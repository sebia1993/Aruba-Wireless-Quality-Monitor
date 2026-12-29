"""Read-only capacity projection for independently measured local volumes.

The sampler supplies completed daily deltas for one collection-volume epoch.
Changing the volume, moving content, or manually cleaning up starts a new
epoch. This module neither checks a path nor admits or stops a writer.
"""
from dataclasses import dataclass
from datetime import date, timedelta
from fractions import Fraction

# Decimal GB, deliberately independent of disk size and of backup policy.
COLLECTION_STOP_BYTES = 5_000_000_000
COLLECTION_RESUME_BYTES = 10_000_000_000
COLLECTION_WARNING_BYTES = 20_000_000_000
_MIN_FREE = 5_000_000_000
_MAX_SIZE = 2**63 - 1
_MIN_DAYS = 3
_WINDOW_DAYS = 7


@dataclass(frozen=True, slots=True)
class DailyGrowth:
    day: date
    delta_bytes: int
    epoch: str
    complete: bool = True


@dataclass(frozen=True, slots=True)
class CapacityForecast:
    reason: str | None
    stop_below_bytes: int | None = None
    samples: int = 0
    growth_bytes_per_day: float | None = None
    stop_after_days: float | None = None
    full_after_days: float | None = None
    stop_on: date | None = None
    full_on: date | None = None


def stop_floor_bytes(total, percent=5):
    """Legacy reserve for backups, restore and relocation. Not a collection gate."""
    if type(total) is not int or not 0 < total <= _MAX_SIZE:
        raise ValueError("valid measured volume total required")
    if type(percent) is not int or percent not in (3, 5, 7):
        raise ValueError("unsupported capacity threshold")
    return max(_MIN_FREE, total * percent // 100)


def capacity_forecast(total, free, daily, *, today, epoch):
    """Estimate time to collection protection and exhaustion without treating gaps as zero."""
    if (type(total) is not int or not 0 < total <= _MAX_SIZE
            or type(free) is not int or not 0 <= free <= total):
        return CapacityForecast("disk_unavailable")
    floor = COLLECTION_STOP_BYTES
    if (type(today) is not date or type(epoch) is not str or not 0 < len(epoch) <= 128
            or type(daily) not in (list, tuple) or len(daily) > 128):
        return CapacityForecast("insufficient_samples", floor)
    values = {}
    for row in daily:
        if (type(row) is not DailyGrowth or row.epoch != epoch or type(row.day) is not date
                or not 1 <= (today - row.day).days <= _WINDOW_DAYS):
            continue
        valid = (row.complete is True and type(row.delta_bytes) is int
                 and -total <= row.delta_bytes <= total)
        delta = row.delta_bytes if valid else None
        values[row.day] = delta if values.get(row.day, delta) == delta else None
    gains = [value for value in values.values() if value is not None]
    count = len(gains)
    if count < _MIN_DAYS:
        return CapacityForecast("insufficient_samples", floor, count)
    rate = Fraction(sum(gains), count)
    if rate <= 0:
        return CapacityForecast("no_positive_growth", floor, count)
    until_stop, until_full = Fraction(max(0, free-floor), 1)/rate, Fraction(free, 1)/rate

    def projected(days):
        whole_days = days.numerator // days.denominator
        if whole_days > (date.max - today).days:
            return None
        return today + timedelta(days=whole_days)

    return CapacityForecast(None, floor, count, float(rate), float(until_stop),
                            float(until_full), projected(until_stop), projected(until_full))
