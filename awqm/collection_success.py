"""Bounded process-local count of evidenced routine command outcomes."""
from collections import Counter, deque
from dataclasses import dataclass, field
from math import isfinite
from statistics import median
from threading import Lock


WINDOW_SECONDS = 3600
_SUCCESS = frozenset(("parsed", "success"))
_TERMINAL = _SUCCESS | {"partial", "parse_error", "permission_denied", "unsupported", "transport_error"}


class CollectionSuccessWindow:
    def __init__(self, *, capacity=4096):
        if not isinstance(capacity, int) or capacity < 1:
            raise ValueError("invalid collection window capacity")
        self._capacity = capacity
        self._entries = deque()
        self._successes = 0
        self._omitted_at = None
        self._lock = Lock()

    def _expire(self, now):
        cutoff = now - WINDOW_SECONDS
        while self._entries and self._entries[0][0] <= cutoff:
            self._successes -= self._entries.popleft()[1]
        if self._omitted_at is not None and self._omitted_at <= cutoff:
            self._omitted_at = None

    def record(self, at, status, *, planned_maintenance=False, delayed=False):
        # The collector captures this flag at attempt start. Maintenance never
        # edits history or filters the underlying result/audit record.
        if planned_maintenance is True or status not in _TERMINAL or not isfinite(at):
            return
        with self._lock:
            if self._entries and at < self._entries[-1][0]:
                return
            self._expire(at)
            if len(self._entries) >= self._capacity:
                self._omitted_at, success, _ = self._entries.popleft()
                self._successes -= success
            success = int(status in _SUCCESS)
            self._entries.append((at, success, 2 if delayed is True and success else 1 if success else 3))
            self._successes += success

    def snapshot(self, now):
        with self._lock:
            self._expire(now)
            if not self._entries or self._omitted_at is not None or now < self._entries[-1][0]:
                return None
            return {"successes": self._successes, "attempts": len(self._entries), "window_seconds": WINDOW_SECONDS}

    def timeline(self, now):
        """Oldest to newest, with right-closed 3-minute intervals."""
        if type(now) not in (int, float) or not isfinite(now):
            return None
        with self._lock:
            self._expire(now)
            if not self._entries or self._omitted_at is not None or now < self._entries[-1][0]:
                return None
            bins = [0] * 20
            for at, _, level in self._entries:
                age = now - at
                # Guard against floating-point underflow at the one-hour cutoff.
                if 0 <= age < WINDOW_SECONDS:
                    index = 19 - int(age // 180)
                    bins[index] = max(bins[index], level)
            labels = ("unknown", "success", "delayed", "failed")
            return [labels[level] for level in bins]

_FAILURE_WINDOW_SECONDS = 24 * 3600
_FAILURE_ORDER = ("timeout", "parse", "transport", "permission", "unsupported")
_FAILURE_STATUS = {
    "partial": "parse", "parse_error": "parse", "transport_error": "transport",
    "permission_denied": "permission", "unsupported": "unsupported",
}
_TIMEOUT_REASONS = frozenset(("ShellPromptTimeout", "TimeoutError", "timeout"))


class CollectionFailureWindow:
    """Exact rolling counts of known routine outcomes observed in this process.

    Store only timestamp/category for failures, not commands, device identifiers,
    or parser/error payloads. If capacity is exceeded, suppress the top list until
    the omitted evidence ages out rather than returning a misleading partial rank.
    """

    def __init__(self, *, capacity=16384):
        if type(capacity) is not int or capacity < 1:
            raise ValueError("invalid collection failure window capacity")
        self._capacity = capacity
        self._events = deque()
        self._counts = Counter()
        self._first = self._last = self._omitted_at = None
        self._lock = Lock()

    @staticmethod
    def _valid_stamp(at):
        return type(at) in (int, float) and 0 <= at <= 1e15 and isfinite(at)

    def _pop(self):
        stamp, category = self._events.popleft()
        self._counts[category] -= 1
        return stamp

    def _expire(self, now):
        cutoff = now - _FAILURE_WINDOW_SECONDS
        while self._events and self._events[0][0] <= cutoff:
            self._pop()
        if self._omitted_at is not None and self._omitted_at <= cutoff:
            self._omitted_at = None

    def record(self, at, status, reason=None):
        if not self._valid_stamp(at) or not isinstance(status, str) or status not in _TERMINAL:
            return
        category = _FAILURE_STATUS.get(status)
        if category == "transport" and isinstance(reason, str) and reason in _TIMEOUT_REASONS:
            category = "timeout"
        with self._lock:
            if self._last is not None and at < self._last:
                return
            if self._first is None:
                self._first = at
            self._last = at
            self._expire(at)
            if category is None:
                return
            if len(self._events) >= self._capacity:
                self._omitted_at = self._pop()
            self._events.append((at, category))
            self._counts[category] += 1

    def snapshot(self, now):
        if not self._valid_stamp(now):
            return None
        with self._lock:
            if self._last is None or not 0 <= now - self._last < _FAILURE_WINDOW_SECONDS:
                return None
            self._expire(now)
            if self._omitted_at is not None:
                return None
            ranked = sorted(_FAILURE_ORDER, key=lambda kind: -self._counts[kind])
            return {
                "window_seconds": _FAILURE_WINDOW_SECONDS,
                "observed_since_seconds": min(_FAILURE_WINDOW_SECONDS, int(now - self._first)),
                "total": len(self._events),
                "top": [{"category": kind, "count": self._counts[kind]} for kind in ranked[:3] if self._counts[kind]],
            }

@dataclass
class CommandDelayTracker:
    """Compare verified command times with this WLC's prior ten samples."""
    _samples: dict = field(default_factory=dict)
    _streaks: dict = field(default_factory=dict)
    _last_mode: bool | None = None
    entered: bool = field(default=False, init=False)

    def record(self, command, outcome, *, slow_link=False):
        self.entered = False
        if self._last_mode != slow_link:
            self._streaks.clear()
            self._last_mode = slow_link
        status = outcome["status"]
        if status in ("budget_deferred", "cpu_protection", "not_run"):
            return False
        elapsed = (outcome.get("diagnostics") or {}).get("elapsed_ms")
        if status not in _SUCCESS or type(elapsed) is not int or elapsed <= 0:
            self._streaks.pop(command, None)
            return False
        prior = self._samples.setdefault(command, deque(maxlen=10))
        slow = bool(prior) and elapsed >= max(3 * median(prior), 7500 if slow_link else 5000)
        prior.append(elapsed)
        if not slow:
            self._streaks.pop(command, None)
            return False
        previous = self._streaks.get(command, 0)
        streak = min(2, previous + 1)
        self.entered = previous < 2 and streak == 2
        self._streaks[command] = streak
        return streak == 2
