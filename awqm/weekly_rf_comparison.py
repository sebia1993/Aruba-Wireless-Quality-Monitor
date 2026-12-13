"""Compare elapsed closed KST hours using the same observed Radio-time basis."""
from .operator_hourly_rf import kst_business_hour, kst_day
from .weekly_rf_heatmap import index_closed_hour_coverage

_HOUR = 3600
_DAY = _HOUR * 24
_WEEK = _DAY * 7


def weekly_comparison_windows(now):
    """This KST Monday through the last closed hour, and equal elapsed last week."""
    if type(now) is not int or not 2*_WEEK <= now < 253402268400:
        raise ValueError("invalid RF comparison time")
    day = kst_day(now)
    weekday = ((day+32400)//_DAY+3)%7
    start = day-weekday*_DAY
    end = day+(now-day)//_HOUR*_HOUR
    return ((start,end),(start-_WEEK,end-_WEEK))


def compare_weekly_rf(now, current_rows, previous_rows, *, business_hours=False):
    """Compute a week-over-week change only from equal and observed coverage.

    If either week has missing, withheld or differently covered hours, the
    matched-hours totals can help check coverage but aren't a weekly delta.
    Durations are summed Radio-seconds, not time users were without service.
    """
    if type(business_hours) is not bool:
        raise ValueError("invalid RF comparison business hours")
    (start,end),(prior,prior_end) = weekly_comparison_windows(now)
    current = index_closed_hour_coverage(current_rows,start,end)
    previous = index_closed_hour_coverage(previous_rows,prior,prior_end)
    coverage = dict(eligible_hours=0,matched_hours=0,unequal_hours=0,unknown_hours=0,withheld_hours=0)
    cur_seen = old_seen = cur_hit = old_hit = 0
    for at in range(start,end,_HOUR):
        day = kst_day(at)
        if business_hours and not kst_business_hour(day,(at-day)//_HOUR):
            continue
        coverage["eligible_hours"] += 1
        cur, old = current.get(at,(0,0)), previous.get(at-_WEEK,(0,0))
        if cur is None or old is None:
            coverage["withheld_hours"] += 1
        elif not cur[0] or not old[0]:
            coverage["unknown_hours"] += 1
        else:
            coverage["matched_hours"] += 1
            coverage["unequal_hours"] += int(cur[0]!=old[0])
            cur_seen += cur[0]
            old_seen += old[0]
            cur_hit += cur[1]
            old_hit += old[1]

    delta = rate = None
    if start == end:
        status = "no_elapsed_hours"
    elif not coverage["eligible_hours"]:
        status = "no_eligible_hours"
    elif coverage["unknown_hours"] or coverage["withheld_hours"]:
        status = "partial_coverage"
    elif coverage["unequal_hours"]:
        status = "unequal_coverage"
    else:
        delta = cur_hit-old_hit
        if old_hit == 0:
            status = "zero_baseline"
        else:
            status = "compared"
            # Signed percentage rounded to one decimal; a zero base is not 100%.
            magnitude = ((2000*abs(delta)+old_hit)//(2*old_hit))/10
            rate = -magnitude if delta < 0 and magnitude else magnitude

    def period(lo, hi, observed, congested):
        return dict(start=lo,end=hi,observed_radio_seconds=observed if coverage["matched_hours"] else None,
                    congested_radio_seconds=congested if coverage["matched_hours"] else None)

    return dict(tz="KST",basis="observed_radio_seconds",business_hours=business_hours,status=status,
                current=period(start,end,cur_seen,cur_hit),previous=period(prior,prior_end,old_seen,old_hit),
                coverage=coverage,delta_radio_seconds=delta,change_percent=rate)
