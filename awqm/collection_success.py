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


SCHEDULE_EVENT_STATUSES = frozenset((
    "scheduled",
    "running",
    "success",
    "partial",
    "parse_error",
    "transport_error",
    "permission_denied",
    "unsupported",
    "not_run",
    "cpu_protection",
    "budget_deferred",
    "paused",
    "publish_failed",
    "timeout",
))
_ATTEMPTED_STATUSES = frozenset((
    "running",
    "success",
    "partial",
    "parse_error",
    "transport_error",
    "permission_denied",
    "unsupported",
    "timeout",
))
_FINALIZED_EXECUTION_STATUSES = frozenset((
    "success",
    "partial",
    "parse_error",
    "transport_error",
    "permission_denied",
    "unsupported",
    "timeout",
))
_DEFERRED_OR_SKIPPED_STATUSES = frozenset((
    "not_run",
    "cpu_protection",
    "budget_deferred",
    "paused",
))


class ScheduledCollectionTracker:
    """Bounded 1-hour process-local tracker for FIX-05 execution success & schedule fulfillment rates.

    Keyed by stable schedule_id so retries update a single logical opportunity without inflating
    denominators or numerators. Distinguishes routine polls from user-approved investigations,
    tracks publish status independently of command execution, and serves 20x3-minute drilldowns
    purely from memory (0 extra SSH commands).
    """

    def __init__(self, *, capacity: int = 8192):
        if type(capacity) is not int or capacity < 1:
            raise ValueError("invalid scheduled collection tracker capacity")
        self._capacity = capacity
        self._events: dict[str, dict] = {}
        self._order = deque()
        self._lock = Lock()

    def _expire_locked(self, now: float):
        cutoff = now - WINDOW_SECONDS
        while self._order:
            sid = self._order[0]
            ev = self._events.get(sid)
            if ev is None:
                self._order.popleft()
                continue
            if ev["scheduled_at"] <= cutoff:
                self._order.popleft()
                self._events.pop(sid, None)
            else:
                break

    def _evict_if_full_locked(self):
        while len(self._events) >= self._capacity and self._order:
            oldest = self._order.popleft()
            self._events.pop(oldest, None)

    def register_due(
        self,
        schedule_id: str,
        *,
        command: str,
        scheduled_at: float,
        allowed_delay: float = 10.0,
        kind: str = "routine",
        policy_version: str = "",
        planned_maintenance: bool = False,
        next_due_at: float | None = None,
    ):
        if not schedule_id or not isfinite(scheduled_at):
            return
        with self._lock:
            self._expire_locked(scheduled_at)
            if schedule_id in self._events:
                return
            self._evict_if_full_locked()
            self._events[schedule_id] = {
                "schedule_id": schedule_id,
                "command": command,
                "kind": "approved_investigation" if kind == "approved_investigation" else "routine",
                "policy_version": policy_version,
                "scheduled_at": float(scheduled_at),
                "allowed_delay": max(0.0, float(allowed_delay)),
                "started_at": None,
                "finished_at": None,
                "last_success_at": None,
                "next_due_at": next_due_at,
                "status": "scheduled",
                "reason": "",
                "planned_maintenance": bool(planned_maintenance),
                "attempted": False,
                "publish_status": "not_applicable",
                "publish_reason": "",
                "attempts": [],
            }
            self._order.append(schedule_id)

    def record_outcome(
        self,
        schedule_id: str,
        *,
        command: str,
        scheduled_at: float,
        status: str,
        started_at: float | None = None,
        finished_at: float | None = None,
        last_success_at: float | None = None,
        next_due_at: float | None = None,
        allowed_delay: float = 10.0,
        reason: str = "",
        kind: str = "routine",
        policy_version: str = "",
        planned_maintenance: bool = False,
        publish_status: str | None = None,
        publish_reason: str = "",
    ):
        norm_status = "success" if status == "parsed" else status
        if norm_status not in SCHEDULE_EVENT_STATUSES or not schedule_id or not isfinite(scheduled_at):
            return
        with self._lock:
            self._expire_locked(max(scheduled_at, finished_at or scheduled_at))
            ev = self._events.get(schedule_id)
            if ev is None:
                self._evict_if_full_locked()
                ev = {
                    "schedule_id": schedule_id,
                    "command": command,
                    "kind": "approved_investigation" if kind == "approved_investigation" else "routine",
                    "policy_version": policy_version,
                    "scheduled_at": float(scheduled_at),
                    "allowed_delay": max(0.0, float(allowed_delay)),
                    "started_at": None,
                    "finished_at": None,
                    "last_success_at": None,
                    "next_due_at": next_due_at,
                    "status": "scheduled",
                    "reason": "",
                    "planned_maintenance": bool(planned_maintenance),
                    "attempted": False,
                    "publish_status": "not_applicable",
                    "publish_reason": "",
                    "attempts": [],
                }
                self._events[schedule_id] = ev
                self._order.append(schedule_id)
            if started_at is not None and isfinite(started_at):
                ev["started_at"] = float(started_at)
            if finished_at is not None and isfinite(finished_at):
                ev["finished_at"] = float(finished_at)
            if last_success_at is not None and isfinite(last_success_at):
                ev["last_success_at"] = float(last_success_at)
            elif norm_status == "success" and finished_at is not None:
                ev["last_success_at"] = float(finished_at)
            if next_due_at is not None:
                ev["next_due_at"] = next_due_at
            if norm_status in _ATTEMPTED_STATUSES:
                ev["attempted"] = True
                if len(ev["attempts"]) < 16:
                    ev["attempts"].append({
                        "started_at": started_at,
                        "finished_at": finished_at,
                        "status": norm_status,
                        "reason": str(reason or "")[:120],
                    })
            if norm_status == "publish_failed":
                ev["publish_status"] = "failed"
                ev["publish_reason"] = str(reason or "publish_failed")[:120]
            else:
                ev["status"] = norm_status
                ev["reason"] = str(reason or "")[:120]
                if publish_status is not None:
                    ev["publish_status"] = publish_status
                    ev["publish_reason"] = str(publish_reason or "")[:120]
                elif norm_status == "success" and ev["publish_status"] == "not_applicable":
                    ev["publish_status"] = "published"
            if planned_maintenance:
                ev["planned_maintenance"] = True

    def latest_routine_policy_run(self, *, owner, generation, command, version, since, now):
        """Bounded, read-only completion receipt; never expose raw schedule IDs."""
        if not self._lock.acquire(blocking=False):
            return False, None
        latest = None
        try:
            for ev in self._events.values():
                start, done = ev["started_at"], ev["finished_at"]
                if (ev["kind"] != "routine" or ev["command"] != command or ev["policy_version"] != version
                        or ev["status"] != "success" or not ev["attempted"] or ev["planned_maintenance"]
                        or start is None or done is None or not max(since, now-WINDOW_SECONDS) < start <= done <= now
                        or ev["schedule_id"] != f"{owner}:{command}:{int(start)}:{generation}"):
                    continue
                latest = max(latest or int(done), int(done))
            return True, latest
        finally:
            self._lock.release()

    def _effective_status(self, ev: dict, now: float) -> tuple[str, bool]:
        """Return (effective_status, eligible_for_denominator) per FIX-05."""
        st = ev["status"]
        deadline = ev["scheduled_at"] + ev["allowed_delay"]
        if st in _FINALIZED_EXECUTION_STATUSES:
            return st, True
        if st in _DEFERRED_OR_SKIPPED_STATUSES:
            return st, True
        if st == "running":
            if now > deadline:
                return "timeout", True
            return "running", False
        # Still 'scheduled'
        if now >= deadline:
            return "not_run", True
        return "scheduled", False

    def summary(self, now: float, *, kind: str = "routine", include_maintenance_in_rate: bool = False) -> dict:
        """Compute FIX-05 execution_success_rate & schedule_fulfillment_rate over the last 1h."""
        if type(now) not in (int, float) or not isfinite(now):
            return {"execution_success_rate": None, "schedule_fulfillment_rate": None, "reason": "invalid_clock"}
        with self._lock:
            self._expire_locked(now)
            events = [ev for ev in self._events.values()
                      if ev["kind"] == kind and now - WINDOW_SECONDS < ev["scheduled_at"] <= now]

        eligible_due = 0
        attempted_due = 0
        finalized_exec = 0
        succeeded_exec = 0
        pending_count = 0
        not_run_count = 0
        deferred_count = 0
        maintenance_excluded = 0
        publish_failed_count = 0

        for ev in events:
            eff_status, is_eligible = self._effective_status(ev, now)
            if ev["publish_status"] == "failed":
                publish_failed_count += 1
            if not is_eligible:
                pending_count += 1
                continue
            if ev["planned_maintenance"] and not include_maintenance_in_rate:
                maintenance_excluded += 1
                continue
            eligible_due += 1
            if ev["attempted"]:
                attempted_due += 1
            if eff_status in _FINALIZED_EXECUTION_STATUSES:
                finalized_exec += 1
                if eff_status == "success":
                    succeeded_exec += 1
            elif eff_status == "not_run":
                not_run_count += 1
            elif eff_status in ("cpu_protection", "budget_deferred", "paused"):
                deferred_count += 1

        exec_rate = round((succeeded_exec / finalized_exec) * 100.0, 2) if finalized_exec > 0 else None
        fulfill_rate = round((attempted_due / eligible_due) * 100.0, 2) if eligible_due > 0 else None
        if eligible_due == 0 and maintenance_excluded > 0:
            exec_reason = fulfill_reason = "planned_maintenance_excluded"
        else:
            exec_reason = "ok" if finalized_exec > 0 else "no_finalized_executions"
            fulfill_reason = "ok" if eligible_due > 0 else "no_scheduled_opportunities"

        return {
            "window_seconds": WINDOW_SECONDS,
            "kind": kind,
            "scheduled_eligible": eligible_due,
            "attempted": attempted_due,
            "finalized": finalized_exec,
            "succeeded": succeeded_exec,
            "pending": pending_count,
            "not_run": not_run_count,
            "deferred": deferred_count,
            "maintenance_excluded": maintenance_excluded,
            "publish_failed": publish_failed_count,
            "execution_success_rate": exec_rate,
            "schedule_fulfillment_rate": fulfill_rate,
            "execution_reason": exec_reason,
            "fulfillment_reason": fulfill_reason,
        }

    def bins(self, now: float, *, include_investigations: bool = True) -> list:
        """Return 20 chronological 3-minute bins [oldest..newest] with per-command drilldown (UI-002 B-plan)."""
        if type(now) not in (int, float) or not isfinite(now):
            return []
        with self._lock:
            self._expire_locked(now)
            events = [dict(ev, attempts=list(ev["attempts"])) for ev in self._events.values()
                      if (include_investigations or ev["kind"] == "routine")
                      and now - WINDOW_SECONDS < ev["scheduled_at"] <= now]

        bins = []
        base_start = now - WINDOW_SECONDS
        for idx in range(20):
            b_start = base_start + idx * 180
            b_end = b_start + 180
            bins.append({
                "index": idx,
                "start": b_start,
                "end": b_end,
                "state": "no_record",
                "scheduled": 0,
                "attempted": 0,
                "succeeded": 0,
                "failed": 0,
                "not_run": 0,
                "deferred": 0,
                "maintenance_excluded": 0,
                "publish_failed": 0,
                "commands": [],
            })

        for ev in sorted(events, key=lambda x: (x["scheduled_at"], x["command"])):
            age = now - ev["scheduled_at"]
            if not (0 <= age < WINDOW_SECONDS):
                continue
            idx = max(0, min(19, 19 - int(age // 180)))
            b = bins[idx]
            eff_status, is_eligible = self._effective_status(ev, now)
            crosses_bin = ev["finished_at"] is not None and ev["finished_at"] >= b["end"]
            b["commands"].append({
                "schedule_id": ev["schedule_id"],
                "command": ev["command"],
                "kind": ev["kind"],
                "scheduled_at": ev["scheduled_at"],
                "started_at": ev["started_at"],
                "finished_at": ev["finished_at"],
                "last_success_at": ev["last_success_at"],
                "next_due_at": ev["next_due_at"],
                "status": eff_status,
                "reason": ev["reason"],
                "planned_maintenance": ev["planned_maintenance"],
                "publish_status": ev["publish_status"],
                "publish_reason": ev["publish_reason"],
                "attempt_count": len(ev["attempts"]),
                "attempts": ev["attempts"],
                "crosses_bin_boundary": crosses_bin,
            })
            if ev["kind"] != "routine":
                continue
            if ev["publish_status"] == "failed":
                b["publish_failed"] += 1
            if not is_eligible:
                continue
            if ev["planned_maintenance"]:
                b["maintenance_excluded"] += 1
                continue
            b["scheduled"] += 1
            if ev["attempted"]:
                b["attempted"] += 1
            if eff_status == "success":
                b["succeeded"] += 1
            elif eff_status == "not_run":
                b["not_run"] += 1
            elif eff_status in ("cpu_protection", "budget_deferred", "paused"):
                b["deferred"] += 1
            elif eff_status in _FINALIZED_EXECUTION_STATUSES:
                b["failed"] += 1

        for b in bins:
            if b["failed"] > 0 or b["publish_failed"] > 0:
                b["state"] = "failed"
            elif b["not_run"] > 0:
                b["state"] = "missed"
            elif b["deferred"] > 0:
                b["state"] = "deferred"
            elif b["succeeded"] > 0:
                b["state"] = "success"
            elif b["maintenance_excluded"] > 0:
                b["state"] = "maintenance"
            elif b["commands"]:
                b["state"] = "pending"
            else:
                b["state"] = "no_record"
        return bins

