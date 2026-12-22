"""Backup calendar, separate from storage writes and owner consent.

An enabled policy is supplied only after an explicit local settings action.
A durable runner must reserve the returned slot under the shared owner lock
before copying; this module never claims slots or creates/delete backups.
"""
from dataclasses import dataclass

_KST_OFFSET = 9 * 3600
_DAY = 86400
_WEEK = 7 * _DAY
_MONDAY = 4 * _DAY - _KST_OFFSET  # 1970-01-05 00:00 KST
_MAX_UTC = 253402214399     # keep projected slots representable in KST


def _timestamp(value):
    return type(value) is int and 0 <= value <= _MAX_UTC


@dataclass(frozen=True, slots=True)
class BackupSchedule:
    enabled: bool = False
    hours: int = 6
    mode: str = "interval"
    anchor_minutes: int = 0
    weekday: int = 0
    enabled_at: int | None = None

    def __post_init__(self):
        if (type(self.enabled) is not bool or type(self.hours) is not int or not 1 <= self.hours <= 24
                or type(self.mode) is not str or self.mode not in ("interval","daily","weekly")
                or type(self.anchor_minutes) is not int or not 0 <= self.anchor_minutes < 1440
                or type(self.weekday) is not int or not 0 <= self.weekday <= 6
                or self.enabled and not _timestamp(self.enabled_at)
                or not self.enabled and self.enabled_at is not None):
            raise ValueError("invalid backup schedule")


def schedule_window(policy, now, *, last_claimed=None):
    """Return (newest permissible due slot, next slot), both UTC seconds.

    KST defines configuration display, with intervals anchored to the local
    day on which they were enabled. Earlier missed slots are not queued.
    Supply the verified last claim for this schedule only, not a manual run
    or an older schedule's success. A future claim (clock rollback) wins.
    """
    if (type(policy) is not BackupSchedule or not _timestamp(now)
            or last_claimed is not None and not _timestamp(last_claimed)):
        raise ValueError("unverified backup calendar input")
    if not policy.enabled:
        return None,None
    if policy.mode == "weekly":
        period = _WEEK
        anchor = _MONDAY + policy.weekday*_DAY + policy.anchor_minutes*60
    else:
        period = _DAY if policy.mode == "daily" else policy.hours*3600
        local_day = (policy.enabled_at + _KST_OFFSET)//_DAY
        anchor = local_day*_DAY - _KST_OFFSET + policy.anchor_minutes*60
    latest = anchor + ((now-anchor)//period)*period
    lower = max(policy.enabled_at,last_claimed if last_claimed is not None else 0)
    due = latest if latest>lower else None
    next_at = anchor + ((max(now,lower)-anchor)//period + 1)*period
    return due,next_at if _timestamp(next_at) else None
