"""Read-only presentation of command evidence. Never changes the poll schedule."""
from dataclasses import dataclass
from math import isfinite

# Explicit snapshots only. In particular, do not copy diagnostics, capture grants,
# operator identities or other payloads into Service or tray status.
TIMING_FIELDS = ("scheduled_at", "period_seconds", "attempted_in_run", "success_in_run",
                 "clock_regressed", "blocked_by_transport", "omitted_rows")
HOLD = frozenset(("cpu_protection", "budget_deferred", "withheld"))
FAILURE = frozenset(("transport_error", "partial", "parse_error", "permission_denied",
                     "unsupported", "configuration_unavailable", "target_unverified", "timeout", "failed"))


def _number(value):
    return type(value) in (int, float) and isfinite(value) and value >= 0


@dataclass(frozen=True)
class CommandProgress:
    """An internal, immutable receipt for an eligible command in a started round.

    Caller owns verification of the current session and round. Comparing the
    admitted deadline and sampling on the monotonic clock prevents UI reads,
    wall-clock edits, or retransmits from extending the admitted window.
    """
    scheduled_at: float
    started_mono: float
    admit_by_mono: float
    expires_mono: float
    executing: bool

    def display_state(self, scheduled_at, sampled_mono):
        if (not all(_number(x) for x in (scheduled_at, sampled_mono, self.scheduled_at,
                                        self.started_mono, self.admit_by_mono, self.expires_mono))
                or scheduled_at != self.scheduled_at
                or self.started_mono > self.admit_by_mono
                or not self.started_mono <= sampled_mono <= self.expires_mono
                or type(self.executing) is not bool):
            return None
        return "collecting" if self.executing else "waiting_in_round"


def _classify(item, now, *, progress=None, sampled_mono=None):
    raw = item.get("status", "not_run")
    due = item.get("scheduled_at")
    period = item.get("period_seconds")
    attempt = item.get("last_attempt_at")
    success = item.get("last_success_at")
    bad_clock = bool(item.get("clock_regressed") or not _number(now)
                     or any(t is not None and (not _number(t) or int(t) > now) for t in (attempt, success)))
    attempted = item.get("attempted_in_run") is True
    valid = raw == "parsed" and item.get("success_in_run") is True and _number(success)
    late = _number(due) and _number(now) and now > due
    old = (item.get("stale") is True or
           (late and _number(period) and period > 0 and now > due + period))
    if raw == "disabled":
        state = "disabled"
    elif raw in FAILURE:
        state = "failed"
    elif raw in HOLD or item.get("blocked_by_transport"):
        state = "held"
    elif bad_clock:
        state = "clock"
    elif old:
        state = "delayed"
    elif late:
        state = ((progress.display_state(due, sampled_mono) if isinstance(progress, CommandProgress) else None)
                 or "delayed")
    elif valid:
        state = "ok"
    elif not attempted and _number(due):
        state = "scheduled"
    else:
        state = "unknown"
    return {**item, "display_state": state, "stale": bool(old), "clock_unverified": bad_clock}


def policy_display_due(item, previous_poll, policy_due):
    """Only move a valid, unmissed deadline when cadence postpones the poll."""
    due = item.get("scheduled_at")
    # Judge at the original poll, before timer wake-up jitter. A hold, failure
    # or previously overdue assignment must retain its original deadline.
    if _number(due) and _classify(item, previous_poll)["display_state"] in ("ok", "scheduled"):
        return max(due, policy_due)
    return due


def command_summary(sources, now, *, stopped=False, progress=None, sampled_mono=None):
    """Keep wire outcomes intact. Compute the modal and counts at one instant."""
    eligible = progress if progress and not stopped else {}
    items = [_classify(src, now, progress=eligible.get(src.get("command")),
                       sampled_mono=sampled_mono) for src in sources]
    counts = dict.fromkeys(("ok", "scheduled", "unknown", "delayed", "held", "failed",
                            "disabled", "clock", "collecting", "waiting_in_round"), 0)
    for item in items:
        counts[item["display_state"]] += 1
    return items, {**counts, "active": len(items) - counts["disabled"], "stopped": stopped}
