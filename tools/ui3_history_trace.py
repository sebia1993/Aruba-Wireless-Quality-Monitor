"""Bounded, test-only timings for selected synthetic desktop read paths."""
from collections import deque
from collections.abc import Mapping
from contextlib import ExitStack, contextmanager
from functools import wraps
from hashlib import blake2s
from secrets import token_bytes
import sqlite3
from threading import Lock, local
from time import monotonic
from unittest.mock import patch

from awqm.audit import AuditLog
from awqm.desktop_operations import DesktopOperations
from awqm.desktop_web import DesktopHandler
from awqm.diagnostic_view import DiagnosticView
from awqm.device_profiles import Profiles
from awqm.device_monitor import DeviceMonitor
from awqm.local_diagnostics import LocalDiagnostics
from awqm.operations_capacity import Capacity
from awqm import desktop_operations, hang_web, ap_stability_api


class HistoryTrace:
    """Retain stage and relative times, never query arguments or response data."""

    def __init__(self, clock=monotonic, *, include_overview=False):
        self._clock = clock
        self._paths = {"/api/history"} | ({"/api/operations/overview"} if include_overview else set())
        self._origin = clock()
        self._lock = Lock()
        self._next = 0
        self._key = token_bytes(16)
        self._context = local()
        self._active = {}
        self._include_overview = include_overview
        self._recent = deque(maxlen=96 if include_overview else 24)
        self._slow = deque(maxlen=24)

    def label(self, source):
        """Use a run-local anonymous label; never retain the source URL."""
        if isinstance(source, str) and source.partition("?")[0] in self._paths:
            return blake2s(source.encode("utf-8"), key=self._key, digest_size=8).hexdigest()
        return None

    def relative(self, when):
        return round(when - self._origin, 3)

    @contextmanager
    def http_context(self):
        self._context.in_post = True
        try:
            yield
        finally:
            self._context.in_post = False
            self._context.label = None
            self._context.overview = False

    @contextmanager
    def observe(self, stage, label=None):
        label = label or getattr(self._context, "label", None)
        with self._lock:
            number = self._next
            self._next += 1
            start = self._clock()
            self._active[number] = (stage, start, label)
        ok = False
        failure = None
        try:
            yield
            ok = True
        except RuntimeError as exc:
            failure = {"storage busy": "storage_busy", "storage pending": "storage_pending"}.get(
                str(exc), "runtime_error"
            )
            raise
        except sqlite3.OperationalError as exc:
            failure = {sqlite3.SQLITE_BUSY: "sqlite_busy", sqlite3.SQLITE_LOCKED: "sqlite_locked"}.get(
                getattr(exc, "sqlite_errorcode", 0) & 0xff, "sqlite_operation_error"
            )
            raise
        except OSError:
            failure = "os_error"
            raise
        finally:
            with self._lock:
                self._active.pop(number)
                row=self._row(number, stage, start, self._clock(), ok, label, failure)
                self._recent.append(row)
                if self._include_overview and row["age_seconds"] >= 1:
                    self._slow.append(row)

    def _row(self, number, stage, start, end, ok, label, failure=None):
        return {"seq": number, "stage": stage,
                "started_seconds": self.relative(start),
                "age_seconds": round(end - start, 3), "ok": ok, "request": label, "failure": failure}

    def snapshot(self):
        with self._lock:
            now = self._clock()
            return {"active": [self._row(seq, stage, start, now, None, label)
                               for seq, (stage, start, label) in self._active.items()],
                    "recent": list(self._recent),
                    **({"slow":list(self._slow)} if self._include_overview else {})}


@contextmanager
def observe_synthetic_history(trace):
    def instrument(method, stage, matches):
        @wraps(method)
        def wrapper(obj, *args, **kwargs):
            if not matches(args, kwargs):
                return method(obj, *args, **kwargs)
            with trace.observe(stage):
                return method(obj, *args, **kwargs)
        return wrapper

    dispatch = DesktopOperations.dispatch
    post = DesktopHandler.do_POST
    send = DesktopHandler._send

    @wraps(dispatch)
    def observed_dispatch(obj, request):
        label = trace.label(request.get("source")) if isinstance(request, Mapping) else None
        if not label:
            return dispatch(obj, request)
        prior = getattr(trace._context, "label", None)
        prior_overview = getattr(trace._context, "overview", False)
        trace._context.label = label
        trace._context.overview = request.get("source","").partition("?")[0]=="/api/operations/overview"
        try:
            with trace.observe("desktop_dispatch"):
                return dispatch(obj, request)
        finally:
            if not getattr(trace._context, "in_post", False):
                trace._context.label = prior
                trace._context.overview = prior_overview

    @wraps(post)
    def observed_post(handler):
        with trace.http_context():
            return post(handler)

    @wraps(send)
    def observed_send(handler, *args, **kwargs):
        if not getattr(trace._context, "label", None):
            return send(handler, *args, **kwargs)
        with trace.observe("response_write"):
            return send(handler, *args, **kwargs)

    def history_audit(args, kwargs):
        return (args[1] if len(args) > 1 else kwargs.get("event")) == "history"

    def from_overview(args, kwargs):
        return getattr(trace._context,"overview",False)

    def background(args,kwargs):
        return trace._include_overview

    patches = (patch.object(DesktopOperations, "dispatch", observed_dispatch),
          patch.object(DesktopHandler, "do_POST", observed_post),
          patch.object(DesktopHandler, "_send", observed_send),
          patch.object(AuditLog, "record", instrument(AuditLog.record, "audit", history_audit)),
          patch.object(DesktopOperations, "overview", instrument(DesktopOperations.overview,
                       "overview_projection", lambda args, kwargs: bool(getattr(trace._context, "label", None)))),
          patch.object(DiagnosticView, "history", instrument(
              DiagnosticView.history, "lookup_and_store", lambda args, kwargs: True)),
          patch.object(Profiles,"list",instrument(Profiles.list,"overview_profile_list",from_overview)),
          patch.object(Profiles,"display_groups",instrument(Profiles.display_groups,"overview_display_groups",from_overview)),
          patch.object(Profiles,"wlc_sites",instrument(Profiles.wlc_sites,"overview_wlc_sites",from_overview)),
          patch.object(Profiles,"management_areas",instrument(Profiles.management_areas,"overview_management",from_overview)),
          patch.object(Profiles,"management_overview_groups",instrument(Profiles.management_overview_groups,"overview_management_groups",from_overview)),
          patch.object(DeviceMonitor,"overview_metadata",instrument(DeviceMonitor.overview_metadata,"overview_monitor",from_overview)),
          patch.object(LocalDiagnostics,"status",instrument(LocalDiagnostics.status,"overview_storage_status",from_overview)),
          patch.object(LocalDiagnostics,"overview_snapshot",instrument(LocalDiagnostics.overview_snapshot,"overview_storage_snapshot",from_overview)),
          patch.object(LocalDiagnostics,"collector_health",instrument(LocalDiagnostics.collector_health,"overview_storage_health",from_overview)),
          patch.object(Capacity,"report",instrument(Capacity.report,"overview_capacity",from_overview)),
          patch.object(desktop_operations,"summarize",instrument(desktop_operations.summarize,"overview_summary",from_overview)),
          patch.object(hang_web,"overview",instrument(hang_web.overview,"overview_hang",from_overview)),
          patch.object(ap_stability_api,"overview",instrument(ap_stability_api.overview,"overview_availability",from_overview)),
          patch.object(LocalDiagnostics,"_sample_storage_growth",instrument(LocalDiagnostics._sample_storage_growth,"heartbeat_storage_growth",background)),
          patch.object(LocalDiagnostics,"_pulse",instrument(LocalDiagnostics._pulse,"heartbeat_publication",background)))
    with ExitStack() as stack:
        for override in patches:
            stack.enter_context(override)
        yield
