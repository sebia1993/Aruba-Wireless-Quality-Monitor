"""Offline physical-counter continuity contract, never a live field attestation."""
import json
from .aos8 import ParseError

MODEL = "physical-counter-epoch-pair-v1"
CHECKS = frozenset(("generator_target_binding", "generation_marker_semantics",
                    "session_and_configuration_binding", "source_identity",
                    "counter_unit_and_scope", "measurement_timestamps"))
CONTEXT = ("generator_kind", "generator_id", "target_id", "session_id",
           "configuration_id", "source_id", "generation_id", "metric_id",
           "unit", "scope", "counter_width_bits")
FIELDS = frozenset((*CONTEXT, "uac_id", "at", "value"))
UNITS = frozenset(("frames", "bytes", "events", "us", "ms", "ns"))
SCOPES = frozenset(("tx", "rx", "whole_interval"))
MAX_TIME = 8640000000000


def _invalid():
    return ParseError("invalid or unattested physical counter manifest")


def _unique(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise _invalid()
        result[key] = value
    return result


def _identity(value, optional=False):
    return (optional and value is None) or (
        isinstance(value, str) and 1 <= len(value) <= 256
        and bool(value.strip()) and value == value.strip()
        and all(c.isprintable() for c in value))


def _sample(row):
    if not isinstance(row, dict) or set(row) != FIELDS:
        raise _invalid()
    for key in ("generator_id", "target_id", "configuration_id", "source_id",
                "generation_id", "metric_id", "session_id", "uac_id"):
        if not _identity(row[key], key in ("session_id", "uac_id")):
            raise _invalid()
    width = row["counter_width_bits"]
    if (row["generator_kind"] not in ("ap", "wlc")
            or not isinstance(row["unit"], str) or row["unit"] not in UNITS
            or not isinstance(row["scope"], str) or row["scope"] not in SCOPES
            or (width is not None and (type(width) is not int or width not in (8, 16, 32, 64)))
            or type(row["at"]) is not int or not 0 <= row["at"] <= MAX_TIME
            or type(row["value"]) is not int or not 0 <= row["value"] < 2**(width or 64)):
        raise _invalid()
    return row


def inspect_epoch_pair(raw):
    """Return a bounded conditional delta or categorical withheld boundary.

    All metadata and attestations are operator supplied. Never infer wrap,
    physical continuity, live support, or measured Airtime from this input.
    UAC-only change is not an AP-generated counter reset when all other
    attested context is unchanged. A changed WLC/source remains a boundary.
    """
    if not isinstance(raw, str) or len(raw) > 64000:
        raise _invalid()
    try:
        data = json.loads(raw, object_pairs_hook=_unique)
    except (ValueError, RecursionError, ParseError):
        raise _invalid() from None
    if (not isinstance(data, dict)
            or set(data) != {"version", "model", "previous", "current", "checks"}
            or type(data["version"]) is not int or data["version"] != 1
            or data["model"] != MODEL):
        raise _invalid()
    checks = data["checks"]
    if (not isinstance(checks, dict) or set(checks) != CHECKS
            or any(v is not True for v in checks.values())):
        raise _invalid()
    old, new = _sample(data["previous"]), _sample(data["current"])
    duration = new["at"] - old["at"]
    if not 1 <= duration <= 180:
        raise _invalid()
    changed = [key for key in CONTEXT if old[key] != new[key]]
    uac_changed = old["uac_id"] != new["uac_id"]
    # WLC-generated statistics may depend on the user anchor. Missing or
    # changed anchor identity cannot be treated as continuity across a change.
    if uac_changed and old["generator_kind"] != "ap":
        changed.append("uac_id")
    decreased = new["value"] < old["value"]
    if decreased:
        changed.append("counter_decrease")
    comparable = not changed
    return {
        "status": "conditional_delta" if comparable else "new_epoch_or_withhold",
        "model": MODEL, "interval_start": old["at"], "interval_end": new["at"],
        "duration_seconds": duration, "boundary_reasons": changed,
        "uac_changed": uac_changed,
        "conditional_delta_decimal": str(new["value"] - old["value"]) if comparable else None,
        "unit": old["unit"] if old["unit"] == new["unit"] else None,
        "scope": old["scope"] if old["scope"] == new["scope"] else None,
        "field_validated": False, "physical_epoch_verified": False,
        "wrap_corrected": False, "airtime_percent": None, "live_scoring_enabled": False,
    }
