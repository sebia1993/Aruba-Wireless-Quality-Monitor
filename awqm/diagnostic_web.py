"""Opt-in HTTPS view for the read-only diagnostic Windows service.

The listener accepts only configured source networks and a fixed Host header.
Its bounded request pool never starts collection commands. The sole SSH
operation is coordinated, temporary personal-credential verification.
"""
import hashlib,html,hmac,ipaddress,json,ssl,sqlite3,threading,time,re
from pathlib import Path
from contextlib import ExitStack
from .control_ledger import ControlLockBusy, ControlRestoreBlocked
from .restore_preview_receipts import RestorePreviewError
from .policy_restore_transport import (
    POLICY_PREVIEW, POLICY_UPLOAD_ROUTES, POLICY_UPLOAD_MEDIA, POLICY_UPLOAD_CSRF,
    UPLOAD_SLOTS, PolicyBodyTooLarge, read_upload, upload_size,
)
from email.message import Message
from http import HTTPStatus
from io import BytesIO
from types import SimpleNamespace
from http.server import BaseHTTPRequestHandler
from http.cookies import SimpleCookie,CookieError
from urllib.parse import urlsplit,parse_qs,quote
from .auth import Auth,AuthBusy,AuthDenied,ArubaVerifier,ReauthenticationDenied
from .web_config import tls_context
from .diagnostic_exports import ExportDenied, prepare_export
from .report_jobs import ReportJobs, ReportNotReady, ReportQueueFull
from .audit import AuditLog
from .display_settings import service_groups, service_wlc_sites
from .incidents import ReviewConflict
from .operations_queries import (
    AP_AS_OF, AP_WEEKDAY_CLIENTS, AP_CAPACITY, AP_STABILITY, CLIENT_ANALYSIS_PATHS, FLOOR_CLIENT_WEEK, OPERATOR_EVENT_TIMELINE, PREVIOUS_RF, READ_PATHS, WEEKLY_RF_PATHS, WLC_DAILY_COLLECTION, note_identity_payload, previous_rf_query, query_fields, read_query, target_id,
    ap_capacity_response, ap_stability_response, floor_client_response, ap_asof_response, ap_weekday_response, operator_timeline_response, weekly_rf_response, wlc_daily_collection_scope, wlc_pin_identity_payload,
)
from .operations_capacity import Capacity
from .operations_overview import summarize
from .collection_restart import full_restart_scope
from .operations_shell import APP_ICON, operations_shell
from .manual_jobs import ManualReservations,ReservationRejected,preset_snapshot
from .operations import OperationConflict,OperationRejected
from .controller_maintenance import AUDIT_EVENTS, UNDO_AUDIT_EVENT, reported_remaining_seconds
from .notifications import Notifications,Busy as NotificationBusy
from wsproto.utilities import LocalProtocolError,RemoteProtocolError
from .http_bounds import AWQMHTTPServer,BoundedWSGIDispatcher,ConnectionDeadline,HeaderBudget
from .internal_diagnostics import record_suppressed_exception
from .user_interests import UserInterests,InterestRejected
from .ap_alias_backup import decode_alias_backup, encode_alias_backup
from . import ap_pin_backup
from . import hang_web, ap_stability_api
from .hang_roles import MM, UNKNOWN, UNTRUSTED
from .service_config import load_hang_policy, set_hang_pilot

STATIC = Path(__file__).with_name("static")
COOKIE="__Host-awqm_session"
_AP_ALIAS_BACKUP="/api/settings/ap-alias-backup"
_AP_ALIAS_RESTORE_ROWS=10  # Fits the existing 8 KiB bounded form, even UTF-8.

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

class RestrictedTLS(AWQMHTTPServer):
    daemon_threads=False
    block_on_close=True
    request_queue_size=32
    def __init__(self,cfg,handler,context,max_connections=24,*,use_waitress=True):
        self.cfg=cfg;self.context=context;self.capacity=threading.BoundedSemaphore(max_connections)
        self.report_jobs=ReportJobs()
        self._stream_stop = threading.Event()
        self.wsgi_dispatcher = None
        super().__init__((cfg.bind,cfg.port),handler)
        if use_waitress and getattr(handler, "uses_wsgi_dispatch", False):
            try:
                self.wsgi_dispatcher = BoundedWSGIDispatcher()
            except Exception:
                self.server_close()
                raise
    def server_close(self):
        self._stream_stop.set()
        try:
            super().server_close()
        finally:
            dispatcher = self.wsgi_dispatcher
            if dispatcher is not None:
                dispatcher.close()
            self.report_jobs.close()
            close_v15 = getattr(self.RequestHandlerClass, "_close_v15", None)
            if callable(close_v15):
                close_v15()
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

def handler_for(view,auth,audit,cfg,manual=None,operations=None,stop=None,http_deadline=30,maintenance_status=None,interests=None,service_targets=None,workers=None,display_groups=None,display_group_error=False,ap_loss=None,ap_group_loss=None,ap_loss_events=None,ap_intermittent=None,ap_intermittent_events=None,wlc_site_names=None,wlc_site_error=False,wlc_note_proofs=None,command_timeline=None,ap_flap_timeline=None,service_config=None):
    def excluded_managers():
        # Existing role evidence is local. Never ask a worker to run a probe on a read.
        from .hang_roles import MM
        return {t.id for t in service_targets or ()
                if (gate := getattr((workers or {}).get(t.id), "role_gate", None)) is not None
                and gate.status(t.id, t.ip).get("role") == MM}

    notifications=Notifications(view,auth,cfg,stop)
    capacity = Capacity(view.store.root) if getattr(view, "store", None) is not None else None
    _v15_lock = threading.RLock()
    _v15_holder = [None]
    def _v15():
        with _v15_lock:
            if _v15_holder[0] is None:
                from .v15_api import V15Services
                data_dir = view.store.root if getattr(view, "store", None) is not None else (Path(service_config.root) / "data")
                state_root = Path(service_config.root) if service_config is not None else data_dir.parent
                _v15_holder[0] = V15Services(state_root, data_dir, owner="service", clock=getattr(view, "clock", time.time))
            return _v15_holder[0]
    def _release_v15():
        with _v15_lock:
            if _v15_holder[0] is not None:
                _v15_holder[0].close()
                _v15_holder[0] = None
    class Handler(BaseHTTPRequestHandler):
        protocol_version="HTTP/1.0"
        uses_wsgi_dispatch = True
        _close_v15 = staticmethod(_release_v15)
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
        def response_headers(self, kind):
            policy = "same-origin" if kind.split(";", 1)[0] == "text/html" else "no-referrer"
            return [
                ("Content-Type", kind), ("Cache-Control", "no-store"),
                ("X-Content-Type-Options", "nosniff"), ("Referrer-Policy", policy),
                ("X-Frame-Options", "DENY"),
                ("Content-Security-Policy", "default-src 'self'; connect-src 'self' wss://"
                 + cfg.authority + "; form-action 'self'; frame-ancestors 'none'; object-src 'none'; base-uri 'none'"),
            ]

        def _send(self,status,body=b"",kind="text/plain; charset=utf-8",headers=()):
            self.send_response(status)
            for key, value in self.response_headers(kind):
                self.send_header(key, value)
            self.send_header("Content-Length",str(len(body)))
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
                    try:notifications.run(self.connection,ws,reply,token,ingress_stop=self.server._stream_stop)
                    except (AuthDenied,OSError,ValueError,LocalProtocolError,RemoteProtocolError):pass
            except NotificationBusy:self._send(503)
        def _view_id(self):
            expected = self.headers.get_all("X-AWQM-View", [])
            if len(expected) > 1:
                raise AuthDenied("ambiguous session view")
            return expected[0] if expected else None

        def _diagnostic_get(self):
            if not self._local():self._send(403);return
            if self.headers.get_all("Transfer-Encoding") or self.headers.get_all("Content-Length",[]) not in ([],["0"]):
                self._send(400);return
            path=urlsplit(self.path)
            # Public login assets contain no telemetry or session data.
            if path.path=="/diagnostic.css" and not path.query:
                self._send(200,(STATIC/"diagnostic.css").read_bytes(),"text/css; charset=utf-8");return
            if self.path=="/login-detail.js":
                self._send(200,(STATIC/"login-detail.js").read_bytes(),"text/javascript; charset=utf-8");return
            try:
                expected = self._view_id()
                s=auth.session(self._token(),view_id=expected,
                               touch=path.path in ("/","/api/history","/api/history.csv","/api/history.html","/api/admin/status","/api/incidents","/api/incidents/as-of","/api/incident","/api/incident/summary","/api/incident/report.csv","/api/incident/report.html","/api/neighbors","/api/ap-radios","/api/observations/ap","/api/observations/clients","/api/observations/diagnostics","/api/association-history","/api/admin/collection","/api/admin/selected-history","/api/admin/cl02-history","/api/admin/cl02-history.csv","/api/admin/cl02-history.html","/api/rf/groups","/api/rf/rankings","/api/rf/radio","/api/rf/export.xlsx","/api/rf/export.html","/api/rf/export.csv"))
            except AuthDenied:
                if self.path.partition("?")[0]=="/":self._login()
                else:self._json(401,{"error":"authentication_required"})
                return
            if self.path == "/api/ui-session":
                # Excluded from the touch list above, including on idle pages.
                self._send(204 if expected else 400)
                return
            try:
                if self.path.partition("?")[0]=="/":
                    page = operations_shell(desktop=False, role=s.role, csrf=s.csrf, session_view=s.view_id,
                                            preference_scope=hashlib.sha256(("awqm-ui3:" + s.username).encode()).hexdigest())
                    self._send(200,page,"text/html; charset=utf-8")
                elif self.path == "/app.ico":
                    self._send(200, APP_ICON.read_bytes(), "image/x-icon")
                elif self.path in ("/tab-good.svg", "/tab-warn.svg", "/tab-bad.svg"):
                    self._send(200, (STATIC/self.path[1:]).read_bytes(), "image/svg+xml")
                elif self.path in ("/unified.css", "/unified.js"):
                    mime = "text/css" if self.path.endswith(".css") else "text/javascript"
                    self._send(200, (STATIC/self.path[1:]).read_bytes(), mime + "; charset=utf-8")
                elif self.path in ("/diagnostic.js", "/diagnostic-dom.js", "/diagnostic-charts.js", "/diagnostic-panels.js", "/portable-backup.js", "/hang-panel.js", "/v15-panels.js", "/ap-availability.js"):
                    self._send(200,(STATIC/self.path[1:]).read_bytes(),"text/javascript; charset=utf-8")
                elif self.path=="/cli-structure.js":
                    self._send(200,(STATIC/"cli-structure.js").read_bytes(),"text/javascript; charset=utf-8")
                elif path.path == ap_stability_api.ROUTE:
                    if not expected or s.role not in ("operator", "admin"):
                        self._json(403, {"error":"access_denied"})
                        return
                    self._json(*ap_stability_api.route(
                        view.store.stability, path, None, admin=s.role=="admin", actor=s.username, now=int(view.clock()),
                        audit=lambda event:audit.record(s.username,event), rf_view=view,
                        rf_context={"excluded_managers":excluded_managers, "display_groups": display_groups or {},
                                    "display_group_error": bool(display_group_error),
                                    "registered_controllers":tuple(t.id for t in service_targets) if service_targets else None},
                        controllers=tuple(t.id for t in service_targets or ()),
                        watch_registry={t.id:t.ip for t in (service_targets or ())},
                        watch_workers=lambda: workers))
                elif path.path=="/api/settings/note-identities":
                    if not expected or s.role not in ("operator","admin"):
                        self._json(401,{"error":"authentication_required"});return
                    if interests is None:
                        self._json(503,{"error":"memo_scope_unavailable"});return
                    q=query_fields(path,{"kind"})
                    if q["kind"]=="ap":
                        refs=(interests.ap_note_id(s.username,physical)
                              for physical in view.current_physical_alias_targets())
                    elif q["kind"] in ("wlc","wlc-pins"):
                        identities={target.id:interests.wlc_note_id(s.username,target.id,target.ip,
                                    (wlc_note_proofs or {}).get(target.id,"")) for target in service_targets or ()}
                        if q["kind"]=="wlc-pins":
                            self._json(200,wlc_pin_identity_payload(identities));return
                        refs=identities.values()
                    else:
                        raise ValueError("invalid memo scope")
                    self._json(200,note_identity_payload(q["kind"],refs))
                elif path.path==ap_pin_backup.ROUTE:
                    if not expected or s.role not in ("operator","admin"):
                        self._json(401,{"error":"authentication_required"});return
                    if interests is None:
                        self._json(503,{"error":"interests_unavailable"});return
                    query_fields(path,())
                    raw=interests.export_ap_pin_backup(s.username,view)
                    self._attachment(("application/json; charset=utf-8",ap_pin_backup.FILENAME,raw))
                elif path.path==_AP_ALIAS_BACKUP:
                    if not expected or s.role not in ("operator","admin"):
                        self._json(401,{"error":"authentication_required"});return
                    if interests is None:
                        self._json(503,{"error":"ap_alias_unavailable"});return
                    query_fields(path,())
                    raw=interests.export_ap_aliases(s.username,view)
                    self._attachment(("application/json; charset=utf-8","AWQM-ap-location-aliases.json",raw))
                elif path.path=="/api/observations/ap-alias":
                    if not expected or s.role not in ("operator","admin"):
                        self._json(401,{"error":"authentication_required"});return
                    if interests is None:
                        self._json(503,{"error":"ap_alias_unavailable"});return
                    q=query_fields(path,{"anchor"})
                    physical=view.current_physical_alias_target(target_id(q["anchor"]))
                    if physical is None:
                        self._json(404,{"error":"target_not_found"});return
                    self._json(200,{"label":interests.ap_alias_lookup(s.username)(physical)})
                elif (path.path == PREVIOUS_RF or path.path in WEEKLY_RF_PATHS):
                    origin = "https://" + cfg.authority
                    if (not expected or s.role not in ("operator","admin")
                            or self.headers.get_all("Origin", []) not in ([], [origin])
                            or self.headers.get_all("Sec-Fetch-Site", []) not in ([], ["same-origin"])):
                        self._json(403,{"error":"access_denied"});return
                    slots = tuple(t.id for t in service_targets or ())
                    # A per-view authenticated grant, not a client-chosen query parameter.
                    grant = f"service:{s.role}:{s.view_id}"
                    if path.path in WEEKLY_RF_PATHS:
                        status,result = weekly_rf_response(path, view, slots=slots, grant=grant)
                    else:
                        token, weekday, maintenance = previous_rf_query(path)
                        status = 200
                        result = view.previous_rf(token, controller_scope=slots, grant=grant,
                                                  maintenance=maintenance, previous_weekday=weekday)
                    try:
                        current = auth.session(self._token(), view_id=expected, touch=False)
                    except AuthDenied:
                        self._json(401,{"error":"authentication_required"});return
                    if (current.role, current.username, current.view_id) != (s.role, s.username, s.view_id):
                        self._json(403,{"error":"access_denied"});return
                    self._json(status,result)
                elif path.path == OPERATOR_EVENT_TIMELINE:
                    origin = "https://" + cfg.authority
                    if (not expected or s.role not in ("operator","admin")
                            or self.headers.get_all("Origin", []) not in ([], [origin])
                            or self.headers.get_all("Sec-Fetch-Site", []) not in ([], ["same-origin"])):
                        self._json(403,{"error":"access_denied"});return
                    status, result = operator_timeline_response(
                        path,view,slots=tuple(t.id for t in service_targets or ()),commands=command_timeline,
                        flap_events=ap_flap_timeline or ap_intermittent_events,down_events=ap_loss_events,
                    )
                    try:
                        current = auth.session(self._token(), view_id=expected, touch=False)
                    except AuthDenied:
                        self._json(401,{"error":"authentication_required"});return
                    if (current.role, current.username, current.view_id) != (s.role, s.username, s.view_id):
                        self._json(403,{"error":"access_denied"});return
                    self._json(status,result)
                elif path.path == AP_AS_OF:
                    origin = "https://" + cfg.authority
                    if (not expected or s.role not in ("operator","admin")
                            or self.headers.get_all("Origin",[]) not in ([],[origin])
                            or self.headers.get_all("Sec-Fetch-Site",[]) not in ([],["same-origin"])):
                        self._json(403,{"error":"access_denied"});return
                    status,result=ap_asof_response(path,view,tuple(t.id for t in service_targets or ()))
                    try:
                        current=auth.session(self._token(),view_id=expected,touch=False)
                    except AuthDenied:
                        self._json(401,{"error":"authentication_required"});return
                    if (current.role,current.username,current.view_id)!=(s.role,s.username,s.view_id):
                        self._json(403,{"error":"access_denied"});return
                    self._json(status,result)
                elif path.path in CLIENT_ANALYSIS_PATHS:
                    origin = "https://" + cfg.authority
                    if (not expected or s.role not in ("operator","admin")
                            or self.headers.get_all("Origin",[]) not in ([],[origin])
                            or self.headers.get_all("Sec-Fetch-Site",[]) not in ([],["same-origin"])):
                        self._json(403,{"error":"access_denied"});return
                    slots=frozenset(t.id for t in service_targets or ())
                    active_analysis = {
                        AP_CAPACITY: ("ap_capacity_candidates",ap_capacity_response),
                        AP_STABILITY: ("ap_weekly_stability_sources",ap_stability_response),
                        FLOOR_CLIENT_WEEK: ("ap_floor_client_week",floor_client_response),
                    }
                    method,respond=active_analysis.get(path.path,("ap_floor_clients",floor_client_response))
                    def floor_lookup(slot,*scope):
                        reader=getattr((workers or {}).get(slot),method,None)
                        return reader(*scope) if slot in slots and callable(reader) else None
                    status,result=respond(path,view,slots=slots,lookup=floor_lookup)
                    try:
                        current=auth.session(self._token(),view_id=expected,touch=False)
                    except AuthDenied:
                        self._json(401,{"error":"authentication_required"});return
                    if (current.role,current.username,current.view_id)!=(s.role,s.username,s.view_id):
                        self._json(403,{"error":"access_denied"});return
                    self._json(status,result)
                elif path.path == AP_WEEKDAY_CLIENTS:
                    origin = "https://" + cfg.authority
                    if (not expected or s.role not in ("operator","admin")
                            or self.headers.get_all("Origin",[]) not in ([],[origin])
                            or self.headers.get_all("Sec-Fetch-Site",[]) not in ([],["same-origin"])):
                        self._json(403,{"error":"access_denied"});return
                    slots=frozenset(t.id for t in service_targets or ())
                    def weekday_lookup(slot,mac):
                        if slot not in slots:
                            return None
                        reader=getattr((workers or {}).get(slot),"ap_weekday_clients",None)
                        return reader(mac) if callable(reader) else None
                    status,result=ap_weekday_response(path,view,weekday_lookup)
                    self._json(status,result)
                elif path.path == WLC_DAILY_COLLECTION:
                    origin = "https://" + cfg.authority
                    if (not expected or s.role not in ("operator","admin")
                            or self.headers.get_all("Origin", []) not in ([], [origin])
                            or self.headers.get_all("Sec-Fetch-Site", []) not in ([], ["same-origin"])):
                        self._json(403,{"error":"access_denied"});return
                    slot, days = wlc_daily_collection_scope(path)
                    if not any(target.id == slot for target in (service_targets or ())):
                        self._json(404,{"error":"unknown_controller"});return
                    snapshot = getattr((workers or {}).get(slot), "daily_collection_snapshot", None)
                    window = {"days":7} if days==7 else {}
                    self._json(200,{"collection":snapshot(**window) if callable(snapshot) else None})
                elif path.path in hang_web.READS:
                    if s.role not in ("admin", "operator"):
                        self._json(403, {"error": "access_denied"});return
                    hosts = service_config.targets if service_config else service_targets or ()
                    owners = {t.ip: t.id for t in hosts}
                    scope_context = {"registered_controllers": tuple(owners.values()),
                                     "excluded_managers": excluded_managers,
                                     "display_groups": display_groups or {},
                                     "display_group_error": bool(display_group_error)} if owners else None
                    code, data = hang_web.read(path, view, lambda event: audit.record(s.username, event),
                                               owners=owners, scope_context=scope_context)
                    self._json(code, data)
                elif path.path == "/api/hang/policy" and not path.query:
                    if s.role not in ("admin", "operator"):
                        self._json(403, {"error": "access_denied"});return
                    if service_config is None:
                        self._json(503, {"error": "service_owner_required"});return
                    policy = load_hang_policy(service_config.root, service_config.hang_detection)
                    roles = []
                    for target in service_config.targets:
                        gate = getattr((workers or {}).get(target.id), "role_gate", None)
                        if gate:
                            roles.append(hang_web.node_status(service_config.root, target.id, target.ip, gate, policy))
                    self._json(200, {"enabled": policy.enabled, "mode": "shadow", "path": "PATH_C_PASSIVE_ONLY", "roles": roles})
                elif path.path in READ_PATHS:
                    if path.path in ("/api/incidents/cases", "/api/incidents/targets") and (
                            not expected or s.role not in ("operator", "admin")):
                        self._json(403, {"error":"access_denied"}); return
                    def ap_note_ref(physical):
                        return interests.ap_note_id(s.username, physical) if interests else None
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
                                rate = getattr(w, "collection_success", None)
                                timeline = getattr(w, "collection_timeline", None)
                                sched_sum = getattr(w, "collection_schedule_summary", None)
                                sched_bins = getattr(w, "collection_schedule_bins", None)
                                failures = getattr(w, "collection_failures", None)
                                planned = getattr(w, "planned_maintenance_remaining", None)
                                planned_st = getattr(w, "planned_maintenance_status", None)
                                cpu_display = getattr(w, "cpu_display_snapshot", None)
                                peak, routine_cpu = cpu_display() if callable(cpu_display) else (None, None)
                                command_sources = getattr(w, "collection_sources", ())
                                if not isinstance(command_sources, tuple):
                                    command_sources = ()
                                cpu_period = next((item.get("period_seconds") for item in command_sources
                                                   if item.get("command") == "show cpuload"), None)
                                svc_status.append({
                                    "id": target.id,
                                    "device_role": "mm" if pipe.get("blocked") == MM else "wlc",
                                    "collection_role": ("unknown" if pipe.get("blocked") in (MM, UNKNOWN, UNTRUSTED)
                                                        else None),
                                    "sources": command_sources,
                                    "cpu_interval_seconds": int(cpu_period) if cpu_period else None,
                                    "collection_success": rate() if callable(rate) else None,
                                    "collection_timeline": timeline() if callable(timeline) else None,
                                    "collection_schedule_summary": sched_sum() if callable(sched_sum) else None,
                                    "collection_schedule_bins": sched_bins() if callable(sched_bins) else None,
                                    "collection_failures": failures() if callable(failures) else None,
                                    "daily_cpu_peak": peak, "routine_cpu": routine_cpu,
                                    "planned_maintenance_seconds": reported_remaining_seconds(planned()) if callable(planned) else None,
                                    "maintenance_status": planned_st() if callable(planned_st) else None,
                                    "display_group": (display_groups or {}).get(target.id),
                                    "group_name": (wlc_site_names or {}).get(target.id),
                                    "group_name_error": wlc_site_error,
                                    "display_group_error": display_group_error,
                                    "management_ip": target.ip if s.role == "admin" else None,
                                    "connected": bool(pipe.get("connected")),
                                    "blocked": pipe.get("blocked"),
                                    "paused": bool(pipe.get("paused") or pipe.get("maintenance")),
                                    "retry_after_seconds": pipe.get("retry_after_seconds"),
                                    "connection_error": pipe.get("connection_error"),
                                })
                        result = summarize(active_view, filters, source="service", storage={"scope":"service"},
                                         controller_status=svc_status, registered_controllers=reg_ids,
                                         capacity=capacity if s.role == "admin" else None, show_path=s.role == "admin",
                                         ap_note_ref=ap_note_ref, noc_link_allowed=s.role in ("operator","admin"))
                        if expected and s.role in ("operator", "admin") and full_restart_scope(active_view, filters):
                            gap = getattr(active_view.store, "restart_gap", None)
                            if gap and gap["source"] == "service":
                                result["collector_health"] = {"restart_gap": dict(gap)}
                        if (filters.get("noc_current") == "1" and expected and service_config is not None
                                and s.role in ("operator", "admin")):
                            result.update(hang_web.noc_current(active_view, service_config.root, filters,
                                base=service_config.hang_detection, admin=s.role=="admin",
                                owners={t.id:t.ip for t in service_targets or ()}))
                            from .ap_incident_review import noc_review_frame
                            try:
                                result["incident_review"]=noc_review_frame(active_view,{
                                    "root":service_config.root,"admin":s.role=="admin","owner":True,
                                    "registered":tuple(t.id for t in service_targets or ()),
                                    "owners":{t.ip:t.id for t in service_config.targets}
                                },filters,source="service",rf_list_reference=_v15().ap_rf_list_reference())
                            except (OSError,ValueError,RuntimeError,sqlite3.Error,AttributeError):
                                result["incident_review"]={"schema":1,"state":"unavailable"}
                        if getattr(active_view, "observation_scope", None) is not None:
                            if service_config is not None and s.role in ("operator", "admin"):
                                result.update(hang_web.overview(active_view, service_config.root,
                                    service_config.hang_detection,
                                    scope_owners={target.id: target.ip for target in service_targets or ()}))
                            return result
                        if expected and s.role in ("operator", "admin"):
                            result.update(ap_stability_api.overview(active_view, filters, admin=s.role=="admin",
                                controllers=tuple(t.id for t in service_targets or ()), writable=True))
                        if service_config is not None and s.role in ("operator", "admin"):
                            result.update(hang_web.overview(active_view, service_config.root, service_config.hang_detection))
                        return result
                    def command_periods():
                        outputs = []
                        for target in service_targets or ():
                            plan = getattr((workers or {}).get(target.id), "collection_period_plan", None)
                            outputs.append({"id": target.id, "schedule": plan() if callable(plan) else None})
                        return {"source": "service", "controllers": outputs}
                    rf_ctx = {
                        "excluded_managers": excluded_managers,
                        "display_groups": display_groups or {},
                        "display_group_error": bool(display_group_error),
                        "registered_controllers": tuple(t.id for t in service_targets) if service_targets else None,
                    }
                    surge_targets = frozenset(t.id for t in service_targets or ())
                    def ap_client_surge(controller, mac):
                        if controller not in surge_targets:
                            return None
                        lookup = getattr((workers or {}).get(controller), "ap_client_surge_reference", None)
                        return lookup(mac) if callable(lookup) else None
                    def loss_lookup(lookup):
                        if not callable(lookup):
                            return None
                        return lambda controller, key: lookup(controller, key) if controller in surge_targets else None
                    def wlc_note_ids(rows):
                        if not interests or not wlc_note_proofs:
                            return {}
                        visible = {slot for slot, _ in rows}
                        return {target.id:interests.wlc_note_id(s.username,
                                target.id, target.ip, wlc_note_proofs.get(target.id, ""))
                                for target in service_targets or () if target.id in visible}
                    def private_ap_alias_search():
                        try:
                            return interests.ap_alias_lookup(s.username)
                        except (sqlite3.Error, OSError):
                            return None  # Keep ordinary AP name search available.
                    status, data = read_query(path, view, lambda event, target=None: audit.record(s.username, event, target),
                                              interests=interests, overview=overview,
                                              incident_context={
                                                  "root": service_config.root if service_config else view.store.root.parent,
                                                  "admin": s.role == "admin", "owner": True,
                                                  "registered": tuple(surge_targets),
                                                  "aliases": private_ap_alias_search if interests else None,
                                                  "owners": {t.ip:t.id for t in (
                                                      service_config.targets if service_config else service_targets or ()
                                                  ) if getattr(t, "ip", None)}
                                              } if path.path in ("/api/incidents/cases","/api/incidents/targets","/api/observations/aps","/api/observations/ap") else None,
                                              source="service", role=s.role, desktop_cache=None, wlc_note_ids=wlc_note_ids, ap_note_ref=ap_note_ref,
                                              service_ap_alias_search=private_ap_alias_search if
                                              path.path=="/api/observations/aps" and expected and interests is not None
                                              and s.role in ("operator","admin") else None,
                                              manual_available=bool(manual is not None and (not hasattr(manual, "stop") or not manual.stop.is_set())),
                                              rf_context=rf_ctx,
                                              command_periods=command_periods,
                                              ap_rf_list_reference=(lambda: _v15().ap_rf_list_reference())
                                              if path.path in ("/api/observations/aps","/api/observations/ap","/api/incidents/cases") else None,
                                              ap_client_surge=ap_client_surge if path.path in (
                                                  "/api/observations/aps", "/api/observations/ap",
                                              ) else None,
                                              ap_loss=loss_lookup(ap_loss) if path.path in (
                                                  "/api/observations/aps", "/api/observations/ap",
                                              ) else None,
                                              ap_group_loss=loss_lookup(ap_group_loss) if path.path ==
                                              "/api/observations/aps" else None,
                                              ap_loss_events=(lambda slot: ap_loss_events(slot) if slot in surge_targets else ())
                                              if path.path == "/api/observations/aps" and callable(ap_loss_events) else None,
                                              ap_loss_service_slots=tuple(sorted(surge_targets)),
                                              ap_intermittent=loss_lookup(ap_intermittent) if path.path in (
                                                  "/api/observations/aps", "/api/observations/ap",
                                              ) else None,
                                              ap_intermittent_events=(lambda slot: ap_intermittent_events(slot) if slot in surge_targets else ())
                                              if path.path == "/api/observations/aps" and callable(ap_intermittent_events) else None)
                    if status == 200 and service_config and s.role in ("admin", "operator") and path.path in hang_web.ROW_ROUTES:
                        hang_web.mark_rows(view, path.path, data, service_config.root, service_config.hang_detection)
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
                                    "/api/rf/export.xlsx","/api/rf/export.html","/api/rf/export.csv"):
                    rf_ctx = {
                        "excluded_managers": excluded_managers,
                        "display_groups": display_groups or {},
                        "display_group_error": bool(display_group_error),
                        "registered_controllers": tuple(t.id for t in service_targets) if service_targets else None,
                    }
                    event,target,render=prepare_export(
                        self.path,s.role,view,self._query,
                        host_source="service",manual_available=bool(manual is not None and (not hasattr(manual, "stop") or not manual.stop.is_set())),
                        rf_context=rf_ctx,
                    )
                    audit.record(s.username,event,target)
                    self._attachment(render())
                elif path.path=="/api/manual-jobs/preset":
                    if s.role not in ("operator", "admin"):raise AuthDenied("role denied")
                    q=self._query(path,{"preset","id"})
                    audit.record(s.username,"manual_diagnostic_preset")
                    self._json(200,preset_snapshot(view,q["preset"],q["id"],view.clock()))
                elif self.path=="/api/manual-jobs":
                    self._json(200,manual.list(s.username) if manual is not None else {"enabled":False,"epoch":None,"rows":[],"total":0})
                elif path.path=="/api/interests":
                    from .operations_queries import scoped_interests
                    if s.role not in ("operator","admin"):raise AuthDenied("role denied")
                    def read_interests():
                        return interests.list(s.username,view) if interests is not None else {"rows":[],"total":0,"limit":20}
                    result = scoped_interests(path, view, {
                        "excluded_managers": excluded_managers,
                        "display_groups": display_groups or {},
                        "display_group_error": bool(display_group_error),
                        "registered_controllers": tuple(t.id for t in service_targets) if service_targets else None,
                    }, read_interests)
                    audit.record(s.username,"interest_list","self")
                    self._json(200,result)
                elif path.path=="/api/association-history":
                    if s.role!="admin":self._json(403,{"error":"access_denied"});return
                    q=self._query(path,{"id","page"})
                    audit.record(s.username,"association_history")
                    self._json(200,view.association_page(q["id"],int(q["page"])))
                elif path.path=="/api/admin/service-data-reset":
                    # A Web admin session is not a Windows administrator token.
                    # Review only; never accept a path/mode/consent for deletion.
                    if s.role!="admin" or not expected:
                        self._json(403,{"error":"access_denied"});return
                    if path.query:
                        self._json(400,{"error":"invalid_request"});return
                    self._json(200,{"scope":"service","shared":True,"host_admin_required":True,
                        "service_stop_required":True,"remote_execute":False,"available":False,
                        "modes":["history","full"]})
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
                elif self.path=="/api/admin/settings-audit":
                    if s.role!="admin":self._json(403,{"error":"access_denied"});return
                    self._json(200,{"events":audit.recent_settings()})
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
                elif path.path.startswith("/api/v15/"):
                    if s.role not in ("operator", "admin"):
                        self._json(403, {"error": "access_denied"}); return
                    svc = _v15()
                    q = {k: v[-1] for k, v in parse_qs(path.query, keep_blank_values=True).items() if v}
                    route = path.path
                    if route in svc.RF_ROUTES:
                        rf_ctx = {
                            "excluded_managers": excluded_managers,
                            "display_groups": display_groups or {},
                            "display_group_error": bool(display_group_error),
                            "registered_controllers": tuple(t.id for t in service_targets) if service_targets else None,
                        }
                        if route.startswith("/api/v15/comparison/export."):
                            audit.record(s.username, "comparison_export")
                            self._attachment(svc.read_rf(path, view, rf_ctx))
                        else:
                            self._json(200, svc.read_rf(path, view, rf_ctx))
                    elif route == "/api/v15/rf-policy":
                        self._json(200, svc.rf_policy_snapshot())
                    elif route == "/api/v15/collection-policy":
                        from .collection_policy import policy_summary, read_saved_collection_policy, service_cadence_receipt
                        saved=read_saved_collection_policy(svc.root)
                        pol=saved or svc.collection_policy()
                        now=int(time.time())
                        worker_receipt=service_cadence_receipt(workers,{t.id:t.ip for t in (service_targets or ())},saved,now)
                        self._json(200, {"ok":True,"policy":pol.to_dict(),"cadence":policy_summary(now,pol),
                                         "worker_receipt":worker_receipt,
                                         "readback":{"file_version":saved.policy_version if saved else None,
                                                     "file_updated_at":saved.updated_at if saved else None}})
                    elif route == "/api/v15/areas":
                        self._json(200, {"ok": True, "assignments": svc.area_store.list_assignments()})
                    elif route == "/api/v15/areas/export.csv":
                        self._attachment(("text/csv; charset=utf-8", "awqm-ap-areas.csv", svc.area_store.export_csv().encode("utf-8")))
                    elif route == "/api/v15/collection-schedule":
                        wid = q.get("id")
                        ctrls = []
                        for cid, w in sorted((workers or {}).items()):
                            if wid and cid != wid:
                                continue
                            tracker = getattr(w, "schedule_tracker", None)
                            now_ts = int(time.time())
                            maint_st = getattr(w, "maintenance_store", None)
                            ctrls.append({
                                "id": cid,
                                "summary": tracker.summary(now_ts) if tracker else None,
                                "bins": tracker.bins_20(now_ts) if tracker else [],
                                "maintenance_status": maint_st.status_at(cid, now_utc=now_ts) if maint_st else None,
                            })
                        self._json(200, {"ok": True, "controllers": ctrls})
                    elif route == "/api/v15/backup/policy-export":
                        if s.role != "admin":
                            self._json(403, {"error": "access_denied"}); return
                        self._attachment(svc.export_policy_bundle())
                    elif route == "/api/v15/self-diagnostics":
                        self._json(200, svc.self_diag.snapshot())
                    elif route == "/api/v15/hang/incidents":
                        if "anchor" in q or "owner_wlc_id" in q:
                            if not expected:
                                self._json(403, {"error": "access_denied"}); return
                            self._json(*hang_web.read_physical_incidents(
                                path, view, svc.hang_investigations,
                                allowed_owners={target.id for target in service_targets or ()},
                            ))
                            return
                        self._json(200, {"ok": True, "incidents": svc.hang_investigations.list_incidents(
                            physical_ap_id=q.get("physical_ap_id") or None,
                            state=q.get("state") or None,
                        )})
                    elif route == "/api/v15/hang/investigations":
                        self._json(200, {
                            "ok": True,
                            "investigations": svc.hang_investigations.list_investigations(
                                owner_wlc_id=q.get("owner_wlc_id") or None,
                                state=q.get("state") or None,
                            ),
                            "queue": svc.hang_investigations.queue_stats(),
                        })
                    elif route == "/api/v15/common-cause":
                        from .incident_workspace import common_causes
                        if not expected:
                            self._json(403, {"error":"access_denied"}); return
                        self._json(200, common_causes(path, view, {
                            "root": service_config.root if service_config else view.store.root.parent,
                            "admin": s.role == "admin", "owner": True,
                            "owners": {t.ip:t.id for t in (
                                service_config.targets if service_config else service_targets or ()
                            ) if getattr(t, "ip", None)},
                        }, {
                            "excluded_managers": excluded_managers, "display_groups": display_groups or {},
                            "display_group_error": bool(display_group_error),
                            "registered_controllers": tuple(t.id for t in service_targets) if service_targets else None,
                        }, svc.area_store.build_batch_resolver()))
                    elif route == "/api/v15/control/status":
                        self._json(200, svc.control_status())
                    else:
                        self._send(404)
                else:self._send(404)
            except ExportDenied:self._json(403,{"error":"access_denied"})
            except (ValueError,TypeError,OverflowError):self._json(400,{"error":"invalid_request"})
            except (RuntimeError,sqlite3.Error,OSError):self._json(503,{"error":"data_or_audit_unavailable"})
        def _raw_policy_file(self):
            return self.path in POLICY_UPLOAD_ROUTES and self.headers.get_all("Content-Type", []) == [POLICY_UPLOAD_MEDIA]

        def _policy_file_session(self):
            expected, token = self._view_id(), self._token()
            csrf = self.headers.get_all(POLICY_UPLOAD_CSRF, [])
            if not expected or len(csrf) != 1 or not csrf[0].isascii():
                raise AuthDenied("restore session required")
            who = auth.session(token, role="admin", view_id=expected, touch=False)
            if not hmac.compare_digest(csrf[0], who.csrf):
                raise AuthDenied("invalid csrf")
            return who, token, expected

        def _apply_policy_request(self, body, s, token, expected):
            svc = _v15()
            def check_ready():
                if auth.session(token, role="admin", view_id=expected, touch=False).username != s.username:
                    raise ExportDenied("service session changed")
            preview = self.path == POLICY_PREVIEW
            with ExitStack() as acquired:
                selected = body.get("selected_sections")
                attached_workers = sorted((workers or {}).items())
                if not preview and type(selected) is list and "collection_policy" in selected:
                    if service_targets and {t.id for t in service_targets} - set(workers or {}):
                        raise RestorePreviewError("settings_restore_collection_runtime_unavailable")
                    for _, worker in attached_workers:
                        if not worker.lock.acquire(blocking=False):
                            raise RestorePreviewError("settings_restore_collection_busy")
                        acquired.callback(worker.lock.release)
                prior = []
                def sync_collection(policy):
                    for _, worker in attached_workers:
                        scheduler = worker.schedule
                        prior.append((scheduler, scheduler.policy, scheduler.mode, dict(scheduler.due)))
                    for _, worker in attached_workers:
                        worker.schedule.update_policy(policy, worker.clock())
                def verify_collection(policy):
                    return all(worker.schedule.policy == policy and worker.schedule.mode == policy.cadence_profile
                               for _, worker in attached_workers)
                def rollback_collection():
                    for scheduler,policy,mode,due in prior:
                        scheduler.policy, scheduler.mode, scheduler.due = policy, mode, dict(due)
                    return all((scheduler.policy,scheduler.mode,scheduler.due) == (policy,mode,due)
                               for scheduler,policy,mode,due in prior)
                result = svc.policy_restore_request(
                    body, preview=preview, scope=("service",s.username,expected),
                    actor=s.username, check_ready=check_ready, sync_collection=sync_collection,
                    verify_collection=verify_collection, rollback_collection=rollback_collection,
                    on_applied=lambda result:audit.record(s.username,"service_backup_restored","device_policy"),
                )
            self._json(200, result)

        def _diagnostic_post(self):
            if not self._local() or self.headers.get_all("Origin")!=["https://"+cfg.authority]:
                self._send(403);return
            try:
                if self._raw_policy_file():
                    s, token, expected = self._policy_file_session()
                    self._apply_policy_request(read_upload(self.headers, self.rfile), s, token, expected)
                elif self.path=="/auth/login":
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
                        "excluded_managers": excluded_managers,
                        "display_groups": display_groups or {},
                        "display_group_error": bool(display_group_error),
                        "registered_controllers": tuple(t.id for t in service_targets) if service_targets else None,
                    }
                    event,target,render=prepare_export(
                        d["source"],s.role,view,self._query,
                        host_source="service",manual_available=bool(manual is not None and (not hasattr(manual, "stop") or not manual.stop.is_set())),
                        rf_context=rf_ctx,
                    )
                    audit.record(s.username,event,target)
                    job_id=self.server.report_jobs.submit(self._report_owner(s),render)
                    self._json(202,{"id":job_id})
                elif urlsplit(self.path).path == "/api/admin/service-data-reset":
                    # A remote Web request, even with a valid admin cookie,
                    # cannot supply the host's Windows token and local consent.
                    self._json(403,{"error":"host_admin_required"});return
                elif self.path == "/api/admin/controller-planned-maintenance":
                    s = auth.session(self._token(), view_id=self._view_id())
                    if s.role != "admin":
                        self._json(403, {"error":"access_denied"});return
                    d = self._form({"csrf", "id"},optional=("mode","undo","offer_undo"))
                    if not d["csrf"].isascii() or not hmac.compare_digest(d["csrf"], s.csrf):
                        raise AuthDenied("invalid csrf")
                    permitted = next((t for t in service_targets or () if t.id == d["id"]), None)
                    worker = (workers or {}).get(permitted.id) if permitted is not None else None
                    change = getattr(worker, "set_planned_maintenance", None)
                    if not callable(change):
                        self._json(404, {"error": "unknown_controller"});return
                    if set(d)=={"csrf","id","undo"}:
                        restore=getattr(worker,"undo_planned_maintenance",None)
                        remaining=restore(d["undo"],s.view_id,
                            lambda:audit.record(s.username,UNDO_AUDIT_EVENT,permitted.id)) if callable(restore) else None
                        if remaining is None:self._json(409,{"error":"maintenance_undo_unavailable"})
                        else:self._json(200,{"remaining_seconds":remaining})
                    elif (set(d) in ({"csrf","id","mode"},{"csrf","id","mode","offer_undo"}) and
                            d["mode"] in AUDIT_EVENTS and d.get("offer_undo","1")=="1"):
                        audit.record(s.username,AUDIT_EVENTS[d["mode"]],permitted.id)
                        if "offer_undo" in d:
                            remaining,receipt=change(d["mode"],undo_owner=s.view_id)
                            payload={"remaining_seconds":remaining}
                            if receipt:payload["undo_receipt"]=receipt
                        else:payload={"remaining_seconds":change(d["mode"])}
                        self._json(200,payload)
                    else:raise ValueError("invalid WLC planned maintenance mode")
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
                elif self.path == "/api/hang/paths":
                    s = auth.session(self._token(), view_id=self._view_id())
                    if s.role != "admin":
                        self._json(403, {"error": "access_denied"});return
                    form = self._form({"csrf", "id", "bulk", "targeted"})
                    csrf = form.pop("csrf")
                    if not csrf.isascii() or not hmac.compare_digest(csrf, s.csrf):
                        self._json(403, {"error": "invalid_request"});return
                    if service_config is None or stop is not None and stop.is_set():
                        self._json(503, {"error": "service_owner_required"});return
                    target = next((t for t in service_config.targets if t.id == form["id"]), None)
                    gate = getattr((workers or {}).get(form["id"]), "role_gate", None)
                    self._json(*hang_web.set_paths(service_config.root, getattr(target, "ip", None), gate,
                                                   load_hang_policy(service_config.root, service_config.hang_detection),
                                                   form, lambda event: audit.record(s.username, event)))
                elif self.path in ("/api/hang/action", "/api/hang/policy", "/api/hang/role", "/api/hang/trust"):
                    s = auth.session(self._token(), view_id=self._view_id())
                    if s.role not in ("admin", "operator") or self.path != "/api/hang/action" and s.role != "admin":
                        self._json(403, {"error": "access_denied"});return
                    optional = hang_web.ACTION_FIELDS if self.path.endswith("/action") else ()
                    required = {"csrf"} if optional else {"csrf", "id" if self.path.endswith(("/role","/trust")) else "enabled"}
                    if self.path.endswith("/trust"):
                        required.update(("public_key", "fingerprint"))
                    form = self._form(required, optional=optional)
                    csrf = form.pop("csrf")
                    if not csrf.isascii() or not hmac.compare_digest(csrf, s.csrf):
                        self._json(403, {"error": "invalid_request"});return
                    if service_config is None or stop is not None and stop.is_set():
                        self._json(503, {"error": "service_owner_required"});return
                    if self.path.endswith("/policy"):
                        if form["enabled"] not in ("true","false"):
                            raise ValueError("invalid policy")
                        enabled = form["enabled"] == "true"
                        audit.record(s.username, "hang_policy")
                        set_hang_pilot(service_config.root, enabled)
                        self._json(200, {"enabled": enabled, "restart_required": True})
                    elif self.path.endswith("/trust"):
                        worker = (workers or {}).get(form["id"])
                        if not getattr(worker, "role_gate", None):
                            self._json(409, {"error": "hang_role_unavailable"});return
                        audit.record(s.username, "hang_host_trust")
                        self._json(200, worker.approve_role_key(form["public_key"], form["fingerprint"]))
                    elif self.path.endswith("/role"):
                        worker = (workers or {}).get(form["id"])
                        if not getattr(worker, "role_gate", None):
                            self._json(409, {"error": "hang_role_unavailable"});return
                        audit.record(s.username, "hang_role_recheck")
                        worker.recheck_role()
                        self._json(202, {"queued": True})
                    else:
                        if form.get("action_type") == "REPORT" and not load_hang_policy(service_config.root, service_config.hang_detection).enabled:
                            self._json(409, {"error": "hang_detection_disabled"});return
                        status, result = hang_web.record_action(view.store, view, form, s.username,
                                                                lambda event: audit.record(s.username,event))
                        self._json(status, result)
                elif self.path=="/api/incident/review":
                    s=auth.session(self._token(),view_id=self._view_id())
                    if s.role not in ("operator","admin"):raise AuthDenied("role denied")
                    d=self._form({"csrf","id","revision","request_id","verdict","reason","candidate"})
                    if not hmac.compare_digest(d["csrf"],s.csrf):raise AuthDenied("invalid csrf")
                    # The durable review itself records actor, exact evidence,
                    # decision and timestamp in one core transaction.
                    self._json(200,view.incident_review(d["id"],int(d["revision"]),d["request_id"],
                        s.username,d["verdict"],d["reason"],d["candidate"]))
                elif self.path=="/api/dashboard-release-notice":
                    s=auth.session(self._token(),view_id=self._view_id())
                    d=self._form({"csrf"})
                    if not hmac.compare_digest(d["csrf"],s.csrf):raise AuthDenied("invalid csrf")
                    self._json(200,interests.dashboard_release_notice(s.username) if interests else {"changes":[]})
                elif self.path=="/api/association-history/search":
                    s=auth.session(self._token(),view_id=self._view_id())
                    if s.role!="admin":self._json(403,{"error":"access_denied"});return
                    d=self._form({"csrf","id","page","q","ssid","controller","band","start","end"})
                    if not hmac.compare_digest(d["csrf"],s.csrf):raise AuthDenied("invalid csrf")
                    audit.record(s.username,"association_history")
                    self._json(200,view.association_page(d["id"],int(d["page"]),query=d["q"],allow_mac=True,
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
                elif self.path==ap_pin_backup.ROUTE:
                    expected=self._view_id()
                    if not expected:raise AuthDenied("session view required")
                    s=auth.session(self._token(),view_id=expected)
                    if s.role not in ("operator","admin"):raise AuthDenied("role denied")
                    d=self._form({"csrf","selection"},optional=("revision",))
                    if not hmac.compare_digest(d["csrf"],s.csrf):raise AuthDenied("invalid csrf")
                    if interests is None:raise InterestRejected("interests_unavailable",503)
                    raw=d["selection"].encode("utf-8")
                    if "revision" in d:
                        result=interests.restore_ap_pin_backup(s.username,view,raw,d["revision"])
                    else:
                        result=interests.preview_ap_pin_backup(s.username,view,raw)
                    self._json(200,result)
                elif self.path==_AP_ALIAS_BACKUP:
                    expected=self._view_id()
                    if not expected:raise AuthDenied("session view required")
                    s=auth.session(self._token(),view_id=expected)
                    if s.role not in ("operator","admin"):raise AuthDenied("role denied")
                    d=self._form({"csrf","mode","selection"},optional=("revision",))
                    if not hmac.compare_digest(d["csrf"],s.csrf):raise AuthDenied("invalid csrf")
                    if interests is None:raise InterestRejected("ap_alias_unavailable",503)
                    options=decode_alias_backup(d["selection"].encode("utf-8"))
                    if not 1<=len(options)<=_AP_ALIAS_RESTORE_ROWS or d["mode"] not in ("merge","replace"):
                        raise ValueError("invalid alias selection")
                    selection=encode_alias_backup(options)
                    if "revision" in d:
                        result=interests.restore_ap_aliases(s.username,view,selection,d["mode"],d["revision"])
                    else:
                        plan=interests.preview_ap_aliases(s.username,view,selection,d["mode"])
                        result={"changes":len(plan["changes"]),"unavailable":plan["unavailable"],
                                "revision":plan["revision"]}
                    self._json(200,result)
                elif self.path=="/api/observations/ap-alias":
                    expected=self._view_id()
                    if not expected:raise AuthDenied("session view required")
                    s=auth.session(self._token(),view_id=expected)
                    if s.role not in ("operator","admin"):raise AuthDenied("role denied")
                    d=self._form({"csrf","anchor","label"})
                    if not hmac.compare_digest(d["csrf"],s.csrf):raise AuthDenied("invalid csrf")
                    if interests is None:raise InterestRejected("ap_alias_unavailable",503)
                    changed=interests.set_ap_alias(s.username,target_id(d["anchor"]),d["label"],view)
                    self._json(200,{"changed":changed})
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
                elif self.path == ap_stability_api.ROUTE:
                    expected = self._view_id()
                    s = auth.session(self._token(), view_id=expected)
                    d = self._form({"csrf","payload"})
                    if (not expected or s.role not in ("operator", "admin") or not d["csrf"].isascii()
                            or not hmac.compare_digest(d["csrf"], s.csrf)):
                        self._json(403, {"error":"access_denied"})
                        return
                    self._json(*ap_stability_api.route(
                        view.store.stability, urlsplit(self.path), d["payload"], admin=s.role=="admin",
                        actor=s.username, now=int(view.clock()), audit=lambda event:audit.record(s.username,event),
                        controllers=tuple(t.id for t in service_targets or ())))
                elif self.path.startswith("/api/v15/"):
                    s=auth.session(self._token(),view_id=self._view_id())
                    if s.role not in ("operator","admin"):raise AuthDenied("role denied")
                    d=self._form({"csrf","payload"})
                    if not hmac.compare_digest(d["csrf"],s.csrf):raise AuthDenied("invalid csrf")
                    body=json.loads(d["payload"])
                    if not isinstance(body, dict):raise ValueError("invalid v15 payload")
                    svc=_v15()
                    if self.path=="/api/v15/rf-policy":
                        if s.role!="admin":self._json(403,{"error":"access_denied"});return
                        res=svc.update_rf_policy(body,actor=s.username)
                        if res["ok"]: audit.record(s.username,"rf_policy_changed",res["policy"]["policy_version"])
                        self._json(200,res)
                    elif self.path=="/api/v15/collection-policy":
                        if s.role!="admin":self._json(403,{"error":"access_denied"});return
                        res=svc.update_collection_policy(body)
                        audit.record(s.username,"collection_policy_changed")
                        self._json(200,res)
                    elif self.path=="/api/v15/areas/assign":
                        saved=svc.assign_area(
                            physical_ap_id=str(body.get("physical_ap_id") or ""),
                            site=str(body.get("site") or "default"),
                            building=str(body.get("building") or ""),
                            floor=str(body.get("floor") or ""),
                            zone=str(body.get("zone") or ""),
                            source="manual",
                            actor=s.username,
                            wired_mac=str(body.get("wired_mac") or ""),
                            ap_name=str(body.get("ap_name") or ""),
                        )
                        audit.record(s.username,"area_updated")
                        self._json(200,{"ok":True,"assignment":saved})
                    elif self.path=="/api/v15/areas/remove":
                        removed=svc.remove_area(str(body.get("physical_ap_id") or ""))
                        audit.record(s.username,"area_updated")
                        self._json(200,{"ok":True,"removed":removed})
                    elif self.path in ("/api/v15/areas/import-preview","/api/v15/areas/import-apply"):
                        if s.role!="admin":self._json(403,{"error":"access_denied"});return
                        snap=view.store.snapshot() if getattr(view,"store",None) is not None else {}
                        known={}
                        for r in snap.get("radios",()):
                            ap_id=r.get("ap_id")
                            if ap_id and ap_id not in known:
                                site=ap_id.split(":",1)[0] if ":" in ap_id else "default"
                                mac=ap_id.split(":",1)[1] if ":" in ap_id else ""
                                known[ap_id]={"wired_mac":mac,"ap_name":r.get("ap_name",""),"site":site}
                        if self.path.endswith("preview"):
                            self._json(200,{"ok":True,"preview":svc.preview_area_import(body,known_aps=known)})
                        else:
                            res=svc.apply_area_import(body,known_aps=known,actor=s.username)
                            audit.record(s.username,"area_updated")
                            self._json(200,res)
                    elif self.path in ("/api/v15/backup/policy-preview", "/api/v15/backup/policy-apply"):
                        expected, token = self._view_id(), self._token()
                        if s.role != "admin" or not expected:
                            self._json(403, {"error": "access_denied"}); return
                        self._apply_policy_request(body, s, token, expected)
                    elif self.path == "/api/v15/hang/manual-report":
                        inc = svc.register_manual_hang_report(body, actor=s.username)
                        audit.record(s.username, "hang_operator_action", inc["incident_id"])
                        self._json(200, {"ok": True, "incident": inc})
                    elif self.path == "/api/v15/hang/investigate":
                        job = svc.approve_hang_investigation(body, actor=s.username)
                        audit.record(s.username, "hang_operator_action", job["job_id"])
                        self._json(200, {"ok": True, "job": job})
                    elif self.path == "/api/v15/hang/cancel":
                        job = svc.cancel_hang_investigation(body, actor=s.username)
                        audit.record(s.username, "hang_operator_action", job["job_id"])
                        self._json(200, {"ok": True, "job": job})
                    elif self.path == "/api/v15/hang/recovery":
                        inc = svc.record_hang_recovery(body, actor=s.username)
                        audit.record(s.username, "hang_operator_action", inc["incident_id"])
                        self._json(200, {"ok": True, "incident": inc})
                    elif self.path == "/api/v15/control/account":
                        if s.role != "admin":
                            self._json(403, {"error": "access_denied"}); return
                        if body.get("clear") is True:
                            st = svc.control_credentials.clear()
                            audit.record(s.username, "control_account_updated", "cleared")
                            self._json(200, {"ok": True, "account": st}); return
                        st = svc.control_credentials.configure(
                            username=str(body.get("username") or ""),
                            password=str(body.get("password") or ""),
                            remember=bool(body.get("remember", False)),
                            enable_password=body.get("enable_password"),
                        )
                        audit.record(s.username, "control_account_updated", "configured")
                        self._json(200, {"ok": True, "account": st})
                    elif self.path == "/api/v15/control/attestation":
                        if s.role != "admin":
                            self._json(403, {"error": "access_denied"}); return
                        rec = svc.control_credentials.record_attestation(
                            wlc_id=str(body.get("wlc_id") or ""),
                            management_ip=str(body.get("management_ip") or ""),
                            host_key_fingerprint=str(body.get("host_key_fingerprint") or ""),
                            apboot_wired_mac_supported=bool(body.get("apboot_wired_mac_supported")),
                            privileged_exec_verified=bool(body.get("privileged_exec_verified")),
                            attested_by=s.username,
                            firmware=str(body.get("firmware") or ""),
                            model=str(body.get("model") or ""),
                            note=str(body.get("note") or ""),
                        )
                        audit.record(s.username, "control_account_updated", f"attest:{rec['wlc_id']}")
                        self._json(200, {"ok": True, "attestation": rec})
                    elif self.path == "/api/v15/control/resolve":
                        if s.role != "admin":
                            self._json(403, {"error": "access_denied"}); return
                        act = svc.reboot_controller.resolve_unconfirmed(
                            str(body.get("request_id") or ""),
                            actor=s.username,
                            confirmation_note=str(body.get("confirmation_note") or ""),
                        )
                        audit.record(s.username, "ap_reboot_resolved", act["request_id"])
                        self._json(200, {"ok": True, "action": act})
                    else:self._send(404)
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
            except PolicyBodyTooLarge:self._json(413,{"error":"policy_file_too_large"})
            except (ControlRestoreBlocked,ControlLockBusy):self._json(409,{"error":"settings_restore_control_busy"})
            except RestorePreviewError as exc:self._json(409,{"error":str(exc)})
            except (ValueError,TypeError,UnicodeError,TimeoutError):self._send(400)
            except (RuntimeError,sqlite3.Error,OSError):self._send(503)
        def _open_events(self, ingress_stop=None):
            if not self._local():
                return 403, None
            if self.path != "/api/events/updates" or self.headers.get_all("Transfer-Encoding") or self.headers.get_all("Content-Length", []) not in ([], ["0"]):
                return 400, None
            expected = "https://" + cfg.authority
            fetch_site = self.headers.get_all("Sec-Fetch-Site", [])
            if self.headers.get_all("Origin", []) not in ([], [expected]) or fetch_site not in ([], ["same-origin"]):
                return 403, None
            token = self._token()
            try:
                auth.session(token, touch=False)
            except AuthDenied:
                return 401, None
            try:
                stream = notifications.open_events(token, ingress_stop=ingress_stop)
            except NotificationBusy:
                return 503, None
            return 200, stream

        def _event_stream(self):
            status, stream = self._open_events(self.server._stream_stop)
            if stream is None:
                self._send(status)
                return
            try:
                if not self.http_deadline.disarm():
                    return
                self.close_connection = True
                self.connection.settimeout(2.0)
                self.send_response(200)
                for key, value in self.response_headers("text/event-stream; charset=utf-8"):
                    self.send_header(key, value)
                self.send_header("Connection", "close")
                self.end_headers()
                for payload in stream:
                    self.wfile.write(payload)
                    self.wfile.flush()
            except (AuthDenied, OSError):
                pass
            finally:
                stream.close()

        def _via_wsgi(self):
            # Bound request reading on the existing HTTPS socket BEFORE
            # scheduling a Waitress worker. Invalid framing never reads a body.
            if not self._local() or (self.command == "POST" and
                    self.headers.get_all("Origin") != ["https://" + cfg.authority]):
                self._send(403)
                return
            if self.command == "POST" and self._raw_policy_file():
                if not UPLOAD_SLOTS.acquire(blocking=False):
                    self._json(503, {"error":"policy_file_upload_busy"})
                    return
                try:
                    self._policy_file_session()
                    self._via_wsgi_read(upload_size(self.headers))
                except PolicyBodyTooLarge:
                    self._json(413, {"error":"policy_file_too_large"})
                except AuthDenied:
                    self._json(403, {"error":"access_denied"})
                except (ValueError, OSError):
                    self._json(400, {"error":"invalid_policy_file"})
                finally:
                    UPLOAD_SLOTS.release()
                return
            self._via_wsgi_read()

        def _via_wsgi_read(self, policy_size=None):
            lengths = self.headers.get_all("Content-Length", [])
            body = b""
            if policy_size is not None:
                count = policy_size
            elif self.command == "POST" and not self.headers.get_all("Transfer-Encoding") and len(lengths) == 1:
                if not re.fullmatch(r"[0-9]{1,5}", lengths[0]):
                    self._send(400)
                    return
                count = int(lengths[0])
                if not 0 <= count <= 8192:
                    self._send(400)
                    return
            else:
                count = 0
            if count:
                body = self.rfile.read(count)
                if len(body) != count:
                    self._send(400)
                    return
            environ = {
                "wsgi.url_scheme": "https", "wsgi.input": BytesIO(body),
                "REMOTE_ADDR": self.client_address[0], "REQUEST_METHOD": self.command,
                "awqm.request_target": self.path, "awqm.raw_headers": self.headers,
                "awqm.report_jobs": self.server.report_jobs,
            }
            def route():
                headers = []
                def respond(status, values):
                    headers.extend((int(status.split(" ", 1)[0]), values))
                [payload] = _diagnostic_wsgi(Handler, cfg, None)(environ, respond)
                status, meta = headers
                kind = meta[0][1]
                # response_headers() remains common to all transports; this
                # also preserves an existing diagnostic handler's _send hook.
                extras = meta[len(self.response_headers(kind)) + 1:]
                return status, payload, kind, extras
            dispatcher = getattr(self.server, "wsgi_dispatcher", None)
            reply = dispatcher.run(route, timeout=self.http_deadline.remaining()) if dispatcher is not None else route()
            if reply is None:
                self._send(503)
                return
            self._send(*reply)

        def do_GET(self):
            path = urlsplit(self.path).path
            if path == "/ws/updates":
                if not self._local():
                    self._send(403)
                    return
                if self.headers.get_all("Transfer-Encoding") or self.headers.get_all("Content-Length", []) not in ([], ["0"]):
                    self._send(400)
                    return
                self._notifications()  # bounded compatibility for older validation tools
            elif path == "/api/events/updates":
                self._event_stream()
            else:
                self._via_wsgi()

        def do_POST(self):
            self._via_wsgi()

    return Handler

def _diagnostic_wsgi(handler, cfg, report_jobs):
    """The request/routing policy shared by the trusted TLS ingress and WSGI."""
    def app(environ, start_response):
        def respond(code, body=b"", kind="text/plain; charset=utf-8", headers=()):
            meta = route.response_headers(kind) + [("Content-Length", str(len(body))), *headers]
            start_response(f"{code} {HTTPStatus(code).phrase}", meta)
            chunks.append(body)
        route = object.__new__(handler)
        chunks = []
        route._send = respond
        try:
            peer = ipaddress.IPv4Address(environ.get("REMOTE_ADDR", ""))
        except (ValueError, TypeError):
            respond(403)
            return chunks
        if (environ.get("wsgi.url_scheme") != "https" or time.time() >= cfg.expires_at
                or not any(peer in network for network in cfg.networks)):
            respond(403)
            return chunks
        route.rfile = environ["wsgi.input"]
        route.server = SimpleNamespace(report_jobs=environ.get("awqm.report_jobs", report_jobs))
        route.headers = environ.get("awqm.raw_headers")
        if route.headers is None:
            route.headers = Message()
            for key, value in environ.items():
                if key.startswith("HTTP_") or key in ("CONTENT_TYPE", "CONTENT_LENGTH"):
                    if value:
                        route.headers[key.removeprefix("HTTP_").replace("_", "-")] = value
        target = environ.get("awqm.request_target")
        if target is None:
            target = quote(environ.get("PATH_INFO", "/"), safe="/")
            query = environ.get("QUERY_STRING")
            if query:
                target += "?" + query
        route.path = target
        request = environ.get("REQUEST_METHOD")
        if request == "GET":
            if urlsplit(route.path).path == "/api/events/updates":
                status, stream = route._open_events()
                if stream is not None:
                    try:
                        start_response("200 OK", route.response_headers("text/event-stream; charset=utf-8"))
                    except BaseException:
                        stream.close()
                        raise
                    return stream
                respond(status)
            else:
                route._diagnostic_get()
        elif request == "POST":
            route._diagnostic_post()
        else:
            respond(405, headers=(("Allow", "GET, POST"),))
        return chunks
    return app


def diagnostic_wsgi_app(view, auth, audit, cfg, *, report_jobs, **options):
    """Pure diagnostic WSGI adapter; production requires a trusted TLS ingress."""
    return _diagnostic_wsgi(handler_for(view, auth, audit, cfg, **options), cfg, report_jobs)


def _configured_note_proofs(service_cfg):
    """Read only the approved local trust file at listener startup."""
    try:
        from paramiko import HostKeys
        path = service_cfg.known_hosts
        if path.is_symlink() or not path.is_file() or path.stat().st_size > 1_000_000:
            return {}
        keys = HostKeys(str(path))
        proven = {}
        for target in service_cfg.targets:
            approved = keys.lookup(target.ip)
            if approved:
                fingerprints = sorted(hashlib.sha256(key.asbytes()).hexdigest() for key in approved.values())
                if fingerprints:
                    proven[target.id] = hashlib.sha256(":".join(fingerprints).encode("ascii")).hexdigest()
        return proven
    except Exception:
        return {}  # Optional notes never change the real transport or block startup.


def create_listener(cfg,service_cfg,workers,gate,view,stop,manual_enabled=False,operations=None,maintenance_status=None,ap_loss=None,ap_group_loss=None,ap_loss_events=None,ap_intermittent=None,ap_intermittent_events=None,command_timeline=None,ap_flap_timeline=None):
    worker=workers[cfg.controller]
    target=next(t for t in service_cfg.targets if t.id==cfg.controller)
    verifier=CoordinatedVerifier(worker,gate,ArubaVerifier(target.ip,service_cfg.known_hosts),stop,operations=operations)
    audit=AuditLog(service_cfg.root/"logs"/"web-audit.db")
    # Conservative defaults; actual AAA lockout threshold is site-specific.
    auth=Auth(cfg.roles,verifier,user_limit=2,global_limit=20,window=300,audit_sink=audit.auth_event)
    manual=ManualReservations(view,workers,audit,stop,operations=operations) if manual_enabled else None
    interests=UserInterests(view.store.root/"interests.db")
    groups, group_error = service_groups(service_cfg)
    sites, site_error = service_wlc_sites(service_cfg)
    return RestrictedTLS(cfg,handler_for(view,auth,audit,cfg,manual,operations,stop,
        maintenance_status=maintenance_status,interests=interests,service_targets=service_cfg.targets,
        workers=workers,display_groups=groups,display_group_error=group_error,wlc_site_names=sites,wlc_site_error=site_error,
        wlc_note_proofs=_configured_note_proofs(service_cfg),
        ap_loss=ap_loss,ap_group_loss=ap_group_loss,ap_loss_events=ap_loss_events,ap_intermittent=ap_intermittent,ap_intermittent_events=ap_intermittent_events,command_timeline=command_timeline,ap_flap_timeline=ap_flap_timeline,service_config=service_cfg),tls_context(cfg.cert,cfg.key))
