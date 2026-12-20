"""Scoped, in-memory AP investigation calculations; no transport or raw identifiers.

Adapters must supply verified association epochs, opaque keys, counter provenance and
acquisition/last-seen timestamps. An AP name, a poll time, or a pretty account
name cannot substitute for those facts.
"""
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from itertools import count, pairwise
from threading import RLock

U64 = (1 << 64) - 1
MAX_ITEMS = 50_000


@dataclass(frozen=True, order=True)
class AP:
    group: str
    physical_id: str

    def __post_init__(self):
        if not all(isinstance(v, str) and 1 <= len(v) <= 128
                   for v in (self.group, self.physical_id)):
            raise ValueError("verified group and physical AP required")


@dataclass(frozen=True)
class Sample:
    ap: AP
    radio: str
    bss: str
    device: str
    session: str
    source: str
    at: int
    down: int | None
    up: int | None
    bytes_verified: bool = False
    account_kind: str = "unknown"
    account_key: str | None = None
    tx_packets: int | None = None
    rx_packets: int | None = None
    tx_retries: int | None = None
    tx_phy_mbps: float | None = None
    rx_phy_mbps: float | None = None
    sequence: int | None = None  # Ordered full-snapshot receipt within one designation.
    ap_byte_counters: bool = False  # AOS 8 AP perspective, without field calibration.
    # Private in-memory association label, only exposed by the explicit
    # Desktop usage projection; never added to repr/logs or legacy payloads.
    ssid: str | None = field(default=None,repr=False)

    @property
    def direction_basis(self):
        if self.bytes_verified is True:
            return "configured"
        return "aos8_ap" if self.ap_byte_counters is True else None


def _bounded(items):
    for index, item in enumerate(items):
        if index >= MAX_ITEMS:
            raise ValueError("too many observation records")
        yield item


def _valid_counter(v):
    return type(v) is int and 0 <= v <= U64


def _delta(a, b):
    return b - a if _valid_counter(a) and _valid_counter(b) and b >= a else None


def _account(s):
    if s.account_kind == "personal" and s.account_key:
        return "personal", s.account_key
    return (s.account_kind if s.account_kind in {"shared", "machine"} else "unknown"), None


def _direction_basis(bases):
    if not bases:
        return None
    return next(iter(bases)) if len(bases) == 1 else "mixed"


def _covered(intervals):
    seconds, end = 0, None
    for lo, hi in sorted(intervals):
        if end is None or end < lo:
            seconds, end = seconds + hi - lo, hi
        elif hi > end:
            seconds, end = seconds + hi - end, hi
    return seconds


def traffic_report(samples, ap, start, end, *, radio=None, max_gap):
    """Use only whole intervals inside this window, never estimate missing bytes."""
    if not all(type(v) is int for v in (start, end, max_gap)) or not 0 <= start < end or max_gap < 1:
        raise ValueError("invalid range")
    by_device = defaultdict(dict)
    scope = lambda x: x.ap == ap and (radio is None or x.radio == radio)
    for s in _bounded(samples):
        if type(s.at) is int and start <= s.at <= end and s.ap.group == ap.group:
            by_device[s.device].setdefault(s.at, set()).add(s)
    issues = Counter()
    devices, by_account = [], {}
    other_bytes = {"shared": 0, "machine": 0, "unknown": 0}
    windows = defaultdict(set)
    total_bytes = measured = 0
    for key, changes in sorted(by_device.items()):
        if not any(scope(s) for rows in changes.values() for s in rows):
            continue
        ordered = sorted(changes.items())
        for _, variants in ordered:
            if len(variants) > 1 and any(scope(s) for s in variants):
                issues["conflicting_duplicate"] += 1
        latest_rows = ordered[-1][1]
        latest = next(iter(latest_rows)) if len(latest_rows) == 1 else None
        intervals = []
        had_scoped_measurement = False
        for (t0, variants0), (t1, variants1) in pairwise(ordered):
            if len(variants0) != 1 or len(variants1) != 1:
                continue  # A conflicting sample remains a barrier.
            a, b = next(iter(variants0)), next(iter(variants1))
            if not (scope(a) or scope(b)):
                continue
            if ((a.ap, a.radio, a.bss, a.session, a.source,a.ssid) != (b.ap,b.radio,b.bss,b.session,b.source,b.ssid)
                    or not all((a.device,a.radio,a.bss,a.session,a.source))):
                issues["context_changed"] += 1
                continue
            if (t1 - t0 > max_gap or ((a.sequence is not None or b.sequence is not None) and
                    not (type(a.sequence) is type(b.sequence) is int and b.sequence==a.sequence+1))):
                issues["gap"] += 1
                continue
            had_scoped_measurement = True
            down = up = None
            fields = (a.down, a.up, b.down, b.up)
            if a.direction_basis and a.direction_basis == b.direction_basis and all(map(_valid_counter, fields)):
                down, up = _delta(a.down,b.down), _delta(a.up,b.up)
                if down is None or up is None:
                    issues["counter_reset"] += 1
                    continue
            elif any(d is not None and not _valid_counter(d) for d in fields):
                issues["invalid_counter"] += 1
            pkts = (_delta(a.tx_packets,b.tx_packets), _delta(a.rx_packets,b.rx_packets))
            duration = t1 - t0
            # A complete byte pair is required for comparable shares and zero.
            value = None if down is None else down + up
            if value is None:
                issues["bytes_unavailable"] += 1
            state = ("packet_activity" if any(n is not None and n > 0 for n in pkts) else "unmeasured"
                     ) if value is None else ("traffic" if value else "zero")
            intervals.append(dict(start=t0,end=t1,seconds=duration,radio=a.radio,down=down,up=up,state=state,
                                  tx_retries=_delta(a.tx_retries,b.tx_retries)))
            if value is not None:
                measured += 1
                total_bytes += value
                windows[t0,t1].add(a.direction_basis)
                owner = _account(a) if _account(a)==_account(b) else ("unknown",None)
                if owner[0]!="personal":
                    other_bytes[owner[0]] += value
                else:
                    account=by_account.setdefault(owner[1], {"account":owner[1],"down":0,"up":0,"devices":set()})
                    account["down"] += down
                    account["up"] += up
                    account["devices"].add(key)
        good = [v for v in intervals if v["down"] is not None]
        scoped = latest is not None and scope(latest)
        if not scoped and not intervals:
            continue
        down, up = (sum(v[k] for v in good) for k in ("down","up")) if good else (None,None)
        seconds = sum(v["seconds"] for v in good)
        state = ("traffic" if down+up else "zero") if good else (
            "packet_activity" if any(v["state"]=="packet_activity" for v in intervals)
            else "unmeasured" if had_scoped_measurement or len(ordered)>1 else "first")
        recent_scope_frames=[s for _,variants in ordered if len(variants)==1 for s in variants if scope(s)]
        first_scoped=recent_scope_frames[0].at if recent_scope_frames else None
        # Infrastructure snapshots alone cannot confirm a departed client is still attached.
        devices.append(dict(device=key,radio=latest.radio if scoped else None,state=state,latest_in_scope=scoped,first_seen_at=first_scoped,
                            last_seen_at=latest.at if scoped else None,intervals=intervals,down=down,up=up,
                            total_bytes=down+up if good else None,seconds=seconds,
                            down_mbps=down*8/seconds/1_000_000 if seconds else None,
                            up_mbps=up*8/seconds/1_000_000 if seconds else None,
                            tx_phy_mbps=latest.tx_phy_mbps if scoped else None,
                            rx_phy_mbps=latest.rx_phy_mbps if scoped else None))
    ordered = sorted(by_account.values(),key=lambda row:(-(row["down"]+row["up"]),row["account"]))
    previous, rank = None, 0
    for index,row in enumerate(ordered, start=1):
        value = row["down"]+row["up"]
        if previous != value:
            rank, previous = index, value
        row.update(total_bytes=value, rank=rank, share_pct=value*100/total_bytes if total_bytes else None,
                   devices=sorted(row["devices"]))
    latest_pair = max(windows,key=lambda p:(p[1],p[0]),default=None)
    bases = {basis for values in windows.values() for basis in values}
    simultaneous = None
    if latest_pair is not None:
        start_at,end_at=latest_pair
        seconds=end_at-start_at
        ranks=[]
        for d in devices:
            v=next((x for x in d["intervals"] if (x["start"],x["end"])==latest_pair and x["down"] is not None),None)
            if v is not None:
                ranks.append({"device":d["device"],"radio":v["radio"],"down":v["down"]*8/seconds/1_000_000,
                              "up":v["up"]*8/seconds/1_000_000})
        ranks.sort(key=lambda r:(-(r["down"]+r["up"]),r["device"]))
        simultaneous={"start":start_at,"at":end_at,"down":sum(r["down"] for r in ranks),
                      "up":sum(r["up"] for r in ranks),"measured":len(ranks),
                      "visible":len(devices),"ranks":ranks,
                      "direction_basis":_direction_basis(windows[latest_pair])}
    covered=_covered(windows)
    partial=(bool(issues) or covered!=end-start or any(
        d["state"] in {"first","packet_activity","unmeasured"} or d["seconds"]!=end-start for d in devices))
    return dict(start=start,end=end,covered_seconds=covered,partial=partial,status=(
                    "partial" if measured and partial else "measured" if measured else "unmeasured"),
                direction_basis=_direction_basis(bases),
                total_bytes=total_bytes if measured else None,devices=devices,ranked=ordered,simultaneous=simultaneous,
                other_bytes=other_bytes if measured else {k:None for k in other_bytes},issues=dict(issues))


@dataclass(frozen=True)
class Channel:
    band: str
    primary: int
    width: int | None
    secondary: str | None = None


@dataclass(frozen=True)
class RFFrame:
    ap: AP
    radio: str
    at: int
    channel: Channel
    utilization: float | None
    verified: bool
    interference: float | None = None
    regime: str | None = None  # Set only by an explicit validated policy.


@dataclass(frozen=True)
class Neighbor:
    observer: AP
    observer_radio: str
    key: str
    last_seen_at: int | None
    channel: Channel
    snr_db: float | None


_5G_SEGMENTS = (tuple(range(36,65,4)),tuple(range(100,145,4)),tuple(range(149,178,4)))
def _segment(channel):
    band,ch,width,second = channel.band,channel.primary,channel.width,channel.secondary
    if type(ch) is not int or type(width) is not int:
        return None
    if band=="2.4GHz":
        if ch==14 and width==20:
            return (2473,2495)
        if not 1<=ch<=13:
            return None
        center=2407+5*ch
        if width==20:
            return (center-11,center+11)
        if width!=40 or second not in {"+","-"}:
            return None
        other=ch+(4 if second=="+" else -4)
        if not 1<=other<=13:
            return None
        low,high=sorted((center,2407+5*other))
        return (low-11,high+11)
    if band=="5GHz" and width in (20,40,80,160):
        groups,base=_5G_SEGMENTS,5000
    elif band=="6GHz" and width in (20,40,80,160):
        groups,base=(tuple(range(1,234,4)),),5950
    else:
        return None  # No inference about 80+80/320 MHz centre and placement.
    n=width//20
    for group in groups:
        if ch in group:
            offset=group.index(ch)//n*n
            segment=group[offset:offset+n]
            if len(segment)!=n:
                return None
            if n==2 and second in {"+","-"} and ((ch==segment[0]) != (second=="+")):
                return None
            return (base+5*segment[0]-10,base+5*segment[-1]+10)
    return None


def rf_candidates(frame,neighbors,*,scan_at,scan_channel,max_skew,scan_complete,managed,inventory_coverage):
    """Time-aligned channel overlap is a candidate, not proof of causation."""
    seen,expected=inventory_coverage
    inventory_ok=(type(seen) is type(expected) is int and 0<seen==expected)
    scope = _segment(frame.channel)
    valid=(frame.verified is True and scan_complete is True and scope is not None
           and type(frame.at) is type(scan_at) is type(max_skew) is int and max_skew>=0
           and abs(frame.at-scan_at)<=max_skew and scan_channel==frame.channel)
    reports={}
    for n in _bounded(neighbors):
        if n.observer==frame.ap and n.observer_radio==frame.radio:
            reports.setdefault(n.key,set()).add(n)
    out=[]
    for key, variants in reports.items():
        if len(variants)!=1:
            out.append(dict(key=key,status="conflicting_duplicate",snr_db=None,last_seen_at=None))
            continue
        n=next(iter(variants))
        candidate=_segment(n.channel)
        if not valid:
            status="insufficient"
        elif type(n.last_seen_at) is not int or not (scan_at-max_skew<=n.last_seen_at<=scan_at
                                                       and abs(frame.at-n.last_seen_at)<=max_skew):
            status="stale"
        elif key in managed:
            status="managed"
        elif candidate is None:
            status="unknown_overlap"
        elif n.channel.band!=frame.channel.band or max(candidate[0],scope[0])>=min(candidate[1],scope[1]):
            status="nonoverlap"
        else:
            status="candidate" if inventory_ok else "ownership_unknown"
        out.append(dict(key=key,status=status,snr_db=n.snr_db,last_seen_at=n.last_seen_at,
                        band=n.channel.band,channel=n.channel.primary,width=n.channel.width))
    complete=valid and inventory_ok and not any(x["status"] in {
        "unknown_overlap","conflicting_duplicate","stale"} for x in out)
    return dict(status="observed" if complete else "insufficient",rows=out,
                candidate_count=sum(x["status"]=="candidate" for x in out) if complete else None,
                utilization=frame.utilization if frame.verified is True else None,
                interference=frame.interference if frame.verified is True else None,
                regime=frame.regime if valid and frame.regime in {"busy","normal"} else None,
                observed_at=frame.at,scan_at=scan_at,
                channel={"band":frame.channel.band,"primary":frame.channel.primary,
                         "width":frame.channel.width,"secondary":frame.channel.secondary},
                inventory_coverage=inventory_coverage,cause_verified=False,airtime_pct=None)


@dataclass
class _Designation:
    generation: int
    controller: str
    expires_at: int
    reasons: set[str] = field(default_factory=set)


class DetailQueue:
    """Policy injected explicitly. Provides permission to schedule, does not do I/O."""
    # The desktop view (and its AP tokens) can outlive a writer restart.
    _generations = count(1)

    def __init__(self, *, per_controller, max_targets):
        if not all(type(n) is int and n>0 for n in (per_controller,max_targets)):
            raise ValueError("positive limits required")
        self._limit=per_controller
        self._max=max_targets
        self._lock=RLock()
        self._jobs={}
        self._hold={}

    def _expire(self, now):
        self._jobs={ap:j for ap,j in self._jobs.items() if now<j.expires_at}
        self._hold={controller:until for controller,until in self._hold.items() if now<until}

    def designate(self, ap, controller, reason, now, *, expires_at):
        if reason not in {"manual","rf"} or not controller or expires_at<=now:
            raise ValueError("valid designation and expiry required")
        with self._lock:
            self._expire(now)
            j=self._jobs.get(ap)
            if j:
                if j.controller!=controller:
                    raise ValueError("AP ownership changed; rebind first")
                j.reasons.add(reason)
                return j.generation
            if len(self._jobs)>=self._max:
                raise RuntimeError("detail capacity reached")
            generation=next(self._generations)
            self._jobs[ap]=_Designation(generation,controller,expires_at,{reason})
            return generation

    def extend(self, ap, generation, now, *, expires_at):
        with self._lock:
            self._expire(now)
            job=self._jobs.get(ap)
            if not job or job.generation!=generation or expires_at<=job.expires_at:
                return False
            job.expires_at=expires_at
            return True

    def cancel(self, ap):
        with self._lock:
            self._jobs.pop(ap,None)

    def suspend(self, controller, until):
        with self._lock:
            if controller in self._hold or len(self._hold)<self._max:
                self._hold[controller]=max(until,self._hold.get(controller,until))

    def active(self, now):
        with self._lock:
            self._expire(now)
            counts=Counter()
            result=[]
            for job in self._jobs.values():
                c=job.controller
                if c not in self._hold and counts[c]<self._limit:
                    counts[c]+=1
                    result.append(job.generation)
            return tuple(result)
