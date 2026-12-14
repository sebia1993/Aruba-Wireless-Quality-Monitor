"""Bounded AP recurrence over admitted physical Radios in closed KST hours."""
from itertools import islice

from .operator_hourly_rf import kst_business_hour, kst_day
from .weekly_rf_heatmap import weekly_heatmap_window

_HOUR = 3600
_HOURS = 168
_MAX_RADIOS_PER_HOUR = 16384
_MAX_IDENTITIES = 8192


def _read_hour(rows):
    if rows is None:
        return None
    radios, by_ap = set(), {}
    for i, reading in enumerate(islice(rows, _MAX_RADIOS_PER_HOUR+1)):
        if i == _MAX_RADIOS_PER_HOUR or type(reading) not in (tuple,list) or len(reading)!=5:
            return None
        ap,radio,label,observed,congested = reading
        if (not isinstance(ap,str) or not 1<=len(ap)<=160
                or not isinstance(radio,str) or not 1<=len(radio)<=192 or radio in radios
                or not isinstance(label,str) or not 1<=len(label.strip())<=128 or len(label)>128
                or any(ord(c)<32 or 127<=ord(c)<160 for c in label)
                or type(observed) is not int or type(congested) is not int
                or not 0<=congested<=observed<=_HOUR):
            return None
        radios.add(radio)
        if observed:
            value=by_ap.setdefault(ap,[label,0,0])
            if value[0]!=label:
                return None
            value[1]+=observed
            value[2]+=congested
    return by_ap


def _eligible(at,business_hours):
    day=kst_day(at)
    return not business_hours or kst_business_hour(day,(at-day)//_HOUR)


def rank_repeat_rf_aps(now, hours, *, business_hours=False):
    """Rank APs with ≥2 affected hours, then by observed congested Radio-time.

    Input is a trusted per-hour stream of (time, verified Radio rows), with None
    for withheld coverage. Returned labels are presentation only; internal
    physical AP/Radio identities are never included in the ranking result.
    """
    if type(business_hours) is not bool:
        raise ValueError("invalid recurrent RF business-hours selection")
    start,end=weekly_heatmap_window(now)
    eligible=sum(_eligible(at,business_hours) for at in range(start,end,_HOUR))
    seen=set()
    ap_rows={}
    measured=withheld=0
    capacity=False
    for i, pair in enumerate(islice(hours,_HOURS+1)):
        if i==_HOURS or type(pair) not in (tuple,list) or len(pair)!=2:
            raise ValueError("invalid recurrent RF hours")
        at,rows=pair
        if type(at) is not int or not start<=at<end or at%_HOUR or at in seen:
            raise ValueError("invalid recurrent RF timestamp")
        seen.add(at)
        if not _eligible(at,business_hours):
            continue
        values=_read_hour(rows)
        if values is None:
            withheld+=1
        elif values:
            measured+=1
            if not capacity and len(ap_rows)+sum(ap not in ap_rows for ap in values)>_MAX_IDENTITIES:
                capacity=True
                ap_rows.clear()
            if capacity:
                continue
            for ap,(label,observed,congested) in values.items():
                combined=ap_rows.setdefault(ap,{"ap_name":label,"observed_hours":0,"congested_hours":0,
                    "observed_radio_seconds":0,"congested_radio_seconds":0,
                    "latest_congested_hour":None,"_name_at":at})
                if at>combined["_name_at"]:
                    combined["ap_name"],combined["_name_at"]=label,at
                combined["observed_hours"]+=1
                combined["observed_radio_seconds"]+=observed
                if congested:
                    combined["congested_hours"]+=1
                    combined["congested_radio_seconds"]+=congested
                    prior=combined["latest_congested_hour"]
                    if prior is None or at>prior:
                        combined["latest_congested_hour"]=at
    candidates=[(ap,row) for ap,row in ap_rows.items() if row["congested_hours"]>=2]
    candidates.sort(key=lambda item:(-item[1]["congested_hours"],-item[1]["congested_radio_seconds"],
                                     item[1]["ap_name"].casefold(),item[1]["ap_name"],item[0]))
    unknown=eligible-measured-withheld
    result=[{k:v for k,v in row.items() if k!="_name_at"} for _,row in candidates[:5]]
    return dict(start=start,end=end,tz="KST",basis="affected_hours_and_radio_seconds",
                business_hours=business_hours,
                status="capacity" if capacity else "partial_coverage" if unknown or withheld else "observed_coverage",
                coverage=dict(eligible_hours=eligible,observed_hours=measured,unknown_hours=unknown,withheld_hours=withheld),
                candidate_count=None if capacity else len(candidates),rows=result)
