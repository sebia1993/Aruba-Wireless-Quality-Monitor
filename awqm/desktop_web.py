"""Loopback-only HTTP interface for the current desktop user's WLC profiles."""
import errno
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler
import hmac
import hashlib
import secrets
from . import desktop_clients
import json
from pathlib import Path
from threading import BoundedSemaphore, Condition
import sqlite3
from time import monotonic

from .collection_owner import CollectionBusy
from .desktop_storage_fence import DesktopStorageFence, StorageTransitionBusy
from .http_bounds import (
    BoundedLocalHTTPServer,
    DEFAULT_LOCAL_MAX_CONNECTIONS,
    DEFAULT_LOCAL_SOCKET_TIMEOUT,
)
from .device_profiles import ProfileStorageUnavailable
from .dpapi import DPAPIError
from .internal_diagnostics import record_suppressed_exception
from .local_diagnostics import DesktopStorageUnavailable
from .local_observation_filters import ObservationIntegrityError
from .operations_shell import APP_ICON, operations_shell
from .diagnostic_exports import ExportDenied
from .manual_investigation import InvestigationChanged
from .incidents import ReviewConflict
from .manual_jobs import ReservationRejected
from .storage import ObservationDiskProtection
from .user_interests import InterestRejected
from .portable_settings_backup import MAX_BACKUP_BYTES
from .policy_restore_transport import POLICY_PREVIEW, POLICY_UPLOAD_ROUTES, UPLOAD_SLOTS, PolicyBodyTooLarge, read_upload
from .offline_analysis_http import OFFLINE_ROUTES, OfflineViews, TransportError
from .offline_analysis_package import PackageError
from .offline_analysis_workspace import WorkspaceChanged
from .restore_preview_receipts import RestorePreviewError
from .control_ledger import ControlLockBusy, ControlRestoreBlocked

_OFFLINE_CREATE = "/api/desktop/offline-observations"
_OFFLINE_PREVIEW = _OFFLINE_CREATE + "/preview"
_OFFLINE_CREATE_SLOTS = BoundedSemaphore(1)

_WLC_METADATA_BACKUP_PATH = "/api/desktop/wlc-metadata-backup"
_WLC_METADATA_BODY_BYTES = 2 * MAX_BACKUP_BYTES + 1024



class DesktopPostGate:
    """Stop new POST work and bound the wait for already admitted handlers."""
    def __init__(self):
        self._condition = Condition()
        self._admitting = True
        self._running = 0

    @contextmanager
    def enter(self):
        with self._condition:
            accepted = self._admitting
            if accepted:
                self._running += 1
        try:
            yield accepted
        finally:
            if accepted:
                with self._condition:
                    self._running -= 1
                    self._condition.notify_all()

    def drain(self, timeout):
        with self._condition:
            self._admitting = False
            return self._condition.wait_for(lambda: self._running == 0, timeout=timeout)

_STATIC = Path(__file__).resolve().parent / "static"
_ROUTES = {
    "/": ("devices.html", "text/html"),
    "/devices": ("devices.html", "text/html"),
    "/devices.css": ("devices.css", "text/css"),
    "/observation-filters.js": ("observation-filters.js", "text/javascript"),
    "/devices.js": ("devices.js", "text/javascript"),
    "/offline-analysis.js": ("offline-analysis.js", "text/javascript"),
    "/local-capture.js": ("local-capture.js", "text/javascript"),
    "/capture-editor.js": ("capture-editor.js", "text/javascript"),
    "/cli-structure.js": ("cli-structure.js", "text/javascript"),
    "/diagnostic.css": ("diagnostic.css", "text/css"),
    "/diagnostic-dom.js": ("diagnostic-dom.js", "text/javascript"),
    "/diagnostic-charts.js": ("diagnostic-charts.js", "text/javascript"),
    "/diagnostic-panels.js": ("diagnostic-panels.js", "text/javascript"),
    "/portable-backup.js": ("portable-backup.js", "text/javascript"),
    "/hang-panel.js": ("hang-panel.js", "text/javascript"),
    "/v15-panels.js": ("v15-panels.js", "text/javascript"),
    "/ap-availability.js": ("ap-availability.js", "text/javascript"),
    "/diagnostic.js": ("diagnostic.js", "text/javascript"),
    "/ap-investigation.css": ("ap-investigation.css", "text/css"),
    "/unified.css": ("unified.css", "text/css"),
    "/unified.js": ("unified.js", "text/javascript"),
    "/tab-good.svg": ("tab-good.svg", "image/svg+xml"),
    "/tab-warn.svg": ("tab-warn.svg", "image/svg+xml"),
    "/tab-bad.svg": ("tab-bad.svg", "image/svg+xml"),
    "/style.css": ("style.css", "text/css"),
}


class DesktopHandler(BaseHTTPRequestHandler):
    def _local_host(self):
        host = self.headers.get("Host", "")
        return (self.headers.get_all("Host") == [host] and
                host in (f"127.0.0.1:{self.server.server_port}", f"localhost:{self.server.server_port}"))

    def _send(self, status, content_type, body, *, filename=None):
        self.send_response(status)
        binary = content_type.startswith(("image/", "application/vnd.", "application/octet-stream"))
        mime = content_type if ";" in content_type or binary else content_type + "; charset=utf-8"
        self.send_header("Content-Type", mime)
        if filename:
            self.send_header("Content-Disposition", 'attachment; filename="' + filename + '"')
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Content-Security-Policy", "default-src 'self'; frame-ancestors 'none'; object-src 'none'; base-uri 'none'; form-action 'none'")
        self.end_headers()
        self.wfile.write(body)

    def _json(self, status, value):
        self._send(status, "application/json", json.dumps(value, ensure_ascii=False).encode("utf-8", errors="backslashreplace"))

    def _deny_settings_post(self):
        self._json(403, {"error": "현재 PC의 AWQM에서 웹 화면을 다시 여세요."})
        # Closing with unread upload bytes can reset the connection on Windows and erase the 403.
        lengths = self.headers.get_all("Content-Length", [])
        if (len(lengths) != 1 or self.headers.get_all("Transfer-Encoding")
                or len(lengths[0]) > 6 or not lengths[0].isascii() or not lengths[0].isdigit()):
            return
        remaining = int(lengths[0])
        limit = _WLC_METADATA_BODY_BYTES if self.path == _WLC_METADATA_BACKUP_PATH else 32768
        if not 0 < remaining <= limit:
            return
        deadline = monotonic() + 0.25
        try:
            while remaining:
                timeout = deadline - monotonic()
                if timeout <= 0:
                    break
                self.connection.settimeout(timeout)
                chunk = self.rfile.read1(remaining)
                if not chunk:
                    break
                remaining -= len(chunk)
        except OSError:
            pass

    def do_GET(self):
        if not self._local_host():
            return self._json(403, {"error": "로컬 주소를 확인하세요."})
        if self.path == "/app.ico":
            return self._send(200, "image/x-icon", APP_ICON.read_bytes())
        # Presentation query parameters apply only to the already-allowed root
        # shell. They are neither rendered nor used for authorization.
        route = _ROUTES.get("/" if self.path.partition("?")[0] == "/" else self.path)
        if route is None:
            return self._json(404, {"error": "페이지가 없습니다."})
        name, content_type = route
        try:
            body = operations_shell(desktop=True, role="operator") if name == "devices.html" else (_STATIC / name).read_bytes()
        except (ValueError, OSError):
            return self._json(503, {"error": "설치된 화면 파일을 읽을 수 없습니다."})
        self._send(200, content_type, body)

    def _read_inventory(self, remaining):
        # Each line is bounded while the operator's complete inventory is applied atomically.
        def line():
            nonlocal remaining
            raw = self.rfile.readline(min(remaining, 32769))
            if not raw or len(raw) > 32768 or (len(raw) < remaining and not raw.endswith(b"\n")):
                raise ValueError
            remaining -= len(raw)
            return json.loads(raw)

        header = line()
        if not isinstance(header, dict) or header.get("action") not in ("configure", "configure_start") or "hosts" in header:
            raise ValueError
        hosts = []
        while remaining:
            host = line()
            if not isinstance(host, str):
                raise ValueError
            hosts.append(host)
        return {**header, "hosts": hosts}

    def do_POST(self):
        # This authenticated, read-only route reports progress while admitted
        # writes drain. It cannot enqueue device or settings work.
        if self.path == "/api/desktop/lifecycle":
            return self._handle_post()
        with self.server.post_gate.enter() as accepted:
            if not accepted:
                return self._json(503, {"reason": "desktop_shutdown", "error": "AWQM 종료 요청을 받았습니다."})
            return self._handle_post()

    def _handle_post(self):
        fence=getattr(getattr(getattr(self.server,"devices",None),"operations",None),"storage_fence",None)
        supplied=self.headers.get("X-AWQM-Settings","")
        if (not isinstance(fence,DesktopStorageFence) or not supplied.isascii()
                or not hmac.compare_digest(supplied,self.server.settings_token)):
            return self._do_POST()
        try:
            with fence.request():
                return self._do_POST()
        except StorageTransitionBusy:
            self.close_connection=True
            return self._json(423,{"state":"storage_transition_running"})

    def _do_POST(self):
        lifecycle_route = self.path == "/api/desktop/lifecycle"
        clients_route = self.path == "/api/desktop/clients"
        capture_route = self.path == "/api/desktop/local-capture"
        analysis_route = self.path == "/api/desktop/analysis"
        backup_route = self.path == _WLC_METADATA_BACKUP_PATH
        policy_file = self.path in POLICY_UPLOAD_ROUTES
        offline_create = self.path in (_OFFLINE_CREATE, _OFFLINE_PREVIEW)
        offline_route = self.path in OFFLINE_ROUTES
        if not lifecycle_route and not offline_route and not offline_create and not clients_route and not analysis_route and not capture_route and not backup_route and not policy_file and self.path != "/api/desktop/devices":
            return self._json(404, {"error": "요청 경로가 없습니다."})
        supplied = self.headers.get("X-AWQM-Settings", "")
        if (not self._local_host() or self.headers.get_all("Origin") != ["http://" + self.headers["Host"]]
                or self.headers.get_all("X-AWQM-Settings") != [supplied] or not supplied.isascii()
                or not hmac.compare_digest(supplied, self.server.settings_token)):
            return self._deny_settings_post()
        fence=getattr(getattr(getattr(self.server,"devices",None),"operations",None),"storage_fence",None)
        restart=isinstance(fence,DesktopStorageFence) and fence.restart_required
        if restart and not (analysis_route or lifecycle_route):
            self.close_connection=True
            return self._json(409,{"state":"restart_required","error":"수집 위치를 적용하려면 AWQM을 다시 시작하세요."})
        if ((offline_create or policy_file or (offline_route and not self.path.endswith("/close")))
                and self.server.lifecycle() != "running"):
            return self._json(503, {"reason": "desktop_shutdown", "error": "AWQM 종료 요청을 받았습니다."})
        if offline_create:
            server, owner = self.server, self.server.client_owner
            def authorize_offline():
                if (not owner or server.client_owner != owner or server.lifecycle() != "running"
                        or not hmac.compare_digest(supplied, server.settings_token)):
                    raise ExportDenied("Local session changed")
            if not _OFFLINE_CREATE_SLOTS.acquire(blocking=False):
                return self._json(503, {"error":"offline_create_busy"})
            try:
                from .desktop_operations import OfflinePreviewChanged
                from .offline_analysis_http import _unique_keys
                lengths = self.headers.get_all("Content-Length", [])
                if (len(lengths)!=1 or not lengths[0].isascii() or not lengths[0].isdigit()
                        or len(lengths[0])>4 or not 1<=int(lengths[0])<=4096
                        or self.headers.get_all("Transfer-Encoding") or self.headers.get_all("Content-Encoding")
                        or self.headers.get_all("Content-Type")!=["application/json"]):
                    raise ValueError
                self.connection.settimeout(3)
                raw=self.rfile.read(int(lengths[0]))
                if len(raw)!=int(lengths[0]):
                    raise ValueError
                fields=json.loads(raw,object_pairs_hook=_unique_keys)
                authorize_offline()
                preview=self.path==_OFFLINE_PREVIEW
                value=server.devices.operations.offline_radio_file(
                    fields,authorize=authorize_offline,owner_binding=(owner,hashlib.sha256(supplied.encode("ascii")).digest()),preview=preview)
                if preview:
                    return self._json(200,value)
                return self._send(200,"application/octet-stream",value,filename="AWQM-observations.awqmdata")
            except OfflinePreviewChanged:
                return self._json(409, {"error":"offline_preview_changed"})
            except ExportDenied:
                return self._json(403, {"error":"offline_scope_unverified"})
            except (ValueError, RecursionError):
                return self._json(400, {"error":"offline_invalid_file_selection"})
            except (RuntimeError, OSError, sqlite3.Error):
                return self._json(503, {"error":"offline_create_unavailable"})
            finally:
                _OFFLINE_CREATE_SLOTS.release()
        if offline_route:
            def read_offline(size):
                remaining = size
                deadline = monotonic() + 15
                result = bytearray()
                while remaining:
                    left = deadline - monotonic()
                    if left <= 0:
                        raise TimeoutError
                    self.connection.settimeout(min(5, left))
                    chunk = self.rfile.read1(min(remaining, 65536))
                    if not chunk:
                        raise ValueError
                    result.extend(chunk)
                    remaining -= len(chunk)
                return bytes(result)
            try:
                result = self.server.offline_views.dispatch(
                    self.path.rsplit("/", 1)[1], self.headers, read_offline)
                if isinstance(result, tuple):
                    mime, filename, body = result
                    return self._send(200, mime, body, filename=filename)
                return self._json(200, result)
            except TransportError as exc:
                return self._json(exc.status, {"error": exc.code})
            except WorkspaceChanged:
                return self._json(409, {"error": "offline_view_changed"})
            except PackageError as exc:
                return self._json(400, {"error": "offline_invalid_package", "reason": str(exc)})
            except (ValueError, OSError, RecursionError):
                return self._json(400, {"error": "offline_invalid_request"})
        if policy_file:
            server, owner = self.server, self.server.client_owner
            def authorize_restore():
                if (not owner or owner != server.client_owner or server.lifecycle() != "running"
                        or not hmac.compare_digest(supplied, server.settings_token)):
                    raise ExportDenied("local session changed")
            if not UPLOAD_SLOTS.acquire(blocking=False):
                return self._json(503, {"error":"policy_file_upload_busy"})
            try:
                authorize_restore()
                self.connection.settimeout(5)
                body = read_upload(self.headers, self.rfile)
                return self._json(200, server.devices.operations.policy_file_restore(
                    body, preview=self.path == POLICY_PREVIEW, restore_owner=owner,
                    authorize_restore=authorize_restore,
                ))
            except PolicyBodyTooLarge:
                return self._json(413, {"error":"policy_file_too_large"})
            except ExportDenied:
                return self._json(403, {"error":"access_denied"})
            except (ControlRestoreBlocked, ControlLockBusy, RestorePreviewError) as exc:
                return self._json(409, {"error": str(exc) if isinstance(exc, RestorePreviewError) else "settings_restore_control_busy"})
            except (ValueError, TypeError, RecursionError):
                return self._json(400, {"error":"invalid_policy_file"})
            except (OSError, RuntimeError, sqlite3.Error):
                return self._json(503, {"error":"policy_file_restore_unavailable"})
            finally:
                UPLOAD_SLOTS.release()
        try:
            lengths = self.headers.get_all("Content-Length", [])
            if (len(lengths) != 1 or not lengths[0].isascii() or not lengths[0].isdigit()
                    or self.headers.get_all("Transfer-Encoding")):
                raise ValueError
            length = int(lengths[0])
            self.connection.settimeout(5)
            media = self.headers.get_content_type()
            if self.path == "/api/desktop/devices" and media == "application/x-ndjson" and length > 0:
                request = self._read_inventory(length)
            elif media == "application/json" and 1 <= length <= (_WLC_METADATA_BODY_BYTES if (backup_route or analysis_route) else 32768):
                raw = self.rfile.read(length)
                if len(raw) != length:
                    raise ValueError
                request = json.loads(raw)
            else:
                raise ValueError
        except (ValueError, OSError, RecursionError):
            return self._json(400, {"error": "요청 형식과 크기를 확인하세요."})
        if restart and analysis_route and (type(request) is not dict or
                request.get("source") not in ("/api/operations/collection-location","/api/operations/observation-restore")):
            return self._json(409,{"state":"restart_required","error":"수집 위치를 적용하려면 AWQM을 다시 시작하세요."})
        state = self.server.lifecycle()
        if lifecycle_route:
            if request != {}:
                return self._json(400, {"error": "invalid_lifecycle_request"})
            return self._json(200, {"state": state})
        if state != "running":
            return self._json(503, {"reason": "desktop_shutdown", "error": "AWQM 종료 요청을 받았습니다."})
        try:
            if clients_route:
                server = self.server
                session = server.client_owner
                def authorized():
                    return (session is not None and session == server.client_owner and
                            hmac.compare_digest(supplied, server.settings_token))
                value = desktop_clients.dispatch(server.devices, request, owner=session, authorized=authorized)
                if not authorized():
                    return self._json(403, {"error": "access_denied"})
                return self._json(200, value)
            if analysis_route:
                operations = self.server.devices.operations
                source = request.get("source") if isinstance(request, dict) else None
                if source=="/api/operations/storage-resume":
                    server,owner=self.server,self.server.client_owner
                    def authorized_resume():
                        return bool(owner and owner==server.client_owner and server.lifecycle()=="running"
                                    and hmac.compare_digest(supplied,server.settings_token))
                    if (request.keys()!={"source","fields"} or type(request["fields"]) is not dict
                            or request["fields"].keys()!={"payload"}
                            or type(request["fields"]["payload"]) is not str
                            or len(request["fields"]["payload"])>256):
                        raise ValueError("저장소 자동 재개 요청을 확인하세요.")
                    def unique_resume(fields):
                        mapped=dict(fields)
                        if len(mapped)!=len(fields):
                            raise ValueError("중복된 저장소 재개 요청입니다.")
                        return mapped
                    fields=json.loads(request["fields"]["payload"],object_pairs_hook=unique_resume)
                    result=server.devices.storage_resume_request(fields,authorized=authorized_resume)
                    if not authorized_resume():
                        raise ExportDenied("local session changed")
                    return self._json(200,result)
                from .ap_detail_host import USAGE_ROUTES
                if isinstance(source,str) and (source in ("/api/v15/backup/policy-preview", "/api/v15/backup/policy-apply", "/api/operations/data-reset-review", "/api/operations/backup-schedule", "/api/operations/storage-threshold", "/api/operations/manual-backup", "/api/operations/manual-history-review", "/api/operations/backup-location", "/api/operations/collection-location", "/api/operations/observation-restore", "/api/operations/observation-restore-review", "/api/operations/backup-delete")
                                                or source.partition("?")[0] in USAGE_ROUTES
                                                or source.partition("?")[0] in ("/api/incidents/manual-investigation",
                                                    "/api/incidents/manual-investigation.csv", "/api/incidents/manual-investigation.html")):
                    server, owner = self.server, self.server.client_owner
                    def authorize_restore():
                        if (not owner or owner != server.client_owner or server.lifecycle() != "running"
                        or not hmac.compare_digest(supplied, server.settings_token)):
                            raise ExportDenied("local session changed")
                    status, data = operations.dispatch(request, restore_owner=owner, authorize_restore=authorize_restore)
                    if source.startswith("/api/incidents/manual-investigation"):
                        authorize_restore()
                else:
                    status, data = operations.dispatch(request)
                if isinstance(data, tuple):
                    mime, filename, content = data
                    return self._send(status, mime, content, filename=filename)
                return self._json(status, data)
            if backup_route:
                return self._json(200, self.server.devices.wlc_metadata_backup(request))
            if (self.path == "/api/desktop/devices" and isinstance(request,dict)
                    and request.get("action") in ("precheck_device_registration","cancel_device_registration_review",
                            "commit_device_registration","start_selected","selected_start_status",
                            "selected_start_preview","verify_device_batch",
                            "verify_start_device_batch","recheck_device_batch_role","test_wlc_exception")):
                server, owner = self.server, self.server.client_owner
                def authorize_registration():
                    return (bool(owner) and owner == server.client_owner and server.lifecycle() == "running"
                            and hmac.compare_digest(supplied,server.settings_token))
                if request["action"] in ("precheck_device_registration","cancel_device_registration_review",
                                          "commit_device_registration"):
                    value = server.devices.registration_review_request(
                        request,owner=owner,authorized=authorize_registration)
                elif request["action"] in ("start_selected","selected_start_status","selected_start_preview"):
                    value = server.devices.dispatch(request,authorized=authorize_registration,owner=owner)
                else:
                    value = server.devices.dispatch(request,authorized=authorize_registration)
                if not authorize_registration():
                    return self._json(403,{"error":"access_denied"})
                return self._json(200,value)
            value = (self.server.devices.capture_request(request) if capture_route
                     else self.server.devices.dispatch(request))
        except CollectionBusy as exc:
            if exc.reason == "handoff_pending":
                message = "이전 연결 정리 중입니다. 잠시 후 다시 시도하세요."
            elif exc.reason == "session_limit":
                message = "동시 수집 세션 상한에 도달했습니다. 일부 장비 수집을 중지한 뒤 다시 시도하세요."
            else:
                message = "다른 수집기가 동작 중이거나 SSH 종료를 확인할 수 없습니다. 수집 상태를 확인하세요."
            return self._json(409, {"reason": exc.reason, "error": message})
        except InterestRejected as error:
            return self._json(error.status, {"error": error.reason})
        except ExportDenied:
            return self._json(403, {"error": "access_denied"})
        except InvestigationChanged:
            return self._json(409, {"error": "investigation_snapshot_changed"})
        except ReservationRejected as error:
            return self._json(409, {"error": str(error)})
        except ReviewConflict:
            return self._json(409, {"error": "evidence_revision_changed"})
        except (ControlRestoreBlocked, ControlLockBusy):
            return self._json(409, {"error": "settings_restore_control_busy"})
        except RestorePreviewError as error:
            return self._json(409, {"error": str(error)})
        except ValueError as error:
            if clients_route:
                return self._json(400, {"error": "단말 검색 형식과 대상을 확인하세요."})
            if analysis_route:
                return self._json(400, {"error": "invalid_analysis_request"})
            if capture_route:
                return self._json(400, {"error": "로컬 진단 요청을 처리할 수 없습니다. 선택 장비와 실행 상태를 확인하세요."})
            return self._json(400, {"error": str(error)[:160] if type(error) is ValueError else "장비 설정 요청을 확인하세요."})
        except (TypeError, KeyError):
            return self._json(400, {"error": "장비 설정 요청을 확인하세요."})
        except ObservationIntegrityError as error:
            return self._json(503, {"reason": "observation_integrity_failed", "error": str(error)})
        except ObservationDiskProtection as error:
            record_suppressed_exception("desktop_web.disk_protection", error)
            if getattr(self.server.devices, "closed", False):
                return self._json(503, {"reason": "session_closed", "error": "로컬 세션이 종료되었습니다. Windows AWQM에서 다시 여세요."})
            return self._json(503, {
                "reason": "disk_protection",
                "error": "진단 저장 공간이 부족하여 수집을 시작할 수 없습니다. 디스크 여유 공간을 확보한 뒤 다시 시도하세요.",
            })
        except DPAPIError as error:
            record_suppressed_exception("desktop_web.dpapi", error)
            if getattr(self.server.devices, "closed", False):
                return self._json(503, {"reason": "session_closed", "error": "로컬 세션이 종료되었습니다. Windows AWQM에서 다시 여세요."})
            return self._json(503, {
                "reason": "dpapi_unavailable",
                "error": "Windows DPAPI 자격 증명 저장에 실패했습니다. 비밀번호 저장 옵션을 해제하고 세션 비밀번호로 다시 시도하세요.",
            })
        except (DesktopStorageUnavailable, ProfileStorageUnavailable) as error:
            if getattr(self.server.devices, "closed", False):
                return self._json(503, {"reason": "session_closed", "error": "로컬 세션이 종료되었습니다. Windows AWQM에서 다시 여세요."})
            return self._json(503, {"reason": error.reason, "error": str(error)})
        except (RuntimeError, OSError, sqlite3.Error) as error:
            record_suppressed_exception("desktop_web.devices_post", error)
            if getattr(self.server.devices, "closed", False):
                return self._json(503, {"reason": "session_closed", "error": "로컬 세션이 종료되었습니다. Windows AWQM에서 다시 여세요."})
            return self._json(503, {"reason": "desktop_operation_unavailable", "error": "장비 설정 또는 조회를 처리할 수 없습니다."})
        self._json(200, value)

    def log_message(self, *args):
        pass


@contextmanager
def desktop_server(
    port,
    *,
    settings_token,
    devices,
    fixed=False,
    lifecycle=lambda: "running",
    max_connections=DEFAULT_LOCAL_MAX_CONNECTIONS,
    socket_timeout=DEFAULT_LOCAL_SOCKET_TIMEOUT,
):
    if not settings_token or not settings_token.isascii():
        raise ValueError("A local desktop session token is required")
    def bind(port_number):
        return BoundedLocalHTTPServer(
            ("127.0.0.1", port_number), DesktopHandler,
            max_connections=max_connections, socket_timeout=socket_timeout,
        )
    try:
        server = bind(port)
    except OSError as exc:
        # Winsock may report WSAEACCES rather than WSAEADDRINUSE for a
        # port already held exclusively or reserved. Do not reuse that port,
        # widen the bind address, or retry an OS-selected bind.
        unavailable = exc.errno == errno.EADDRINUSE or getattr(exc, "winerror", None) in (10013, 10048)
        if fixed or port == 0 or not unavailable:
            raise
        server = bind(0)
    with server:
        server.post_gate = DesktopPostGate()
        server.offline_views = OfflineViews()
        server.settings_token = settings_token
        server.lifecycle = lifecycle
        server.devices = devices
        owner = server.client_owner = secrets.token_hex(16)
        try:
            yield server
        finally:
            server.client_owner = None
            clear_receipts = getattr(getattr(devices, "startup", None), "clear_selected_receipts", None)
            if callable(clear_receipts):
                clear_receipts(owner)
            cancel_review = getattr(devices,"cancel_registration_review",None)
            if callable(cancel_review):
                cancel_review(owner)
            server.offline_views.close_all()
            diagnostics = getattr(getattr(devices, "operations", None), "diagnostics", None)
            clear = getattr(diagnostics, "clear_client_tables", None)
            if clear:
                clear(owner)
