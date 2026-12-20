"""Admission decisions for replacing an existing AP inventory polling slot."""
from math import isfinite

INVENTORY = "show ap database long"
MAX_REQUEST_AGE = 60
NEAR_SLOT = 45
MIN_ADVANCE_INTERVAL = 300


def advance_status(now, last, due, interval, recent, *, healthy, deadline):
    """No counterfactual read without recent successful data and a live deadline."""
    if not all(type(v) in (int, float) and isfinite(v)
               for v in (now, last, due, interval, deadline)):
        return "unavailable"
    if not 0 < deadline - now <= MAX_REQUEST_AGE:
        return "expired"
    if not healthy:
        return "protected"
    if now - recent < MIN_ADVANCE_INTERVAL:
        return "cooldown"
    if not 0 <= now - last <= interval + 60:
        return "stale"
    if now - last < max(120, interval / 5):
        return "minimum_gap"
    if due - now <= NEAR_SLOT:
        return "scheduled_soon"
    return "accepted"
