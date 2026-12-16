"""Unified KST business-hours, holiday calendar, and cadence policy (UI-013, V141-08).

Shared across Desktop (DeviceMonitor), Service (Scheduler/Worker), hourly/weekly RF
analytics, and Hang observation windows. Local calendar only: never fetches or guesses
public holidays from the internet.
"""
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
import hashlib
import json
from math import isfinite
from pathlib import Path
import re
import time

from .fs_safe import atomic_write_text
from .service_config import safe_path

KST = timezone(timedelta(hours=9))
POLICY_FILE = "config/collection-policy.json"
DATE_RE = re.compile(r"^[0-9]{4}-[0-9]{2}-[0-9]{2}$", re.ASCII)
MAX_HOLIDAYS = 3660
MAX_POLICY_BYTES = 131072

DEFAULT_BUSINESS_START_HOUR = 8
DEFAULT_BUSINESS_END_HOUR = 17
DEFAULT_BUSINESS_INTERVAL = 60
DEFAULT_OFFHOURS_INTERVAL = 120
MIN_BUSINESS_INTERVAL = 60
MAX_BUSINESS_INTERVAL = 600
MAX_OFFHOURS_INTERVAL = 1200

# Commands whose protection cadence must stay intact regardless of off-hours scaling.
PROTECTED_CADENCE_COMMANDS = frozenset(("show cpuload",))


def _valid_date(value):
    if not isinstance(value, str) or not DATE_RE.fullmatch(value):
        return False
    try:
        datetime.strptime(value, "%Y-%m-%d")
    except ValueError:
        return False
    return True


@dataclass(frozen=True)
class CollectionPolicy:
    version: int = 1
    business_start_hour: int = DEFAULT_BUSINESS_START_HOUR
    business_end_hour: int = DEFAULT_BUSINESS_END_HOUR
    business_interval: int = DEFAULT_BUSINESS_INTERVAL
    offhours_interval: int = DEFAULT_OFFHOURS_INTERVAL
    differentiated: bool = True
    holidays: tuple = ()
    updated_at: int | None = None
    cadence_profile: str = "standard"

    def __post_init__(self):
        if type(self.version) is not int or self.version != 1:
            raise ValueError("invalid collection policy version")
        if (type(self.business_start_hour) is not int or type(self.business_end_hour) is not int
                or not 0 <= self.business_start_hour < self.business_end_hour <= 24):
            raise ValueError("invalid KST business hours range")
        if (type(self.business_interval) is not int
                or not MIN_BUSINESS_INTERVAL <= self.business_interval <= MAX_BUSINESS_INTERVAL):
            raise ValueError("business_interval must be an integer between 60 and 600")
        if (type(self.offhours_interval) is not int
                or not self.business_interval <= self.offhours_interval <= MAX_OFFHOURS_INTERVAL):
            raise ValueError("offhours_interval must be >= business_interval and <= 1200")
        if type(self.differentiated) is not bool:
            raise ValueError("differentiated must be a boolean")
        if self.cadence_profile not in ("standard", "safe"):
            raise ValueError("invalid cadence_profile")
        if self.updated_at is not None and (type(self.updated_at) is not int or not 0 <= self.updated_at <= 253402300799):
            raise ValueError("invalid policy updated_at")
        raw_holidays = self.holidays
        if not isinstance(raw_holidays, (tuple, list)):
            raise ValueError("holidays must be a list of YYYY-MM-DD strings")
        normalized = []
        seen = set()
        for item in raw_holidays:
            if not _valid_date(item):
                raise ValueError(f"invalid holiday date: {item!r}")
            if item not in seen:
                seen.add(item)
                normalized.append(item)
        if len(normalized) > MAX_HOLIDAYS:
            raise ValueError("too many holidays configured")
        object.__setattr__(self, "holidays", tuple(sorted(normalized)))
        payload = {
            "v": self.version,
            "start": self.business_start_hour,
            "end": self.business_end_hour,
            "biz": self.business_interval,
            "off": self.offhours_interval,
            "diff": self.differentiated,
            "profile": self.cadence_profile,
            "holidays": list(self.holidays),
        }
        digest = hashlib.sha256(json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")).hexdigest()
        object.__setattr__(self, "_policy_version", f"cp-v1-{digest[:12]}")

    @property
    def policy_version(self) -> str:
        return self._policy_version

    @property
    def offhours_ratio(self) -> float:
        return self.offhours_interval / self.business_interval

    def to_dict(self) -> dict:
        return {
            "version": self.version,
            "business_start_hour": self.business_start_hour,
            "business_end_hour": self.business_end_hour,
            "business_interval": self.business_interval,
            "offhours_interval": self.offhours_interval,
            "differentiated": self.differentiated,
            "holidays": list(self.holidays),
            "cadence_profile": self.cadence_profile,
            "updated_at": self.updated_at,
            "policy_version": self.policy_version,
        }

    @classmethod
    def from_dict(cls, data: dict) -> "CollectionPolicy":
        if not isinstance(data, dict):
            raise ValueError("invalid collection policy")
        allowed = {
            "version", "business_start_hour", "business_end_hour",
            "business_interval", "offhours_interval", "differentiated",
            "holidays", "cadence_profile", "updated_at", "policy_version",
        }
        if data.keys() - allowed:
            raise ValueError("unknown collection policy field")
        return cls(
            version=data.get("version", 1),
            business_start_hour=data.get("business_start_hour", DEFAULT_BUSINESS_START_HOUR),
            business_end_hour=data.get("business_end_hour", DEFAULT_BUSINESS_END_HOUR),
            business_interval=data.get("business_interval", DEFAULT_BUSINESS_INTERVAL),
            offhours_interval=data.get("offhours_interval", DEFAULT_OFFHOURS_INTERVAL),
            differentiated=data.get("differentiated", True),
            holidays=tuple(data.get("holidays", ())),
            cadence_profile=data.get("cadence_profile", "standard"),
            updated_at=data.get("updated_at"),
        )


DEFAULT_POLICY = CollectionPolicy()


def kst_datetime(epoch) -> datetime:
    if type(epoch) not in (int, float) or not isfinite(epoch):
        raise ValueError("invalid epoch timestamp")
    return datetime.fromtimestamp(epoch, tz=KST)


def kst_day_start(epoch) -> int:
    return (int(epoch) + 32400) // 86400 * 86400 - 32400


def kst_date_str(epoch) -> str:
    return kst_datetime(epoch).strftime("%Y-%m-%d")


def is_kst_holiday_or_weekend(epoch, policy: CollectionPolicy = DEFAULT_POLICY) -> bool:
    local = kst_datetime(epoch)
    if local.weekday() >= 5:
        return True
    return local.strftime("%Y-%m-%d") in policy.holidays


def is_kst_business_time(epoch, policy: CollectionPolicy = DEFAULT_POLICY) -> bool:
    """True only during KST weekdays (excluding configured holidays) within [start, end)."""
    local = kst_datetime(epoch)
    if local.weekday() >= 5:
        return False
    if local.strftime("%Y-%m-%d") in policy.holidays:
        return False
    return policy.business_start_hour <= local.hour < policy.business_end_hour


def is_kst_business_hour(day_start_epoch: int, hour: int, policy: CollectionPolicy = DEFAULT_POLICY) -> bool:
    """Classify one KST hour slot [hour:00, hour+1:00) for analytics and filtering."""
    if type(hour) is not int or not 0 <= hour < 24:
        return False
    return is_kst_business_time(day_start_epoch + hour * 3600, policy)


def kst_business_windows(start: int, end: int, policy: CollectionPolicy = DEFAULT_POLICY):
    """Chronological clipped KST weekday (non-holiday) business windows [lo, hi)."""
    if end <= start:
        return
    for day in range(kst_day_start(start), end, 86400):
        day_dt = kst_datetime(day)
        if day_dt.weekday() >= 5 or day_dt.strftime("%Y-%m-%d") in policy.holidays:
            continue
        lo = max(start, day + policy.business_start_hour * 3600)
        hi = min(end, day + policy.business_end_hour * 3600)
        if lo < hi:
            yield lo, hi


def active_base_interval(epoch, policy: CollectionPolicy = DEFAULT_POLICY) -> int:
    """Return effective base polling interval in seconds for the given wall-clock epoch."""
    if not policy.differentiated or is_kst_business_time(epoch, policy):
        return policy.business_interval
    return policy.offhours_interval


def cadence_multiplier(epoch, policy: CollectionPolicy = DEFAULT_POLICY) -> float:
    if not policy.differentiated or is_kst_business_time(epoch, policy):
        return 1.0
    return policy.offhours_interval / policy.business_interval


def scale_command_interval(
    nominal_seconds: float,
    epoch,
    policy: CollectionPolicy = DEFAULT_POLICY,
    *,
    command: str | None = None,
    max_cap: float = 3600.0,
) -> float:
    """Scale a command interval by the active KST business/off-hours ratio.

    Protection commands like show cpuload keep their protection cadence intact.
    """
    if command in PROTECTED_CADENCE_COMMANDS:
        return nominal_seconds
    ratio = cadence_multiplier(epoch, policy)
    if ratio <= 1.0:
        return nominal_seconds
    return min(max_cap, round(nominal_seconds * ratio, 3))


def next_transition_at(epoch, policy: CollectionPolicy = DEFAULT_POLICY) -> int | None:
    """Compute the next KST epoch where business/off-hours classification changes."""
    if not policy.differentiated:
        return None
    current = is_kst_business_time(epoch, policy)
    local = kst_datetime(epoch)
    day_zero = local.replace(hour=0, minute=0, second=0, microsecond=0)
    if current:
        # Currently inside business hours -> transitions at today's business_end_hour.
        end_dt = day_zero + timedelta(hours=policy.business_end_hour)
        return int(end_dt.timestamp())
    # Currently off-hours -> check today's business_start_hour if still ahead, else scan up to 370 days.
    for offset in range(0, 371):
        candidate_day = day_zero + timedelta(days=offset)
        if candidate_day.weekday() >= 5:
            continue
        if candidate_day.strftime("%Y-%m-%d") in policy.holidays:
            continue
        start_dt = candidate_day + timedelta(hours=policy.business_start_hour)
        ts = int(start_dt.timestamp())
        if ts > int(epoch):
            return ts
    return None


def expected_opportunities_for_hour(
    hour_start_epoch: int,
    nominal_interval: float,
    policy: CollectionPolicy = DEFAULT_POLICY,
    *,
    command: str | None = None,
    elapsed_end_epoch: int | None = None,
    allowed_delay: float = 0.0,
) -> int:
    """Compute expected unique scheduled opportunities in [hour_start, hour_start + 3600)."""
    if nominal_interval <= 0:
        return 0
    hour_end = hour_start_epoch + 3600
    eff = scale_command_interval(nominal_interval, hour_start_epoch, policy, command=command)
    if eff <= 0:
        return 0
    if elapsed_end_epoch is None or elapsed_end_epoch >= hour_end:
        return int(3600 // eff)
    if elapsed_end_epoch <= hour_start_epoch:
        return 0
    # Count scheduled slots whose (scheduled_at + allowed_delay) <= elapsed_end_epoch
    count = 0
    slot = float(hour_start_epoch)
    while slot < hour_end and slot + allowed_delay <= elapsed_end_epoch:
        count += 1
        slot += eff
    return count


def policy_summary(epoch, policy: CollectionPolicy = DEFAULT_POLICY) -> dict:
    business = is_kst_business_time(epoch, policy)
    local = kst_datetime(epoch)
    is_weekend = local.weekday() >= 5
    is_holiday = local.strftime("%Y-%m-%d") in policy.holidays
    period_kind = "business" if business else ("holiday" if is_holiday else ("weekend" if is_weekend else "offhours"))
    return {
        "policy": policy.to_dict(),
        "policy_version": policy.policy_version,
        "kst_now": local.strftime("%Y-%m-%d %H:%M:%S KST"),
        "is_business_hours": business,
        "period_kind": period_kind,
        "active_label": "표준 업무시간" if business else (
            "등록 휴무일 (비업무)" if is_holiday else ("주말 (비업무)" if is_weekend else "비업무시간")
        ),
        "effective_base_seconds": active_base_interval(epoch, policy),
        "multiplier": cadence_multiplier(epoch, policy),
        "next_transition_at": next_transition_at(epoch, policy),
        "holiday_count": len(policy.holidays),
    }


def read_saved_collection_policy(root):
    """Read back actual persisted bytes, never the default or an in-memory forecast."""
    try:
        path=safe_path(root,POLICY_FILE)
        with path.open("rb") as file:
            raw=file.read(MAX_POLICY_BYTES+1)
        if not 1<=len(raw)<=MAX_POLICY_BYTES:
            return None
        data=json.loads(raw.decode("utf-8"))
        policy=CollectionPolicy.from_dict(data)
        if data!=policy.to_dict():
            return None
        return policy
    except (OSError,ValueError,TypeError,RecursionError):
        return None


def load_collection_policy(root, *, fallback_business_interval=None, fallback_differentiated=None) -> CollectionPolicy:
    """Load persisted collection policy from <root>/config/collection-policy.json."""
    try:
        path = safe_path(root, POLICY_FILE)
    except ValueError:
        return _default_with_fallback(fallback_business_interval, fallback_differentiated)
    if not path.is_file():
        return _default_with_fallback(fallback_business_interval, fallback_differentiated)
    try:
        raw = path.read_bytes()
        if len(raw) > MAX_POLICY_BYTES:
            raise ValueError("collection policy file too large")
        data = json.loads(raw.decode("utf-8"))
        return CollectionPolicy.from_dict(data)
    except (OSError, ValueError):
        return _default_with_fallback(fallback_business_interval, fallback_differentiated)


def _default_with_fallback(business_interval, differentiated) -> CollectionPolicy:
    biz = business_interval if (type(business_interval) is int and MIN_BUSINESS_INTERVAL <= business_interval <= MAX_BUSINESS_INTERVAL) else DEFAULT_BUSINESS_INTERVAL
    off = min(MAX_OFFHOURS_INTERVAL, max(biz, biz * 2))
    diff = differentiated if type(differentiated) is bool else True
    return CollectionPolicy(business_interval=biz, offhours_interval=off, differentiated=diff)


def save_collection_policy(root, policy: CollectionPolicy, *, now: int | None = None) -> CollectionPolicy:
    if not isinstance(policy, CollectionPolicy):
        policy = CollectionPolicy.from_dict(policy)
    stamped = CollectionPolicy(
        version=policy.version,
        business_start_hour=policy.business_start_hour,
        business_end_hour=policy.business_end_hour,
        business_interval=policy.business_interval,
        offhours_interval=policy.offhours_interval,
        differentiated=policy.differentiated,
        holidays=policy.holidays,
        cadence_profile=policy.cadence_profile,
        updated_at=int(time.time()) if now is None else int(now),
    )
    path = safe_path(root, POLICY_FILE)
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    atomic_write_text(path, json.dumps(stamped.to_dict(), ensure_ascii=False, indent=2) + "\n")
    return stamped


def service_cadence_receipt(workers, registry, saved, now):
    """Summarize existing Service worker memory without exposing any identity or running a poll."""
    if (not isinstance(workers, dict) or not isinstance(registry, dict) or len(registry) > 64
            or not isinstance(saved, CollectionPolicy) or type(saved.updated_at) is not int
            or type(now) is not int or not 0 <= saved.updated_at <= now):
        return None
    checked = matching_loaded = execution_checked = matching_executed = 0
    last_execution = None
    for slot, host in registry.items():
        read = getattr(workers.get(slot), "service_cadence_readback", None)
        receipt = read(slot=slot, host=host, saved_version=saved.policy_version,
                       saved_at=saved.updated_at, now=now) if callable(read) else None
        if receipt is None:
            continue
        matches, has_execution_read, latest = receipt
        checked += 1
        matching_loaded += int(matches)
        execution_checked += int(has_execution_read)
        if type(latest) is int:
            matching_executed += 1
            last_execution = max(last_execution or latest, latest)
    return {"registered": len(registry), "checked": checked, "matching_loaded": matching_loaded,
            "other_loaded": checked-matching_loaded, "execution_checked": execution_checked,
            "matching_executed": matching_executed if execution_checked else None,
            "last_execution_at": last_execution}
