"""Bounded sample-based KST AP stability, not a continuous SLA or incident ledger."""
from collections import Counter
from threading import Lock

from .aos8 import MAC
from .model import number
from .operator_hourly_rf import kst_day
from .radio_attention import UTILIZATION_DANGER

_DAY = 86400
_DAYS = 7
AP_STABILITY_AP_LIMIT = 4096
_STATUS_GAP = 660
_RF_FRESH = 150
_CROWD = 60
_MIN_DAYS = 3


class APStatusWeek:
    """Complete corroborated Inventory/Active samples, under one current owner."""

    def __init__(self):
        self._lock = Lock()
        self._previous = {}
        self._days = {}
        self._clock = None

    def withdraw(self):
        with self._lock:
            self._previous.clear()

    def clear(self):
        with self._lock:
            self._clock = None
            self._previous.clear()
            self._days.clear()

    def observe(self, rows, service, owner, stamp, wall):
        """Only an explicit Down after same-identity service evidence is Down."""
        from .ap_area_loss import safe_ap_loss_name
        from .ap_stability import _DOWN, _UP

        if (not owner or type(stamp) is not int or stamp<0 or type(wall) is not int
                or not 8*_DAY < wall < 253402268400 or len(rows)>AP_STABILITY_AP_LIMIT):
            return
        day = kst_day(wall)
        names = Counter(row["name"].casefold() for row in rows if isinstance(row.get("name"),str))
        with self._lock:
            previous = self._previous
            if self._clock:
                old_stamp,old_wall,old_owner = self._clock
                if stamp<=old_stamp:
                    return
                if owner!=old_owner or abs((stamp-old_stamp)-(wall-old_wall))>5 or wall<old_wall:
                    self._days.clear()
                    previous = {}
                elif stamp-old_stamp>_STATUS_GAP:
                    previous = {}
                if kst_day(old_wall)!=day:
                    for key,(_,days) in tuple(self._days.items()):
                        for past in tuple(days):
                            if past<day-_DAYS*_DAY:
                                days.pop(past)
                        if not days:
                            self._days.pop(key)
            self._clock = (stamp,wall,owner)
            self._previous = {}
            for row in rows:
                key,name,model,status=(row.get(k) for k in ("mac","name","model","status"))
                if not isinstance(key,str) or not MAC.fullmatch(key):
                    continue
                if (row.get("switch_ip") not in (None,"",owner) or not safe_ap_loss_name(name)
                        or not isinstance(model,str) or not model.strip()):
                    self._days.pop(key,None)
                    continue
                model=model.strip().upper().removeprefix("AP").lstrip("- ")
                if (not model.isascii() or not model.isalnum() or model=="505"):
                    self._days.pop(key,None)
                    continue
                identity = (name,model,row.get("ip"))
                known = self._days.get(key)
                if known and known[0]!=identity:
                    self._days.pop(key)
                    known=None
                if (row.get("switch_ip")!=owner or not row.get("ip") or names[name.casefold()]!=1
                        or not isinstance(status,str)):
                    continue
                before=previous.get(key)
                same=before is not None and before[0]==identity
                witnessed_up = key in service and bool(_UP.fullmatch(status.strip()))
                witnessed_down = same and key not in service and bool(_DOWN.fullmatch(status.strip()))
                if not witnessed_up and not witnessed_down:
                    continue
                trail=tuple(t for t in before[2] if stamp-t<=_DAY) if same else ()
                changed = same and before[1]!=witnessed_up
                if changed:
                    trail=(*trail,stamp)[-3:]
                self._previous[key]=(identity,witnessed_up,trail)
                if not same:  # Cannot evaluate Flap without a comparable previous sample.
                    continue
                if known is None:
                    if len(self._days)>=AP_STABILITY_AP_LIMIT:
                        continue
                    known=self._days[key]=(identity,{})
                down,flap=known[1].get(day,(False,False))
                known[1][day]=(down or witnessed_down,flap or bool(changed and len(trail)>=3))

    def snapshot(self, allowed, now):
        if type(now) is not int:
            return {}
        end = kst_day(now)
        with self._lock:
            if not self._clock or not 0<=now-self._clock[1]<=_STATUS_GAP:
                return {}
            captured = {}
            for key,name in allowed.items():
                current,history=self._previous.get(key),self._days.get(key)
                if current and history and current[0]==history[0] and current[0][0]==name:
                    days={day:flags for day,flags in history[1].items() if end-_DAYS*_DAY<=day<end}
                    if days:
                        captured[key]=days
            return captured


class RFStabilityWeek:
    """Daily high-utilization flags from complete identified same-owner RF frames."""

    def __init__(self):
        self._frames = {}
        self._days = {}

    def clear(self):
        self._frames.clear()
        self._days.clear()

    def observe(self, slot, at, epoch, readings):
        if type(at) is not int or not 8*_DAY<at<253402268400 or len(readings)>AP_STABILITY_AP_LIMIT:
            return
        previous=self._frames.get(slot)
        if previous and at<=previous[0]:
            return
        start=kst_day(at)-_DAYS*_DAY
        if not previous or previous[1]!=epoch:
            for key in tuple(self._days):
                if key[0]==slot:
                    self._days.pop(key)
        if not previous or kst_day(previous[0])!=kst_day(at):
            for key,(_,rows) in tuple(self._days.items()):
                for day in tuple(rows):
                    if day<start:
                        rows.pop(day)
                if not rows:
                    self._days.pop(key)
        admitted={}
        for ap,(name,scope,values) in readings.items():
            key=(slot,ap)
            identity=(name,scope)
            old=self._days.get(key)
            if old and old[0]!=identity:
                self._days.pop(key)
                old=None
            # A missing Radio measurement isn't an observation of low utilization.
            utilization=tuple(number(v,0,100) for v in values)
            if not utilization or None in utilization:
                continue
            if old is None:
                if len(self._days)>=AP_STABILITY_AP_LIMIT:
                    continue
                old=self._days[key]=(identity,{})
            admitted[ap]=identity
            day=kst_day(at)
            old[1][day]=old[1].get(day,False) or any(v>=UTILIZATION_DANGER for v in utilization)
        self._frames[slot]=(at,epoch,admitted)

    def retain(self, slots):
        """Clear retired scope identities; transient lack of a frame does not invent evidence."""
        stale=self._frames.keys()-set(slots)
        if stale:
            for slot in stale:
                self._frames.pop(slot)
            for key in tuple(self._days):
                if key[0] in stale:
                    self._days.pop(key)

    def days(self, slot, ap, name, now):
        frame=self._frames.get(slot)
        values=self._days.get((slot,ap))
        if (not frame or not values or not 0<=now-frame[0]<=_RF_FRESH
                or frame[2].get(ap)!=values[0] or values[0][0]!=name):
            return {}
        end=kst_day(now)
        return {day:bad for day,bad in values[1].items() if end-_DAYS*_DAY<=day<end}


def rank_weekly_stability(now, sources):
    """Equal-weight sampled risk-day shares across each AP's jointly observed days."""
    from .ap_area_loss import safe_ap_loss_name

    end=kst_day(now)
    start=end-_DAYS*_DAY
    ranked=[]
    considered=0
    for name,status,clients,rf in sources:
        considered+=1
        if not safe_ap_loss_name(name):
            continue
        days=[d for d in status.keys() & clients.keys() & rf.keys() if start<=d<end]
        if len(days)<_MIN_DAYS:
            continue
        down=sum(status[d][0] for d in days)
        flap=sum(status[d][1] for d in days)
        crowded=sum(clients[d]>=_CROWD for d in days)
        congested=sum(rf[d] for d in days)
        score=round(100-25*(down+flap+crowded+congested)/len(days))
        ranked.append({"name":name,"score":score,"observed_days":len(days),"down_days":down,
                       "flap_days":flap,"crowded_days":crowded,"congested_days":congested})
    ranked.sort(key=lambda r:(r["score"],-r["observed_days"],r["name"].casefold(),r["name"]))
    return {"tz":"KST","basis":"sampled_ap_stability","start":start,"end":end,"client_threshold":_CROWD,
            "rf_threshold":UTILIZATION_DANGER,"considered":considered,"scored":len(ranked),"rows":ranked[:10]}
