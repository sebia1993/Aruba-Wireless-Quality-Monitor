"""Bounded, test-only timings for the synthetic desktop history path."""
from collections import deque
from collections.abc import Mapping
from contextlib import contextmanager
from functools import wraps
from threading import Lock
from time import monotonic
from unittest.mock import patch

from awqm.audit import AuditLog
from awqm.desktop_operations import DesktopOperations
from awqm.diagnostic_view import DiagnosticView


class HistoryTrace:
    """Retain stage and relative times, never query arguments or response data."""

    def __init__(self, clock=monotonic):
        self._clock = clock
        self._origin = clock()
        self._lock = Lock()
        self._next = 0
        self._active = {}
        self._recent = deque(maxlen=24)

    @contextmanager
    def observe(self, stage):
        with self._lock:
            number = self._next
            self._next += 1
            start = self._clock()
            self._active[number] = (stage, start)
        ok = False
        try:
            yield
            ok = True
        finally:
            with self._lock:
                self._active.pop(number)
                self._recent.append(self._row(number, stage, start, self._clock(), ok))

    def _row(self, number, stage, start, end, ok):
        return {"seq": number, "stage": stage,
                "started_seconds": round(start - self._origin, 3),
                "age_seconds": round(end - start, 3), "ok": ok}

    def snapshot(self):
        with self._lock:
            now = self._clock()
            return {"active": [self._row(seq, stage, start, now, None)
                               for seq, (stage, start) in self._active.items()],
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

    def history_dispatch(args, kwargs):
        request = args[0] if args else kwargs.get("request")
        source = request.get("source") if isinstance(request, Mapping) else None
        return isinstance(source, str) and source.partition("?")[0] == "/api/history"

    def history_audit(args, kwargs):
        return (args[1] if len(args) > 1 else kwargs.get("event")) == "history"

    with (patch.object(DesktopOperations, "dispatch", instrument(
              DesktopOperations.dispatch, "desktop_dispatch", history_dispatch)),
          patch.object(AuditLog, "record", instrument(AuditLog.record, "audit", history_audit)),
          patch.object(DiagnosticView, "history", instrument(
              DiagnosticView.history, "lookup_and_store", lambda args, kwargs: True))):
        yield
