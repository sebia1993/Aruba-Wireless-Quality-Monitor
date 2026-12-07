"""Scope service-quality observations without modifying diagnostic source tables."""

from collections import Counter
import re

_WIPS_MODELS = frozenset(("505", "ap-505"))
_MONITOR_MODE = re.compile(r"^(?:AM|Monitor)(?:$|[:^?])", re.IGNORECASE)


def is_wips_model(model):
    """Only the normalized inventory model identifies a WIPS AP."""
    return isinstance(model, str) and model.strip().casefold() in _WIPS_MODELS


def is_monitor_radio(row):
    mode = row.get("mode")
    return isinstance(mode, str) and bool(_MONITOR_MODE.match(mode.strip()))


def is_service_radio(row):
    # Honor the parser's validated AP mode; never elevate unknown or missing
    # metrics to evidence of either service or monitor mode.
    return row.get("service") is True and not is_monitor_radio(row)


def wips_inventory_macs(snapshots):
    return {
        row["mac"] for snapshot in snapshots for row in snapshot.inventory
        if row.get("mac") and is_wips_model(row.get("model"))
    }


def wips_inventory_names(snapshots, wips_macs):
    """Unique names within a current WLC inventory for its raw status rollup."""
    out = {}
    for snapshot in snapshots:
        counts = Counter(row.get("name") for row in snapshot.inventory)
        out[snapshot.controller] = {
            row["name"] for row in snapshot.inventory
            if row.get("name") and counts[row["name"]] == 1
            and (row.get("mac") in wips_macs or is_wips_model(row.get("model")))
        }
    return out


def wips_inventory_keys(snapshot):
    """Positive local inventory evidence even when a wired MAC was omitted."""
    keys = Counter((row.get("name"), row.get("ip")) for row in snapshot.inventory)
    return {
        (row["name"], row["ip"]) for row in snapshot.inventory
        if row.get("name") and row.get("ip") and keys[(row["name"], row["ip"])] == 1
        and is_wips_model(row.get("model"))
    }
