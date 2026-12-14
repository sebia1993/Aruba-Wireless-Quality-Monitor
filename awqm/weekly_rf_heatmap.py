"""Small presentation model for a scoped week of closed hourly RF summaries."""
from itertools import islice

from .operator_hourly_rf import kst_business_hour, kst_day

_HOUR = 3600
_DAY = 24*_HOUR
_CELLS = 7*24
_MAX_RADIO_SECONDS = 2**31-1


def weekly_heatmap_window(now):
    """Last seven complete dates in Korea; never label the current day complete."""
    if type(now) is not int or not 7*_DAY <= now < 253402268400:
        raise ValueError("invalid weekly RF time")
    end = kst_day(now)
    if end < 7*_DAY:
        raise ValueError("invalid weekly RF window")
    return end-7*_DAY, end


def index_closed_hour_coverage(rows, start, end):
    """Validate compact scoped triples, marking contradictory hours withheld."""
    by_hour = {}
    for index, record in enumerate(islice(rows, _CELLS+1)):
        if index == _CELLS or type(record) not in (tuple, list) or len(record) != 3:
            raise ValueError("invalid weekly RF result shape")
        at, observed, congested = record
        if type(at) is not int or not start <= at < end or (at-start) % _HOUR:
            raise ValueError("invalid weekly RF hour")
        if (at in by_hour or type(observed) is not int or type(congested) is not int
                or not 0 <= congested <= observed <= _MAX_RADIO_SECONDS):
            by_hour[at] = None  # Unverifiable summary, not an inferred zero.
        else:
            by_hour[at] = (observed, congested)
    return by_hour


def weekly_heatmap(now, rows, *, business_hours=False):
    """Render validated (hour, observed radio-seconds, congested radio-seconds).

    These durations sum over admitted Radios, not wall-clock congestion or
    outage duration. The ratio uses only supported observed intervals. A closed
    hour with no proof of such intervals is not an observed zero.
    """
    if type(business_hours) is not bool:
        raise ValueError("invalid weekly RF business-hours scope")
    start, end = weekly_heatmap_window(now)
    by_hour = index_closed_hour_coverage(rows, start, end)
    days = [None]*7
    coverage = dict(eligible_hours=0, observed_hours=0, unknown_hours=0, withheld_hours=0)
    for day in range(start, end, _DAY):
        weekday = ((day+32400)//_DAY + 3) % 7  # Unix day zero was a Thursday.
        hours = []
        for hour in range(24):
            at = day+hour*_HOUR
            state, observed, congested, percent = "excluded", None, None, None
            if not business_hours or kst_business_hour(day, hour):
                coverage["eligible_hours"] += 1
                values = by_hour.get(at, (0, 0))
                if values is None:
                    state = "withheld"
                elif not values[0]:
                    state = "unknown"
                else:
                    state = "observed"
                    observed, congested = values
                    percent = ((2000*congested + observed)//(2*observed))/10
                coverage[state+"_hours"] += 1
            hours.append(dict(at=at,state=state,observed_radio_seconds=observed,
                              congested_radio_seconds=congested,congested_percent=percent))
        days[weekday] = dict(weekday=weekday,day_start=day,hours=hours)
    return dict(start=start,end=end,tz="KST",basis="observed_radio_seconds",
                business_hours=business_hours,days=days,coverage=coverage)
