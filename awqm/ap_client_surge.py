"""Short-window AP client increase reference from corroborated scheduled counts."""
from math import isfinite
import re
from threading import Lock
from typing import NamedTuple

from .ap_area_loss import prepare_area_loss_frame, safe_ap_loss_name
from .ap_owner_transition import OWNER_FRAME_BUSY, OwnerFrame, _counted_active
from .ap_stability import (
    _CAPACITY, _verified_inventory_membership, comparable_active_scopes, comparable_client_counts,
)
from .aos8 import MAC
from .operator_hourly_rf import kst_day
from .operator_floor_clients import FloorClientHistory, complete_area_counts
from .operator_ap_weekly_stability import APStatusWeek

AP_MODEL = re.compile(r"(?:AP[- ]?)?[0-9]{3,4}[A-Z]?", re.ASCII | re.IGNORECASE)


class SurgeSource(NamedTuple):
    at: int | float
    rows: list | tuple
    diagnostics: dict


def _counted_association(rows, diagnostics):
    if (not isinstance(rows, (list, tuple)) or len(rows) > 50_000
            or not isinstance(diagnostics, dict)
            or diagnostics.get("parser_contract") != "aos8_association_v2"):
        return False
    structure = diagnostics.get("structure")
    stage = structure.get("stage2") if isinstance(structure, dict) else None
    return (
        isinstance(stage, dict) and stage.get("batch_complete") is True
        and all(type(obj.get(key)) is int and obj[key] == expected for obj, key, expected in (
            (diagnostics, "primary_footer_count", 1), (diagnostics, "declared_row_count", len(rows)),
            (stage, "parsed_record_count", len(rows)), (stage, "dropped_row_count", 0),
        ))
    )


def _apply_models(samples, inventory):
    models = {row["mac"]: row["model"] for row in inventory
              if isinstance(row.get("model"), str) and row["model"].strip()}
    return {mac: ((scope, models[mac]), count) for mac, (scope, count) in samples.items() if mac in models}


def current_surge_scopes(inventory, active, owner_host, now):
    """Refresh membership/coverage for withdrawal only, never emit a new measurement."""
    if (not owner_host or not APClientSurgeHistory._valid_stamp(now)
            or not all(isinstance(src, SurgeSource) and APClientSurgeHistory._valid_stamp(src.at)
                       for src in (inventory, active))
            or not 0 <= now - inventory.at <= 660 or not 0 <= now - active.at <= 150
            or _verified_inventory_membership(inventory.rows, inventory.diagnostics) is None
            or not _counted_active(active.rows, active.diagnostics)):
        return None
    return _apply_models(comparable_active_scopes(inventory.rows, active.rows, owner_host), inventory.rows)


def comparable_count_sources(inventory, active, association, owner_host, now):
    """Whether the three counted source frames are eligible for comparison."""
    return not (not owner_host or not APClientSurgeHistory._valid_stamp(now)
            or not all(isinstance(src, SurgeSource) and APClientSurgeHistory._valid_stamp(src.at)
                       and src.at <= now for src in (inventory, active, association))
            or abs(association.at - inventory.at) > 660 or now - inventory.at > 660
            or abs(association.at - active.at) > 150 or now - active.at > 150
            or now - association.at > 150
            or _verified_inventory_membership(inventory.rows, inventory.diagnostics) is None
            or not _counted_active(active.rows, active.diagnostics)
            or not _counted_association(association.rows, association.diagnostics))


def compare_surge_sources(inventory, active, association, owner_host, now, *, resolved=None):
    """Admit only counted, bounded-time sources from a caller-verified owner.

    None denotes an unusable global frame and breaks comparison continuity.
    An empty mapping is a valid frame without comparable per-AP measurements.
    """
    if not comparable_count_sources(inventory, active, association, owner_host, now):
        return None
    # Keep all rows in the duplicate-name/identity validation before filtering models.
    compared = comparable_client_counts(inventory.rows, active.rows, association.rows, owner_host, resolved=resolved)
    return _apply_models(compared, inventory.rows)


class APClientSurgeHistory:
    """Store only bounded evidence under a single, externally verified WLC context."""

    WINDOW_SECONDS = 600
    MIN_INCREASE = 10
    MAX_SAMPLES = 6

    def __init__(self):
        self._lock = Lock()
        self._last = None
        self._samples = {}
        self._references = {}
        self._weekday = {}
        self._weekday_clock = None
        self._floor = FloorClientHistory()
        self._status_week = APStatusWeek()

    @staticmethod
    def _valid_stamp(stamp):
        return (type(stamp) is int and stamp >= 0
                or type(stamp) is float and stamp >= 0 and isfinite(stamp))

    def reset(self):
        with self._lock:
            self._samples.clear()
            self._references.clear()
            self._floor.withdraw()
            self._status_week.withdraw()

    def clear_weekday_clients(self):
        with self._lock:
            self._weekday.clear()
            self._weekday_clock = None

    def clear_status_week(self):
        self._status_week.clear()

    def observe_weekly_status(self, inv, active, owner, now, wall):
        frame = OwnerFrame("weekly-owned",int(inv.at),int(active.at),inv.rows,active.rows,
                           inv.diagnostics,active.diagnostics)
        source = prepare_area_loss_frame(frame,int(now))
        if source is None:
            self._status_week.withdraw()
        elif source is not OWNER_FRAME_BUSY:
            rows,service,stamp = source
            self._status_week.observe(rows,service,owner,stamp,int(wall-(now-inv.at)))

    def clear_floor_clients(self):
        self._floor.clear()

    def floor_clients(self, label, now, *, expected_members=None):
        return self._floor.trend(label, now, expected_members=expected_members)

    def floor_client_week(self, cohorts, now):
        return self._floor.weekly(cohorts, now)

    @classmethod
    def _matches(cls, before, after):
        return after - before >= cls.MIN_INCREASE and after * 2 >= before * 3

    def retain_confirmable(self, scopes, *, inventory=None, owner=None):
        """New Inventory/Active may contradict, but never extend, a sampled event."""
        floors = complete_area_counts(inventory, scopes, owner) if inventory is not None else None
        with self._lock:
            if floors is not None:
                self._floor.retain(floors)
            for mac, (scope, _) in tuple(self._samples.items()):
                row = scopes.get(mac)
                if row is None or row[0] != scope:
                    if row is not None and row[0] != scope:
                        self._weekday.pop(mac,None)
                    self._samples.pop(mac, None)
                    self._references.pop(mac, None)
                    continue
                current = self._references.get(mac)
                if current and not self._matches(current[0], row[1]):
                    self._references.pop(mac, None)

    def record(self, samples, stamp, *, observed_at=None, inventory=None, owner=None):
        """Accept a new unique complete sample; absence breaks that AP's continuity."""
        if not self._valid_stamp(stamp):
            return
        floors = complete_area_counts(inventory, samples, owner) if inventory is not None else None
        with self._lock:
            if self._last is not None and stamp <= self._last:
                return
            old = self._samples
            self._samples = {}
            self._references = {}
            self._last = stamp
            if not isinstance(samples, dict) or len(samples) > _CAPACITY:
                return
            if floors is not None:
                self._floor.record(floors, stamp, observed_at)
            day = self._weekday_day(stamp,observed_at)
            for mac, sample in samples.items():
                if (not isinstance(mac, str) or mac != mac.lower() or not MAC.fullmatch(mac)
                        or not isinstance(sample, tuple) or len(sample) != 2):
                    continue
                scope, count = sample
                if not scope or type(count) is not int or not 0 <= count <= 50_000:
                    continue
                prior = old.get(mac)
                history = tuple((at, before) for at, before in prior[1]
                                if stamp - at <= self.WINDOW_SECONDS) if prior and prior[0] == scope else ()
                if history:
                    # Compare the lowest count, breaking ties in favor of the
                    # most recent source observation (the smaller evidence span).
                    at, before = min(history, key=lambda s: (s[1], -s[0]))
                    if self._matches(before, count):
                        self._references[mac] = (before, count, at, stamp)
                self._samples[mac] = (scope, (*history, (stamp, count))[-self.MAX_SAMPLES:])
                if day is not None:
                    saved = self._weekday.get(mac)
                    if saved is None or saved[0]!=scope:
                        if saved is None and len(self._weekday)>=_CAPACITY:
                            continue
                        saved = self._weekday[mac] = (scope,{})
                    total = saved[1].setdefault(day,[0,0,0])
                    total[0] += count
                    total[1] += 1
                    total[2] = max(total[2],count)

    def _weekday_day(self, stamp, observed_at):
        if type(observed_at) is not int or not 86400*8 < observed_at < 253402268400:
            return None
        day = kst_day(observed_at)
        if self._weekday_clock:
            last_stamp,last_wall = self._weekday_clock
            if observed_at<last_wall or abs((stamp-last_stamp)-(observed_at-last_wall))>5:
                self._weekday.clear()
            elif day!=kst_day(last_wall):
                for mac,(_,totals) in tuple(self._weekday.items()):
                    for old in [d for d in totals if d<day-7*86400]:
                        del totals[old]
                    if not totals:
                        self._weekday.pop(mac,None)
        self._weekday_clock = stamp,observed_at
        return day

    def weekday_clients(self, mac, now):
        if type(now) is not int or not 86400*8 < now < 253402268400:
            return None
        with self._lock:
            clock,current,saved = self._weekday_clock,self._samples.get(mac),self._weekday.get(mac)
            if (not clock or clock[0]!=self._last or not 0<=now-clock[1]<=self.WINDOW_SECONDS
                    or not current or not saved or saved[0]!=current[0]):
                return None
            totals = {day:tuple(row) for day,row in saved[1].items()}
        today = kst_day(now)
        result = [None]*7
        for day in range(today-7*86400,today,86400):
            weekday = ((day+32400)//86400+3)%7
            total,samples,_ = totals.get(day,(0,0,0))
            result[weekday] = {"weekday":weekday,"samples":samples,
                               "average":round(total/samples,1) if samples else None}
        return {"tz":"KST","basis":"same_owner_completed_days","start":today-7*86400,"end":today,"days":result}

    def _daily_client_evidence(self, mac, name, start, end):
        current,saved = self._samples.get(mac), self._weekday.get(mac)
        if (not current or not saved or current[0]!=saved[0] or not safe_ap_loss_name(name)):
            return None
        scope = saved[0]
        if not isinstance(scope,tuple) or len(scope)!=2 or not isinstance(scope[0],tuple) or not scope[0]:
            return None
        ap,model = scope
        if ap[0]!=name or not isinstance(model,str) or not AP_MODEL.fullmatch(model.strip()):
            return None
        normalized = model.strip().upper().removeprefix("AP").lstrip("- ")
        if normalized=="505":
            return None
        return normalized,{day:stats[2] for day,stats in saved[1].items() if start<=day<end}

    def weekly_stability_sources(self, allowed, now):
        """Private same-owner snapshots, never serialized without projection."""
        if type(now) is not int or not 86400*8<now<253402268400 or len(allowed)>_CAPACITY:
            return {}
        end=kst_day(now)
        with self._lock:
            clock=self._weekday_clock
            if not clock or clock[0]!=self._last or not 0<=now-clock[1]<=self.WINDOW_SECONDS:
                return {}
            statuses=self._status_week.snapshot(allowed,now)
            result={}
            for mac,status in statuses.items():
                admitted=self._daily_client_evidence(mac,allowed[mac],end-7*86400,end)
                if admitted:
                    result[mac]=(status,admitted[1])
            return result

    def capacity_candidates(self, allowed, now, threshold):
        """Rank repeated AP-total peaks; thresholds do not rate hardware capacity."""
        if (type(now) is not int or not 86400*8 < now < 253402268400
                or type(threshold) is not int or not 1<=threshold<=1000 or len(allowed)>_CAPACITY):
            return None
        today = kst_day(now)
        start = today-7*86400
        rows, covered = [], 0
        with self._lock:
            clock = self._weekday_clock
            if not clock or not self._samples or clock[0]!=self._last or not 0<=now-clock[1]<=self.WINDOW_SECONDS:
                return None
            for mac,name in allowed.items():
                admitted = self._daily_client_evidence(mac,name,start,today)
                if admitted is None:
                    continue
                normalized,peaks = admitted
                days = peaks.values()
                if len(days)<3:
                    continue
                covered += 1
                high = sum(value>=threshold for value in days)
                if high>=2:
                    rows.append({"name":name,"model":"AP-"+normalized,"measured_days":len(days),
                                 "high_days":high,"peak":max(days)})
        rows.sort(key=lambda r:(-r["high_days"],-r["peak"],r["name"].casefold(),r["name"]))
        return {"tz":"KST","basis":"runtime_ap_total_peak","start":start,"end":today,
                "threshold":threshold,"covered":covered,"considered":len(allowed),
                "candidate_count":len(rows),"rows":rows[:20]}

    def alert(self, mac, now):
        if not self._valid_stamp(now):
            return None
        with self._lock:
            if self._last is None or not 0 <= now - self._last <= self.WINDOW_SECONDS:
                return None
            return self._references.get(mac)
