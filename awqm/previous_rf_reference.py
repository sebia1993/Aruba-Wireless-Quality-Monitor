"""Nearest exact Radio-context comparison with an admitted historical interval."""
from itertools import islice

from .long_history_cache import comparison_window
from .model import number

MAX_BASELINE_ROWS = 240
_IDENTITY = ("radio_id", "controller", "source", "band", "channel", "epoch")
_METRICS = {"utilization": (0, 100), "interference": (0, 100), "noise": (-130, 0)}


def _identity(row):
    fields = tuple(row.get(name) for name in _IDENTITY)
    radio, controller, source, band, channel, epoch = fields
    if (not all(isinstance(value, str) and value for value in (radio, controller, epoch))
            or len(radio) > 192 or len(controller) > 64 or len(epoch) > 192
            or source != "aos8-cli-unvalidated" or band not in ("2.4GHz", "5GHz", "6GHz")
            or type(channel) is not int or not 1 <= channel <= 233):
        return None
    return fields


def _metrics(row):
    if row.get("complete") is not True:
        return None
    values = {metric: number(row.get(metric), *bounds) for metric, bounds in _METRICS.items()}
    if any(value is None for value in values.values()):
        return None
    clients = row.get("clients")
    if type(clients) is int and 0 <= clients <= 2**53 - 1:
        values["clients"] = clients
    return values


def compare_previous_rf(current, rows, *, previous_weekday=False):
    """Compare one coherent sample, not independent maxima or mixed contexts."""
    if not isinstance(current, dict):
        return {"status": "current_unavailable"}
    identity, values = _identity(current), _metrics(current)
    if identity is None or values is None:
        return {"status": "current_unavailable"}
    try:
        low, target, end = comparison_window(current.get("observed_at"), previous_weekday=previous_weekday)
    except ValueError:
        return {"status": "current_unavailable"}
    baseline = {"status": "no_comparable_observation", "target_at": target}
    best = None
    prior_samples = {}
    for i, row in enumerate(islice(rows, MAX_BASELINE_ROWS+1)):
        if i == MAX_BASELINE_ROWS:
            return {**baseline, "status": "bounded"}
        if not isinstance(row, dict) or _identity(row) != identity:
            continue
        at = row.get("observed_at")
        prior = _metrics(row)
        if type(at) is not int or not low <= at < end or prior is None:
            continue
        if at in prior_samples and prior_samples[at] != prior:
            return {**baseline, "status": "inconsistent"}
        prior_samples[at] = prior
        rank = (abs(target-at), at)
        if best is None or rank < best:
            best = rank
    if best is None:
        return baseline
    previous = prior_samples[best[1]]
    metrics = {key: {"current": value, "previous": previous[key], "delta": round(value-previous[key], 3)}
               for key, value in values.items() if key in previous}
    return {"status": "observed", "target_at": target, "current_at": current["observed_at"],
            "baseline_at": best[1], "metrics": metrics}
