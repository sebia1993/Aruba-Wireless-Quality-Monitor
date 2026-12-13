"""Reference RF ranking calculation for attributed, deduplicated observations."""
from collections import defaultdict
from dataclasses import dataclass
from math import ceil
from statistics import fmean

from .model import number

INTERVAL_PAD=1800  # twice the largest accepted RF cadence of 900 seconds


@dataclass(frozen=True)
class Sample:
    group: str
    radio: str
    controller: str
    band: str
    channel: int
    epoch: str
    metric: str
    value: float | int | None
    at: int
    key: str
    cycle: str | None = None
    expected_interval: int = 60
    source: str = "unknown"


def _valid(row):
    if row.metric == "utilization":
        return number(row.value,0,100) is not None
    return row.metric=="clients" and type(row.value) is int and row.value>=0


RF_EXPORT_ROW_CAP = 1000


def rankings(samples, *, group, band="5GHz", start, end, top=10, order="max",
             controller=None, channel=None, threshold=75, pairing_seconds=30,
             freshness_seconds=120):
    """Rank Radio, not names or controllers; do not infer historical membership."""
    if (not group or band not in {"5GHz","2.4GHz"} or start>=end or
            top not in (10,20,50,100,RF_EXPORT_ROW_CAP+1) or order not in {"current","max","mean","p95"} or
            number(threshold,0,100) is None or pairing_seconds<0 or freshness_seconds<0):
        raise ValueError("invalid RF range")
    samples=tuple(samples)
    identities=defaultdict(set)
    for row in samples:
        if start-INTERVAL_PAD<=row.at<end+INTERVAL_PAD:
            identities[(row.radio,row.at)].add((row.group,row.controller))
    selected=defaultdict(dict)
    inconsistent=set()
    # Resolve identity before scope filters so contradictory duplicate claims
    # cannot be hidden by choosing only one group or controller.
    for row in samples:
        if (row.group!=group or row.band!=band or not start-INTERVAL_PAD<=row.at<end+INTERVAL_PAD or
                len(identities[(row.radio,row.at)])!=1 or not row.key or row.metric not in ("utilization","clients")):
            continue
        collection=selected[row.radio,row.metric]
        previous=collection.setdefault(row.key,row)
        # Repeated references may appear in a different summary cycle; the
        # adapter supplies the original sample's cycle, time and provenance.
        if previous!=row:
            inconsistent.add((row.radio,row.metric,row.key))
    for radio,metric,key in inconsistent:
        del selected[radio,metric][key]
    def matches(s):
        return (controller is None or s.controller==controller) and (channel is None or s.channel==channel)
    result={}
    for radio in sorted({r for r,_ in selected}):
        original={m:sorted(selected[radio,m].values(),key=lambda s:(s.at,s.key)) for m in ("utilization","clients")}
        valid={m:[s for s in rows if start<=s.at<end and matches(s) and _valid(s)] for m,rows in original.items()}
        entry={"radio":radio}
        for metric,rows in valid.items():
            if not rows:
                entry[metric]={"count":0,"current":None,"max":None,"mean":None,"p95":None,"peak":None}
                continue
            peak=min(rows,key=lambda s:(-s.value,s.at,s.key))
            other=valid["clients" if metric=="utilization" else "utilization"]
            linked=[s for s in other if (s.controller,s.channel,s.epoch)==(peak.controller,peak.channel,peak.epoch)
                    and ((peak.cycle and peak.cycle==s.cycle and abs(peak.at-s.at)<=pairing_seconds)
                         or (not peak.cycle and s.key==peak.key and peak.at==s.at))]
            peer=min(linked,key=lambda s:(abs(peak.at-s.at),s.at,s.key),default=None)
            last=rows[-1]
            values=sorted(s.value for s in rows)
            entry[metric]={"count":len(rows),"current":last.value if end-last.at<=freshness_seconds else None,
                           "max":peak.value,"mean":fmean(values),"p95":values[ceil(.95*len(values))-1],
                           "peak":{"at":peak.at,"channel":peak.channel,"controller":peak.controller,"source":peak.source,
                                   "peer":None if peer is None else {"value":peer.value,"at":peer.at,"source":peer.source}}}
        observed=congested=0
        util=original["utilization"]
        for a,b in zip(util,util[1:]):
            gap=b.at-a.at
            covered=max(0,min(b.at,end)-max(a.at,start))
            if (_valid(a) and _valid(b) and matches(a) and matches(b)
                    and (a.controller,a.channel,a.epoch)==(b.controller,b.channel,b.epoch)
                    and covered and 0<gap<=2*a.expected_interval<=INTERVAL_PAD):
                observed+=covered
                if min(a.value,b.value)>=threshold:
                    congested+=covered
        entry.update(observed_seconds=observed,congested_seconds=congested)
        result[radio]=entry
    def best(metric,by):
        rows=[r for r in result.values() if r[metric][by] is not None]
        return sorted(rows,key=lambda r:(-r[metric][by],r["radio"]))[:top]
    return {"group":group,"band":band,"start":start,"end":end,"threshold":threshold,
            "utilization":best("utilization",order),"clients":best("clients","mean" if order=="mean" else "max")}
