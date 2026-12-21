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


@dataclass(frozen=True, slots=True, repr=False)
class ImpactReceipt:
    physical_ap: str
    owner: str
    source: str
    generation: int
    at: int


@dataclass(frozen=True, slots=True, repr=False)
class ReceivedCell:
    receipt: ImpactReceipt
    observation: ImpactCell


def summarize_received_impact(rows, *, receipt, now, max_age, shared_service=False):
    """Adapt exact validated collection receipts, not a BSS counter or UI label.

    The caller must obtain receipts from its own observation store. A different
    receipt may mark a cell unmeasured, but can never prove a healthy control.
    A missing/stale target receipt cannot publish an impact classification.
    """
    def valid(r):
        return (type(r) is ImpactReceipt
                and all(type(key) is str and 0 < len(key) <= 256
                        for key in (r.physical_ap, r.owner, r.source))
                and type(r.generation) is int and r.generation > 0
                and type(r.at) is int and r.at > 0)

    context = "selected-receipt"
    if (not valid(receipt) or type(now) is not int or type(max_age) is not int
            or not 1 <= max_age <= 300 or not 0 <= now - receipt.at <= max_age
            or type(rows) not in (list, tuple) or len(rows) > 1024):
        return summarize_impact((), context=context)

    matched = []
    comparable = False
    for row in rows:
        if type(row) is not ReceivedCell or type(row.observation) is not ImpactCell:
            continue
        if valid(row.receipt) and row.receipt == receipt:
            item = row.observation
            state = item.state if item.context else "unmeasured"
            comparable |= state in ("suspected", "normal")
            matched.append(ImpactCell(item.radio, item.band, item.ssid, state, item.clients, context))
        else:
            item = row.observation
            matched.append(ImpactCell(item.radio, item.band, item.ssid, "unmeasured", None, context))
    return summarize_impact(matched, context=context,
                            shared_service=shared_service is True and comparable)
