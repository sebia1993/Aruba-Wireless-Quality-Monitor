"""Process-local exact peaks from existing deduplicated association cohorts."""
from threading import RLock

from .client_count_aggregation import evaluate_client_count_view
from .operator_hourly_rf import kst_business_hour, kst_day

_MIN_SCOPE = 1
_MAX_SCOPE = 64
_MAX_SKEW_SECONDS = 45
_FOCUS_BUCKET_SECONDS = 300
_FOCUS_RADIUS_SECONDS = 1800
_REFERENCE_DAYS = 30


def _scope(slots):
    slots = tuple(slots)
    if (not _MIN_SCOPE <= len(slots) <= _MAX_SCOPE
            or not all(isinstance(slot, str) and 0 < len(slot) <= 64 for slot in slots)
            or len(set(slots)) != len(slots)):
        return ()
    return tuple(sorted(slots))


def _count(value):
    return type(value) is int and 0 <= value <= 2**53 - 1


class OperatorDailyClients:
    """Bounded exact full-scope and per-controller hourly maxima; never sum peers."""

    def __init__(self):
        self._lock = RLock()
        self._day = self._clock = None
        self._roster = ()
        self._peaks = {}
        self._samples = {}
        self._daily = {}

    def reset(self):
        with self._lock:
            self._day = self._clock = None
            self._roster = ()
            self._peaks.clear()
            self._samples.clear()
            self._daily.clear()

    def ingest(self, now, roster, state, meta, *, pending_writes=False):
        roster = _scope(roster)
        day = kst_day(now)
        with self._lock:
            reset = roster != self._roster or (self._clock is not None and now < self._clock)
            if reset:
                self._daily.clear()
            if self._day != day or reset:
                self._peaks.clear()
                self._samples.clear()
                for old in [d for d in self._daily if d<day-_REFERENCE_DAYS*86400]:
                    del self._daily[old]
            self._day, self._roster, self._clock = day, roster, now
            if (not roster or not isinstance(state, dict) or meta.get("available") is not True or meta.get("paused")
                    or meta.get("storage_error") or pending_writes):
                return
            records = state.get("controllers")
            if not isinstance(records, dict) or _scope(records) != roster or state.get("expected_controllers") != len(roster):
                return
            admitted = evaluate_client_count_view(state, meta, now)
            eligible = {}
            for row in admitted["controllers"]:
                slot = row["controller"]
                entry = records[slot]
                source = entry.get("snapshot") or {}
                generation = source.get("generation")
                at, count = row["last_success_at"], entry.get("active_clients")
                if (row["fresh"] and type(generation) is int and generation > 0
                        and source.get("last_success_generation") == generation
                        and type(at) is int and day <= at <= now and _count(count)):
                    eligible[slot] = at
                    self._record((slot,), count, at, at)

            cohort = state.get("cohort_controllers")
            if (admitted["mode"] != "full" or not isinstance(cohort, (list, tuple)) or _scope(cohort) != roster
                    or len(eligible) != len(roster)):
                return
            count, at, newest = (state.get(k) for k in (
                "cohort_active_clients", "cohort_observed_at", "cohort_newest_observed_at",
            ))
            if (not _count(count) or type(at) is not int or type(newest) is not int
                    or at != min(eligible.values()) or newest != max(eligible.values())
                    or not 0 <= newest-at <= _MAX_SKEW_SECONDS or (at-day)//3600 != (newest-day)//3600):
                return
            self._record(roster, count, at, newest)

    def _record(self, scope, count, at, newest):
        key = (scope, (at-self._day)//3600)
        sample = (count, -at, -newest)
        bucket = (at-self._day)//_FOCUS_BUCKET_SECONDS
        samples = self._samples.setdefault(scope, {})
        if samples.get(bucket, (-1, 0, 0)) < sample:
            samples[bucket] = sample
        if self._peaks.get(key, (-1, 0, 0)) < sample:
            self._peaks[key] = sample
        daily = self._daily.setdefault(self._day,{})
        flags=(False,True) if kst_business_hour(self._day,key[1]) else (False,)
        for business in flags:
            marker=(scope,business)
            if daily.get(marker,(-1,0,0))<sample:
                daily[marker]=sample

    def read(self, now, controllers, *, business_hours=False):
        scope = _scope(controllers)
        with self._lock:
            if (not scope or self._clock is None or now < self._clock or kst_day(now) != self._day
                    or (scope != self._roster and (len(scope) != 1 or scope[0] not in self._roster))):
                return None
            result = max((self._peaks.get((scope, hour), (-1, 0, 0)) for hour in range(24)
                          if not business_hours or kst_business_hour(self._day, hour)), default=(-1, 0, 0))
        count, at, newest = result
        if count < 0:
            return None
        return {"clients": count, "at": -at, "newest_at": -newest, "controllers": len(scope)}

    def compare_window(self, now, controllers, *, business_hours=False):
        """Compare today with prior 30 completed KST days, with explicit coverage."""
        scope=_scope(controllers)
        end=kst_day(now)
        start=end-_REFERENCE_DAYS*86400
        with self._lock:
            if (not scope or self._clock is None or now<self._clock
                    or (scope!=self._roster and (len(scope)!=1 or scope[0] not in self._roster))):
                return None
            eligible=tuple(day for day in range(start,end,86400)
                           if not business_hours or kst_business_hour(day,9))
            measured=[self._daily.get(day,{}).get((scope,business_hours)) for day in eligible]
            measured=[sample for sample in measured if sample is not None]
            today=self.read(now,scope,business_hours=business_hours)
        prior=max(measured,default=None)
        reference=None if prior is None else {"clients":prior[0],"at":-prior[1],"newest_at":-prior[2],
                                             "controllers":len(scope)}
        return {"start":start,"end":end,"basis":"same_scope_runtime","business_hours":business_hours,
                "eligible_days":len(eligible),"observed_days":len(measured),"controllers":len(scope),
                "today":today,"reference":reference,
                "delta":today["clients"]-reference["clients"] if today is not None and reference is not None else None}

    def focus(self, now, controllers, at, *, business_hours=False):
        """An exact past peak and observed 5-minute maxima, no gap filling."""
        scope = _scope(controllers)
        with self._lock:
            peak = self.read(now, scope, business_hours=business_hours)
            if peak is None or peak["at"] != at:
                return None
            start, end = at-_FOCUS_RADIUS_SECONDS, at+_FOCUS_RADIUS_SECONDS
            first = max(0, (start-self._day)//_FOCUS_BUCKET_SECONDS)
            last = min(86400//_FOCUS_BUCKET_SECONDS-1, (end-1-self._day)//_FOCUS_BUCKET_SECONDS)
            samples = self._samples.get(scope, {})
            points = []
            for bucket in range(first, last+1):
                sample = samples.get(bucket)
                if sample is None:
                    continue
                count, stamp, _ = sample
                stamp = -stamp
                if start <= stamp < end and (not business_hours or
                        kst_business_hour(self._day, (stamp-self._day)//3600)):
                    points.append({"at":stamp, "clients":count})
            return {"start":start, "end":end, "at":at, "controllers":len(scope),
                    "bucket_seconds":_FOCUS_BUCKET_SECONDS, "points":points}
