"""Shared read-only Cluster RF service layer for Desktop, Service, UI, and exports.

Every view (Overview, NOC, Live Observations Radio tab, Radio Detail, Excel, HTML)
reads from this single server-side layer so masking, group boundaries, and metrics
stay strictly aligned across hosts and roles.
"""
from datetime import datetime, timedelta, timezone
import re
import sqlite3

from .cluster import MEMBERSHIP_MAX_AGE
from .model import number
from .reporting import resolution_label
from .rf_metrics import RF_EXPORT_ROW_CAP
from .rf_reports import SOURCE_LABELS, csv_report, html_report, xlsx_report
from .rf_store import RFStore

KST = timezone(timedelta(hours=9))
_UUID_RE = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}", re.I)
_TOKEN_RE = re.compile(r"[0-9a-f]{32}")
PRESET_SECONDS = {
    "live": 900,
    "1h": 3600,
    "24h": 86400,
    "7d": 7 * 86400,
    "30d": 30 * 86400,
}
ALLOWED_TOP = (10, 20, 50, 100)
ALLOWED_ORDER = ("max", "mean", "p95", "current")
ALLOWED_BANDS = ("5GHz", "2.4GHz")
MAX_CUSTOM_SPAN = 366 * 86400


def _clean_num(value):
    if isinstance(value, float):
        rounded = round(value, 2)
        return int(rounded) if rounded.is_integer() else rounded
    return value


def _kst_str(ts):
    if ts is None:
        return None
    return datetime.fromtimestamp(ts, KST).strftime("%Y-%m-%d %H:%M:%S")


def _validate_group_id(group):
    if not isinstance(group, str) or not _UUID_RE.fullmatch(group):
        raise ValueError("invalid RF group id")
    return group


def _resolve_window(view, preset="24h", start=None, end=None):
    now = int(view.clock())
    if preset not in (*PRESET_SECONDS, "custom"):
        raise ValueError("invalid RF window preset")
    if preset == "custom":
        if start is None or end is None:
            raise ValueError("custom RF range requires start and end")
        try:
            s_int = int(start)
            e_int = int(end)
        except (TypeError, ValueError):
            raise ValueError("invalid custom RF timestamps") from None
        if s_int < 0 or e_int <= s_int or e_int - s_int > MAX_CUSTOM_SPAN or e_int > now + 120:
            raise ValueError("invalid custom RF range")
        return s_int, e_int, "custom"
    span = PRESET_SECONDS[preset]
    e_int = now + 1
    s_int = max(0, e_int - span)
    return s_int, e_int, preset


def _match_display_group(member_slots, display_groups, display_group_error, registered_slots):
    if display_group_error or not display_groups or not member_slots:
        return None
    def key_and_name(slot):
        value=display_groups.get(slot)
        if isinstance(value,str) and value:
            return value,value
        if isinstance(value,dict) and value.get("type")=="cluster":
            key,name=value.get("id"),value.get("name")
            if isinstance(key,str) and key and isinstance(name,str) and name:
                return key,name
        return None,None
    group_keys={key_and_name(slot) for slot in member_slots}
    if len(group_keys)!=1:
        return None
    key,name=next(iter(group_keys))
    if not key:
        return None
    # Never apply a display label that spans a different confirmed group.
    outside=set(registered_slots or ())-set(member_slots)
    return None if any(key_and_name(slot)[0]==key for slot in outside) else name


def _radio_display_labels(view, catalog, radio_ids, band):
    """Build non-secret human display labels for Radios, disambiguating duplicate names."""
    base = {}
    counts = {}
    for rid in radio_ids:
        tok = view.token(rid)
        cat = catalog.get(rid)
        if cat and cat.get("ap_name"):
            slot_part = f" (Slot {cat['radio_slot']})" if cat.get("radio_slot") is not None else ""
            text = f"{cat['ap_name']} · {band}{slot_part}"
        else:
            resolved = view.resolve_radio(tok)
            if resolved:
                text = resolved[1]
            else:
                text = f"Radio {tok[:8]} · {band}"
        base[rid] = text
        counts[text] = counts.get(text, 0) + 1
    result = {}
    for rid in radio_ids:
        tok = view.token(rid)
        text = base[rid]
        if counts[text] > 1:
            text = f"{text} #{tok[:6]}"
        result[rid] = text
    return result


def _resolve_group_radio(view, rf, group, radio_token):
    """Resolve an opaque radio token strictly inside one confirmed RF group."""
    if not isinstance(radio_token, str) or not _TOKEN_RE.fullmatch(radio_token):
        raise ValueError("invalid RF radio token")
    catalog = rf.radio_catalog(group)
    for rid in catalog:
        if view.token(rid) == radio_token:
            return rid
    if rf._exists():
        with rf._read_db() as db:
            if rf._available(db):
                for (rid,) in db.execute("SELECT DISTINCT radio FROM rf_raw_v1 WHERE group_id=?", (group,)):
                    if view.token(rid) == radio_token:
                        return rid
                if rf._has_table(db, "rf_rollup_summary_v1"):
                    from .rf_rollup import Rollups
                    from .rf_history import RawHistory
                    rollups = Rollups(RawHistory(db, initialize=False), initialize=False)
                    for (blob,) in db.execute(
                        "SELECT summary FROM rf_rollup_summary_v1 WHERE group_id=? ORDER BY step DESC, bucket_at DESC LIMIT 64",
                        (group,),
                    ):
                        obj = rollups._unpack_summary(blob)
                        for rid in obj.get("radios") or ():
                            if view.token(rid) == radio_token:
                                return rid
    raise LookupError("unknown_rf_radio")


def _format_metric_block(m, slot_map):
    if not isinstance(m, dict):
        return {"count": 0, "current": None, "max": None, "mean": None, "p95": None, "peak": None}
    peak = m.get("peak")
    peak_out = None
    if isinstance(peak, dict):
        peer = peak.get("peer")
        peer_out = None
        if isinstance(peer, dict):
            peer_out = {
                "value": _clean_num(peer.get("value")),
                "at": peer.get("at"),
                "at_kst": _kst_str(peer.get("at")),
                "source": peer.get("source"),
                "source_label": SOURCE_LABELS.get(peer.get("source"), peer.get("source")),
            }
        ctrl_gen = peak.get("controller")
        peak_out = {
            "at": peak.get("at"),
            "at_kst": _kst_str(peak.get("at")),
            "channel": peak.get("channel"),
            "controller": slot_map.get(ctrl_gen, ctrl_gen) if ctrl_gen is not None else None,
            "source": peak.get("source"),
            "source_label": SOURCE_LABELS.get(peak.get("source"), peak.get("source")),
            "peer": peer_out,
        }
    return {
        "count": m.get("count", 0),
        "current": _clean_num(m.get("current")),
        "max": _clean_num(m.get("max")),
        "mean": _clean_num(m.get("mean")),
        "p95": _clean_num(m.get("p95")),
        "peak": peak_out,
    }


def _group_permitted(scope, group):
    if scope is None:
        return True
    # A group aggregate with an unknown/forbidden member cannot be narrowed after aggregation.
    members = set(group["member_slots"])
    return (bool(members & scope.slots) and members <= set(scope.primary)
            and (not scope.observed or scope.observed == group["group"]))


def list_rf_groups(view, *, display_groups=None, display_group_error=False,
                   controller_status=(), registered_controllers=None, band="5GHz", window=86400,
                   current_enabled=None):
    """List confirmed RF group diagnostics and current/24-hour metrics for one band."""
    if band not in ALLOWED_BANDS:
        raise ValueError("invalid RF band")
    rf = RFStore(view.store)
    now = int(view.clock())
    published_at = view.meta.get("published_at") if isinstance(getattr(view, "meta", None), dict) else None
    try:
        details, disc, slot_map = rf.overview_snapshot()
    except (sqlite3.OperationalError, OSError):
        details, disc, slot_map = [], {}, {}
    reg_list = list(dict.fromkeys(
        registered_controllers if registered_controllers is not None
        else (
            *(s.get("id") or s.get("controller") for s in controller_status if isinstance(s, dict) and (s.get("id") or s.get("controller"))),
            *disc.keys(),
        )
    ))
    reg_set = set(reg_list)
    selection = getattr(view, "observation_scope", None)
    if selection:
        details = [g for g in details if _group_permitted(selection, g)
                   and set(g["member_slots"]) <= selection.slots]
    confirmed_slots = set()
    for g in details:
        confirmed_slots.update(g["member_slots"])

    if current_enabled is None:
        current_enabled = bool(view.page().get("available"))
    groups_out = []
    start = max(0, now + 1 - window)
    end = now + 1
    all_gids = {g["group"] for g in details}
    for g in details:
        gid = g["group"]
        members = g["member_slots"]
        dname = _match_display_group(members, display_groups, display_group_error, reg_set)
        stale = not (g["last_at"] <= now <= g["last_at"] + MEMBERSHIP_MAX_AGE)
        unreg_peers = max((disc.get(s, {}).get("unregistered_peers", 0) for s in members), default=0)
        member_states = [
            {
                "slot": s,
                "state": disc.get(s, {}).get("state", "unknown"),
                "reason": disc.get(s, {}).get("reason", "membership_missing"),
                "observed_at": disc.get(s, {}).get("observed_at"),
            }
            for s in members
        ]
        withhold_reasons = []
        if stale:
            withhold_reasons.append("membership_stale")
        if unreg_peers > 0:
            withhold_reasons.append("unregistered_cluster_peers")
        for ms in member_states:
            if ms["state"] != "confirmed" and ms["reason"] not in withhold_reasons:
                withhold_reasons.append(ms["reason"])

        top_util = None
        top_clients = None
        group_client_peak = None
        current = {}
        peak_interference = None
        observed_members = 0
        catalog = None
        try:
            ranked = rf.rank(
                group=gid, allowed_groups=all_gids, band=band, start=start, end=end,
                top=10, order="max", max_step=86400, expected_members=len(members), include_meta=True,
                historical_members=True,
            )
            obs_slots = {slot_map.get(c, c) for c in ranked.get("controllers_observed") or ()}
            observed_members = len(obs_slots & set(members)) if members else len(obs_slots)
            catalog = rf.radio_catalog(gid)
            top_rids = []
            if ranked["utilization"]:
                top_rids.append(ranked["utilization"][0]["radio"])
            if ranked["clients"]:
                top_rids.append(ranked["clients"][0]["radio"])
            labels = _radio_display_labels(view, catalog, top_rids, band)
            if ranked["utilization"]:
                u0 = ranked["utilization"][0]
                ub = _format_metric_block(u0["utilization"], slot_map)
                top_util = {
                    "radio_token": view.token(u0["radio"]),
                    "display_name": labels[u0["radio"]],
                    "max": ub["max"],
                    "at": ub["peak"]["at"] if ub["peak"] else None,
                    "at_kst": ub["peak"]["at_kst"] if ub["peak"] else None,
                    "channel": ub["peak"]["channel"] if ub["peak"] else None,
                    "controller": ub["peak"]["controller"] if ub["peak"] else None,
                }
            if ranked["clients"]:
                c0 = ranked["clients"][0]
                cb = _format_metric_block(c0["clients"], slot_map)
                top_clients = {
                    "radio_token": view.token(c0["radio"]),
                    "display_name": labels[c0["radio"]],
                    "max": cb["max"],
                    "at": cb["peak"]["at"] if cb["peak"] else None,
                    "at_kst": cb["peak"]["at_kst"] if cb["peak"] else None,
                    "channel": cb["peak"]["channel"] if cb["peak"] else None,
                    "controller": cb["peak"]["controller"] if cb["peak"] else None,
                }
            group_client_peak = ranked.get("group_client_peak")
            if isinstance(group_client_peak, dict):
                group_client_peak = {
                    **group_client_peak,
                    "at_kst": _kst_str(group_client_peak.get("at")),
                    "partial_at_kst": _kst_str(group_client_peak.get("partial_at")),
                }
        except (ValueError, KeyError, sqlite3.OperationalError, OSError):
            pass
        try:
            points = rf.board_metrics(group=gid,band=band,now=now,window=window,
                                      current_enabled=bool(current_enabled and not withhold_reasons))
            radios = [v["radio"] for v in points.values() if isinstance(v, dict) and "radio" in v]
            if radios:
                labels = _radio_display_labels(view, catalog if catalog is not None else rf.radio_catalog(gid),
                                               list(dict.fromkeys(radios)), band)
            else:
                labels = {}
            def rf_point(point):
                if point is None:
                    return None
                out = {"value":point["value"], "at":point["at"], "at_kst":_kst_str(point["at"])}
                if "radio" in point:
                    out.update(radio_token=view.token(point["radio"]), display_name=labels[point["radio"]],
                               channel=point["channel"], controller=slot_map.get(point["generation"]))
                else:
                    out["members"] = point["members"]
                return out
            current = {name:rf_point(point) for name,point in points.items() if name not in {"peak_interference", "channels"}}
            peak_interference = rf_point(points["peak_interference"])
        except (ValueError, KeyError, sqlite3.OperationalError, OSError):
            pass

        groups_out.append({
            "group": gid,
            "label": dname or g["label"],
            "confirmed_label": g["label"],
            "display_group_name": dname,
            "display_group_applied": bool(dname),
            "confirmed_members": len(members),
            "observed_members": observed_members,
            "registered_controllers": len(reg_list),
            "member_slots": list(members),
            "member_states": member_states,
            "unregistered_peers": unreg_peers,
            "last_confirmed_at": g["last_at"],
            "last_confirmed_kst": _kst_str(g["last_at"]),
            "last_sample_at": g["last_sample_at"],
            "last_sample_kst": _kst_str(g["last_sample_at"]),
            "first_sample_at": g["first_sample_at"],
            "published_at": published_at,
            "published_kst": _kst_str(published_at),
            "stale": stale,
            "withhold_reasons": withhold_reasons,
            "summary_band": band,
            "summary_window_seconds": window,
            "current": current,
            "top_interference": peak_interference,
            "top_utilization": top_util,
            "top_clients": top_clients,
            "group_client_peak": group_client_peak,
        })

    unconfirmed = []
    for slot in reg_list:
        if slot in confirmed_slots:
            continue
        info = disc.get(slot, {})
        unconfirmed.append({
            "slot": slot,
            "state": info.get("state", "unconfirmed"),
            "reason": info.get("reason", "membership_missing"),
            "unregistered_peers": info.get("unregistered_peers", 0),
            "observed_at": info.get("observed_at"),
            "observed_kst": _kst_str(info.get("observed_at")),
        })

    return {
        "groups": groups_out,
        "group_count": len(groups_out),
        "registered_controllers": len(reg_list),
        "unconfirmed_controllers": unconfirmed,
        "display_group_error": bool(display_group_error),
        "published_at": published_at,
        "published_kst": _kst_str(published_at),
        "timezone": "Asia/Seoul",
        "location_filter_available": False,
        "field_validated": False,
    }


def query_rf_rankings(view, *, group, band="5GHz", preset="24h", start=None, end=None,
                      top=10, order="max", controller="", channel="", location="",
                      threshold=75, display_groups=None, display_group_error=False,
                      controller_status=(), registered_controllers=None,
                      role="operator", source="service", export_scope=None, business_hours=False):
    """Authoritative single-group RF ranking query shared by UI and exports."""
    gid = _validate_group_id(group)
    if band not in ALLOWED_BANDS:
        raise ValueError("invalid RF band")
    try:
        top_int = int(top)
    except (TypeError, ValueError):
        raise ValueError("invalid RF top limit") from None
    if top_int not in ALLOWED_TOP:
        raise ValueError("invalid RF top limit")
    if export_scope not in (None, "filtered", "all"):
        raise ValueError("invalid RF export scope")
    if export_scope == "all":
        top_int = RF_EXPORT_ROW_CAP+1
        if getattr(view, "observation_scope", None) is None:
            controller = ""
        channel = location = ""
    order_str = order or "max"
    if order_str not in ALLOWED_ORDER:
        raise ValueError("invalid RF sort order")
    if export_scope == "all":
        # An expired current value must not exclude a measured historical Radio.
        order_str = "max"
    try:
        thresh_val = float(threshold)
        if thresh_val.is_integer():
            thresh_val = int(thresh_val)
    except (TypeError, ValueError):
        raise ValueError("invalid RF threshold") from None
    if number(thresh_val, 0, 100) is None:
        raise ValueError("invalid RF threshold")
    if location:
        raise ValueError("location filter unavailable")

    ch_val = None
    if channel not in ("", None):
        try:
            ch_val = int(channel)
        except (TypeError, ValueError):
            raise ValueError("invalid RF channel") from None
        if not 1 <= ch_val <= 233:
            raise ValueError("invalid RF channel")

    s_int, e_int, resolved_preset = _resolve_window(view, preset=preset, start=start, end=end)
    if type(business_hours) is not bool or business_hours and e_int-s_int>30*86400:
        raise ValueError("invalid RF business hours range")
    rf = RFStore(view.store)
    details = rf.group_details()
    ginfo = next((g for g in details if g["group"] == gid), None)
    selection = getattr(view, "observation_scope", None)
    if ginfo is None or not _group_permitted(selection, ginfo):
        raise ValueError("RF group unavailable")

    ctrl_gens = None
    ctrl_filter_slot = ""
    if controller not in ("", None):
        if not isinstance(controller, str) or len(controller) > 64:
            raise ValueError("invalid RF controller filter")
        matched_gens = rf.slot_generations(gid, controller, s_int, e_int)
        if not matched_gens:
            # Also check current member slots for a valid member that simply had 0 rows in window.
            if controller not in ginfo["member_slots"]:
                raise ValueError("controller not in RF group")
            slot_map = rf.controller_slots()
            matched_gens = tuple(gen for gen in ginfo["member_generations"] if slot_map.get(gen, gen) == controller)
        if not matched_gens:
            raise ValueError("controller not in RF group")
        ctrl_gens = matched_gens
        ctrl_filter_slot = controller

    if selection:
        mapping = rf.controller_slots()
        ctrl_gens = tuple(gen for gen in ginfo["member_generations"]
                          if mapping.get(gen, gen) in selection.slots and (not controller or mapping.get(gen, gen) == controller))
        if not ctrl_gens:
            raise ValueError("RF member unavailable")
        ginfo = {**ginfo, "member_slots": [s for s in ginfo["member_slots"] if s in selection.slots]}
    expected_members = len(ginfo["member_slots"])
    max_step = 300 if (e_int - s_int) <= 3600 else 86400
    raw_ranked = rf.rank(
        group=gid, allowed_groups={gid}, band=band, start=s_int, end=e_int,
        top=top_int, order=order_str, controller=ctrl_gens, channel=ch_val,
        threshold=thresh_val, max_step=max_step, expected_members=expected_members,
        include_meta=True, historical_members=(not ctrl_gens and ch_val is None), business_hours=business_hours,
    )

    slot_map = rf.controller_slots()
    catalog = rf.radio_catalog(gid)
    if selection:
        catalog = {rid: item for rid, item in catalog.items() if item["last_slot"] in selection.slots}
    disc = rf.discovery_states()
    now = int(view.clock())
    # Interference provides exact retained raw mean/max. p95 has no supplemental rollup;
    # the UI explicitly labels the fallback and never claims a p95 value.
    intr_order = "max" if order_str=="p95" else order_str
    try:
        intr_rows=rf.interference_rank(group=gid,band=band,start=s_int,end=e_int,now=now,
                                       top=top_int,order=intr_order,controllers=ctrl_gens,channel=ch_val,business_hours=business_hours)
    except (sqlite3.OperationalError,OSError):
        if export_scope == "all":
            raise ValueError("RF export incomplete") from None
        intr_rows=[]
    if export_scope == "all" and (raw_ranked.get("boundary_reason") or
            any(len(rows)>RF_EXPORT_ROW_CAP for rows in (raw_ranked["utilization"], raw_ranked["clients"],intr_rows))):
        raise ValueError("RF export exceeds complete scope or retention coverage")
    all_rids = list(dict.fromkeys(
        [r["radio"] for r in raw_ranked["utilization"]] + [r["radio"] for r in raw_ranked["clients"]]
        + [r["radio"] for r in intr_rows]
    ))
    display_labels = _radio_display_labels(view, catalog, all_rids, band)

    def _project_rows(items):
        out = []
        for idx, item in enumerate(items, 1):
            rid = item["radio"]
            tok = view.token(rid)
            cat = catalog.get(rid) or {}
            out.append({
                "rank": idx,
                "radio": tok,
                "radio_token": tok,
                "display_name": display_labels[rid],
                "ap_name": cat.get("ap_name") or display_labels[rid].split(" · ", 1)[0],
                "radio_slot": cat.get("radio_slot"),
                "utilization": _format_metric_block(item["utilization"], slot_map),
                "clients": _format_metric_block(item["clients"], slot_map),
                "observed_seconds": item.get("observed_seconds", 0),
                "congested_seconds": item.get("congested_seconds", 0),
            })
        return out

    obs_slots = sorted({slot_map.get(c, c) for c in raw_ranked.get("controllers_observed") or ()
                        if selection is None or c in ctrl_gens})
    member_set = set(ginfo["member_slots"])
    observed_in_group = len(set(obs_slots) & member_set) if member_set else len(obs_slots)
    now = int(view.clock())
    stale = not (ginfo["last_at"] <= now <= ginfo["last_at"] + MEMBERSHIP_MAX_AGE)
    unreg_peers = max((disc.get(s, {}).get("unregistered_peers", 0) for s in ginfo["member_slots"]), default=0)
    withhold_reasons = []
    if stale:
        withhold_reasons.append("membership_stale")
    if unreg_peers > 0:
        withhold_reasons.append("unregistered_cluster_peers")
    for s in ginfo["member_slots"]:
        st = disc.get(s, {})
        if st.get("state") and st["state"] != "confirmed":
            reason = st.get("reason") or st["state"]
            if reason not in withhold_reasons:
                withhold_reasons.append(reason)
    try:
        current_channels = rf.board_metrics(
            group=gid,band=band,now=now,window=0,
            current_enabled=bool(not withhold_reasons and view.page(size=1).get("available"))
        )["channels"]
    except (ValueError,sqlite3.OperationalError,OSError):
        current_channels=[]
    if selection and ctrl_filter_slot:
        current_channels = []  # The group-wide live channel distribution is not a per-WLC metric.
    if raw_ranked.get("boundary_reason"):
        withhold_reasons.append(raw_ranked["boundary_reason"])

    reg_slots = registered_controllers if registered_controllers is not None else [
        s.get("id") or s.get("controller") for s in controller_status if isinstance(s, dict)
    ]
    dname = _match_display_group(ginfo["member_slots"], display_groups, display_group_error, reg_slots)
    published_at = view.meta.get("published_at") if isinstance(getattr(view, "meta", None), dict) else None
    gcp = raw_ranked.get("group_client_peak") or {}
    gcp_out = {
        **gcp,
        "at_kst": _kst_str(gcp.get("at")),
        "partial_at_kst": _kst_str(gcp.get("partial_at")),
    }

    return {
        "group": gid,
        "label": dname or ginfo["label"],
        "confirmed_label": ginfo["label"],
        "display_group_name": dname,
        "display_group_applied": bool(dname),
        "display_group_error": bool(display_group_error),
        "band": band,
        "preset": resolved_preset,
        "start": s_int,
        "end": e_int,
        "start_kst": _kst_str(s_int),
        "end_kst": _kst_str(e_int),
        "timezone": "Asia/Seoul",
        "top": top_int,
        "export_scope": export_scope,
        "business_hours": business_hours,
        "order": order_str,
        "threshold": thresh_val,
        "controller": ctrl_filter_slot,
        "channel": ch_val,
        "location_filter_available": False,
        "member_slots": list(ginfo["member_slots"]),
        "channels": list(raw_ranked.get("channels") or ()),
        "resolution": raw_ranked.get("resolution", "raw"),
        "analyzed_radios": raw_ranked.get("analyzed_radios", 0),
        "boundary_reason": raw_ranked.get("boundary_reason"),
        "available_range": raw_ranked.get("available_range"),
        "coverage": {
            "members": expected_members,
            "observed_members": observed_in_group,
            "observed_slots": obs_slots,
            "registered_controllers": len(set(reg_slots)) if reg_slots else expected_members,
            "unregistered_peers": unreg_peers,
            "last_confirmed_at": ginfo["last_at"],
            "last_confirmed_kst": _kst_str(ginfo["last_at"]),
            "published_at": published_at,
            "published_kst": _kst_str(published_at),
            "stale": stale,
            "withhold_reasons": withhold_reasons,
        },
        "group_client_peak": gcp_out,
        "utilization": _project_rows(raw_ranked["utilization"]),
        "current_channels": current_channels,
        "interference": [{
            "rank":i, "radio":view.token(r["radio"]), "radio_token":view.token(r["radio"]),
            "display_name":display_labels[r["radio"]],
            "interference":_format_metric_block(r["metric"],slot_map),
            "first_at":r["first_at"],"last_at":r["last_at"],
        } for i,r in enumerate(intr_rows,1)],
        "interference_order":intr_order,
        "interference_resolution":"retained_raw_only",
        "clients": _project_rows(raw_ranked["clients"]),
        "field_validated": False,
        "source": source,
        "role": role,
    }


def query_rf_radio_detail(view, *, group, radio_token, band="5GHz", preset="24h",
                          start=None, end=None, threshold=75,
                          display_groups=None, display_group_error=False,
                          registered_controllers=None, role="operator", source="service"):
    """Single-group physical Radio detail with dual-track series, gaps, and transitions."""
    gid = _validate_group_id(group)
    if band not in ALLOWED_BANDS:
        raise ValueError("invalid RF band")
    try:
        thresh_val = float(threshold)
        if thresh_val.is_integer():
            thresh_val = int(thresh_val)
    except (TypeError, ValueError):
        raise ValueError("invalid RF threshold") from None
    if number(thresh_val, 0, 100) is None:
        raise ValueError("invalid RF threshold")
    s_int, e_int, resolved_preset = _resolve_window(view, preset=preset, start=start, end=end)
    rf = RFStore(view.store)
    details = rf.group_details()
    ginfo = next((g for g in details if g["group"] == gid), None)
    selection = getattr(view, "observation_scope", None)
    if ginfo is None or not _group_permitted(selection, ginfo):
        raise ValueError("RF group unavailable")

    rid = _resolve_group_radio(view, rf, gid, radio_token)
    detail = rf.radio_detail(
        group=gid, allowed_groups={gid}, radio=rid, band=band, start=s_int, end=e_int, threshold=thresh_val,
        allowed_slots=selection.slots if selection else None
    )
    slot_map = rf.controller_slots()
    catalog = rf.radio_catalog(gid)
    if selection:
        catalog = {rid: item for rid, item in catalog.items() if item["last_slot"] in selection.slots}
    labels = _radio_display_labels(view, catalog, [rid], band)
    dname = _match_display_group(ginfo["member_slots"], display_groups, display_group_error, registered_controllers)
    summary_raw = detail["summary"]
    cat = detail.get("catalog") or {}
    return {
        "group": gid,
        "label": dname or ginfo["label"],
        "confirmed_label": ginfo["label"],
        "display_group_name": dname,
        "band": band,
        "preset": resolved_preset,
        "start": s_int,
        "end": e_int,
        "start_kst": _kst_str(s_int),
        "end_kst": _kst_str(e_int),
        "timezone": "Asia/Seoul",
        "threshold": thresh_val,
        "radio_token": radio_token,
        "display_name": labels[rid],
        "ap_name": cat.get("ap_name") or labels[rid].split(" · ", 1)[0],
        "radio_slot": cat.get("radio_slot"),
        "last_controller": cat.get("last_slot"),
        "summary": {
            "utilization": _format_metric_block(summary_raw["utilization"], slot_map),
            "clients": _format_metric_block(summary_raw["clients"], slot_map),
            "observed_seconds": summary_raw.get("observed_seconds", 0),
            "congested_seconds": summary_raw.get("congested_seconds", 0),
        },
        "series": {
            "utilization": [
                {**pt, "value": _clean_num(pt["value"]), "at_kst": _kst_str(pt["at"]),
                 "source_label": SOURCE_LABELS.get(pt.get("source"), pt.get("source"))}
                for pt in detail["series"]["utilization"]
            ],
            "clients": [
                {**pt, "value": _clean_num(pt["value"]), "at_kst": _kst_str(pt["at"]),
                 "source_label": SOURCE_LABELS.get(pt.get("source"), pt.get("source"))}
                for pt in detail["series"]["clients"]
            ],
        },
        "gaps": [
            {**gap, "start_kst": _kst_str(gap["start"]), "end_kst": _kst_str(gap["end"])}
            for gap in detail["gaps"]
        ],
        "transitions": [
            {**tr, "at_kst": _kst_str(tr["at"])}
            for tr in detail["transitions"]
        ],
        "retired_notice": detail.get("retired_notice"),
        "field_validated": False,
        "source": source,
        "role": role,
    }


def render_rf_report(ranked, fmt):
    """Render report bytes from an already-computed query_rf_rankings dict."""
    if fmt not in ("xlsx", "html", "csv"):
        raise ValueError("unsupported RF export format")
    show_radios = {}
    for section in ("utilization", "clients", "interference"):
        for item in ranked.get(section,()):
            show_radios[item["radio"]] = item["display_name"]
    cov = ranked["coverage"]
    gcp = ranked.get("group_client_peak") or {}
    if gcp.get("status") == "complete" and gcp.get("max") is not None:
        gcp_text = f"{gcp['max']}대 ({gcp.get('at_kst') or '미확인'} · {gcp.get('observed_members')}/{gcp.get('expected_members')} WLC)"
    elif gcp.get("partial_max") is not None:
        gcp_text = f"부분 관측 최대 {gcp['partial_max']}대 ({gcp.get('partial_at_kst') or '미확인'} · {gcp.get('observed_members')}/{gcp.get('expected_members')} WLC · 전체 피크 미확정)"
    else:
        gcp_text = "미측정"
    export_scope = ranked.get("export_scope")
    extra_meta = [
        ("Top 기준", "행 상한 이내 전체 (정렬: "+ranked["order"]+")" if export_scope=="all" else
                     f"Top {ranked['top']} (정렬: {ranked['order']})"),
        ("멤버 WLC 필터", ranked["controller"] or "전체 멤버"),
        ("채널 필터", ranked["channel"] if ranked["channel"] is not None else "전체 채널"),
        ("자료 집계 간격", resolution_label(ranked.get("resolution"))),
        ("최근 멤버십 확인(KST)", cov.get("last_confirmed_kst") or "미확인"),
        ("최근 대시보드 게시(KST)", cov.get("published_kst") or "미확인"),
        ("그룹 동시 접속 단말 피크(M05)", gcp_text),
        ("미등록 클러스터 Peer", cov.get("unregistered_peers", 0)),
        ("결측·보류 사유", ", ".join(cov.get("withhold_reasons") or ()) or "없음"),
    ]
    if "interference" in ranked:
        extra_meta.append(("간섭률 순위", "보존된 원본 표본만 · 정렬: "+ranked.get("interference_order","max")))
    if ranked.get("business_hours"):
        extra_meta.append(("시간 필터","평일 08:00~17:00 KST"))
    if export_scope is not None:
        extra_meta.extend([
            ("내보내기 범위", "선택 그룹·대역·기간 전체" if export_scope=="all" else "현재 필터 결과만"),
            ("내보낸 행 수 (사용률 / 단말 / 간섭률)",
             " / ".join(str(len(ranked.get(metric,()))) for metric in ("utilization","clients","interference"))),
        ])
    renderer = {"xlsx":xlsx_report, "html":html_report, "csv":csv_report}[fmt]
    return renderer(
        ranked,
        label=ranked["label"],
        coverage=cov,
        show_radios=show_radios,
        extra_meta=extra_meta,
    )


def export_rf_report(view, fmt, **kwargs):
    """Render .xlsx or .html report strictly from the same ranked snapshot as the UI."""
    if fmt not in ("xlsx", "html"):
        raise ValueError("unsupported RF export format")
    ranked = query_rf_rankings(view, **kwargs)
    return render_rf_report(ranked, fmt)
