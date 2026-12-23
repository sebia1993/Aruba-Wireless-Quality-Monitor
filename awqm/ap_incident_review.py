"""Shared read-only incident review evidence; no device commands or state writes."""
from .radio_attention import evaluate_radio_observation_attention


class RadioReviewFrames:
    """Two committed frames per authorized controller, never advance on a UI read.

    The publisher supplies prior_at only for its already verified contiguous
    worker/generation/commit sequence. Radio identity includes physical AP,
    channel, band and epoch. Values are kept so the active policy (not the
    default threshold or a previously cached verdict) determines both samples.
    """

    def __init__(self):
        self._frames = {}

    def retain(self, slots):
        for slot in self._frames.keys() - set(slots):
            del self._frames[slot]

    def advance(self, slot, at, rows, prior_at):
        if len(rows) > 20000:
            self._frames.pop(slot, None)
            return
        if slot not in self._frames and len(self._frames) >= 64:
            return
        last, current, prior = self._frames.get(slot, (None, {}, {}))
        if last is not None and at <= last:
            return
        prior = current if last is not None and last == prior_at else {}
        current = {token: (ident, {field: values.get(field) for field in
                    ("observed_at", "utilization", "interference", "noise")})
                   for token, (ident, values) in rows.items()
                   if values.get("observed_at") == at}
        self._frames[slot] = (at, current, prior)

    def reasons(self, slot, token, identity, row, *, policy, prior_allowed=lambda at: True):
        at = row.get("observed_at")
        stamp, current, prior = self._frames.get(slot, (None, {}, {}))
        if (policy is None or stamp is None or at != stamp or token not in current
                or current[token][0] != identity):
            return []
        latest = current[token][1]
        # A late projection must not borrow the previous frame of another
        # receipt, even if it used a coincidentally identical display label.
        if any(row.get(k) != v for k, v in latest.items()):
            return []
        previous = prior.get(token)
        prior_values = previous[1] if previous and previous[0] == identity else None
        if (prior_values and (not prior_allowed(prior_values["observed_at"]) or
                policy.updated_at is not None and prior_values["observed_at"] < policy.updated_at)):
            prior_values = None
        return radio_reasons(latest, policy=policy, prior=prior_values)

    def current_reasons(self, slot, token, physical, row, *, policy, prior_allowed=lambda at: True):
        """Read only the current exact Radio/owner binding."""
        _, current, _ = self._frames.get(slot, (None, {}, {}))
        item = current.get(token)
        if item and item[0][:3] == (physical, row.get("band"), row.get("channel")):
            return self.reasons(slot, token, item[0], row, policy=policy, prior_allowed=prior_allowed)
        # A single current valid danger remains a reference candidate.
        return [r for r in radio_reasons(row, policy=policy) if r["kind"] == "rf_danger"]



def radio_reasons(row, *, policy, prior=None):
    """Current danger is sufficient; watch needs the same valid metric twice."""
    if policy is None:
        return []
    now = evaluate_radio_observation_attention(row, eligible=True, policy=policy)
    at = row["observed_at"]
    old = (evaluate_radio_observation_attention(prior, eligible=True, policy=policy)
           if prior and prior.get("observed_at") is not None and prior["observed_at"] < at else {})
    older = {(t["metric"], t["level"]) for t in old.get("triggers", ())}
    result = []
    for trigger in now["triggers"]:
        metric, level = trigger["metric"], trigger["level"]
        repeated = (metric, level) in older
        if level == "watch" and not repeated:
            continue
        first = prior["observed_at"] if repeated else at
        result.append({"kind": "rf_" + level, "metric": metric,
                       "value": row[metric], "first_at": first, "last_at": at,
                       "observed_seconds": at-first})
    return result


WORKFLOW_STAGES = frozenset(("action_needed", "working", "recovery_pending", "held", "closed"))


def case_workflow(row):
    """Separate actual work, recovery and assignment from incident observation.

    A queue or assignment is not evidence that work began. Unknown/unsupported
    assignee metadata is distinct from a verified empty assignment field.
    """
    action = row.get("action")
    closed = row.get("ended") is not None
    assignee = ("assigned" if row.get("assignee") else
                "unassigned" if row.get("assignee_known") else "unconfirmed")
    if closed:
        stage = "closed"
        # Only an explicitly outstanding task is a definite follow-up.
        follow_up = (row.get("source") == "availability" and
                     action in ("ack", "working", "pending", "open"))
        next_action = "review_follow_up" if follow_up else "review_history"
    else:
        follow_up = False
        if row.get("observed_recovery") is not None and not row.get("service_recovery"):
            stage, next_action = "recovery_pending", "verify_recovery"
        elif action in ("exception", "hold", "held", "snoozed") or row.get("state") in ("HELD","EXCEPTION"):
            stage, next_action = "held", "review_exception"
        elif row.get("actual_work") or (row.get("source") == "availability" and action == "working"):
            stage, next_action = "working", "review_work"
        else:
            stage = "action_needed"
            next_action = ("assign" if assignee == "unassigned" else
                           "verify_impact" if row.get("reported") or row.get("kind") == "hang" else
                           "review_connection" if row.get("kind") == "availability" else
                           "review_rf" if row.get("kind") == "rf" else "review_evidence")
    return {"stage": stage, "assignee_state": assignee, "follow_up": follow_up,
            "next_action": next_action}


def case_priority(row):
    """Confirmed impact before any suspected observation; order is stable."""
    workflow = case_workflow(row)
    if row.get("impact"):
        rank = 0
    elif workflow["stage"] == "recovery_pending":
        rank = 6
    elif row.get("reason") == "STATE_DOWN":
        rank = 1
    elif row.get("kind") == "hang" and row.get("suspected"):
        rank = 2
    elif row.get("kind") == "availability":
        rank = 3
    elif row.get("kind") == "rf":
        rank = 4
    else:
        rank = 5
    # Notes and live redraws do not reshuffle incident priority.
    started = row.get("started")
    return (rank, started if type(started) is int else 2**62,
            str(row.get("source") or ""), str(row.get("id") or ""),
            str(row.get("controller") or ""))
