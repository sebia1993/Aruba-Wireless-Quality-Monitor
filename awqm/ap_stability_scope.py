"""Owner and observation-time checks for projections of committed AP records."""

from .ap_stability_metrics import DAY, classify, rollup
from .observation_scope import in_window


def incident_owner(tx, case):
    """Older incident headers predate controller storage. Only the opening event is proof."""
    if case.get("controller"):
        return case["controller"]
    opened = case.get("started_at")
    if opened is None or not case.get("uid") or not case.get("incident"):
        return None
    owners = {
        event.get("controller")
        for event in tx.rows("events", uid=case["uid"], incident=case["incident"],
                             since=opened, until=opened)
        if event["kind"] in ("OPENED", "RECURRENCE")
    }
    return owners.pop() if len(owners) == 1 else None


class LedgerScope:
    """One read transaction. No ownership inference from AP name, UID or latest owner alone."""

    def __init__(self, tx, now, slots=None, windows=None):
        self.tx = tx
        self.now = now
        self.slots = slots
        self.windows = windows
        self._cases = {}
        self._groups = {}

    def allows(self, owner, at):
        return (bool(owner) and (self.slots is None or owner in self.slots)
                and at <= self.now and in_window(self.windows, owner, at))

    def _case(self, uid, key, owner):
        if key not in self._cases:
            self._cases[key] = self.tx.get("incidents", key, {})
        case = self._cases[key]
        return (case.get("uid") == uid and incident_owner(self.tx, case) == owner
                and self.allows(owner, case.get("started_at", case["at"])))

    def task_matches(self, task, row):
        owner = row.get("controller")
        uid = row["uid"]
        if (task.get("uid") != uid or task.get("controller", owner) != owner
                or not self.allows(owner, task["at"])
                or (task.get("closed_at") or 0) > self.now):
            return False
        # An open review can be linked to several incidents. Mixed or
        # missing ownership cannot establish whose notes/assignment these are.
        linked = set(task.get("linked", ()))
        if task.get("incident"):
            linked.add(task["incident"])
        if linked:
            return all(self._case(uid, key, owner) for key in linked)
        return bool(task.get("controller"))

    def inspection(self, row, group=None):
        if not row.get("inspection"):
            return {}
        task = self.tx.get("inspections", row["inspection"], {})
        if (group and task.get("uid") == group["key"] == task.get("incident")
                and group.get("inspection") == row["inspection"]
                and self.allows(row["controller"], task["at"])):
            return task
        return task if self.task_matches(task, row) else {}

    def _group(self, key):
        group = self.tx.get("incidents", key, {})
        sources = group.get("sources", {})
        if not sources or set(group.get("members", ())) != set(sources):
            return {}
        # A shared verdict/inspection describes the whole parent. Showing a
        # partial member set would still expose causes from excluded members.
        for uid, source in sources.items():
            mark = self.tx.get("watermarks", uid, {})
            owner = mark.get("controller")
            if (not self.allows(owner, group["at"]) or mark["at"] > self.now
                    or not self._case(uid, source.get("incident"), owner)):
                return {}
        return group

    def _owner_metrics(self, row):
        """Keep the durable AP-wide detector untouched; re-count scoped events on a move."""
        at, uid = row["at"], row["uid"]
        owner = row["controller"]
        if self.windows is not None and not self.allows(owner, at):
            return dict(row, metrics={}, risk="미확인", severity="normal", risk_reasons=[],
                        rapid=False, repeat=False, mandatory=False, recurrence=False, watching=False,
                        first_down=None, last_down=None, first_up=None, recovered_at=None,
                        continuous_since=None, started_at=None, last_valid=None)
        first = max((lo for slot, lo, hi in self.windows or () if slot == owner and lo <= at < hi),
                    default=0)
        if "owner_since" in row:
            first = max(row["owner_since"], first)
        else:
            moves = self.tx.rows("events", uid=uid, until=at, reverse=True, limit=1,
                                 controller=owner, kind="OWNER_MOVED")
            if moves:
                first = max(first, moves[0]["at"])
        if not first or first <= (row.get("started_at") or 0):
            return row
        row = dict(row, started_at=first)
        for field in ("first_down", "last_down", "first_up", "last_valid", "continuous_since"):
            if row.get(field) is not None and row[field] < first:
                row[field] = None
        if row["state"] == "DOWN" and not row.get("first_down"):
            row["first_down"] = first
            duration = at - first
            row["severity"] = ("stale" if duration >= 7 * DAY else "urgent" if duration >= 900
                               else "warning" if duration >= 300 else "watch")
        if row["state"] == "DOWN" and not row.get("last_down"):
            row["last_down"] = at
        # A transition or span starting before the handover is not a full
        # cycle observed by the destination controller.
        entries = self.tx.rows("events", uid=uid, controller=row["controller"],
                               since=max(first, at - 30 * DAY + 1), until=at,
                               accept=lambda e: self.direct(e)
                               and (e.get("previous_at") or first) >= first
                               and (e.get("start") or first) >= first)
        rollup(self.tx, row, changed=True, entries=entries)
        row.setdefault("recurrence", False)
        classify(row, correction=True)
        return row

    def current(self, row):
        key = row.get("common") or row.get("common_candidate")
        if key and key not in self._groups:
            self._groups[key] = self._group(key)
        group = self._groups.get(key, {})
        if group and group["sources"].get(row["uid"], {}).get("incident") != row.get("incident"):
            group = {}
        if key and not group:
            row = dict(row, common="", common_candidate="")
            if row.get("exclusion") == "COMMON_INFRA_OUTAGE":
                row["exclusion"] = ""
        if row.get("incident") and not self._case(row["uid"], row["incident"], row.get("controller")):
            row = dict(row, incident="", kind="", recurrence=False, recovered_at=None,
                       additional_evidence=False)
        row = self._owner_metrics(row)
        return row, self.inspection(row, group), group

    def direct(self, item):
        return (self.allows(item.get("controller"), item["at"])
                and all((item.get(field) or 0) <= self.now
                        for field in ("started_at", "attempted_at", "ended_at")))

    def repeat_history(self, row):
        """Read a bounded, exact-owner 24h view of observed Down episodes.

        Use the existing detector's segments and corrections, not transitions
        inferred from missing rows. Preserve risk classification separately.
        """
        since = self.now - DAY + 1
        limit = 512
        owner = row["controller"]

        def accepts(start, end):
            return (type(start) is int and type(end) is int
                    and (row.get("owner_since") or 0) <= start <= end <= row["at"] <= self.now
                    and self.allows(owner, start) and self.allows(owner, end)
                    and (self.windows is None or any(
                        slot == owner and low <= start <= end < high
                        for slot, low, high in self.windows)))

        # Separate indexed, bounded streams; unrelated LEVEL and GAP records
        # cannot crowd out a start. Require an explicit same-owner/scope record.
        def fetch(kind):
            return self.tx.rows("events", uid=row["uid"], controller=owner,
                                scope=row["scope"], since=since,
                                until=self.now if kind == "CORRECTION" else row["at"],
                                kind=kind, limit=limit+1, reverse=True)

        starts, ends, changes = (fetch(k) for k in ("STATE_DOWN", "RANGE_END", "CORRECTION"))
        partial = any(len(records) > limit for records in (starts, ends, changes))
        corrected = {e.get("target") for e in changes if self.allows(owner, e["at"])}
        earliest_correction = changes[-1]["at"] if len(changes) > limit else since
        observed = {}
        for e in ends:
            a, b = e.get("start"), e.get("end")
            if (e.get("segment") and accepts(a, b) and b <= e["at"]
                    and self.allows(owner, e["at"])):
                observed.setdefault(e["segment"], []).append((a, b))
        if row["state"] == "DOWN" and accepts(row.get("first_down"), row.get("last_down")):
            observed.setdefault(row.get("segment"), []).append((row["first_down"], row["last_down"]))

        segments, seen = [], set()
        for e in reversed(starts[:limit]):
            segment, onset = e.get("segment"), e["at"]
            if (not segment or segment in seen or segment in corrected or e.get("exclusion")
                    or type(e.get("weight")) is not int or e["weight"] != 1
                    or onset < earliest_correction or not accepts(e.get("previous_at"), onset)):
                continue
            seen.add(segment)
            bounds = {b for a, b in observed.get(segment, ()) if a == onset}
            through = bounds.pop() if len(bounds) == 1 else None
            segments.append({"from": onset, "through": through,
                             "seconds": None if through is None else through - onset})
        times = [s["from"] for s in segments]
        return {"valid_down_starts": len(times),
                "observed_seconds": sum(s["seconds"] or 0 for s in segments),
                "intervals_seconds": [b - a for a, b in zip(times, times[1:])],
                "segments": segments, "partial": partial}

    def recent(self, table, row, since, limit):
        uid, owner = row["uid"], row["controller"]

        def accepted(item):
            if not self.allows(owner, item["at"]) or item.get("controller", owner) != owner:
                return False
            if table == "events":
                for field in ("previous_at", "start", "first_down", "last_down", "first_up"):
                    stamp = item.get(field)
                    if stamp is not None and (not self.allows(owner, stamp)
                            or stamp < (row.get("started_at") or 0) <= item["at"]):
                        return False
            if table == "inspections":
                return self.task_matches(item, row)
            if table == "evidence" and item.get("job"):
                job = self.tx.get("jobs", item["job"], {})
                return (job.get("uid") == uid and job.get("controller") == owner
                        and job.get("incident") == item.get("incident") and self.direct(job))
            if item.get("controller"):
                return self.direct(item)
            return bool(item.get("incident") and self._case(uid, item["incident"], owner))

        return self.tx.rows(table, uid=uid, since=since, until=self.now, limit=limit,
                            controller=owner, include_unowned=table != "jobs",
                            reverse=True, accept=accepted)
