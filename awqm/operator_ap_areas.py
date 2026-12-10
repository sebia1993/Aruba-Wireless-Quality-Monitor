"""Read-only name-derived AP groupings; guesses never certify physical location."""
import re

from .model import number
from .radio_attention import INTERFERENCE_WATCH, UTILIZATION_WATCH

_AREA_RE = re.compile(
    r"(?:[A-Z][A-Z0-9]{0,14}-(?:[0-9]{1,3}F|B[0-9]{1,3}|RF)"
    r"|B[0-9]{1,3}-(?:LOBBY|HALL|EAST|WEST|NORTH|SOUTH)"
    r"|[0-9]{1,3}F|B[0-9]{1,3})-([0-9]{1,5})", re.ASCII)
AREA_ID = re.compile(r"[a-f0-9]{32}", re.ASCII)
AREA_LIMIT = 120


def area_prefix(name):
    if not isinstance(name, str) or len(name) > 64 or not name.isascii():
        return None
    canonical = name.strip().upper().replace("_", "-")
    return canonical.rsplit("-",1)[0] if _AREA_RE.fullmatch(canonical) else None


def ap_area(view, record):
    labels = {area_prefix(name) for name in record.get("observed_names") or (record["ap_name"],)}
    controllers = tuple(dict.fromkeys(record.get("controllers") or (record["controller"],)))
    if len(labels) != 1 or None in labels or len(controllers) != 1:
        return view.token("operator-area-other"), "기타 구역", ""
    label = next(iter(labels))
    site = record["physical_id"].split(":",1)[0]
    slot = controllers[0]
    return view.token("operator-area\0"+site+"\0"+slot+"\0"+label), label, slot


def _live_channel(row, band, channel, at=None):
    return (row.get("display_fresh") and row.get("freshness") == "observed"
            and row.get("band") == band and row.get("channel") == channel
            and (at is None or row.get("observed_at") == at))


def current_channel_rows(ap, band, channel, at=None):
    return [row for row in ap["_radios"] if _live_channel(row, band, channel, at)]


def area_groups(view, matched, records, selected, *, hidden, channel, channel_at):
    """Accurate counts over admitted APs before the page is cut."""
    areas, by_group = {}, {}
    for item in matched:
        record=records[item["id"]]
        ident, label, slot = ap_area(view, record)
        if channel is not None and (ident != selected or item["maintenance_id"] in hidden):
            continue
        group=areas.setdefault(ident,{"id":ident,"label":label,"controller":slot,
                                      "total":0,"attention":0,"measured":0})
        group["total"] += 1
        if item["maintenance_id"] not in hidden and item["operator_reading"].get("level"):
            group["measured"] += 1
            group["attention"] += item["operator_reading"]["level"] in ("watch","danger")
        by_group.setdefault(ident,[]).append(item)
    for group in areas.values():
        if not group["measured"]:
            group["attention"] = None
    ordered=sorted(areas.values(), key=lambda g: (not g["controller"], -(g["attention"] or 0),
                                                  g["label"],g["controller"],g["id"]))
    active=selected if selected in areas else (ordered[0]["id"] if ordered and channel is None else "")
    visible=ordered[:AREA_LIMIT]
    visible_ids={g["id"] for g in visible}
    for group in ordered:
        if group["id"] not in visible_ids and (group["id"]==active or not group["controller"]):
            visible.append(group)
    return ({"groups":visible,"selected":active,"scope_groups":len(ordered),
             "matched_total":sum(g["total"] for g in ordered),"channel":channel,"channel_at":channel_at},
            by_group.get(active, []))


def cochannel_reference(view, target, records, *, excluded, maintenance_id):
    """Corroborating same-cycle reuse only; never infer interference causation."""
    ident, label, slot = ap_area(view, target)
    if not slot or maintenance_id(view,target["physical_id"]) in excluded:
        return None
    peers=[ap for ap in records if ap["id"]!=target["id"] and ap_area(view,ap)[0]==ident
           and maintenance_id(view,ap["physical_id"]) not in excluded]
    if not peers:
        return None
    candidates = []
    for radio in target["_radios"]:
        band, ch, at = radio.get("band"), radio.get("channel"), radio.get("observed_at")
        if (band not in ("2.4GHz","5GHz","6GHz") or type(ch) is not int or not 1<=ch<=233
                or type(at) is not int or not _live_channel(radio,band,ch,at)):
            continue
        utilization = number(radio.get("utilization"), 0, 100)
        interference = number(radio.get("interference"), 0, 100)
        if not ((utilization is not None and utilization >= UTILIZATION_WATCH)
                or (interference is not None and interference >= INTERFERENCE_WATCH)):
            continue
        count=1+sum(any(_live_channel(row,band,ch,at) for row in ap["_radios"]) for ap in peers)
        if count >= 2:
            candidates.append((count, band, ch, at))
    if not candidates:
        return None
    count, band, channel, at = max(candidates)
    return {"area":ident,"label":label,"controller":slot,"band":band,"channel":channel,
            "count":count,"observed_at":at}
