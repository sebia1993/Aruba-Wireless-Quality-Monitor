"""Private T06 projection contract, not wired into a collector or API.

Collectors must construct receipts from their own accepted captures, never
from a browser payload, cache name, or a guessed collection-round identifier.
"""
from collections import namedtuple
from math import isfinite

from .aos8 import merge_association_tables
from .ap_client_surge import comparable_count_sources
from .ap_stability import comparable_active_scopes

# owner identifies the exact controller slot, authenticated host, session and
# generation. Only the claimed current Radio capture supplies radio_round.
Receipt = namedtuple("Receipt", ("owner", "round_id", "source"))


def scoped_client_evidence(inventory, active, association, *, owner, radio_round, radio_at,
                           now, physical_ap, radios):
    """Return numeric/redacted evidence for one trusted, current physical AP.

    `radios` contains canonical (Radio slot, band, client count) from a
    verified current Radio frame for this owner and physical AP. This pure
    helper cannot establish that provenance on behalf of the caller.
    """
    def result(state="unavailable", expected=None, clients=None):
        return {"state": state, "expected_radios": expected, "total_clients": clients}

    if (not isinstance(owner, tuple) or len(owner) != 4
            or any(not isinstance(x, str) or not x for x in owner[:3])
            or type(owner[3]) is not int or owner[3] < 0
            or not isinstance(radio_round, str) or not radio_round
            or type(radio_at) not in (int, float) or not isfinite(radio_at)
            or not isinstance(physical_ap, str)
            or not all(isinstance(frame, Receipt) and frame.owner == owner
                       for frame in (inventory, active, association))
            or active.round_id != radio_round or association.round_id != radio_round
            or not comparable_count_sources(inventory.source, active.source, association.source,
                                            owner[1], now)
            or not 0 <= now - radio_at <= 150):
        return result()

    scope = comparable_active_scopes(inventory.source.rows, active.source.rows, owner[1]).get(physical_ap)
    if scope is None:
        return result()
    (name, address, roster), active_count = scope
    expected = len(roster)
    operational = next((a for a in active.source.rows if a["name"] == name and a["ip"] == address), None)
    if operational is None or not isinstance(radios, (list, tuple)) or len(radios) != expected:
        return result(expected=expected)
    received = {}
    for item in radios:
        if (not isinstance(item, tuple) or len(item) != 3 or type(item[0]) is not int
                or item[0] < 0 or not isinstance(item[1], str) or type(item[2]) is not int
                or item[2] < 0 or item[0] in received):
            return result(expected=expected)
        received[item[0]] = item[1:]
    if received != {r["radio_id"]: (r["band"], r["clients"]) for r in operational["radios"]}:
        return result(expected=expected)
    measured, conflicts = merge_association_tables((association.source.rows,))
    if any(claim["ap_name"] == name for rows in conflicts.values() for claim in rows):
        return result(expected=expected)
    assoc_count = sum(claim["ap_name"] == name for claim in measured.values())
    if assoc_count != active_count:
        return result("mismatch", expected)
    return result("confirmed", expected, active_count)
