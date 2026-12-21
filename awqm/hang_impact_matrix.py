"""Conservative grouping for one AP's already validated, comparable observations.

Input assembly must bind an exact AP, owner, time and source receipt before
using this projection. A cached client count or an absent row is not evidence.
No raw identifiers or display labels leave the projection; this makes no
network requests and does not classify an outage or generate alerts.
"""
from dataclasses import dataclass


@dataclass(frozen=True, slots=True, repr=False)
class ImpactCell:
    radio: str
    band: str
    ssid: str
    state: str
    clients: frozenset[str] | None
    context: str


def summarize_impact(cells, *, context, shared_service=False):
    """Classify a comparable scope; preserve unknowns and deduplicate opaque clients."""
    if not context or type(context) is not str:
        raise ValueError("current evidence context required")
    rows = {}
    for row in cells:
        if type(row) is not ImpactCell or not row.radio or not row.ssid:
            continue
        key = row.radio, row.ssid
        state = row.state if row.context == context and row.band in ("2.4GHz","5GHz","6GHz") else "unmeasured"
        if state not in ("suspected","normal"):
            state = "unmeasured"
        clients = row.clients if state == "suspected" and type(row.clients) is frozenset and all(
            type(token) is str and token for token in row.clients) else None
        item = (row.radio,row.band,row.ssid,state,clients)
        if key in rows:
            prior = rows[key]
            if item != prior:
                item = (row.radio,"",row.ssid,"unmeasured",None)
        rows[key] = item

    bad = [r for r in rows.values() if r[3]=="suspected"]
    controls = [r for r in rows.values() if r[3]=="normal"]
    unknown = len(rows)-len(bad)-len(controls)
    pattern = "insufficient"
    if shared_service:
        pattern = "shared_service"
    elif len(bad)>=2:
        radios, bands, ssids = ({r[index] for r in bad} for index in range(3))
        if (len(radios)==1 and len(bands)==1 and len(ssids)>=2
                and any(c[0] not in radios and c[2] in ssids for c in controls)):
            pattern = "radio_multiple_ssids"
        elif (len(ssids)==1 and len(bands)>=2
              and {(r[0],r[1]) for r in bad} <= {(c[0],c[1]) for c in controls if c[2] not in ssids}):
            pattern = "ssid_multiple_bands"
    affected = None
    if pattern in ("radio_multiple_ssids","ssid_multiple_bands") and all(r[4] is not None for r in bad):
        affected = len(frozenset().union(*(r[4] for r in bad)))
    return {"pattern":pattern,"affected_clients":affected,"suspected_cells":len(bad),
            "normal_cells":len(controls),"unknown_cells":unknown}
