"""Offline numeric contract for a separately validated Airtime counter.

No live Aruba CLI Airtime field is enabled by this module. The caller must
establish actual counter semantics, unit, scope and continuity; PHY rate or
successful-frame counts alone cannot substitute for time occupancy.
"""
from dataclasses import dataclass
from .model import delta
from .client import Airtime

@dataclass(frozen=True)
class Counter:
    at:int
    value:int
    unit:str
    scope:str
    epoch:str
    metric_id:str
    validated:bool=False

def measured(previous,current):
    if not isinstance(previous,Counter) or not isinstance(current,Counter) or previous.validated is not True or current.validated is not True:return None
    if any(not isinstance(v,str) or not 1<=len(v)<=256 for v in (previous.epoch,previous.metric_id,current.epoch,current.metric_id)):return None
    if any(type(v) is not int or not 0<=v<=2**64-1 for v in (previous.value,current.value)):return None
    if (previous.unit,previous.scope,previous.epoch,previous.metric_id)!=(current.unit,current.scope,current.epoch,current.metric_id):return None
    if previous.unit not in ("us","ms","ns") or previous.scope not in ("tx","rx","whole_interval"):return None
    if type(previous.at) is not int or type(current.at) is not int:return None
    duration=current.at-previous.at
    if not 1<=duration<=180:return None
    change=delta(previous.value,current.value,previous.epoch,current.epoch)
    if change is None:return None
    scale={"us":1_000_000,"ms":1_000,"ns":1_000_000_000}[previous.unit]
    if change>duration*scale:return None
    return Airtime(100*(change/(duration*scale)),"measured",previous.scope,previous.at,current.at,previous.epoch,True)


# Estimated transmission time is a different contract from measured occupancy.
# This offline validator consumes an explicitly attested, interval-wide byte
# distribution and overhead model output. It never approves a live field.
import json
from math import fsum
from .aos8 import ParseError

ESTIMATE_MODEL = "payload-rate-plus-attested-overhead-v1"
ESTIMATE_CHECKS = frozenset((
    "byte_delta_coverage", "rate_distribution", "overhead_model",
    "scope_and_nonoverlap", "counter_and_association_continuity",
))
_MAX_UINT64 = (1 << 64) - 1
_MAX_TIMESTAMP = 8640000000000


def _estimate_error():
    # Never echo the supplied manifest, epoch, or a malformed field.
    return ParseError("invalid or unattested transmission estimate input")


def _unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise _estimate_error()
        result[key] = value
    return result


def estimated_transmission(raw):
    """Validate an offline JSON estimate; do not infer physical occupancy.

    Attestation booleans are supplied by the local operator, not verified by
    this calculation. No recent/last PHY rate, packet-count proxy, measured
    percentage, identity or causal score can be emitted by this path.
    """
    if not isinstance(raw, str) or len(raw) > 64000:
        raise _estimate_error()
    try:
        data = json.loads(raw, object_pairs_hook=_unique_object)
    except (ValueError, RecursionError):
        raise _estimate_error() from None
    if isinstance(data, dict) and data.get("model") == PHYSICAL_ESTIMATE_MODEL:
        return _physical_airtime(data, estimate=True)
    required = {"version", "start", "end", "previous_epoch", "current_epoch",
                "scope", "byte_delta", "groups", "overhead_us", "model", "checks"}
    if not isinstance(data, dict) or set(data) != required:
        raise _estimate_error()
    if (type(data["version"]) is not int or data["version"] != 1
            or data["model"] != ESTIMATE_MODEL
            or data["scope"] not in ("tx", "rx", "whole_interval")):
        raise _estimate_error()
    checks = data["checks"]
    if not isinstance(checks, dict) or set(checks) != ESTIMATE_CHECKS or any(
            value is not True for value in checks.values()):
        raise _estimate_error()
    start, end = data["start"], data["end"]
    if (type(start) is not int or type(end) is not int
            or not 0 <= start < end <= _MAX_TIMESTAMP or not 1 <= end-start <= 180):
        raise _estimate_error()
    before, after = data["previous_epoch"], data["current_epoch"]
    if (not isinstance(before, str) or not isinstance(after, str)
            or not 1 <= len(before) <= 256 or not before.strip()
            or any(ord(c) < 32 for c in before) or before != after):
        raise _estimate_error()
    byte_delta, overhead = data["byte_delta"], data["overhead_us"]
    if (type(byte_delta) is not int or not 1 <= byte_delta <= _MAX_UINT64
            or type(overhead) is not int or not 0 <= overhead <= (end-start)*1000000):
        raise _estimate_error()
    groups = data["groups"]
    if not isinstance(groups, list) or not 1 <= len(groups) <= 256:
        raise _estimate_error()
    total = 0
    seconds = []
    rates = set()
    for group in groups:
        if not isinstance(group, dict) or set(group) != {"bytes", "rate_mbps"}:
            raise _estimate_error()
        size, rate = group["bytes"], group["rate_mbps"]
        if (type(size) is not int or not 1 <= size <= _MAX_UINT64
                or type(rate) not in (int, float) or not .001 <= rate <= 100000
                or rate in rates):
            raise _estimate_error()
        total += size
        if total > byte_delta:
            raise _estimate_error()
        rates.add(rate)
        seconds.append(size * 8 / (rate * 1000000))
    if total != byte_delta:
        raise _estimate_error()
    payload = fsum(seconds)
    estimate = fsum((payload, overhead / 1000000))
    duration = end-start
    if not 0 < estimate <= duration:
        raise _estimate_error()
    return {
        "status": "estimated_from_supplied_attestations",
        "method": "estimated", "scope": data["scope"],
        "model": ESTIMATE_MODEL, "interval_start": start, "interval_end": end,
        "duration_seconds": duration, "rate_group_count": len(groups),
        "payload_seconds": payload, "overhead_seconds": overhead / 1000000,
        "estimated_transmission_seconds": estimate,
        "estimated_transmission_percent": 100 * estimate / duration,
        "airtime_percent": None, "field_validated": False,
        "physical_occupancy_verified": False, "live_scoring_enabled": False,
    }


# A normalized counter pair is an offline numerical validation aid, not a
# device field attestation. Keep the candidate ratio out of live Airtime.
COUNTER_CHECKS = frozenset((
    "time_unit_and_cumulative_semantics", "direction_and_aggregation_scope",
    "nonoverlap_including_mu_ofdma", "complete_counter_coverage",
    "counter_epoch_and_association_continuity", "observation_interval",
))
COUNTER_MODEL = "attested-counter-pair-v1"


def _counter_error():
    return ParseError("invalid or unattested airtime counter pair")


def inspect_counter_pair(raw):
    """Calculate a conditional ratio from an explicitly normalized pair.

    Operator-supplied checks do not establish real device support. In
    particular, this never sums opaque TID fields or enables live scoring.
    """
    if not isinstance(raw, str) or len(raw) > 64000:
        raise _counter_error()
    try:
        data = json.loads(raw, object_pairs_hook=_unique_object)
    except (ValueError, RecursionError, ParseError):
        raise _counter_error() from None
    if isinstance(data, dict) and data.get("model") == PHYSICAL_COUNTER_MODEL:
        return _physical_airtime(data, estimate=False)
    if (not isinstance(data, dict)
            or set(data) != {"version", "model", "previous", "current", "checks"}
            or type(data["version"]) is not int or data["version"] != 1
            or data["model"] != COUNTER_MODEL):
        raise _counter_error()
    checks = data["checks"]
    if (not isinstance(checks, dict) or set(checks) != COUNTER_CHECKS
            or any(v is not True for v in checks.values())):
        raise _counter_error()

    def counter(row):
        if (not isinstance(row, dict)
                or set(row) != {"at", "value", "unit", "scope", "epoch", "metric_id"}
                or type(row["at"]) is not int or not 0 <= row["at"] <= _MAX_TIMESTAMP
                or type(row["value"]) is not int or not 0 <= row["value"] <= _MAX_UINT64
                or row["unit"] not in ("us", "ms", "ns")
                or row["scope"] not in ("tx", "rx", "whole_interval")):
            raise _counter_error()
        for key in ("epoch", "metric_id"):
            v = row[key]
            if (not isinstance(v, str) or not 1 <= len(v) <= 256
                    or not v.strip() or any(ord(c) < 32 for c in v)):
                raise _counter_error()
        return Counter(**row, validated=True)

    previous, current = counter(data["previous"]), counter(data["current"])
    value = measured(previous, current)
    if value is None:
        raise _counter_error()
    return {
        "status": "counter_ratio_from_supplied_attestations",
        "method": "measured_counter_candidate", "model": COUNTER_MODEL,
        "scope": value.scope, "unit": previous.unit,
        "interval_start": value.start, "interval_end": value.end,
        "duration_seconds": value.end - value.start,
        "conditional_counter_percent": value.value,
        "airtime_percent": None, "field_validated": False,
        "physical_occupancy_verified": False, "live_scoring_enabled": False,
    }


# Version 2 manifests bind the numerical calculation to the *same* physical
# counter pair. Legacy v1 contracts remain supported for standalone inspection.
PHYSICAL_COUNTER_MODEL = "physical-counter-ratio-v2"
PHYSICAL_ESTIMATE_MODEL = "physical-byte-rate-plus-attested-overhead-v2"


def _physical_airtime(data, estimate):
    error = _estimate_error if estimate else _counter_error
    model = PHYSICAL_ESTIMATE_MODEL if estimate else PHYSICAL_COUNTER_MODEL
    required = {"version", "model", "counter_pair", "checks"}
    if estimate:
        required |= {"groups", "overhead_us"}
    if (set(data) != required or type(data["version"]) is not int
            or data["version"] != 2 or data["model"] != model):
        raise error()
    # Reuse the strict physical context contract rather than accepting an
    # unrelated user-supplied epoch string or independently supplied delta.
    from .counter_epoch import inspect_epoch_pair
    try:
        pair = inspect_epoch_pair(json.dumps(data["counter_pair"],
                                           ensure_ascii=False, separators=(",", ":")))
    except (ParseError, ValueError, TypeError, RecursionError):
        raise error() from None
    if pair["status"] != "conditional_delta":
        raise error()
    unit = pair["unit"]
    if (estimate and unit != "bytes") or (not estimate and unit not in ("us", "ms", "ns")):
        raise error()
    delta_value = int(pair["conditional_delta_decimal"])
    start, end, scope = pair["interval_start"], pair["interval_end"], pair["scope"]
    # Internal normalization is possible only after a matched physical pair.
    # The original IDs and cumulative values are not passed to the result.
    marker = "matched-physical-pair"
    if estimate:
        normalized = dict(version=1, model=ESTIMATE_MODEL, start=start, end=end,
                          previous_epoch=marker, current_epoch=marker, scope=scope,
                          byte_delta=delta_value, groups=data["groups"],
                          overhead_us=data["overhead_us"], checks=data["checks"])
        result = estimated_transmission(json.dumps(normalized))
    else:
        previous = dict(at=start, value=0, unit=unit, scope=scope,
                        epoch=marker, metric_id=marker)
        normalized = dict(version=1, model=COUNTER_MODEL, previous=previous,
                          current=dict(previous, at=end, value=delta_value),
                          checks=data["checks"])
        result = inspect_counter_pair(json.dumps(normalized))
    return dict(result, model=model, counter_epoch_model=pair["model"],
                physical_epoch_verified=False, uac_changed=pair["uac_changed"])
