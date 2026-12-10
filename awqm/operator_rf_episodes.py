"""Local, bounded reference-state transitions; no device or history reads."""
from collections import deque

from .operator_hourly_rf import kst_day


class OperatorRFEpisodes:
    def __init__(self):
        self.frames = {}
        self.counts = {}
        self.events = {}
        self.day = None

    def retain(self, slots):
        self.frames = {key: value for key, value in self.frames.items() if key in slots}
        self.events = {key: value for key, value in self.events.items() if key in slots}

    def advance(self, slot, at, rows, *, continuous):
        if slot not in self.frames and len(self.frames) >= 64:
            return
        prior_at, prior = self.frames.get(slot, (0, {}))
        if at <= prior_at:
            return
        if len(rows) > 20000:
            self.frames.pop(slot, None)
            self.events.pop(slot, None)
            return
        today = kst_day(at)
        if self.day is None or today > self.day:
            self.counts = {}
            self.day = today
        if today != self.day:
            return
        events = {}
        if continuous:
            for ap, (kind, when, label, token, cohort) in self.events.get(slot, {}).items():
                current = rows.get(ap)
                still_valid = (current is not None and current[0] == cohort and current[1] == 0
                               if kind == "returned" else current is None or current[1] is None)
                if still_valid and at-when < 600:
                    events[ap] = (kind, when, label, token, cohort)
            for ap, (cohort, before, label, token) in prior.items():
                current = rows.get(ap)
                if current is None or current[0] != cohort or current[1] is None:
                    if before in (1, 2):
                        events[ap] = ("missing", at, label, token, cohort)
                    continue
                after = current[1]
                if before == 0 and after in (1, 2):
                    key = (slot, ap)
                    if key in self.counts or len(self.counts) < 20000:
                        self.counts[key] = (self.counts.get(key, (0, 0))[0]+1, at)
                elif before in (1, 2) and after == 0:
                    events[ap] = ("returned", at, current[2], current[3], cohort)
        self.events[slot] = events
        self.frames[slot] = (at, rows)

    def read(self, now, slots, excluded):
        result = {"repeat": [], "returned": [], "missing": []}
        today = kst_day(now) == self.day
        if not (today and self.counts) and not any(self.events.get(slot) for slot in slots):
            return result
        occurrences = {}
        for slot in slots:
            for ap in self.frames.get(slot, (0, {}))[1].keys() | self.events.get(slot, {}).keys():
                occurrences[ap] = occurrences.get(ap, 0) + 1
        for slot in slots:
            for ap, (_, _, label, token) in self.frames.get(slot, (0, {}))[1].items():
                count, at = self.counts.get((slot, ap), (0, 0))
                if today and count >= 2 and at <= now and occurrences[ap] == 1 and ap not in excluded:
                    result["repeat"].append({"ap_name": label, "ap_id": token, "at": at, "count": count})
            for ap, (kind, at, label, token, _) in self.events.get(slot, {}).items():
                if ap not in excluded and occurrences[ap] == 1 and 0 <= now-at < 600:
                    result[kind].append({"ap_name": label, "ap_id": token, "at": at})
        for items in result.values():
            items.sort(key=lambda r: (-r.get("count", 0), -r["at"], r["ap_name"].casefold(), r["ap_id"]))
            del items[5:]
        return result


class OperatorRFContinuity:
    """Same-process, consecutive complete measured frames; never a service SLA."""

    def __init__(self):
        self._slots = {}

    def retain(self, slots):
        for slot in self._slots.keys() - set(slots):
            del self._slots[slot]

    def advance(self, slot, now, interval, measured, *, continuous, complete):
        old = self._slots.get(slot)
        if not complete or not measured or len(measured) > 20000 or any(
            v[1] not in (0, 1, 2) for v in measured.values()
        ):
            self._slots.pop(slot, None)
            return
        if old and now <= old[1]:
            if now < old[1]:
                self._slots.pop(slot, None)
            return
        if not old and len(self._slots) >= 64:
            return
        same = (continuous and old and old[2] == interval and
                interval / 2 <= now - old[1] <= interval * 1.5 and
                measured.keys() == old[3].keys() and
                all(item[0] == old[3][ap][0] for ap, item in measured.items()))
        start, recoveries = (old[0], old[4]) if same else (now, deque())
        if same:
            recovered = sum(old[3][ap][1] > 0 and item[1] == 0 for ap, item in measured.items())
            if recovered:
                recoveries.append((now, recovered))
        while recoveries and recoveries[0][0] <= now - 3600:
            recoveries.popleft()
        self._slots[slot] = (start, now, interval, measured, recoveries,
                             all(item[1] == 0 for item in measured.values()))

    def read(self, now, slots):
        if not slots:
            return None
        verified, recovered = [], 0
        for slot in set(slots):
            state = self._slots.get(slot)
            if state is None:
                return None
            start, at, interval, _, recoveries, clear = state
            if not clear or at - start < 3600 or not 0 <= now - at <= min(180, interval + 30):
                return None
            verified.append(at)
            recovered += sum(count for when, count in recoveries if now-3600 < when <= now)
        # Use the oldest latest sample: that is the check all WLCs have passed.
        return {"verified_at":min(verified), "recoveries":recovered}
