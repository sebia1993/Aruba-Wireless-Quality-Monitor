"""Bounded, test-only timings for selected synthetic desktop read paths."""
from collections import deque
from collections.abc import Mapping
from contextlib import contextmanager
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
        self._recent = deque(maxlen=24)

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
                self._recent.append(self._row(number, stage, start, self._clock(), ok, label, failure))

    def _row(self, number, stage, start, end, ok, label, failure=None):
        return {"seq": number, "stage": stage,
                "started_seconds": self.relative(start),
                "age_seconds": round(end - start, 3), "ok": ok, "request": label, "failure": failure}

    def snapshot(self):
        with self._lock:
            now = self._clock()
            return {"active": [self._row(seq, stage, start, now, None, label)
                               for seq, (stage, start, label) in self._active.items()],
                    "recent": list(self._recent)}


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
        trace._context.label = label
        try:
            with trace.observe("desktop_dispatch"):
                return dispatch(obj, request)
        finally:
            if not getattr(trace._context, "in_post", False):
                trace._context.label = prior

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

    with (patch.object(DesktopOperations, "dispatch", observed_dispatch),
          patch.object(DesktopHandler, "do_POST", observed_post),
          patch.object(DesktopHandler, "_send", observed_send),
          patch.object(AuditLog, "record", instrument(AuditLog.record, "audit", history_audit)),
          patch.object(DesktopOperations, "overview", instrument(DesktopOperations.overview,
                       "overview_projection", lambda args, kwargs: bool(getattr(trace._context, "label", None)))),
          patch.object(DiagnosticView, "history", instrument(
              DiagnosticView.history, "lookup_and_store", lambda args, kwargs: True))):
        yield
