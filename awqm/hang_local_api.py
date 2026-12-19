"""Service-owned loopback delegation for explicitly mapped local Windows operators."""
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, HTTPServer

from .http_bounds import NumericLoopbackBind
from threading import Thread
from urllib.parse import urlsplit
import hmac
import json
import os
import secrets
import time

from . import hang_web
from .audit import AuditLog
from .service_config import load_hang_policy, safe_path, set_hang_pilot
from .web_config import tls_context


def _principal(cfg, web):
    path = safe_path(cfg.root, "config/hang-local-api.json")
    if not path.exists():
        return None
    if web is None or path.stat().st_size > 4096:
        raise ValueError("local delegation requires an approved web identity")
    with path.open(encoding="utf-8") as stream:
        data = json.load(stream)
    if (type(data) is not dict or set(data) != {"version","windows_account","web_user"}
            or type(data["version"]) is not int or data["version"] != 1
            or not isinstance(data["windows_account"],str) or not 1 <= len(data["windows_account"]) <= 128
            or not isinstance(data["web_user"],str) or data["web_user"] not in web.roles):
        raise ValueError("invalid delegated desktop principal")
    from .windows_security import account_sid
    return account_sid(data["windows_account"]), data["web_user"], web.roles[data["web_user"]]


def dispatch(cfg, view, workers, audit, principal, method, target, data, stop):
    """No proxy for arbitrary hosts, URLs, commands, usernames, or credentials."""
    _, actor, role = principal
    route = urlsplit(target)
    if (role not in ("admin","operator") or route.scheme or route.netloc or route.fragment
            or len(target) > 4096 or type(data) is not dict or stop.is_set()):
        return 403, {"error": "local_service_denied"}
    event = lambda name: audit.record(actor,name)
    if method == "GET" and not data:
        if route.path == "/api/hang/overview" and not route.query:
            return 200, hang_web.overview(view, cfg.root, cfg.hang_detection)
        if route.path in hang_web.READS:
            from .display_settings import service_groups
            from .hang_roles import MM
            owners = {target.ip: target.id for target in cfg.targets}
            def scope_context():
                labels, errors = service_groups(cfg)
                excluded = set()
                for target in cfg.targets:
                    gate = getattr(workers.get(target.id), "role_gate", None)
                    if gate is not None and gate.status(target.id, target.ip).get("role") == MM:
                        excluded.add(target.id)
                return {"registered_controllers": tuple(owners.values()),
                        "excluded_managers": lambda: excluded,
                        "display_groups": labels, "display_group_error": errors}
            return hang_web.read(route, view, event, owners=owners, scope_context=scope_context)
        if route.path == "/api/hang/policy" and not route.query:
            policy = load_hang_policy(cfg.root,cfg.hang_detection)
            roles = []
            for t in cfg.targets:
                gate = workers[t.id].role_gate
                if gate is not None:
                    roles.append(hang_web.node_status(cfg.root,t.id,t.ip,gate,policy))
            return 200, {"enabled":policy.enabled,"mode":"shadow","path":"PATH_C_PASSIVE_ONLY","roles":roles}
    if method != "POST" or route.query:
        return 404, {"error":"local_route_unknown"}
    if route.path == "/api/hang/resolve-anchor":
        from .ap_detail_target import binding_from_physical_id
        if set(data) != {"owner","binding"} or not isinstance(data["binding"],str) or len(data["binding"]) != 64:
            raise ValueError("invalid AP binding")
        owner = next((t.id for t in cfg.targets if t.ip == data["owner"]), None)
        matches = {}
        with view.lock:
            now = int(view.clock())
            if owner and view.meta.get("available") and 0 <= now - view.meta["published_at"] <= 20:
                for row in view.rows:
                    physical = view.ap_index.get(row["id"])
                    if not physical or row.get("freshness") != "observed":
                        continue
                    try:
                        same = binding_from_physical_id(physical) == data["binding"]
                    except (ValueError, RuntimeError):
                        continue
                    if same:
                        matches[(physical,row.get("controller"))] = row["id"]
        if len(matches) != 1 or next(iter(matches))[1] != owner:
            return 409, {"error":"hang_ap_unverified"}
        return 200, {"anchor":next(iter(matches.values()))}
    if route.path == "/api/hang/action":
        if data.get("action_type") == "REPORT" and not load_hang_policy(cfg.root,cfg.hang_detection).enabled:
            return 409, {"error":"hang_detection_disabled"}
        return hang_web.record_action(view.store,view,data,actor,event)
    if role != "admin":
        return 403, {"error":"local_service_denied"}
    if route.path == "/api/hang/paths":
        target = next((t for t in cfg.targets if t.id == data.get("id")), None)
        gate = getattr(workers.get(data.get("id")), "role_gate", None)
        return hang_web.set_paths(cfg.root, getattr(target, "ip", None), gate,
                                  load_hang_policy(cfg.root, cfg.hang_detection), data, event)
    if route.path == "/api/hang/trust" and set(data) == {"id","public_key","fingerprint"}:
        w = workers.get(data["id"])
        if w is None or w.role_gate is None:
            return 409, {"error":"hang_role_unavailable"}
        event("hang_host_trust")
        return 200, w.approve_role_key(data["public_key"],data["fingerprint"])
    if route.path == "/api/hang/policy" and set(data) == {"enabled"} and data["enabled"] in ("true","false"):
        event("hang_policy")
        enabled = data["enabled"] == "true"
        set_hang_pilot(cfg.root,enabled)
        return 200, {"enabled":enabled,"restart_required":True}
    if route.path == "/api/hang/role" and set(data) == {"id"}:
        w = workers.get(data["id"])
        if w is None or w.role_gate is None:
            return 409, {"error":"hang_role_unavailable"}
        event("hang_role_recheck")
        w.recheck_role()
        return 202, {"queued":True}
    if route.path == "/api/hang/probe" and set(data) == {"targets"}:
        batch = data["targets"]
        if not isinstance(batch,list) or not 1 <= len(batch) <= 64:
            raise ValueError("invalid registered probes")
        registered = {t.id:t.ip for t in cfg.targets}
        selected = []
        for item in batch:
            if (not isinstance(item,dict) or set(item) != {"id","ip"} or not isinstance(item["id"],str)
                    or item["id"] not in workers or item["id"] in selected or registered.get(item["id"]) != item["ip"]):
                return 409, {"error":"service_target_unverified"}
            if workers[item["id"]].role_gate is None:
                return 409, {"error":"hang_role_unavailable"}
            selected.append(item["id"])
        event("hang_connection_probe")
        return 200, {"ok":True,"targets":[{"id":slot,**workers[slot].request_connection_probe()} for slot in selected]}
    return 404, {"error":"local_route_unknown"}


class _LoopbackServer(NumericLoopbackBind, HTTPServer):
    allow_reuse_address = False

    def handle_error(self, request, client_address):
        # Private API connections never log client addresses or request text.
        pass

    def get_request(self):
        client, peer = super().get_request()
        try:
            client.settimeout(3)
            return self.context.wrap_socket(client, server_side=True), peer
        except BaseException:
            client.close()
            raise


def make_server(tls, token, process):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self,*args):
            pass

        def do_POST(self):
            authority = "127.0.0.1:" + str(self.server.server_port)
            auth = self.headers.get("Authorization","")
            if (self.client_address[0] != "127.0.0.1" or self.path != "/v1" or self.headers.get("Host") != authority
                    or self.headers.get("Origin") is not None or self.headers.get("Transfer-Encoding") is not None
                    or not auth.isascii() or not hmac.compare_digest(auth, "Bearer " + token)):
                self.reply(403,{"error":"local_service_denied"})
                return
            try:
                length = int(self.headers.get("Content-Length","0"))
                if not 1 <= length <= 32768 or self.headers.get("Content-Type") != "application/json":
                    raise ValueError("invalid body")
                data = json.loads(self.rfile.read(length))
                if (not isinstance(data,dict) or set(data) != {"method","path","data"}
                        or not isinstance(data["path"],str)):
                    raise ValueError("invalid request")
                status, payload = process(data["method"],data["path"],data["data"])
            except (TypeError,KeyError,ValueError):
                status, payload = 400, {"error":"invalid_request"}
            except Exception:
                status, payload = 503, {"error":"service_owner_unavailable"}
            self.reply(status,payload)

        def reply(self,status,payload):
            body = json.dumps(payload,ensure_ascii=False,allow_nan=False).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type","application/json; charset=utf-8")
            self.send_header("Cache-Control","no-store")
            self.send_header("Content-Length",str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    server = _LoopbackServer(("127.0.0.1",0), Handler)
    server.context = tls
    return server


def _set_reader(path,service_sid,reader_sid):
    import win32security as w
    acl = w.ACL()
    for sid in {service_sid, "S-1-5-18","S-1-5-32-544"}:
        acl.AddAccessAllowedAce(w.ACL_REVISION,0x1F01FF,w.ConvertStringSidToSid(sid))
    if reader_sid not in {service_sid,"S-1-5-18","S-1-5-32-544"}:
        acl.AddAccessAllowedAce(w.ACL_REVISION,0x120089,w.ConvertStringSidToSid(reader_sid))
    w.SetNamedSecurityInfo(str(path),w.SE_FILE_OBJECT,
                           w.DACL_SECURITY_INFORMATION | w.PROTECTED_DACL_SECURITY_INFORMATION,
                           None,None,acl,None)


def _publish(cfg, reader_sid, value):
    """Stage under the protected root before granting one named SID read access."""
    from .windows_security import account_sid, check_acl
    service_sid = account_sid(cfg.account)
    directory = safe_path(cfg.root,"local-api")
    directory.mkdir(exist_ok=True)
    check_acl(directory,service_sid)
    target = safe_path(directory,reader_sid + ".json")
    stage = safe_path(directory,"pending-" + secrets.token_hex(12))
    try:
        # dir ACL is verified first, so the new file contains no broadly readable secret.
        with stage.open("x",encoding="utf-8") as f:
            check_acl(stage,service_sid)
            json.dump(value,f,ensure_ascii=True)
        _set_reader(stage,service_sid,reader_sid)
        os.replace(stage,target)
        return target
    finally:
        stage.unlink(missing_ok=True)


@contextmanager
def local_service_api(cfg, web, view, workers, stop):
    principal = _principal(cfg,web)
    if principal is None:
        yield
        return
    from .internal_diagnostics import record_suppressed_exception
    token = secrets.token_urlsafe(32)
    audit = AuditLog(safe_path(cfg.root,"logs/web-audit.db"))
    def process(method,path,data):
        if time.time() >= web.expires_at or _principal(cfg,web) != principal:
            return 403,{"error":"local_service_denied"}
        return dispatch(cfg,view,workers,audit,principal,method,path,data,stop)
    server = make_server(tls_context(web.cert,web.key),token,process)
    target = None
    thread = None
    try:
        from cryptography import x509
        from cryptography.hazmat.primitives import serialization
        leaf = x509.load_pem_x509_certificate(web.cert.read_bytes())
        value = {"version":1,"token":token,"port":server.server_port,
                 "hostname":urlsplit("https://" + web.authority).hostname,
                 "cert":leaf.public_bytes(serialization.Encoding.PEM).decode("ascii"),"expires":web.expires_at}
        target = _publish(cfg,principal[0],value)
        thread = Thread(target=server.serve_forever,daemon=True,name="AWQM-service-local-api")
        thread.start()
        yield
    finally:
        if thread is not None and thread.is_alive():
            server.shutdown()
            thread.join()
        server.server_close()
        if target is not None:
            try:
                target.unlink(missing_ok=True)
            except OSError as exc:
                record_suppressed_exception("hang_local_api.cleanup",exc)
