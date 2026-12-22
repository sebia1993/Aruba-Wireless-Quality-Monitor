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
    radio_bands = {}
    for row in cells:
        if (type(row) is not ImpactCell or type(row.radio) is not str or not 0 < len(row.radio) <= 256
                or type(row.ssid) is not str or not 0 < len(row.ssid) <= 256):
            continue
        key = row.radio, row.ssid
        state = row.state if row.context == context and row.band in ("2.4GHz","5GHz","6GHz") else "unmeasured"
        if state not in ("suspected","normal"):
            state = "unmeasured"
        else:
            radio_bands.setdefault(row.radio,set()).add(row.band)
        clients = row.clients if state == "suspected" and type(row.clients) is frozenset and all(
            type(token) is str and token for token in row.clients) else None
        item = (row.radio,row.band,row.ssid,state,clients)
        if key in rows:
            prior = rows[key]
            if item != prior:
                item = (row.radio,"",row.ssid,"unmeasured",None)
        rows[key] = item

    conflicted = {radio for radio,bands in radio_bands.items() if len(bands) != 1}
    bad = [r for r in rows.values() if r[3]=="suspected" and r[0] not in conflicted]
    controls = [r for r in rows.values() if r[3]=="normal" and r[0] not in conflicted]
    unknown = len(rows)-len(bad)-len(controls)
    pattern = "insufficient"
    if shared_service:
        pattern = "shared_service"
    elif len(bad)>=2:
        radios, bands, ssids = ({r[index] for r in bad} for index in range(3))
        healthy_by_radio = {}
        for control in controls:
            if control[0] not in radios:
                healthy_by_radio.setdefault(control[0],set()).add(control[2])
        if (len(radios)==1 and len(bands)==1 and len(ssids)>=2
                and any(ssids <= healthy for healthy in healthy_by_radio.values())):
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


def packet_impact_projection(tracker, bindings, *, owner, ap, session, run, at, now, minimum, shared_service=False, shared_ssids=frozenset()):
    """Project one exact, already approved packet cohort onto an attested BSS roster.

    Call only under the optional runtime's result lock after current approval
    and BSS scope checks. Same run/time/session is required across cells.
    A positive comparator requires every measured attachment in the complete
    cell to show bilateral activity, not merely a BSS count or an idle client.
    No raw BSSID, packet counter, client token or session leaves this result.
    """
    from .hang_packets import PacketSample,PacketStalls
    if (type(tracker) is not PacketStalls or type(bindings) not in (tuple,list)
            or not 0<len(bindings)<=256 or any(type(x) is not str or not 0<len(x)<=256
                for x in (owner,ap,session,run)) or type(at) is not int or type(now) is not int
            or not 0<=now-at<=150 or type(minimum) is not int or not 1<=minimum<=10000):
        return None
    roster={};by_cell={}
    for binding in bindings:
        if (type(binding) is not tuple or len(binding)!=4
                or any(type(x) is not str or not 0<len(x)<=256 for x in binding)):
            return None
        radio,band,ssid,bssid=binding
        if band not in ("2.4GHz","5GHz","6GHz") or bssid in roster:
            return None
        roster[bssid]=(radio,band,ssid)
        by_cell.setdefault((radio,band,ssid),[]).append(bssid)
    rows=[]
    for (radio,band,ssid),bssids in sorted(by_cell.items()):
        states=[];affected=set()
        for bssid in bssids:
            key=(owner,ap,radio,bssid)
            cached=tracker.samples.get(key)
            if cached is None:
                states.append("unmeasured");continue
            _,table,qualified=cached
            if (type(table) is not PacketSample or table.session!=session or table.run!=run or table.utc!=at
                    or table.verified is not True or table.complete is not True
                    or (table.owner,table.ap,table.radio,table.bssid)!=key):
                states.append("unmeasured");continue
            current=tracker.open.get(key)
            if current is None and ssid in shared_ssids:
                current=tracker.shared.get(key)
            stopped={client for client,(intervals,first) in qualified.items()
                     if intervals>=3 and table.mono-first>=180}
            if (current is not None and not current.get("invalidated") and current["context"]==(session,bssid,table.counter_epoch)
                    and len(stopped)>=minimum and stopped<=current["clients"]):
                states.append("suspected")
                affected.update(client for client,_ in stopped)
            elif current is None and table.totals and tracker.activity_control(table,now=now)==len(table.totals):
                states.append("normal")
            else:
                states.append("unmeasured")
        state=("unmeasured" if "unmeasured" in states else "suspected" if "suspected" in states else "normal")
        rows.append(ImpactCell(radio,band,ssid,state,frozenset(affected) if state=="suspected" else None,"packet"))
    bad={r.ssid for r in rows if r.state=="suspected"}
    shared=bad & shared_ssids
    summary=summarize_impact(rows,context="packet",shared_service=bool(bad) and (shared_service is True or shared==bad))
    if shared and shared!=bad:
        summary.update(pattern="insufficient",affected_clients=None)
    return {"impact":summary,"cells":[{"radio":r.radio,"band":r.band,"ssid":r.ssid,"state":r.state}
                                      for r in rows]}
