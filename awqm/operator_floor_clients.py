"""Bounded, corroborated same-owner AP client totals by name-derived area."""
from collections import Counter, defaultdict
from hashlib import sha256
import json
from math import isfinite
from threading import Lock

from .operator_ap_areas import AREA_LIMIT, area_prefix
from .service_ap_scope import is_wips_model

_HOUR = 3600
_HOURS = 14 * 24
_FRESH_SECONDS = 600


def _membership_digest(members):
    return sha256("\0".join(sorted(members)).encode("ascii")).hexdigest()


def complete_area_counts(inventory, samples, owner):
    """Use only input already admitted by compare_surge_sources.

    Unknown membership/count is not zero. Do not infer monitor-only mode from
    absence of AP radios: that can also mean the sample was incomplete.
    """
    by_area = defaultdict(list)
    uncertain = set()
    names = Counter(row["name"].casefold() for row in inventory)
    for row in inventory:
        label = area_prefix(row["name"])
        if not label or is_wips_model(row.get("model")):
            continue
        if not row.get("switch_ip"):
            uncertain.add(label)
            continue
        if row["switch_ip"] != owner:
            continue
        sample = samples.get(row["mac"])
        if sample is None or names[row["name"].casefold()] != 1:
            uncertain.add(label)
            continue
        scope, count = sample
        by_area[label].append((row["mac"], scope, count))
    result = {}
    if len(by_area) > AREA_LIMIT:
        return result
    for label in sorted(by_area.keys() - uncertain):
        members = sorted(by_area[label])
        total = sum(count for _, _, count in members)
        if 0 <= total <= 50_000:
            roster = json.dumps([(mac, scope) for mac, scope, _ in members], separators=(",", ":"))
            result[label] = (sha256(roster.encode("utf-8")).hexdigest(), len(members), total,
                             _membership_digest(mac for mac, _, _ in members))
    return result


class FloorClientHistory:
    """One owner's lifetime: latest actual complete observation per KST hour."""

    def __init__(self):
        self._lock = Lock()
        self._clock = None
        self._active = {}
        self._areas = {}

    def withdraw(self):
        with self._lock:
            self._active = {}

    def clear(self):
        with self._lock:
            self._clock = None
            self._active = {}
            self._areas.clear()

    def retain(self, measurements):
        """A newer corroborated roster can invalidate, never add a sample."""
        with self._lock:
            for label in tuple(self._active):
                current = measurements.get(label)
                if current is None or current[0] != self._areas[label][0]:
                    self._active.pop(label, None)
                    self._areas.pop(label, None)

    def record(self, measurements, stamp, observed_at):
        if (type(stamp) not in (int, float) or not 0 <= stamp <= 1e15 or not isfinite(stamp)
                or type(observed_at) is not int or not 86400 * 8 < observed_at < 253402268400):
            return
        hour = observed_at // _HOUR * _HOUR  # KST offset is a whole number of hours.
        with self._lock:
            if self._clock is not None:
                previous, wall = self._clock
                if stamp <= previous:
                    return
                if observed_at < wall or abs((observed_at - wall) - (stamp - previous)) > 5:
                    self._areas.clear()
                elif hour != wall // _HOUR * _HOUR:
                    for label, (_, rows) in tuple(self._areas.items()):
                        for key in [key for key in rows if key < hour - (_HOURS - 1) * _HOUR]:
                            del rows[key]
                        if not rows:
                            del self._areas[label]
            self._clock = stamp, observed_at
            self._active = {}
            if len(measurements) > AREA_LIMIT:
                return
            for label, (roster, size, clients, membership) in measurements.items():
                existing = self._areas.get(label)
                if existing is None or existing[0] != roster:
                    if existing is None and len(self._areas) >= AREA_LIMIT:
                        continue
                    existing = self._areas[label] = (roster, {})
                self._active[label] = (size, membership)
                existing[1][hour] = (observed_at, clients)

    def trend(self, label, now, *, expected_members=None):
        if type(now) is not int:
            return None
        with self._lock:
            if (not self._clock or label not in self._active
                    or not 0 <= now - self._clock[1] <= _FRESH_SECONDS):
                return None
            _, rows = self._areas[label]
            size, membership = self._active[label]
            if expected_members is not None and (
                    len(expected_members) != size or _membership_digest(expected_members) != membership):
                return None
            end = now // _HOUR * _HOUR + _HOUR
            start = end - _HOURS * _HOUR
            points = [{"bucket": bucket, "at": at, "clients": clients}
                      for bucket, (at, clients) in sorted(rows.items()) if start <= bucket < end]
        return {"tz": "KST", "start": start, "end": end, "roster_size": size, "points": points}

    def weekly(self, expected, now):
        """Compare each exact current cohort on the same completed KST hours."""
        if type(now) is not int or not 86400 * 8 < now < 253402268400:
            return None
        day = (now + 32400) // 86400
        week_start = (day-(day+3)%7)*86400-32400
        week = 7*86400
        complete_until = now // _HOUR * _HOUR
        result = {"tz":"KST", "week_start":week_start, "state":"withheld",
                  "completed_hours":(complete_until-week_start)//_HOUR, "matched_hours":0,
                  "area_count":len(expected), "increases":[], "decreases":[], "unchanged":0}
        with self._lock:
            if (not expected or len(expected)>AREA_LIMIT or not self._clock
                    or not 0 <= now-self._clock[1] <= _FRESH_SECONDS):
                return result
            charts = {}
            for label,members in expected.items():
                if label not in self._active:
                    return result
                size,digest = self._active[label]
                if len(members)!=size or _membership_digest(members)!=digest:
                    return result
                charts[label] = self._areas[label][1]
            matched = [hour for hour in range(week_start,complete_until,_HOUR)
                       if all(hour in rows and hour-week in rows for rows in charts.values())]
            result["matched_hours"] = len(matched)
            if len(matched)<3:
                return result | {"state":"insufficient"}
            tallies = [{"label":label, "this_sum":sum(rows[h][1] for h in matched),
                        "prior_sum":sum(rows[h-week][1] for h in matched)} for label,rows in charts.items()]
        delta = lambda row: row["this_sum"]-row["prior_sum"]
        up = sorted((r for r in tallies if delta(r)>0),key=lambda r:(-delta(r),r["label"]))
        down = sorted((r for r in tallies if delta(r)<0),key=lambda r:(delta(r),r["label"]))
        return result | {"state":"observed", "increases":up,"decreases":down,
                         "unchanged":len(tallies)-len(up)-len(down)}
