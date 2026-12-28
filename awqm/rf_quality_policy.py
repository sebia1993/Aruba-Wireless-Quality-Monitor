"""Versioned RF quality policy and FIX-01 / UI-008 AP & zone evaluators.

Shared single source of truth across:
- awqm/radio_attention.py (real-time reference attention & UI-015 simultaneous 0% NF check)
- awqm/hourly_rf_store.py (UI-006 incremental hourly/5m rollups & simultaneous peak)
- awqm/operator_hourly_rf.py (same-process fallback)
- awqm/incident_comparison.py (UI-018 before/after comparison)
- awqm/rf_service.py (XLSX/HTML exports & 7-day summaries)

All thresholds are explicitly reference/operator-configurable defaults (not vendor SLA
or field-attested outage proofs). Comparisons use exact pre-rounding floats.
"""
from dataclasses import dataclass, replace
import hashlib
import json
from math import isfinite
from pathlib import Path
import time
from bisect import bisect_right
from threading import RLock

from .fs_safe import atomic_write_text
from .model import number
from .service_config import safe_path

RF_POLICY_FILE = "config/rf-quality-policy.json"
MAX_POLICY_BYTES = 131072
MAX_HISTORY_ENTRIES = 64
_POLICY_WRITE_LOCK = RLock()

UTILIZATION_RANGE = (0.0, 100.0)
INTERFERENCE_RANGE = (0.0, 100.0)
NOISE_RANGE = (-130.0, 0.0)


@dataclass(frozen=True)
class RFQualityPolicy:
    version: int = 1
    util_watch: float = 50.0
    util_danger: float = 75.0
    interf_watch: float = 10.0
    interf_danger: float = 30.0
    noise_watch: float = -90.0
    noise_danger: float = -80.0
    zone_watch_pct: float = 5.0
    zone_danger_pct: float = 10.0
    zone_combined_watch_pct: float = 20.0
    ap_min_valid_pct: float = 80.0
    zone_min_valid_pct: float = 80.0
    sustained_min_samples: int = 3
    sustained_min_seconds: int = 180
    long_sustained_seconds: int = 600
    repeated_episodes_threshold: int = 3
    updated_at: int | None = None
    history: tuple = ()

    def __post_init__(self):
        if type(self.version) is not int or self.version != 1:
            raise ValueError("invalid rf quality policy version")
        for name in (
            "util_watch", "util_danger", "interf_watch", "interf_danger",
            "noise_watch", "noise_danger", "zone_watch_pct", "zone_danger_pct",
            "zone_combined_watch_pct", "ap_min_valid_pct", "zone_min_valid_pct",
        ):
            val = getattr(self, name)
            if type(val) not in (int, float) or not isfinite(val):
                raise ValueError(f"invalid numeric threshold: {name}")
            object.__setattr__(self, name, float(val))
        if not (0.0 <= self.util_watch < self.util_danger <= 100.0):
            raise ValueError("utilization thresholds must satisfy 0 <= watch < danger <= 100")
        if not (0.0 <= self.interf_watch < self.interf_danger <= 100.0):
            raise ValueError("interference thresholds must satisfy 0 <= watch < danger <= 100")
        if not (-130.0 <= self.noise_watch < self.noise_danger <= 0.0):
            raise ValueError("noise floor thresholds must satisfy -130 <= watch < danger <= 0")
        if not (0.0 < self.zone_watch_pct < self.zone_danger_pct <= 100.0):
            raise ValueError("zone ratios must satisfy 0 < watch < danger <= 100")
        if not (self.zone_danger_pct <= self.zone_combined_watch_pct <= 100.0):
            raise ValueError("zone combined watch ratio must satisfy danger <= combined <= 100")
        if not (0.0 < self.ap_min_valid_pct <= 100.0 and 0.0 < self.zone_min_valid_pct <= 100.0):
            raise ValueError("minimum valid percentages must be in (0, 100]")
        if type(self.sustained_min_samples) is not int or not 2 <= self.sustained_min_samples <= 60:
            raise ValueError("sustained_min_samples must be between 2 and 60")
        if type(self.sustained_min_seconds) is not int or not 60 <= self.sustained_min_seconds <= 3600:
            raise ValueError("sustained_min_seconds must be between 60 and 3600")
        if type(self.long_sustained_seconds) is not int or not self.sustained_min_seconds <= self.long_sustained_seconds <= 3600:
            raise ValueError("long_sustained_seconds must be >= sustained_min_seconds and <= 3600")
        if type(self.repeated_episodes_threshold) is not int or not 2 <= self.repeated_episodes_threshold <= 30:
            raise ValueError("repeated_episodes_threshold must be between 2 and 30")
        if self.updated_at is not None and (type(self.updated_at) is not int or self.updated_at < 0):
            raise ValueError("invalid updated_at")
        if not isinstance(self.history, (tuple, list)):
            raise ValueError("history must be a list")
        object.__setattr__(self, "history", tuple(self.history[-MAX_HISTORY_ENTRIES:]))
        core = {
            "v": self.version,
            "uw": self.util_watch, "ud": self.util_danger,
            "iw": self.interf_watch, "id": self.interf_danger,
            "nw": self.noise_watch, "nd": self.noise_danger,
            "zw": self.zone_watch_pct, "zd": self.zone_danger_pct,
            "zc": self.zone_combined_watch_pct,
            "amv": self.ap_min_valid_pct, "zmv": self.zone_min_valid_pct,
            "ss": self.sustained_min_samples, "st": self.sustained_min_seconds,
        }
        digest = hashlib.sha256(json.dumps(core, sort_keys=True, separators=(",", ":")).encode("utf-8")).hexdigest()
        object.__setattr__(self, "_policy_version", f"rfp-v1-{digest[:12]}")

    @property
    def policy_version(self) -> str:
        return self._policy_version

    def thresholds_dict(self) -> dict:
        return {
            "utilization": {"watch": self.util_watch, "danger": self.util_danger, "operator": ">=", "unit": "%"},
            "interference": {"watch": self.interf_watch, "danger": self.interf_danger, "operator": ">=", "unit": "%"},
            "noise": {"watch": self.noise_watch, "danger": self.noise_danger, "operator": ">", "unit": "dBm"},
            "zone": {
                "watch_pct": self.zone_watch_pct,
                "danger_pct": self.zone_danger_pct,
                "combined_watch_pct": self.zone_combined_watch_pct,
                "ap_min_valid_pct": self.ap_min_valid_pct,
                "zone_min_valid_pct": self.zone_min_valid_pct,
            },
        }

    def to_dict(self) -> dict:
        return {
            "version": self.version,
            "util_watch": self.util_watch,
            "util_danger": self.util_danger,
            "interf_watch": self.interf_watch,
            "interf_danger": self.interf_danger,
            "noise_watch": self.noise_watch,
            "noise_danger": self.noise_danger,
            "zone_watch_pct": self.zone_watch_pct,
            "zone_danger_pct": self.zone_danger_pct,
            "zone_combined_watch_pct": self.zone_combined_watch_pct,
            "ap_min_valid_pct": self.ap_min_valid_pct,
            "zone_min_valid_pct": self.zone_min_valid_pct,
            "sustained_min_samples": self.sustained_min_samples,
            "sustained_min_seconds": self.sustained_min_seconds,
            "long_sustained_seconds": self.long_sustained_seconds,
            "repeated_episodes_threshold": self.repeated_episodes_threshold,
            "updated_at": self.updated_at,
            "policy_version": self.policy_version,
            "history": list(self.history),
        }

    @classmethod
    def from_dict(cls, data: dict) -> "RFQualityPolicy":
        if not isinstance(data, dict):
            raise ValueError("invalid rf quality policy")
        allowed = {
            "version", "util_watch", "util_danger", "interf_watch", "interf_danger",
            "noise_watch", "noise_danger", "zone_watch_pct", "zone_danger_pct",
            "zone_combined_watch_pct", "ap_min_valid_pct", "zone_min_valid_pct",
            "sustained_min_samples", "sustained_min_seconds",
            "long_sustained_seconds", "repeated_episodes_threshold",
            "updated_at", "policy_version", "history",
        }
        if data.keys() - allowed:
            raise ValueError("unknown rf quality policy field")
        kwargs = {k: v for k, v in data.items() if k != "policy_version"}
        if "history" in kwargs and isinstance(kwargs["history"], list):
            kwargs["history"] = tuple(kwargs["history"])
        return cls(**kwargs)


DEFAULT_RF_POLICY = RFQualityPolicy()


def load_rf_quality_policy(root: Path | str) -> RFQualityPolicy:
    root_path = Path(root)
    path = safe_path(root_path, RF_POLICY_FILE)
    if not path.exists():
        return DEFAULT_RF_POLICY
    raw = path.read_bytes()
    if len(raw) > MAX_POLICY_BYTES:
        raise ValueError("rf quality policy file too large")
    return RFQualityPolicy.from_dict(json.loads(raw.decode("utf-8")))


def save_rf_quality_policy(
    root: Path | str,
    policy: RFQualityPolicy,
    *,
    actor: str = "operator",
    now: int | None = None,
) -> RFQualityPolicy:
    with _POLICY_WRITE_LOCK:
        return _save_policy(root, policy, actor, now)


def record_initial_rf_policy(root, store, *, now):
    """Timestamp the default before collection without creating user settings."""
    with _POLICY_WRITE_LOCK:
        if not safe_path(Path(root), RF_POLICY_FILE).exists():
            store.mark_default_rf_start(DEFAULT_RF_POLICY.policy_version, now)


def investigation_policy(store, reference):
    """Use the collection's own default start only before its first known edit."""
    policy, state = reference
    if policy is None or state not in ("standard", "saved"):
        return None
    if state == "saved" and len(policy.history) >= MAX_HISTORY_ENTRIES:
        return policy  # The first edit may have aged out of the settings file.
    start = store.default_rf_start(DEFAULT_RF_POLICY.policy_version)
    if start is None:
        return policy
    if state == "standard":
        return replace(DEFAULT_RF_POLICY, updated_at=start)
    if policy.history:
        oldest = policy.history[0]
        end = oldest.get("effective_from") if isinstance(oldest, dict) else None
    else:
        end = policy.updated_at
    if type(end) is not int or start >= end:
        return policy
    initial = {"effective_from": start, "effective_until": end,
               "policy_version": DEFAULT_RF_POLICY.policy_version,
               "thresholds": DEFAULT_RF_POLICY.thresholds_dict()}
    return replace(policy, history=(initial, *policy.history))


def _save_policy(root, policy, actor, now):
    root_path = Path(root)
    path = safe_path(root_path, RF_POLICY_FILE)
    prev = None
    if path.exists():
        try:
            prev = load_rf_quality_policy(root_path)
        except (OSError, ValueError):
            prev = None
    ts = int(time.time()) if now is None else int(now)
    history = list(prev.history) if prev is not None else list(policy.history)
    if prev is not None and prev.policy_version != policy.policy_version:
        history.append({
            **({"effective_from": prev.updated_at} if prev.updated_at is not None else {}),
            "effective_until": ts,
            "policy_version": prev.policy_version,
            "actor": actor,
            "thresholds": prev.thresholds_dict(),
        })
    # Saving an unchanged threshold set must not erase its start time.
    if prev is not None and prev.policy_version == policy.policy_version and prev.updated_at is not None:
        ts = prev.updated_at
    updated = replace(policy, updated_at=ts, history=tuple(history[-MAX_HISTORY_ENTRIES:]))
    path.parent.mkdir(parents=True, exist_ok=True)
    atomic_write_text(path, json.dumps(updated.to_dict(), ensure_ascii=False, indent=2))
    return updated


class HistoricalRFPolicy:
    """Resolve a measurement only when one known policy covers its entire interval."""

    def __init__(self, current):
        self._intervals = []
        self._starts = []
        if not current or current.updated_at is None:
            return
        previous_end = None
        for entry in current.history:
            if not isinstance(entry, dict):
                previous_end = None
                continue
            # Older files recorded only the end. The oldest such entry has no
            # provable start, in particular after trimming to the last 64 edits.
            start = entry.get("effective_from", previous_end)
            end = entry.get("effective_until")
            if (type(end) is not int or not 0 <= end <= current.updated_at or
                    (previous_end is not None and end < previous_end) or
                    (type(start) is int and previous_end is not None and start < previous_end)):
                self._intervals.clear()
                break
            previous_end = end
            if type(start) is not int or not 0 <= start < end:
                continue
            try:
                thresholds = entry["thresholds"]
                args = {}
                for key, prefix in (("utilization", "util"), ("interference", "interf"), ("noise", "noise")):
                    pair = thresholds[key]
                    if pair.get("operator") != (">" if key == "noise" else ">="):
                        raise ValueError("unknown threshold operator")
                    for level in ("watch", "danger"):
                        args[prefix+"_"+level] = pair[level]
                policy = RFQualityPolicy(**args)
            except (AttributeError, KeyError, TypeError, ValueError, OverflowError):
                continue
            self._intervals.append((start, end, policy))
        self._intervals.append((current.updated_at, None, current))
        self._starts = [row[0] for row in self._intervals]

    def at(self, stamp, length=1):
        index = bisect_right(self._starts, stamp) - 1
        if index < 0:
            return None
        _, end, policy = self._intervals[index]
        return policy if end is None or stamp + length <= end else None


def is_simultaneous_zero_nf_danger(
    utilization,
    interference,
    noise,
    *,
    policy: RFQualityPolicy = DEFAULT_RF_POLICY,
) -> bool:
    """UI-015 / FIX-01 exact pre-rounding simultaneous 0% utilization & interference with NF danger.

    Returns True ONLY when all three metrics are valid in-range numbers, utilization == 0,
    interference == 0 (exact pre-rounding equality), AND noise > policy.noise_danger.
    Never triggers on 0.1%/0%, missing/None metrics, single-0%, or NF watch (-85 dBm).
    """
    u = number(utilization, *UTILIZATION_RANGE)
    i = number(interference, *INTERFERENCE_RANGE)
    n = number(noise, *NOISE_RANGE)
    if u is None or i is None or n is None:
        return False
    return u == 0.0 and i == 0.0 and n > policy.noise_danger


def classify_metric_level(metric: str, value: float | None, *, policy: RFQualityPolicy = DEFAULT_RF_POLICY) -> str | None:
    if value is None or not isfinite(value):
        return None
    if metric == "utilization":
        if value >= policy.util_danger:
            return "danger"
        if value >= policy.util_watch:
            return "watch"
        return "normal_reference"
    if metric == "interference":
        if value >= policy.interf_danger:
            return "danger"
        if value >= policy.interf_watch:
            return "watch"
        return "normal_reference"
    if metric == "noise":
        if value > policy.noise_danger:
            return "danger"
        if value > policy.noise_watch:
            return "watch"
        return "normal_reference"
    raise ValueError(f"unknown RF metric: {metric}")


def classify_sample(
    utilization,
    interference,
    noise,
    *,
    policy: RFQualityPolicy = DEFAULT_RF_POLICY,
) -> dict:
    """Classify a single Radio sample using FIX-01 / UI-015 rules (exact pre-rounding)."""
    u = number(utilization, *UTILIZATION_RANGE)
    i = number(interference, *INTERFERENCE_RANGE)
    n = number(noise, *NOISE_RANGE)

    if is_simultaneous_zero_nf_danger(u, i, n, policy=policy):
        return {
            "status": "measurement_check_needed",
            "is_risk": False,
            "is_danger": False,
            "is_watch": False,
            "simultaneous_zero_nf_excluded": True,
            "util": u,
            "interf": i,
            "raw_nf": n,
            "grade_nf": None,
            "missing": (),
        }

    missing = tuple(k for k, v in (("utilization", u), ("interference", i), ("noise", n)) if v is None)
    levels = []
    if u is not None:
        levels.append(classify_metric_level("utilization", u, policy=policy))
    if i is not None:
        levels.append(classify_metric_level("interference", i, policy=policy))
    if n is not None:
        levels.append(classify_metric_level("noise", n, policy=policy))

    if not levels:
        status = "unmeasured"
    elif "danger" in levels:
        status = "danger"
    elif "watch" in levels:
        status = "watch"
    elif missing:
        status = "incomplete"
    else:
        status = "normal_reference"

    return {
        "status": status,
        "is_risk": status == "danger",
        "is_danger": status == "danger",
        "is_watch": status == "watch",
        "simultaneous_zero_nf_excluded": False,
        "util": u,
        "interf": i,
        "raw_nf": n,
        "grade_nf": n,
        "missing": missing,
    }


_GRADE_SEVERITY = {"danger": 3, "watch": 2, "normal_reference": 1}


def evaluate_radio_hourly_grade(
    radio_agg: dict,
    *,
    policy: RFQualityPolicy = DEFAULT_RF_POLICY,
) -> dict:
    """Evaluate one Radio's 1-hour average grade under FIX-01 & UI-008 §9.1.

    Uses exact pre-rounding averages and per-metric evaluability rates:
    - util_mean = util_sum / util_count (real 0s included)
    - interf_mean = interf_sum / interf_count (real 0s included)
    - raw_nf_mean = raw_nf_sum / raw_nf_count (all valid NF including 0%/0% excluded samples)
    - grade_nf_mean = grade_nf_sum / grade_nf_count (excludes simultaneous 0% NF danger samples)
    - nf_evaluable_pct = grade_nf_count / scheduled_opportunities * 100
    """
    sched = max(0, int(radio_agg.get("scheduled_opportunities") or 0))
    maint_excl = max(0, int(radio_agg.get("maintenance_excluded_opportunities") or 0))
    util_c = max(0, int(radio_agg.get("util_count") or 0))
    interf_c = max(0, int(radio_agg.get("interf_count") or 0))
    raw_nf_c = max(0, int(radio_agg.get("raw_nf_count") or 0))
    grade_nf_c = max(0, int(radio_agg.get("grade_nf_count") or 0))
    zero_excl = max(0, int(radio_agg.get("zero_zero_nf_excluded") or 0))
    clients_c = max(0, int(radio_agg.get("clients_count") or 0))

    util_mean = (radio_agg["util_sum"] / util_c) if util_c > 0 else None
    interf_mean = (radio_agg["interf_sum"] / interf_c) if interf_c > 0 else None
    raw_nf_mean = (radio_agg["raw_nf_sum"] / raw_nf_c) if raw_nf_c > 0 else None
    grade_nf_mean = (radio_agg["grade_nf_sum"] / grade_nf_c) if grade_nf_c > 0 else None
    clients_mean = (radio_agg["clients_sum"] / clients_c) if clients_c > 0 else None

    util_valid_pct = (util_c / sched * 100.0) if sched > 0 else None
    interf_valid_pct = (interf_c / sched * 100.0) if sched > 0 else None
    raw_nf_valid_pct = (raw_nf_c / sched * 100.0) if sched > 0 else None
    nf_evaluable_pct = (grade_nf_c / sched * 100.0) if sched > 0 else None

    min_pct = policy.ap_min_valid_pct

    base = {
        "radio_id": radio_agg.get("radio_id"),
        "band": radio_agg.get("band"),
        "scheduled_opportunities": sched,
        "maintenance_excluded_opportunities": maint_excl,
        "util_mean": util_mean,
        "util_max": radio_agg.get("util_max"),
        "util_count": util_c,
        "util_valid_pct": util_valid_pct,
        "interf_mean": interf_mean,
        "interf_max": radio_agg.get("interf_max"),
        "interf_count": interf_c,
        "interf_valid_pct": interf_valid_pct,
        "raw_nf_mean": raw_nf_mean,
        "raw_nf_max": radio_agg.get("raw_nf_max"),
        "raw_nf_count": raw_nf_c,
        "raw_nf_valid_pct": raw_nf_valid_pct,
        "grade_nf_mean": grade_nf_mean,
        "grade_nf_max": radio_agg.get("grade_nf_max"),
        "grade_nf_count": grade_nf_c,
        "nf_evaluable_pct": nf_evaluable_pct,
        "zero_zero_nf_excluded": zero_excl,
        "clients_mean": clients_mean,
        "clients_max": radio_agg.get("clients_max"),
        "risk_sample_count": int(radio_agg.get("risk_sample_count") or 0),
        "transient_risk": bool(radio_agg.get("transient_risk_flag") or (radio_agg.get("risk_sample_count") or 0) > 0),
        "sustained_risk": bool(radio_agg.get("sustained_risk_flag")),
        "long_sustained_risk": bool(radio_agg.get("long_sustained_flag")),
        "risk_episode_count": int(radio_agg.get("risk_episode_count") or 0),
        "policy_version": radio_agg.get("policy_version") or policy.policy_version,
    }

    if sched == 0:
        if maint_excl > 0:
            return {**base, "grade": "maintenance_excluded", "hold_reason": "planned_maintenance_full_hour",
                    "measurement_check_needed": False}
        return {**base, "grade": "unmeasured", "hold_reason": "no_scheduled_opportunities",
                "measurement_check_needed": False}

    # Check per-metric evaluability threshold (pre-rounding comparison!)
    nf_short_by_zero_rule = (
        zero_excl > 0
        and raw_nf_valid_pct is not None and raw_nf_valid_pct >= min_pct
        and (nf_evaluable_pct is None or nf_evaluable_pct < min_pct)
    )
    if (
        util_mean is None or interf_mean is None or grade_nf_mean is None
        or util_valid_pct < min_pct or interf_valid_pct < min_pct or nf_evaluable_pct < min_pct
    ):
        if grade_nf_c == 0 and zero_excl > 0:
            reason = "measurement_check_needed_all_nf_excluded"
            mcheck = True
        elif nf_short_by_zero_rule:
            reason = "measurement_check_needed_nf_below_threshold"
            mcheck = True
        else:
            reason = "insufficient_valid_coverage"
            mcheck = zero_excl > 0 and (nf_evaluable_pct is None or nf_evaluable_pct < min_pct)
        return {**base, "grade": "held", "hold_reason": reason, "measurement_check_needed": mcheck}

    u_lvl = classify_metric_level("utilization", util_mean, policy=policy)
    i_lvl = classify_metric_level("interference", interf_mean, policy=policy)
    n_lvl = classify_metric_level("noise", grade_nf_mean, policy=policy)
    worst = max((u_lvl, i_lvl, n_lvl), key=lambda lv: _GRADE_SEVERITY[lv])
    return {
        **base,
        "grade": worst,
        "hold_reason": None,
        "measurement_check_needed": False,
        "metric_grades": {"utilization": u_lvl, "interference": i_lvl, "noise": n_lvl},
    }


def evaluate_ap_hourly_grade(
    radio_aggs: list,
    *,
    policy: RFQualityPolicy = DEFAULT_RF_POLICY,
) -> dict:
    """Evaluate an AP's 1-hour grade across its same-band radios (UI-006 §7.2.4, UI-008 §9.1).

    If any required radio lacks evaluability coverage, AP grade is held while observed
    transient/sustained risks on other radios are preserved.
    If all radios were in planned maintenance for the full hour (non-maintenance scheduled == 0),
    returns grade='maintenance_excluded' so UI-008 separates the AP from zone (N, V).
    """
    if not radio_aggs:
        return {
            "grade": "unmeasured",
            "hold_reason": "no_radio_observations",
            "measurement_check_needed": False,
            "transient_risk": False,
            "sustained_risk": False,
            "long_sustained_risk": False,
            "risk_sample_count": 0,
            "worst_radio": None,
            "radios": [],
            "policy_version": policy.policy_version,
        }

    evals = [evaluate_radio_hourly_grade(r, policy=policy) for r in radio_aggs]
    any_transient = any(e["transient_risk"] for e in evals)
    any_sustained = any(e["sustained_risk"] for e in evals)
    any_long = any(e["long_sustained_risk"] for e in evals)
    total_risk_samples = sum(e["risk_sample_count"] for e in evals)
    any_mcheck = any(e["measurement_check_needed"] for e in evals)

    if all(e["grade"] == "maintenance_excluded" for e in evals):
        return {
            "grade": "maintenance_excluded",
            "hold_reason": "planned_maintenance_full_hour",
            "measurement_check_needed": False,
            "transient_risk": any_transient,
            "sustained_risk": any_sustained,
            "long_sustained_risk": any_long,
            "risk_sample_count": total_risk_samples,
            "worst_radio": evals[0],
            "radios": evals,
            "policy_version": policy.policy_version,
        }

    active_evals = [e for e in evals if e["grade"] != "maintenance_excluded"]
    graded = [e for e in active_evals if e["grade"] in _GRADE_SEVERITY]
    held = [e for e in active_evals if e["grade"] not in _GRADE_SEVERITY]

    if held:
        worst_graded = max(graded, key=lambda e: _GRADE_SEVERITY[e["grade"]]) if graded else None
        return {
            "grade": "held",
            "hold_reason": held[0]["hold_reason"],
            "measurement_check_needed": any_mcheck,
            "transient_risk": any_transient,
            "sustained_risk": any_sustained,
            "long_sustained_risk": any_long,
            "risk_sample_count": total_risk_samples,
            "worst_radio": worst_graded or held[0],
            "radios": evals,
            "policy_version": policy.policy_version,
        }

    worst = max(graded, key=lambda e: (
        _GRADE_SEVERITY[e["grade"]],
        e["util_mean"] if e["util_mean"] is not None else -1.0,
        e["interf_mean"] if e["interf_mean"] is not None else -1.0,
        e["grade_nf_mean"] if e["grade_nf_mean"] is not None else -999.0,
    ))
    return {
        "grade": worst["grade"],
        "hold_reason": None,
        "measurement_check_needed": False,
        "transient_risk": any_transient,
        "sustained_risk": any_sustained,
        "long_sustained_risk": any_long,
        "risk_sample_count": total_risk_samples,
        "worst_radio": worst,
        "radios": evals,
        "policy_version": policy.policy_version,
    }


def evaluate_zone_hourly_grade(
    ap_grades: list,
    *,
    policy: RFQualityPolicy = DEFAULT_RF_POLICY,
    inventory_verified: bool = True,
) -> dict:
    """Evaluate a zone's 1-hour RF quality grade from per-AP grades (UI-008 §9.2 & V141-06).

    - Fully planned-maintenance APs ('maintenance_excluded') are separated from (N, V).
    - Equal-weighted AP averages are computed as reference metrics only; zone grade
      strictly follows D/V and (W+D)/V ratios (pre-rounding).
    """
    maint_excluded_count = 0
    n_total = 0
    v_valid = 0
    d_count = 0
    w_count = 0
    ok_count = 0
    mcheck_count = 0
    transient_count = 0
    sustained_count = 0
    u_sum = i_sum = rnf_sum = gnf_sum = c_sum = 0.0
    u_cnt = i_cnt = rnf_cnt = gnf_cnt = c_cnt = 0

    for a in ap_grades:
        g = a.get("grade")
        if g == "maintenance_excluded":
            maint_excluded_count += 1
            continue
        n_total += 1
        if g == "danger":
            v_valid += 1
            d_count += 1
        elif g == "watch":
            v_valid += 1
            w_count += 1
        elif g == "normal_reference":
            v_valid += 1
            ok_count += 1
        if a.get("measurement_check_needed"):
            mcheck_count += 1
        if a.get("transient_risk"):
            transient_count += 1
        if a.get("sustained_risk"):
            sustained_count += 1
        wr = a.get("worst_radio")
        if wr:
            uv = wr.get("util_mean")
            if uv is not None and isfinite(uv):
                u_sum += uv; u_cnt += 1
            iv = wr.get("interf_mean")
            if iv is not None and isfinite(iv):
                i_sum += iv; i_cnt += 1
            rv = wr.get("raw_nf_mean")
            if rv is not None and isfinite(rv):
                rnf_sum += rv; rnf_cnt += 1
            gv = wr.get("grade_nf_mean")
            if gv is not None and isfinite(gv):
                gnf_sum += gv; gnf_cnt += 1
            cv = wr.get("clients_mean")
            if cv is not None and isfinite(cv):
                c_sum += cv; c_cnt += 1

    held_count = n_total - v_valid
    maint_excluded = [None] * maint_excluded_count
    ref_avgs = {
        "util_mean": (u_sum / u_cnt) if u_cnt else None,
        "interf_mean": (i_sum / i_cnt) if i_cnt else None,
        "raw_nf_mean": (rnf_sum / rnf_cnt) if rnf_cnt else None,
        "grade_nf_mean": (gnf_sum / gnf_cnt) if gnf_cnt else None,
        "clients_mean": (c_sum / c_cnt) if c_cnt else None,
    }

    coverage_pct = (v_valid / n_total * 100.0) if n_total > 0 else None
    danger_pct = (d_count / v_valid * 100.0) if v_valid > 0 else None
    combined_pct = ((w_count + d_count) / v_valid * 100.0) if v_valid > 0 else None

    base = {
        "N": n_total,
        "V": v_valid,
        "D": d_count,
        "W": w_count,
        "normal_reference": ok_count,
        "held_count": held_count,
        "measurement_check_count": mcheck_count,
        "maintenance_excluded_aps": len(maint_excluded),
        "transient_risk_aps": transient_count,
        "sustained_risk_aps": sustained_count,
        "coverage_pct": coverage_pct,
        "danger_pct": danger_pct,
        "combined_watch_danger_pct": combined_pct,
        "reference_averages": ref_avgs,
        "policy_version": policy.policy_version,
        "inventory_verified": bool(inventory_verified),
    }

    if not inventory_verified:
        return {**base, "grade": "scope_uncertain", "reason": "inventory_unverified"}
    if n_total == 0:
        if maint_excluded:
            return {**base, "grade": "maintenance_excluded", "reason": "all_aps_in_planned_maintenance"}
        return {**base, "grade": "held", "reason": "no_eligible_aps"}
    if v_valid == 0 or coverage_pct < policy.zone_min_valid_pct:
        return {**base, "grade": "held", "reason": "zone_coverage_below_threshold"}

    # Exact pre-rounding ratio checks per UI-008 §9.2
    if danger_pct >= policy.zone_danger_pct:
        grade, reason = "danger", "danger_ratio_exceeded"
    elif danger_pct >= policy.zone_watch_pct or combined_pct >= policy.zone_combined_watch_pct:
        grade = "watch"
        reason = "watch_danger_ratio_exceeded" if danger_pct >= policy.zone_watch_pct else "combined_ratio_exceeded"
    else:
        grade, reason = "normal_reference", "within_zone_reference_thresholds"

    return {**base, "grade": grade, "reason": reason}
