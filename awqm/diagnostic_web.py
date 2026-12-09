"""Opt-in HTTPS view for the read-only diagnostic Windows service.

The listener accepts only configured source networks and a fixed Host header.
Its bounded request pool never starts collection commands. The sole SSH
operation is coordinated, temporary personal-credential verification.
"""
import hashlib,html,hmac,ipaddress,json,ssl,sqlite3,threading,time,re
from pathlib import Path
from http.server import BaseHTTPRequestHandler,ThreadingHTTPServer
from http.cookies import SimpleCookie,CookieError
from urllib.parse import urlsplit,parse_qs
from .auth import Auth,AuthBusy,AuthDenied,ArubaVerifier,ReauthenticationDenied
from .web_config import tls_context
from .diagnostic_exports import ExportDenied, prepare_export
from .report_jobs import ReportJobs, ReportNotReady, ReportQueueFull
from .audit import AuditLog
from .display_settings import service_groups
from .incidents import ReviewConflict
from .operations_queries import READ_PATHS, query_fields, read_query
from .operations_capacity import Capacity
from .operations_overview import summarize
from .operations_shell import APP_ICON, operations_shell
from .manual_jobs import ManualReservations,ReservationRejected
from .operations import OperationConflict,OperationRejected
from .notifications import Notifications,Busy as NotificationBusy
from wsproto.utilities import LocalProtocolError,RemoteProtocolError
from .http_bounds import ConnectionDeadline,HeaderBudget
from .internal_diagnostics import record_suppressed_exception
from .user_interests import UserInterests,InterestRejected

STATIC = Path(__file__).with_name("static")
COOKIE="__Host-awqm_session"

def certificate_status(expires_at, now):
    seconds_left=expires_at-now
    days=max(0,seconds_left//86400)
    if seconds_left<=0: level="expired"
    elif seconds_left<=7*86400: level="urgent"
    elif seconds_left<=30*86400: level="warning"
    else: level="normal"
    return {"certificate_days":int(days),"certificate_warning":level!="normal","certificate_warning_level":level}

class CoordinatedVerifier:
    def __init__(self,worker,gate,verify,stop,operations=None):
        self.worker=worker;self.gate=gate;self.verify=verify;self.stop=stop;self.operations=operations
    def __call__(self,user,password):
        w=self.worker
        if self.stop.is_set() or getattr(w,"maintenance_requested",False) or not w.lock.acquire(blocking=False):
            raise AuthBusy("controller busy")
        try:
            if self.operations is not None:
                try:paused=self.operations.paused(w.controller)
                except (OSError,sqlite3.Error,RuntimeError,ValueError):raise AuthBusy("operation state unavailable") from None
                if paused:raise AuthBusy("controller paused")
            p=w.schedule.protection
            now=w.clock()
            if (w.session is None or w.blocked or w.schedule.paused or p.effective(now)!="normal"
                or p.last_cpu is None or p.last_cpu>=70 or p.budget(now,300)>=120):
                raise AuthBusy("controller not available for authentication")
            if not self.gate.lock.acquire(blocking=False):
                raise AuthBusy("authentication gate busy")
            try:
                if self.stop.is_set():raise AuthBusy("service stopping")
                # Account temporary authentication time against the same
                # controller's CLI budget to avoid invisible load.
                started=w.clock()
                try:
                    return self.verify(user,password)
                finally:
                    p.account(started,w.clock())
            finally:self.gate.lock.release()
        finally:w.lock.release()

class RestrictedTLS(ThreadingHTTPServer):
    daemon_threads=False
    block_on_close=True
    request_queue_size=32
    def __init__(self,cfg,handler,context,max_connections=24):
        self.cfg=cfg;self.context=context;self.capacity=threading.BoundedSemaphore(max_connections)
        self.report_jobs=ReportJobs()
        super().__init__((cfg.bind,cfg.port),handler)
    def server_close(self):
        self.report_jobs.close()
        super().server_close()
    def verify_request(self,request,address):
        try:addr=ipaddress.IPv4Address(address[0])
        except ValueError:return False
        return time.time()<self.cfg.expires_at and any(addr in n for n in self.cfg.networks)
    def process_request(self,request,client_address):
        # Ten persistent WSS connections leave fourteen HTTPS slots. A
        # simultaneous search and session check can briefly need more.
        # Wait in the single accept loop, before creating a worker or doing
        # TLS. A sustained overload still closes the unadmitted socket.
        if not self.capacity.acquire(timeout=0.2):
            self.shutdown_request(request);return
        try:super().process_request(request,client_address)
        except BaseException:
            self.capacity.release();raise
    def process_request_thread(self,request,client_address):
        conn=None
        try:
            request.settimeout(5)
            conn=self.context.wrap_socket(request,server_side=True)
            conn.settimeout(10)
            self.finish_request(conn,client_address)
        except (OSError,ssl.SSLError,ValueError):pass
        except Exception as exc:
            # Avoid logging request bodies, identities, tokens or exception text.
            record_suppressed_exception("diagnostic_web.request_thread", exc)
        finally:
            try:self.shutdown_request(conn if conn is not None else request)
            finally:self.capacity.release()

def handler_for(view,auth,audit,cfg,manual=None,operations=None,stop=None,http_deadline=30,maintenance_status=None,interests=None,service_targets=None,workers=None,display_groups=None,display_group_error=False):
    notifications=Notifications(view,auth,cfg,stop)
    capacity = Capacity(view.store.root) if getattr(view, "store", None) is not None else None
    class Handler(BaseHTTPRequestHandler):
        protocol_version="HTTP/1.0"
        def setup(self):
            super().setup()
            self.http_deadline=ConnectionDeadline(self.connection,http_deadline)
        def finish(self):
            if hasattr(self,"http_deadline"):self.http_deadline.disarm()
            super().finish()
        def parse_request(self):
            # Request line and total header bytes are independently bounded.
            if len(self.raw_requestline)>8192:
                self.requestline="";self.request_version="HTTP/1.0";self.command=""
                self.close_connection=True
                self.send_error(414,"Request line too long")
                return False
            original=self.rfile
            self.rfile=HeaderBudget(original)
            try:ok=super().parse_request()
            finally:self.rfile=original
            if ok and getattr(self.headers,"defects",()):
                self.send_error(400,"Malformed headers");return False
            return ok
        def log_message(self,*a):pass
        def _local(self):
            # No proxy trust or X-Forwarded-For. TLS name and port are fixed.
            return self.headers.get_all("Host")==[cfg.authority] and time.time()<cfg.expires_at
        def _token(self):
            try:
                headers=self.headers.get_all("Cookie",[])
                if len(headers)!=1:return None
                jar=SimpleCookie(headers[0])
                return jar[COOKIE].value if COOKIE in jar else None
            except (CookieError,ValueError):return None
        def _send(self,status,body=b"",kind="text/plain; charset=utf-8",headers=()):
            self.send_response(status)
            self.send_header("Content-Type",kind)
            self.send_header("Content-Length",str(len(body)))
            self.send_header("Cache-Control","no-store")
            self.send_header("X-Content-Type-Options","nosniff")
            # Browser navigation POSTs use the document's referrer policy
            # when serializing Origin. Retain the exact same-origin POST gate
            # and prevent document referrers from leaving this origin.
            policy="same-origin" if kind.split(";",1)[0]=="text/html" else "no-referrer"
            self.send_header("Referrer-Policy",policy)
            self.send_header("X-Frame-Options","DENY")
            self.send_header("Content-Security-Policy","default-src 'self'; connect-src 'self' wss://"+cfg.authority+"; form-action 'self'; frame-ancestors 'none'; object-src 'none'; base-uri 'none'")
            self.send_header("Connection","close")
            for k,v in headers:self.send_header(k,v)
            self.end_headers()
            if body:self.wfile.write(body)
        def _json(self,status,value):
            self._send(status,json.dumps(value,ensure_ascii=False,allow_nan=False).encode("utf-8"),"application/json; charset=utf-8")
        def _attachment(self,report):
            mime,filename,body=report
            self._send(200,body,mime,(("Content-Disposition",'attachment; filename="'+filename+'"'),))
        @staticmethod
        def _report_owner(session):
            return hashlib.sha256((session.role+"|"+session.csrf).encode("ascii")).hexdigest()
        def _login(self,status=200,message=""):
            page=("<!doctype html><html lang='ko'><meta charset='utf-8'><meta name='viewport' content='width=device-width,initial-scale=1'>"
                "<title>AWQM 진단 로그인</title><link rel='stylesheet' href='/diagnostic.css'>"
                "<body class='login'><main><h1>AWQM</h1><p>기존 Aruba 개인 계정 · 현장 검증 전 진단 모드</p>"
                "<p>"+html.escape(message)+"</p><form action='/auth/login' method='post'>"
                "<label>Aruba ID<input name='username' required maxlength='128' autocomplete='username'></label>"
                "<label>비밀번호<input name='password' type='password' required maxlength='1024' autocomplete='current-password'></label>"
                "<button type='submit'>로그인</button></form></main>"
                "<script src='/login-detail.js' defer></script></body></html>")
            self._send(status,page.encode("utf-8"),"text/html; charset=utf-8")
        def _redirect(self,cookie):
            self._send(303,headers=(("Location","/"),("Set-Cookie",cookie)))
        def _form(self,fields,optional=()):
            types=self.headers.get_all("Content-Type",[])
            if self.headers.get_all("Transfer-Encoding") or len(types)!=1 or types[0].split(";")[0]!="application/x-www-form-urlencoded":
                raise ValueError("invalid form")
            lengths=self.headers.get_all("Content-Length",[])
            if len(lengths)!=1 or not re.fullmatch(r"[0-9]{1,5}",lengths[0]):raise ValueError("invalid form length")
            n=int(lengths[0])
            if not 1<=n<=8192:raise ValueError("invalid form length")
            raw=self.rfile.read(n)
            if len(raw)!=n:raise ValueError("truncated form")
            allowed=fields|set(optional)
            q=parse_qs(raw.decode("utf-8"),strict_parsing=True,keep_blank_values=True,max_num_fields=len(allowed))
            if not fields<=q.keys()<=allowed or any(len(v)!=1 for v in q.values()):raise ValueError("invalid form")
            return {k:v[0] for k,v in q.items()}
        def _query(self,path,fields,optional=()):
            return query_fields(path, fields, optional)
        def _notifications(self):
            token=self._token()
            try:
                auth.session(token,touch=False)
                ws,reply=notifications.handshake(self.headers,self.request_version,self.path)
            except AuthDenied:self._send(401);return
            except PermissionError:self._send(403);return
            except (ValueError,LocalProtocolError,RemoteProtocolError):self._send(400);return
            try:
                with notifications.slot(token):
                    if not self.http_deadline.disarm():return
                    self.close_connection=True
                    # From here onward only WebSocket bytes may be written.
                    try:notifications.run(self.connection,ws,reply,token)
                    except (AuthDenied,OSError,ValueError,LocalProtocolError,RemoteProtocolError):pass
            except NotificationBusy:self._send(503)
        def _view_id(self):
            expected = self.headers.get_all("X-AWQM-View", [])
            if len(expected) > 1:
                raise AuthDenied("ambiguous session view")
            return expected[0] if expected else None

        def do_GET(self):
            if not self._local():self._send(403);return
            if self.headers.get_all("Transfer-Encoding") or self.headers.get_all("Content-Length",[]) not in ([],["0"]):
                self._send(400);return
            path=urlsplit(self.path)
            if path.path=="/ws/updates":self._notifications();return
            # Public login assets contain no telemetry or session data.
            if path.path=="/diagnostic.css" and not path.query:
                self._send(200,(STATIC/"diagnostic.css").read_bytes(),"text/css; charset=utf-8");return
            if self.path=="/login-detail.js":
                self._send(200,(STATIC/"login-detail.js").read_bytes(),"text/javascript; charset=utf-8");return
            try:
                expected = self._view_id()
                s=auth.session(self._token(),view_id=expected,
                               touch=path.path in ("/","/api/history","/api/history.csv","/api/history.html","/api/admin/status","/api/incidents","/api/incidents/as-of","/api/incident","/api/incident/summary","/api/incident/report.csv","/api/incident/report.html","/api/neighbors","/api/ap-radios","/api/observations/ap","/api/observations/clients","/api/observations/diagnostics","/api/association-history","/api/admin/collection","/api/admin/selected-history","/api/admin/cl02-history","/api/admin/cl02-history.csv","/api/admin/cl02-history.html","/api/rf/groups","/api/rf/rankings","/api/rf/radio","/api/rf/export.xlsx","/api/rf/export.html"))
            except AuthDenied:
                if self.path=="/":self._login()
                else:self._json(401,{"error":"authentication_required"})
                return
            if self.path == "/api/ui-session":
                # Excluded from the touch list above, including on idle pages.
                self._send(204 if expected else 400)
                return
            try:
                if self.path=="/":
                    page = operations_shell(desktop=False, role=s.role, csrf=s.csrf, session_view=s.view_id,
                                            preference_scope=hashlib.sha256(("awqm-ui3:" + s.username).encode()).hexdigest())
                    self._send(200,page,"text/html; charset=utf-8")
                elif self.path == "/app.ico":
                    self._send(200, APP_ICON.read_bytes(), "image/x-icon")
                elif self.path in ("/unified.css", "/unified.js"):
                    mime = "text/css" if self.path.endswith(".css") else "text/javascript"
                    self._send(200, (STATIC/self.path[1:]).read_bytes(), mime + "; charset=utf-8")
                elif self.path in ("/diagnostic.js", "/diagnostic-dom.js", "/diagnostic-charts.js", "/diagnostic-panels.js"):
                    self._send(200,(STATIC/self.path[1:]).read_bytes(),"text/javascript; charset=utf-8")
                elif self.path=="/cli-structure.js":
                    self._send(200,(STATIC/"cli-structure.js").read_bytes(),"text/javascript; charset=utf-8")
                elif path.path in READ_PATHS:
                    def overview(active_view, filters):
                        svc_status = []
                        reg_ids = None
                        if service_targets:
                            reg_ids = tuple(t.id for t in service_targets)
                            worker_map = workers or {}
                            for target in service_targets:
                                w = worker_map.get(target.id)
                                pipe = getattr(w, "radio_pipeline_snapshot", None) if w is not None else None
                                pipe = pipe if isinstance(pipe, dict) else {}
                                svc_status.append({
                                    "id": target.id,
                                    "display_group": (display_groups or {}).get(target.id),
                                    "display_group_error": display_group_error,
                                    "management_ip": target.ip if s.role == "admin" else None,
                                    "connected": bool(pipe.get("connected")),
                                    "blocked": pipe.get("blocked"),
                                    "paused": bool(pipe.get("paused") or pipe.get("maintenance")),
                                    "retry_after_seconds": pipe.get("retry_after_seconds"),
                                    "connection_error": pipe.get("connection_error"),
                                })
                        return summarize(active_view, filters, source="service", storage={"scope":"service"},
                                         controller_status=svc_status, registered_controllers=reg_ids,
                                         capacity=capacity if s.role == "admin" else None, show_path=s.role == "admin")
                    def command_periods():
                        outputs = []
                        for target in service_targets or ():
                            plan = getattr((workers or {}).get(target.id), "collection_period_plan", None)
                            outputs.append({"id": target.id, "schedule": plan() if callable(plan) else None})
                        return {"source": "service", "controllers": outputs}
                    rf_ctx = {
                        "display_groups": display_groups or {},
                        "display_group_error": bool(display_group_error),
                        "registered_controllers": tuple(t.id for t in service_targets) if service_targets else None,
                    }
                    status, data = read_query(path, view, lambda event, target=None: audit.record(s.username, event, target),
                                              interests=interests, overview=overview,
                                              source="service", role=s.role, desktop_cache=None,
                                              manual_available=bool(manual is not None and (not hasattr(manual, "stop") or not manual.stop.is_set())),
                                              rf_context=rf_ctx if path.path.startswith("/api/rf/") or path.path=="/api/radios" else None,
                                              command_periods=command_periods)
                    self._json(status, data)
                elif path.path in ("/api/report-jobs/status","/api/report-jobs/download"):
                    job_id=self._query(path,{"id"})["id"]
                    owner=self._report_owner(s)
                    try:
                        state=self.server.report_jobs.status(owner,job_id)
                        if path.path.endswith("/status"):
                            self._json(200,{"state":state})
                        elif state=="ready":
                            audit.record(s.username,"report_download")
                            self._attachment(self.server.report_jobs.take(owner,job_id))
                        else:self._json(409,{"error":"report_not_ready"})
                    except KeyError:self._json(404,{"error":"unknown_report"})
                    except ReportNotReady:self._json(409,{"error":"report_not_ready"})
                elif path.path in ("/api/history.csv","/api/history.html","/api/incident/report.csv",
                                    "/api/incident/report.html","/api/incidents/manual-investigation.csv",
                                    "/api/incidents/manual-investigation.html","/api/admin/cl02-history.csv","/api/admin/cl02-history.html",
                                    "/api/rf/export.xlsx","/api/rf/export.html"):
                    rf_ctx = {
                        "display_groups": display_groups or {},
                        "display_group_error": bool(display_group_error),
                        "registered_controllers": tuple(t.id for t in service_targets) if service_targets else None,
                    }
                    event,target,render=prepare_export(
                        self.path,s.role,view,self._query,
                        host_source="service",manual_available=bool(manual is not None and (not hasattr(manual, "stop") or not manual.stop.is_set())),
                        rf_context=rf_ctx if path.path.startswith("/api/rf/") else None,
                    )
                    audit.record(s.username,event,target)
                    self._attachment(render())
                elif self.path=="/api/manual-jobs":
                    self._json(200,manual.list(s.username) if manual is not None else {"enabled":False,"epoch":None,"rows":[],"total":0})
                elif self.path=="/api/interests":
                    if s.role not in ("operator","admin"):raise AuthDenied("role denied")
                    result=interests.list(s.username,view) if interests is not None else {"rows":[],"total":0,"limit":20}
                    audit.record(s.username,"interest_list","self")
                    self._json(200,result)
                elif path.path=="/api/association-history":
                    if s.role!="admin":self._json(403,{"error":"access_denied"});return
                    q=self._query(path,{"id","page"})
                    audit.record(s.username,"association_history")
                    self._json(200,view.association_page(q["id"],int(q["page"])))
                elif self.path=="/api/admin/collection":
                    if s.role!="admin":self._json(403,{"error":"access_denied"});return
                    if operations is None:self._json(200,{"enabled":False});return
                    self._json(200,{"enabled":True,"desired":operations.snapshot(),"applied":view.operation_status(),
                                    "recent":operations.recent()})
                elif path.path=="/api/admin/cl02-history":
                    if s.role!="admin":self._json(403,{"error":"access_denied"});return
                    q=self._query(path,{"start","end"},optional=("page","size"))
                    start,end=int(q["start"]),int(q["end"])
                    audit.record(s.username,"cl02_history")
                    result=view.cluster_transition_history(start,end,int(q.get("page",1)),int(q.get("size",20)))
                    self._json(200,result)
                elif path.path=="/api/admin/selected-history":
                    if s.role!="admin":self._json(403,{"error":"access_denied"});return
                    q=self._query(path,{"controller","command","start","end"},
                                  optional=("limit","after_time","after_id"))
                    if ("after_time" in q)!=("after_id" in q):
                        raise ValueError("invalid selected history cursor")
                    after=(int(q["after_time"]),q["after_id"]) if "after_time" in q else None
                    # No arbitrary query strings, AP identities or receipt IDs
                    # in the audit target. Audit failure prevents disclosure.
                    audit.record(s.username,"selected_history")
                    self._json(200,view.selected_history_page(q["controller"],q["command"],
                               int(q["start"]),int(q["end"]),int(q.get("limit",20)),after))
                elif self.path=="/api/admin/status":
                    if s.role!="admin":self._json(403,{"error":"access_denied"});return
                    audit.record(s.username,"admin_status")
                    self._json(200,{"audit":audit.summary(),**certificate_status(cfg.expires_at,int(time.time())),
                        "field_validated":False,
                        "configured_role_counts":auth.role_counts(),
                        "automatic_detail":view.client_enabled,"raw_client_identity_storage":False,
                        "pseudonymous_association_history":view.association_history is not None,
                        "selected_history_capacity":view.selected_history_capacity(),
                        "maintenance":maintenance_status() if maintenance_status else {"available":False}})
                else:self._send(404)
            except ExportDenied:self._json(403,{"error":"access_denied"})
            except (ValueError,TypeError,OverflowError):self._json(400,{"error":"invalid_request"})
            except (RuntimeError,sqlite3.Error,OSError):self._json(503,{"error":"data_or_audit_unavailable"})
        def do_POST(self):
            if not self._local() or self.headers.get_all("Origin")!=["https://"+cfg.authority]:
                self._send(403);return
            try:
                if self.path=="/auth/login":
                    d=self._form({"username","password"})
                    try:token=auth.login(d["username"],d["password"])
                    finally:d.clear()
                    self._redirect(COOKIE+"="+token+"; Path=/; Secure; HttpOnly; SameSite=Strict")
                elif self.path=="/auth/logout":
                    d=self._form({"csrf"})
                    auth.logout(self._token(),d["csrf"])
                    self._redirect(COOKIE+"=; Path=/; Max-Age=0; Secure; HttpOnly; SameSite=Strict")
                elif self.path=="/api/report-jobs":
                    s=auth.session(self._token(),view_id=self._view_id())
                    d=self._form({"csrf","source"})
                    if not hmac.compare_digest(d["csrf"],s.csrf):
                        self._json(403,{"error":"invalid_request"});return
                    rf_ctx = {
                        "display_groups": display_groups or {},
                        "display_group_error": bool(display_group_error),
                        "registered_controllers": tuple(t.id for t in service_targets) if service_targets else None,
                    }
                    event,target,render=prepare_export(
                        d["source"],s.role,view,self._query,
                        host_source="service",manual_available=bool(manual is not None and (not hasattr(manual, "stop") or not manual.stop.is_set())),
                        rf_context=rf_ctx if d["source"].startswith("/api/rf/") else None,
                    )
                    audit.record(s.username,event,target)
                    job_id=self.server.report_jobs.submit(self._report_owner(s),render)
                    self._json(202,{"id":job_id})
                elif self.path in ("/api/admin/collection","/api/admin/collection/reauth"):
                    token=self._token()
                    s=auth.session(token,view_id=self._view_id())
                    if s.role!="admin":self._json(403,{"error":"access_denied"});return
                    challenge=self.path.endswith("/reauth")
                    fields={"csrf","target","action","revision"}
                    d=self._form(fields|{"password"}) if challenge else self._form(fields,optional=("proof",))
                    if not d["csrf"].isascii() or not hmac.compare_digest(d["csrf"],s.csrf):raise AuthDenied("invalid csrf")
                    if operations is None:raise OperationRejected("operation_control_unavailable")
                    target,action=d["target"],d["action"]
                    if target!="all" and target not in operations.controllers:raise OperationRejected("unknown_controller")
                    if action not in ("pause","resume") or not re.fullmatch(r"[0-9]{1,19}",d["revision"]):
                        raise OperationRejected("invalid_operation")
                    revision=int(d["revision"])
                    scope=(target,action,revision)
                    if challenge:
                        if operations.snapshot()["revision"]!=revision:raise OperationConflict("operation_revision_changed")
                        try:proof=auth.reauthenticate_collection(token,d["csrf"],scope,d["password"])
                        finally:d.clear()
                        self._json(200,{"proof":proof});return
                    with auth.authorize_collection(token,d["csrf"],scope,d.get("proof")) as user:
                        result=operations.set("web:"+user,target,action=="pause",revision)
                    self._json(200,result)
                elif self.path in ("/api/manual-jobs/reserve","/api/manual-jobs/cancel"):
                    s=auth.session(self._token(),view_id=self._view_id())
                    if s.role not in ("operator","admin"):raise AuthDenied("role denied")
                    reserve=self.path.endswith("/reserve")
                    d=self._form({"csrf","epoch","request_id","id"} if reserve else {"csrf","epoch","receipt_id"})
                    if not hmac.compare_digest(d["csrf"],s.csrf):raise AuthDenied("invalid csrf")
                    if manual is None:raise ReservationRejected("manual_detail_disabled")
                    if reserve:self._json(200,manual.reserve(s.username,d["epoch"],d["request_id"],d["id"]))
                    else:self._json(200,manual.cancel(s.username,d["epoch"],d["receipt_id"]))
                elif self.path=="/api/incident/review":
                    s=auth.session(self._token(),view_id=self._view_id())
                    if s.role not in ("operator","admin"):raise AuthDenied("role denied")
                    d=self._form({"csrf","id","revision","request_id","verdict","reason","candidate"})
                    if not hmac.compare_digest(d["csrf"],s.csrf):raise AuthDenied("invalid csrf")
                    # The durable review itself records actor, exact evidence,
                    # decision and timestamp in one core transaction.
                    self._json(200,view.incident_review(d["id"],int(d["revision"]),d["request_id"],
                        s.username,d["verdict"],d["reason"],d["candidate"]))
                elif self.path=="/api/association-history/search":
                    s=auth.session(self._token(),view_id=self._view_id())
                    if s.role!="admin":self._json(403,{"error":"access_denied"});return
                    d=self._form({"csrf","id","page","q","ssid","controller","band","start","end"})
                    if not hmac.compare_digest(d["csrf"],s.csrf):raise AuthDenied("invalid csrf")
                    audit.record(s.username,"association_history")
                    self._json(200,view.association_page(d["id"],int(d["page"]),query=d["q"],
                        ssid=d["ssid"],controller=d["controller"],band=d["band"],
                        start=int(d["start"]) if d["start"] else None,end=int(d["end"]) if d["end"] else None))
                elif self.path=="/api/admin/radio-inventory/search":
                    s=auth.session(self._token(),view_id=self._view_id())
                    if s.role!="admin":self._json(403,{"error":"access_denied"});return
                    d=self._form({"csrf","q","page","size","controller","band","freshness","risk_status","ip","group"})
                    if not hmac.compare_digest(d["csrf"],s.csrf):raise AuthDenied("invalid csrf")
                    if not (d["ip"] or d["group"]):raise ValueError("inventory filter required")
                    audit.record(s.username,"ap_inventory_search")
                    self._json(200,view.page(d["q"],int(d["page"]),int(d["size"]),controller=d["controller"],
                        band=d["band"],freshness=d["freshness"],risk_status=d["risk_status"],
                        inventory_ip=d["ip"],ap_group=d["group"]))
                elif self.path in ("/api/interests/add","/api/interests/add-ap","/api/interests/remove"):
                    s=auth.session(self._token(),view_id=self._view_id())
                    if s.role not in ("operator","admin"):raise AuthDenied("role denied")
                    add_ap=self.path.endswith("/add-ap")
                    d=self._form({"csrf","id","anchor"} if add_ap else {"csrf","id"})
                    if not hmac.compare_digest(d["csrf"],s.csrf):raise AuthDenied("invalid csrf")
                    if interests is None:raise InterestRejected("interests_unavailable",503)
                    if add_ap:
                        res=interests.add_ap(s.username,d["id"],d["anchor"],view)
                        audit.record(s.username,"interest_add",d["id"])
                    elif self.path.endswith("/add"):
                        res=interests.add(s.username,d["id"],view)
                        audit.record(s.username,"interest_add",d["id"])
                    else:
                        res=interests.remove(s.username,d["id"],view)
                        audit.record(s.username,"interest_remove",d["id"])
                    self._json(200,res)
                else:self._send(404)
            except ReportQueueFull:self._json(429,{"error":"report_queue_full"})
            except ExportDenied:self._json(403,{"error":"access_denied"})
            except InterestRejected as exc:self._json(exc.status,{"error":exc.reason})
            except (OperationConflict,OperationRejected) as exc:self._json(409,{"error":str(exc)})
            except ReservationRejected as exc:self._json(409,{"error":str(exc)})
            except ReviewConflict:self._json(409,{"error":"evidence_revision_unavailable"})
            except ReauthenticationDenied:self._json(403,{"error":"collection_reauthentication_required"})
            except AuthBusy:
                if self.path=="/api/admin/collection/reauth":self._json(429,{"error":"personal_verification_unavailable"})
                else:self._login(429,"인증 처리 중 또는 보호 정책에 따라 잠시 대기합니다.")
            except AuthDenied:self._login(401,"인증 실패 또는 세션 만료")
            except (ValueError,TypeError,UnicodeError,TimeoutError):self._send(400)
            except (RuntimeError,sqlite3.Error,OSError):self._send(503)
    return Handler

def create_listener(cfg,service_cfg,workers,gate,view,stop,manual_enabled=False,operations=None,maintenance_status=None):
    worker=workers[cfg.controller]
    target=next(t for t in service_cfg.targets if t.id==cfg.controller)
    verifier=CoordinatedVerifier(worker,gate,ArubaVerifier(target.ip,service_cfg.known_hosts),stop,operations=operations)
    audit=AuditLog(service_cfg.root/"logs"/"web-audit.db")
    # Conservative defaults; actual AAA lockout threshold is site-specific.
    auth=Auth(cfg.roles,verifier,user_limit=2,global_limit=20,window=300,audit_sink=audit.auth_event)
    manual=ManualReservations(view,workers,audit,stop,operations=operations) if manual_enabled else None
    interests=UserInterests(view.store.root/"interests.db")
    groups, group_error = service_groups(service_cfg)
    return RestrictedTLS(cfg,handler_for(view,auth,audit,cfg,manual,operations,stop,
        maintenance_status=maintenance_status,interests=interests,service_targets=service_cfg.targets,
        workers=workers,display_groups=groups,display_group_error=group_error),tls_context(cfg.cert,cfg.key))
