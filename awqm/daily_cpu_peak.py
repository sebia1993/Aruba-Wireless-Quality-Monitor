"""Read-only bounded CPU summaries from completed routine samples, per verified WLC."""
from threading import Lock

from .operator_hourly_rf import kst_day


def _valid_percent(value):
    return type(value) in (int, float) and 0 <= value <= 100


def _valid_stamp(value):
    return type(value) is int and value > 0


class DailyCPUPeak:
    """One KST day per owner; never claims readings prior to tracking startup."""

    def __init__(self):
        self._lock = Lock()
        self._state = None

    def record(self, value, observed_at, now):
        if (not _valid_percent(value) or not _valid_stamp(observed_at) or not _valid_stamp(now)
                or observed_at > now or kst_day(observed_at) != kst_day(now)):
            return False
        with self._lock:
            if self._state is not None and observed_at <= self._state[3]:
                return False
            if self._state is None or kst_day(self._state[3]) != kst_day(observed_at):
                first = peak_at = observed_at
                peak = value
            else:
                peak, peak_at, first, _ = self._state
                if value > peak:
                    peak, peak_at = value, observed_at
            self._state = (peak, peak_at, first, observed_at)
            return True

    def snapshot(self, now):
        """Return detached summary; midnight rolls even if there is no new sample."""
        with self._lock:
            if not _valid_stamp(now) or self._state is None:
                return None
            peak, peak_at, first, latest = self._state
            if now < latest or kst_day(latest) != kst_day(now):
                return None
        return {"peak_percent": peak, "peak_at": peak_at, "first_observed_at": first,
                "latest_observed_at": latest}


def cpu_headroom_pp(value, observed_at, now, *, max_age):
    """Display margin from a fresh current sample. Never changes collection policy."""
    if (not _valid_percent(value) or not _valid_stamp(observed_at) or not _valid_stamp(now)
            or not 0 <= now - observed_at <= max_age):
        return None
    # The verified production parser returns CPU to two decimal places.
    return round(70 - value, 2)


def project_daily_cpu(peak, current, now, *, max_age):
    """Expose only a verified KST-day peak plus a separately qualified margin."""
    if not isinstance(peak, dict) or not _valid_stamp(now):
        return None
    percent = peak.get("peak_percent")
    at, first, latest = (peak.get(key) for key in ("peak_at", "first_observed_at", "latest_observed_at"))
    if (not _valid_percent(percent) or not all(_valid_stamp(x) for x in (at, first, latest))
            or not first <= at <= latest <= now
            or kst_day(first) != kst_day(now)):
        return None
    margin = None
    if isinstance(current, tuple) and len(current) == 2 and current[1] == latest:
        margin = cpu_headroom_pp(*current, now, max_age=max_age)
    return {"peak_percent": percent, "peak_at": at, "first_observed_at": first,
            "latest_observed_at": latest, "headroom_pp": margin,
            "current_at": latest if margin is not None else None}
