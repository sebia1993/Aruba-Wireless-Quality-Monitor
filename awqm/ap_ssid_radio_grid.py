"""Desktop-only SSID/Radio cross-reference from existing scoped observations."""
from collections import Counter, defaultdict
from datetime import datetime
import re


_BSSID = re.compile(r"(?:[0-9a-f]{2}:){5}[0-9a-f]{2}", re.ASCII)


def _axis(row):
    band, channel = row.get("band"), row.get("channel")
    if type(channel) is str and re.fullmatch(r"[0-9]{1,3}",channel,re.ASCII):
        channel = int(channel)
    if band not in ("2.4GHz","5GHz","6GHz") or type(channel) is not int or not 1<=channel<=233:
        return None
    return band,channel


def ssid_radio_grid(radios, bsses, slots, *, owner, source, current, now):
    """Observe intersections; never infer successful service or impacted clients.

    Inputs are already restricted to one verified physical AP by the caller.
    Individual BSS addresses never enter the output grid. “Unmeasured” does
    not mean absent, zero connections or a healthy/unhealthy SSID.
    """
    if source!="desktop" or current is not True or not owner or len(radios)>16 or len(bsses)>1024:
        return None
    slot = slots.get(owner,{})
    receipts = [entry for entry in slot.get("sources",()) if entry.get("command")=="show ap bss-table"]
    if slot.get("running") is not True or slot.get("stale") or len(receipts)!=1:
        return None
    receipt=receipts[0]
    at=receipt.get("last_success_at")
    if (receipt.get("status")!="parsed" or receipt.get("stale") or type(at) not in (float,int)
            or not 0<=now-at<=300):
        return None
    try:
        receipt_stamp = datetime.fromtimestamp(at).strftime("%Y-%m-%d %H:%M:%S")
    except (OverflowError, OSError, ValueError):
        return None
    descriptors=[]
    for radio in radios:
        axis=_axis(radio)
        rid=radio.get("id")
        seen=radio.get("observed_at")
        if (radio.get("controller")==owner and axis and isinstance(rid,str) and rid
                and radio.get("display_fresh") is True and radio.get("freshness")=="observed"
                and type(seen) in (int,float) and 0<=now-seen<=150 and abs(seen-at)<=150):
            descriptors.append((rid,axis))
    if not descriptors or len({rid for rid,_ in descriptors}) != len(descriptors):
        return None
    uses=Counter(axis for _,axis in descriptors)
    known=set()
    by_bss=defaultdict(set)
    previous=set()
    for bss in bsses:
        name=bss.get("ssid")
        mac=str(bss.get("bssid") or "").lower()
        stamp=bss.get("bss_at")
        axis=_axis(bss)
        count=bss.get("bss_clients")
        if (bss.get("controller")!=owner or not isinstance(name,str) or len(name)>128
                or not _BSSID.fullmatch(mac) or mac in ("00:00:00:00:00:00","ff:ff:ff:ff:ff:ff")
                or not axis or not isinstance(stamp,str) or not stamp):
            continue
        known.add(name)
        # A fresh controller receipt alone does not upgrade retained rows.
        # The table timestamp must agree at the available display precision.
        if stamp != receipt_stamp:
            previous.add((name,axis))
            continue
        by_bss[mac].add((name,axis,count if type(count) is int and 0<=count<=100000 else None))
    if not known or len(known)>64:
        return None
    cells=defaultdict(list)
    uncertain=previous.copy()
    for entries in by_bss.values():
        if len(entries)==1:
            name,axis,count=next(iter(entries))
            cells[name,axis].append(count)
        else:
            uncertain.update((name,axis) for name,axis,_ in entries)
    rows=[]
    for name in sorted(known,key=lambda name:(name.casefold(),name)):
        projected=[]
        for _,axis in descriptors:
            values=cells.get((name,axis),[])
            positive=uses[axis]==1 and (name,axis) not in uncertain and bool(values)
            projected.append(dict(status="observed" if positive else "unmeasured",
                bss_count=len(values) if positive else None,
                # One BSS counter is an observed count, not a deduplicated
                # total for a cell with multiple BSSIDs.
                connections=values[0] if positive and len(values)==1 else None))
        rows.append(dict(ssid=name,cells=projected))
    observed = sum(cell["status"] == "observed" for row in rows for cell in row["cells"])
    # This input is only inventory and BSS counters. In particular a
    # successful table receipt, or a measured zero, does not prove working
    # service or service degradation on that SSID/Radio.
    impact = dict(status="unconfirmed", reason="measurement_only",
                  observed_cells=observed, unmeasured_cells=len(rows)*len(descriptors)-observed,
                  normal_controls=None, affected_clients=None)
    return dict(radios=[dict(id=i,band=a[0],channel=a[1]) for i,a in descriptors],rows=rows,impact=impact)


def attach_packet_impact(grid, evidence, *, now, bss_at):
    """Attach only a matching private current packet cohort to the Desktop grid.

    The caller has already verified the physical AP, exact source receipt and
    current local owner. Reject differences rather than upgrade cached BSS rows.
    """
    if (type(grid) is not dict or type(evidence) is not dict or type(now) not in (int,float)
            or type(evidence.get("at")) is not int or not 0<=now-evidence["at"]<=150
            or type(bss_at) not in (int,float) or abs(bss_at-evidence["at"])>150):
        return grid
    rows=evidence.get("cells"); summary=evidence.get("impact")
    if type(rows) is not list or not 0<len(rows)<=256 or type(summary) is not dict:
        return grid
    known={}
    for row in rows:
        if type(row) is not dict or row.keys()!={"band","channel","ssid","state"}:
            return grid
        key=(row["band"],row["channel"],row["ssid"])
        if (row["band"] not in ("2.4GHz","5GHz","6GHz")
                or type(row["channel"]) is not int or type(row["ssid"]) is not str
                or row["state"] not in ("suspected","normal","unmeasured") or key in known):
            return grid
        known[key]=row["state"]
    observed={}
    for row in grid["rows"]:
        for radio,cell in zip(grid["radios"],row["cells"],strict=True):
            key=(radio["band"],radio["channel"],row["ssid"])
            if cell["status"]=="observed":
                if key in observed:return grid
                observed[key]=cell
    if set(known)!=set(observed):
        return grid
    normal=sum(s=="normal" for s in known.values())
    suspected=sum(s=="suspected" for s in known.values())
    unknown=len(known)-normal-suspected
    if (summary.get("normal_cells")!=normal or summary.get("suspected_cells")!=suspected
            or summary.get("unknown_cells")!=unknown or normal+suspected==0):
        return grid
    pattern=summary.get("pattern")
    if pattern not in ("radio_multiple_ssids","ssid_multiple_bands","insufficient","shared_service"):
        return grid
    affected=summary.get("affected_clients")
    if affected is not None and (type(affected) is not int or not 0<affected<=2560000
            or pattern not in ("radio_multiple_ssids","ssid_multiple_bands")):
        return grid
    for key,cell in observed.items():
        cell["packet_state"]=known[key]
    grid["impact"].update(status="suspected" if affected is not None else "unconfirmed",
        reason="verified_packet_comparison",pattern=pattern,normal_controls=normal,
        affected_clients=affected, packet_unmeasured_cells=unknown)
    return grid
