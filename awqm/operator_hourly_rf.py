"""Bounded same-process KST summaries of actually committed physical RF observations.

This is not the formal incident ledger, a long-term store, or a proof of coverage.
"""
from threading import RLock

from .model import number
from .radio_attention import REFERENCE_THRESHOLDS


def kst_day(seconds):
    return (seconds + 32400) // 86400 * 86400 - 32400


def _level(row):
    levels = []
    for key, bounds in (("utilization", (0, 100)), ("interference", (0, 100)), ("noise", (-130, 0))):
        value = number(row.get(key), *bounds)
        if value is None:
            return None
        level = 0
        for severity, which in ((2, "danger"), (1, "watch")):
            limit = REFERENCE_THRESHOLDS[key][which]
            exceeds = value > limit if key == "noise" else value >= limit
            if exceeds:
                level = severity
                break
        levels.append(level)
    return max(levels)


class OperatorHourlyRF:
    def __init__(self, hour_limit=20000):
        self._lock = RLock()
        self._day = self._clock = None
        self._hours = {}
        self._capacity = hour_limit

    def _roll(self, now):
        today = kst_day(now)
        if today != self._day or (self._clock is not None and now < self._clock):
            self._day, self._hours = today, {}
        self._clock = now
        return today

    def ingest(self, now, observations):
        with self._lock:
            today = self._roll(now)
            for token, row in observations:
                at = row.get("observed_at", now)
                if type(at) is not int or not today <= at <= now:
                    continue
                band = row.get("band")
                if band not in ("2.4GHz", "5GHz", "6GHz"):
                    continue
                level = _level(row)
                if level is None:
                    continue
                slot = row["controller"]
                hour = (at - today) // 3600
                bucket = self._hours.setdefault(hour, {})
                if bucket is None:
                    continue
                key = (slot, band, token)
                record = (level, at, row["ap_name"], slot, band)
                previous = bucket.get(key)
                if previous is not None:
                    if previous[:2] <= record[:2]:
                        bucket[key] = record
                elif len(bucket) < self._capacity:
                    bucket[key] = record
                else:
                    # Once incomplete, withhold this hour rather than turn a
                    # partial result into a normal-looking all-scope number.
                    self._hours[hour] = None

    def read(self, now, *, controllers, band="", excluded=(), start=None, page=1, size=50):
        with self._lock:
            today = kst_day(now)
            current = (now - today) // 3600
            if start is not None and (type(start) is not int or not today <= start <= now
                                      or (start-today) % 3600):
                raise ValueError("invalid current-day KST hour")
            if type(page) is not int or not 1 <= page <= 10000 or type(size) is not int or not 1 <= size <= 100:
                raise ValueError("invalid hourly RF paging")
            indexes = range(24) if start is None else [(start-today) // 3600]
            snapshots = []
            for hour in indexes:
                bucket = self._hours.get(hour, {}) if today == self._day else {}
                snapshots.append((hour, None if bucket is None else tuple(bucket.items())))
        summaries = []
        for hour, bucket in snapshots:
            measured = {}
            for (slot, candidate_band, token), value in bucket or ():
                if (slot not in controllers or (band and candidate_band != band)
                        or token in excluded or value[1] > now):
                    continue
                prior = measured.get(token)
                if prior is None or prior < value:
                    measured[token] = value
            counts = {"danger": sum(r[0] == 2 for r in measured.values()),
                      "watch": sum(r[0] == 1 for r in measured.values()), "measured": len(measured)}
            state = ("future" if hour > current else "capacity" if bucket is None else
                     "observed" if measured else "unknown")
            if state != "observed":
                counts = {name: None for name in counts}
            summary = {"start": today + hour*3600, "hour": hour, "state": state, **counts}
            if start is None:
                summaries.append(summary)
                continue
            ranked = sorted((r for r in measured.values() if r[0] > 0),
                            key=lambda r: (-r[0], -r[1], r[2].casefold(), r[3], r[4]))
            offset = (page-1)*size
            return {**summary, "end": start+3600, "page": page, "size": size, "total": len(ranked),
                    "rows": [{"level": "danger" if level == 2 else "watch", "at": at,
                              "ap_name": name, "controller": slot, "band": radio_band}
                             for level, at, name, slot, radio_band in ranked[offset:offset+size]]}
        return {"day_start": today, "hours": summaries, "basis": "current_process_committed_observations"}
