"""Object-centric read-only observation models for WLC, AP, Client, SSID/BSSID, and Diagnostics.

Shared across Desktop and authenticated Service hosts without triggering SSH,
weakening attestation/privacy boundaries, or merging unidentified source rows
into verified physical AP records.
"""
from collections import Counter, defaultdict
import re
import sqlite3

from .aos8 import MAC
from .ap_area_loss import APAreaLoss, safe_ap_loss_name
from .ap_stability import down_identity
from .ap_ssid_radio_grid import ssid_radio_grid, attach_packet_impact
from .ap_client_surge import APClientSurgeHistory, AP_MODEL
from .desktop_client_cohort import INCOMPATIBLE_MEASUREMENT
from .diagnostic_view import OBSERVATION_METRIC_SORTS, _BAND_ORDER, _quality_visible, operator_rf_delta, operator_rf_prior_normal, operator_rf_trend
from .observation_list import ap_search_terms, matches_ap, observed_page
from .observation_scope import in_window
from .model import number
from .operator_ap_areas import AREA_ID, AREA_LIMIT, ap_area, area_filter_chips, area_groups, area_prefix, cochannel_reference, current_channel_rows
from .operator_ap_weekly_stability import AP_STABILITY_AP_LIMIT, rank_weekly_stability
from .operator_event_timeline import TimelineEvent, TimelineSource, operator_event_timeline
from .rf_quality_policy import DEFAULT_RF_POLICY
from .radio_attention import evaluate_radio_observation_attention, reference_severity_rank, UTILIZATION_DANGER
from .radio_observation_status import classify_radio_row, evaluate_display_freshness
from .search_filters import ap_name_matcher, maintenance_id, maintenance_ids, band_matches, matches, validate_filters, query_channel


_RISK_RANK = {
    "PERSISTENT": 0,
    "DETECTED": 1,
    "WATCH": 2,
    "RECOVERING": 3,
    "NORMAL": 4,
    "RESOLVED": 5,
    "UNKNOWN": 6,
}
_ATTN_RANK = {
    "danger": 0,
    "watch": 1,
    "incomplete": 2,
    "normal_reference": 3,
    "unmeasured": 4,
    "unavailable": 5,
}
_OBS_RANK = {
    "observed": 0,
    "delayed": 1,
    "protection_withheld": 2,
    "failed": 3,
    "permission_denied": 4,
    "unidentified": 5,
    "storage_failed": 6,
    "publication_delayed": 7,
    "not_run": 8,
}
_POLICY_STATES = frozenset(_RISK_RANK)
_FRESHNESS_STATES = frozenset(("", "observed", "stale_or_unconfirmed"))


def _parse_page_args(page, size, *, default_size=50, limit=100):
    if type(page) is not int or not 1 <= page <= 10000:
        raise ValueError("invalid page")
    if type(size) is not int or not (1 <= size <= 100 or size == limit):
        raise ValueError("invalid page size")
    return page, size


def _validate_query(value, limit=128):
    if not isinstance(value, str) or len(value) > limit or any(ord(c) < 32 or ord(c) == 127 for c in value):
        raise ValueError("invalid query")
    return value.strip()


def _parse_optional_int(value):
    if isinstance(value, int) and not isinstance(value, bool):
        return value
    if isinstance(value, str) and re.fullmatch(r"[0-9]+", value.strip()):
        return int(value.strip())
    return None


def _wlc_load_for(load_section, controller):
    """Extract a single controller's load entry without merging distinct clusters or faking totals."""
    if not isinstance(load_section, dict):
        return None
    if load_section.get("data_source") == "cluster_load":
        if load_section.get("status") == "multi_cluster":
            for g in load_section.get("groups") or ():
                for r in g.get("rows") or ():
                    if r.get("controller") == controller:
                        return {
                            "data_source": "cluster_load",
                            "status": g.get("status"),
                            "group_id": g.get("group_id"),
                            "registration_scope": g.get("registration_scope"),
                            "active": r.get("active"),
                            "standby": r.get("standby"),
                            "active_share_percent": r.get("active_share_percent"),
                            "standby_share_percent": r.get("standby_share_percent"),
                            "observed_at": g.get("observed_at"),
                            "official": True,
                        }
        else:
            for r in load_section.get("rows") or ():
                if r.get("controller") == controller:
                    return {
                        "data_source": "cluster_load",
                        "status": load_section.get("status"),
                        "group_id": "cluster-1",
                        "registration_scope": load_section.get("registration_scope"),
                        "active": r.get("active"),
                        "standby": r.get("standby"),
                        "active_share_percent": r.get("active_share_percent"),
                        "standby_share_percent": r.get("standby_share_percent"),
                        "observed_at": load_section.get("observed_at"),
                        "official": True,
                    }
    fb = load_section.get("fallback")
    if isinstance(fb, dict) and fb.get("available"):
        for r in fb.get("rows") or ():
            if r.get("controller") == controller:
                return {
                    "data_source": "active_ap_fallback",
                    "status": "fallback_active_only",
                    "group_id": None,
                    "registration_scope": "verified_active_ap_owner_only",
                    "active": r.get("active"),
                    "standby": None,
                    "active_share_percent": r.get("active_share_percent"),
                    "standby_share_percent": None,
                    "observed_at": r.get("observed_at"),
                    "official": False,
                }
    return {
        "data_source": "unavailable",
        "status": load_section.get("status") or "unknown",
        "reason": load_section.get("reason") or "not_run",
        "group_id": None,
        "registration_scope": load_section.get("registration_scope") or "unknown",
        "active": None,
        "standby": None,
        "active_share_percent": None,
        "standby_share_percent": None,
        "observed_at": None,
        "official": False,
    }


def _wlc_attention_reasons(node, radio, *, paused):
    planned = node.get("planned_maintenance_seconds")
    if paused or type(planned) is int and 0 < planned <= 14400:
        return []
    reasons = []
    ssh = (node.get("ssh_connection") or {}).get("status")
    if ssh in ("auth_blocked", "disconnected", "reconnecting"):
        reasons.append(ssh)
    observation = (radio or {}).get("observation_status")
    if observation in ("failed", "permission_denied", "storage_failed", "publication_delayed"):
        reasons.append(observation)
    if ((node.get("resource_collection") or {}).get("cpu_status") == "observed"
            and number(node.get("cpu"), 70, 100) is not None):
        reasons.append("cpu_protection")
    return reasons


def summarize_wlcs(view, overview_fn, *, source="service", role="operator", query="", controller="", page=1, size=50,
                   desktop_cache=None, exceptions=False, pins=()):
    """WLC tab read model: registration, SSH/collection, membership, and load per controller."""
    validate_filters(controller, "")
    q = _validate_query(query)
    page, size = _parse_page_args(page, size)
    if (not isinstance(pins, (tuple, list)) or len(pins) > 20
            or any(not isinstance(pin, str) or not pin for pin in pins)):
        raise ValueError("invalid WLC pins")
    for pin in pins:
        validate_filters(pin, "")
    if len(set(pins)) != len(pins):
        raise ValueError("duplicate WLC pins")
    pin_rank = {pin: index for index, pin in enumerate(pins)}
    overview = overview_fn(view, {})
    scope = getattr(view, "observation_scope", None)
    if scope is not None:
        overview = {**overview, "controllers": [
            row for row in overview.get("controllers", ()) if row.get("id") in scope.slots
        ]}
    effective_cache = desktop_cache if source == "desktop" else None
    allow_mgmt_ip = source == "desktop" or role == "admin"

    radio_by_ctrl = {
        item["controller"]: item
        for item in ((overview.get("radio_observation") or {}).get("controllers") or {}).get("items") or ()
        if isinstance(item, dict) and item.get("controller")
    }
    client_by_ctrl = {
        item["controller"]: item
        for item in (overview.get("client_count") or {}).get("controllers") or ()
        if isinstance(item, dict) and item.get("controller")
    }
    load_ap = (overview.get("load") or {}).get("ap") or {}
    load_client = (overview.get("load") or {}).get("client") or {}
    ap_diag_by_ctrl = {
        d["controller"]: d for d in (load_ap.get("command_diagnostics") or ())
        if isinstance(d, dict) and d.get("controller")
    }
    cl_diag_by_ctrl = {
        d["controller"]: d for d in (load_client.get("command_diagnostics") or ())
        if isinstance(d, dict) and d.get("controller")
    }
    cache_slots = (effective_cache or {}).get("slots") or {}
    registered_ids = [n["id"] for n in (overview.get("controllers") or ()) if isinstance(n, dict) and n.get("id")]

    rows = []
    for node in overview.get("controllers") or ():
        cid = node.get("id")
        if not cid:
            continue
        if controller and cid != controller:
            continue
        if q:
            folded = q.casefold()
            haystack = (
                cid,
                node.get("hostname") or "",
                node.get("status") or "",
                (node.get("membership") or {}).get("state") or "",
                (node.get("ssh_connection") or {}).get("label") or "",
            )
            if not any(folded in str(v).casefold() for v in haystack):
                continue
        rc = radio_by_ctrl.get(cid)
        reasons = _wlc_attention_reasons(node, rc, paused=overview.get("paused"))
        if exceptions and not reasons:
            continue
        cc = client_by_ctrl.get(cid)
        slot_cache = cache_slots.get(cid) or {}
        delta = slot_cache.get("ap_inventory_delta")
        ap_inventory_delta = (
            dict(added=delta[0], removed=delta[1])
            if slot_cache.get("running") is True and slot_cache.get("stale") is False
            and isinstance(delta, (list, tuple)) and len(delta) == 2
            and all(type(value) is int and 0 <= value <= 4096 for value in delta) else None
        )
        rows.append({
            "id": cid,
            "controller": cid,
            "display_group": node.get("display_group"),
            "display_group_error": bool(node.get("display_group_error")),
            "hostname": node.get("hostname"),
            "hostname_status": node.get("hostname_status"),
            "management_ip": node.get("management_ip") if allow_mgmt_ip else None,
            "status": node.get("status"),
            "ssh_connection": node.get("ssh_connection"),
            "cpu": node.get("cpu"),
            "memory": node.get("memory"),
            "resource_collection": node.get("resource_collection"),
            "membership": node.get("membership"),
            "cross_check": node.get("cross_check"),
            "timing": node.get("timing"),
            "last_success_at": node.get("last_success_at"),
            "collection_success": node.get("collection_success"),
            "collection_schedule_summary": node.get("collection_schedule_summary"),
            "collection_schedule_bins": node.get("collection_schedule_bins"),
            "planned_maintenance_seconds": node.get("planned_maintenance_seconds"),
            "maintenance_status": node.get("maintenance_status"),
            "collection_failures": node.get("collection_failures"),
            "next_due_at": node.get("next_due_at"),
            "recent_error": node.get("recent_error"),
            "ap_load": _wlc_load_for(load_ap, cid),
            "ap_inventory_delta": ap_inventory_delta,
            "client_load": _wlc_load_for(load_client, cid),
            "radio_observation": rc,
            "client_count": cc,
            "cluster_diagnostics": {
                "ap": ap_diag_by_ctrl.get(cid),
                "client": cl_diag_by_ctrl.get(cid),
            },
            "desktop_sources_count": len(slot_cache.get("sources") or ()),
            "attention_reasons": reasons,
            "outage_inferred": False,
        })

    if pin_rank:
        rows.sort(key=lambda row: pin_rank.get(row["id"], len(pin_rank)))
    total = len(rows)
    start = (page - 1) * size
    return {
        "source": overview.get("source"),
        "available": bool(overview.get("available")),
        "paused": bool(overview.get("paused")),
        "published_at": overview.get("published_at"),
        "registered_total": overview.get("controller_count", len(overview.get("controllers") or ())),
        "registered_controllers": registered_ids,
        "total": total,
        "page": page,
        "size": size,
        "rows": rows[start:start + size],
        "topology": overview.get("topology") or {},
        "load": overview.get("load") or {},
        "field_validated": False,
    }


def _index_desktop_aps_and_bsses(desktop_cache):
    """Build read-only lookup maps from cached desktop DeviceMonitor tables without SSH."""
    ap_by_ctrl_name = {}
    ap_name_counts = defaultdict(int)
    source_ap_list = []
    bsses_by_ctrl_ap = defaultdict(list)
    all_bsses = []
    if not isinstance(desktop_cache, dict):
        return ap_by_ctrl_name, source_ap_list, bsses_by_ctrl_ap, all_bsses

    for item in desktop_cache.get("ap_rows") or ():
        ctrl = item.get("controller")
        name = item.get("ap_name")
        if not ctrl or not name:
            continue
        ap_name_counts[(ctrl, name)] += 1
        source_ap_list.append(item)
    for item in source_ap_list:
        key = (item["controller"], item["ap_name"])
        if ap_name_counts[key] == 1:
            ap_by_ctrl_name[key] = item

    for b in desktop_cache.get("bss_rows") or ():
        ctrl = b.get("controller")
        name = b.get("ap_name")
        all_bsses.append(b)
        if ctrl and name:
            bsses_by_ctrl_ap[(ctrl, name)].append(b)
    return ap_by_ctrl_name, source_ap_list, bsses_by_ctrl_ap, all_bsses


_FACTORY_AP_NAME = re.compile(
    r"[0-9a-f]{12}|(?:[0-9a-f]{2}:){5}[0-9a-f]{2}|(?:[0-9a-f]{2}-){5}[0-9a-f]{2}|(?:[0-9a-f]{4}\.){2}[0-9a-f]{4}",
    re.ASCII | re.IGNORECASE,
)
_FACTORY_SEPARATORS = str.maketrans("", "", ":-.")


def _is_factory_ap_name(display_name, physical):
    """Match the displayed label to its own attested device identity."""
    if not isinstance(display_name, str) or not _FACTORY_AP_NAME.fullmatch(display_name):
        return False
    wired = physical.partition(":")[2]
    if wired in ("00:00:00:00:00:00", "ff:ff:ff:ff:ff:ff"):
        return False
    return display_name.lower().translate(_FACTORY_SEPARATORS) == wired.replace(":", "")


def _build_physical_ap_groups(view, now, *, available, pub_state, ctrl_map, desktop_cache=None, controller_filter="",
                              include_client_surge=False, include_loss=False, rf_reference=DEFAULT_RF_POLICY,
                              review_rf_reference=..., collection=None):
    """Group stored view.rows strictly by verified physical AP identity (site:wired_mac).

    Never groups rows lacking a verified physical AP ID; those are returned
    separately under unidentified_stored so they are never merged by display name/IP.
    """
    if review_rf_reference is ...:
        review_rf_reference = rf_reference
    ap_meta_map, source_ap_list, bsses_by_ctrl_ap, _ = _index_desktop_aps_and_bsses(desktop_cache)
    groups = defaultdict(list)
    unidentified_stored = []
    owner_refs = getattr(view, "_ap_owner_refs", {}) if available else {}
    reference_owners = defaultdict(set)
    loss_owners = defaultdict(set)
    collection = collection or {}
    stopped = collection.get("stopped_at", {})
    paused = collection.get("paused_controllers", ())
    paused_all = bool(view.meta.get("paused"))

    for row in view.rows:
        # A user filter must not conceal a conflicting current owner.
        physical = view.ap_index.get(row["id"])
        slot = row["controller"]
        cutoff = stopped.get(slot, 0)
        controller = ctrl_map.get(slot) or {}
        held = paused_all or slot in paused or row["observed_at"] <= cutoff
        if physical and not held and row["freshness"] == "observed":
            reference_owners[physical].add(row["controller"])
        if physical and include_loss:
            loss_owners[physical].add(row["controller"])
        # Bound identity, alias selection and RF extrema to the same controller before grouping.
        if controller_filter and row["controller"] != controller_filter:
            continue
        current = available and not held and row["freshness"] == "observed"
        attested = _quality_visible(row, not available, now)
        eff_risk = row["risk_status"] if attested else "UNKNOWN"
        row_cls = classify_radio_row(
            row,
            now=now,
            strict_fresh=current,
            publication_state=pub_state,
            controller_state=ctrl_map.get(row["controller"]),
            attested=attested,
        )
        if held:
            row_cls.update(display_fresh=False, strict_fresh=False, observation_status="delayed",
                           observation_reason="awaiting_first_collection")
        # Only a real recent receipt may establish current AP health. The
        # display window alone can retain the previous collection's values.
        recent = available and row_cls["display_fresh"] and evaluate_display_freshness(
            row["observed_at"], now, scheduled_interval=controller.get("scheduled_radio_interval"),
            next_due_at=controller.get("next_radio_due_at"))[0]
        if row_cls["display_fresh"] and not recent:
            row_cls.update(display_fresh=False, strict_fresh=False, observation_status="delayed",
                           observation_reason="refresh_delayed")
        obs_att = evaluate_radio_observation_attention(
            row,
            eligible=rf_reference is not None and available and bool(row_cls.get("display_fresh")),
            unavailable_reason="rf_policy_unverified" if rf_reference is None else row_cls.get("observation_reason"),
            policy=rf_reference,
        )
        enriched = {
            **row,
            "freshness": "observed" if current else "stale_or_unconfirmed",
            "quality": row.get("quality", "unvalidated") if attested else "unvalidated",
            "quality_score": row.get("quality_score") if attested else None,
            "risk_status": eff_risk,
            "incident_id": row.get("incident_id") if attested else None,
            **row_cls,
            "observation_attention": obs_att,
            "_operator_new_issue": view.operator_radio_duration.new_issue(
                row["controller"], row["id"], row["observed_at"], obs_att["status"], now,
            ) if row_cls.get("display_fresh") and rf_reference is not None
                and rf_reference.policy_version == DEFAULT_RF_POLICY.policy_version else None,
            "_incident_rf_reasons": view.incident_radio_review.current_reasons(
                row["controller"],row["id"],physical,row,policy=review_rf_reference,
                prior_allowed=lambda stamp: stamp > cutoff and in_window(
                    getattr(view,"history_windows",None),row["controller"],stamp),
            ) if physical and recent
                and row_cls.get("observation_status")=="observed" else [],
            "_review_current": recent,
            "_measurement_in_scope": (0 < row["observed_at"] <= now and
                in_window(getattr(view, "history_windows", None), slot, row["observed_at"])),
            "_operator_baseline": view._operator_rf_baseline(row, bool(row_cls.get("display_fresh"))),
            "_operator_trend_basis": view._operator_rf_trend_basis(row, bool(row_cls.get("display_fresh"))),
        }
        if physical is None:
            unidentified_stored.append({
                "id": row["id"],
                "controller": row["controller"],
                "ap_name": row["ap_name"],
                "band": row["band"],
                "channel": row["channel"],
                "utilization": row["utilization"],
                "interference": row["interference"],
                "noise": row["noise"],
                "observed_at": row["observed_at"],
                "observation_status": row_cls.get("observation_status"),
                "identification_reason": "stored_radio_without_verified_physical_ap_id",
                "basis": "stored_radio_without_verified_physical_ap_id",
            })
            continue
        groups[physical].append(enriched)

    physical_records = []
    matched_desktop_keys = set()
    for physical, radios in groups.items():
        radios.sort(key=lambda r: (
            _BAND_ORDER.get(r["band"], 3), r["band"],
            str(r.get("channel") or ""), -int(r.get("observed_at") or 0), r["id"],
        ))
        freshest = max(radios, key=lambda r: (
            1 if r["freshness"] == "observed" else 0,
            1 if r.get("display_fresh") else 0,
            int(r.get("observed_at") or 0),
        ))
        ap_token = view.token("obs-ap\0" + physical)
        ap_name = freshest["ap_name"]
        controller = freshest["controller"]
        observed_names = list(dict.fromkeys(r["ap_name"] for r in radios if r.get("ap_name")))
        controllers = list(dict.fromkeys(r["controller"] for r in radios if r.get("controller")))
        bands = sorted(
            {r["band"] for r in radios if r.get("band")},
            key=lambda b: (_BAND_ORDER.get(b, 3), b),
        )
        channels = list(dict.fromkeys(
            f"{r['band']}:{r['channel']}" for r in radios if r.get("channel") not in (None, "")
        ))
        utils = [r["utilization"] for r in radios if isinstance(r.get("utilization"), (int, float))]
        interfs = [r["interference"] for r in radios if isinstance(r.get("interference"), (int, float))]
        noises = [r["noise"] for r in radios if isinstance(r.get("noise"), (int, float))]
        best_obs = min(radios, key=lambda r: _OBS_RANK.get(r.get("observation_status"), 99))
        worst_attn = min(
            radios,
            key=lambda r: _ATTN_RANK.get((r.get("observation_attention") or {}).get("status"), 99),
        )
        worst_risk = min(radios, key=lambda r: _RISK_RANK.get(r.get("risk_status"), 99))
        attn_count = sum(
            1 for r in radios
            if (r.get("observation_attention") or {}).get("status") in ("danger", "watch")
        )
        incident_ids = list(dict.fromkeys(r["incident_id"] for r in radios if r.get("incident_id")))
        # Use the source of the displayed risk, including mixed-source APs.
        risk_source = worst_risk.get("attestation_status")

        d_meta = ap_meta_map.get((controller, ap_name))
        if d_meta is not None:
            matched_desktop_keys.add((controller, ap_name))
        ap_bsses = bsses_by_ctrl_ap.get((controller, ap_name), ())
        ssids = list(dict.fromkeys(b["ssid"] for b in ap_bsses if b.get("ssid") is not None))
        bssids = list(dict.fromkeys(b["bssid"] for b in ap_bsses if b.get("bssid")))
        assoc_vals = [b["assoc_clients"] for b in ap_bsses if isinstance(b.get("assoc_clients"), int)]
        bss_vals = [b["bss_clients"] for b in ap_bsses if isinstance(b.get("bss_clients"), int)]

        move = owner_refs.get(physical)
        conflict = physical in getattr(view, "outside_owner_conflicts", ())
        current_owners = None if conflict else reference_owners.get(physical)
        move_ref = (
            {"from": move[0], "to": move[1], "observed_at": move[2], "reference_only": True}
            if move and current_owners == {move[1]} and controller == move[1]
            and 0 <= now - move[2] < 86400 else None
        )
        verified_total = getattr(view, "_desktop_ap_clients",{}).get(physical)
        verified_total = (verified_total[1] if verified_total and verified_total[0] == controller
                          and current_owners == {controller} and 0 <= now-verified_total[1][3] <= 150 else None)
        physical_records.append({
            "_desktop_verified_client_total": verified_total,
            "_client_owner_conflict": conflict or len(current_owners or ()) > 1,
            "_wlc_move_reference": move_ref,
            "_loss_owner": controller if not conflict and loss_owners.get(physical) == {controller} else None,
            "_client_surge_owner": controller if (include_client_surge and current_owners == {controller}
                                                    and freshest["freshness"] == "observed") else None,
            "physical_id": physical,
            "id": ap_token,
            "anchor_radio_id": freshest["id"],
            "ap_name": ap_name,
            "factory_name": _is_factory_ap_name(ap_name, physical),
            "observed_names": observed_names,
            "controller": controller,
            "controllers": controllers,
            "bands": bands,
            "channels": channels,
            "radio_count": len(radios),
            "fresh_radio_count": sum(1 for r in radios if r["freshness"] == "observed"),
            "display_fresh_radio_count": sum(1 for r in radios if r.get("display_fresh")),
            "max_utilization": max(utils) if utils else None,
            "max_interference": max(interfs) if interfs else None,
            "worst_noise": max(noises) if noises else None,
            "observation_status": best_obs.get("observation_status"),
            "observation_reason": best_obs.get("observation_reason"),
            "freshness": "observed" if any(r["freshness"] == "observed" for r in radios) else "stale_or_unconfirmed",
            "attention_status": (worst_attn.get("observation_attention") or {}).get("status"),
            "attention_count": attn_count,
            "attestation_status": risk_source if risk_source in ("attested", "aos8_observed") else "unattested",
            "risk_status": worst_risk.get("risk_status", "UNKNOWN"),
            "incident_ids": incident_ids,
            "observed_at": max(int(r["observed_at"]) for r in radios),
            "identity_verified": True,
            "model": d_meta.get("model") if d_meta else None,
            "ap_group": d_meta.get("ap_group") if d_meta else None,
            "inventory_status": d_meta.get("status") if d_meta else None,
            "active_listed": d_meta.get("active_listed") if d_meta else None,
            "inventory_at": d_meta.get("inventory_at") if d_meta else None,
            "active_at": d_meta.get("active_at") if d_meta else None,
            "bss_count": len(ap_bsses) if ap_bsses else None,
            "ssids": ssids,
            "bssids": bssids,
            "assoc_clients_sum": sum(assoc_vals) if assoc_vals else None,
            "bss_clients_sum": sum(bss_vals) if bss_vals else None,
            "_radios": radios,
            "_bsses": list(ap_bsses),
        })

    physical_records.sort(key=lambda a: (a["ap_name"].casefold(), a["controller"].casefold(), a["id"]))

    unidentified_desktop_aps = [
        {
            "controller": item["controller"],
            "ap_name": item["ap_name"],
            "ap_group": item.get("ap_group"),
            "model": item.get("model"),
            "status": item.get("status"),
            "active_listed": item.get("active_listed"),
            "inventory_at": item.get("inventory_at"),
            "active_at": item.get("active_at"),
            "identification_reason": "desktop_cached_ap_without_verified_physical_mapping",
            "basis": "desktop_source_ap_unidentified",
        }
        for item in source_ap_list
        if (not controller_filter or item["controller"] == controller_filter)
        and (item["controller"], item["ap_name"]) not in matched_desktop_keys
    ]
    return physical_records, unidentified_stored, unidentified_desktop_aps


def _ap_rf_grade(level, attention, fresh_count, scope_count):
    """Explain existing scoped Radio reference thresholds, not AP health."""
    strongest = {}
    for item in attention:
        for trigger in item.get("triggers", ()):
            metric = trigger["metric"]
            priority = (trigger["level"] == "danger", trigger["value"])
            if metric not in strongest or priority > strongest[metric][0]:
                strongest[metric] = (priority, trigger["summary"])
    return {
        "status": level or "unknown",
        "has_metrics": any(item.get("valid_fields") for item in attention),
        "reasons": [strongest[metric][1] for metric in ("utilization", "interference", "noise")
                    if metric in strongest],
        "complete": bool(scope_count and fresh_count == scope_count
                         and all(item.get("complete_metrics") for item in attention)),
    }


_READING_BANDS = {"2.4GHz": 0, "5GHz": 1, "6GHz": 2}


def _reading_radio_channel(row):
    channel = row.get("channel")
    return channel if type(channel) is int and 1 <= channel <= 233 else None


def _band_readings(rows):
    readings = []
    for row in rows:
        key = row.get("id")
        if not isinstance(key, str) or not key:
            continue
        band, channel = row.get("band"), _reading_radio_channel(row)
        status = row.get("observation_status") or "unmeasured"
        good = row.get("display_fresh")
        usage = number(row.get("utilization"), 0, 100) if good else None
        noise = number(row.get("interference"), 0, 100) if good else None
        readings.append({
            "id": key, "band": band, "channel": channel,
            "label": (band or "대역 미확인") + (f" · ch{channel}" if channel is not None else ""),
            "utilization": usage, "interference": noise,
            "utilization_status": "observed" if usage is not None else "unmeasured" if good else status,
            "interference_status": "observed" if noise is not None else "unmeasured" if good else status,
            "observed_at": row.get("observed_at"), "status": status,
        })
    return sorted(readings, key=lambda r: (
        _READING_BANDS.get(r["band"], 3), r["channel"] or 234, r["id"],
    ))


_UNALIGNED_CLIENT_COUNTS = frozenset(("active_fallback", "provenance_unavailable"))


def _client_total(ap):
    """Prefer scope-verified association evidence; otherwise use observed Radio data."""
    unique = {}
    owner = ap.get("controller")
    state, reason, expected, at, values = "unmeasured", "no_current_count", None, None, []
    for row in ap["_radios"]:
        # Non-operational rows are excluded only when explicitly established.
        if row.get("service_radio") is False:
            continue
        key = row.get("id")
        if not isinstance(key, str) or not key:
            state, reason = "withheld", "unconfirmed_radio_identity"
            break
        signature = tuple(row.get(k) for k in (
            "controller", "observed_at", "display_fresh", "observation_status", "band", "channel", "clients",
            "client_count_basis",
        ))
        if key in unique and unique[key][0] != signature:
            state, reason = "withheld", "conflicting_radio"
            break
        unique[key] = (signature, row)
    rows = [entry[1] for entry in unique.values()]
    if state != "withheld" and (
        not ap.get("identity_verified") or not owner or ap.get("_client_owner_conflict")
        or any(r.get("controller") != owner for r in rows)
    ):
        state, reason = "withheld", "unconfirmed_owner"
    if state != "withheld":
        # A known cohort comes from a complete independent Active frame only.
        proof = ap.get("_desktop_verified_client_total")
        expected = proof[1] if proof else ap.get("_expected_client_radios")
        fresh = [r for r in rows if r.get("display_fresh") and r.get("observation_status") == "observed"]
        clocks = {r.get("observed_at") for r in fresh}
        if len(clocks) > 1 or (clocks and not all(type(t) is int and t > 0 for t in clocks)):
            state, reason = "withheld", "different_rounds"
        elif fresh:
            at = next(iter(clocks))
            # The original per-Radio reading may still display a count from
            # Active details. Its RF timestamp does not date that client count.
            unaligned = any(r.get("client_count_basis") in _UNALIGNED_CLIENT_COUNTS for r in fresh)
            values = [r["clients"] for r in fresh
                      if r.get("client_count_basis") not in _UNALIGNED_CLIENT_COUNTS
                      and type(r.get("clients")) is int and 0 <= r["clients"] <= (1 << 53) - 1]
            incompatible = proof[0] if proof and proof[3] == at and proof[0] in INCOMPATIBLE_MEASUREMENT else None
            full_proof = (proof and proof[3] == at and expected == len(fresh) == len(rows)
                          and all(r.get("client_count_basis") != "provenance_unavailable"
                                  and type(r.get("clients")) is int and 0 <= r["clients"] <= (1 << 53) - 1
                                  for r in fresh))
            if expected is not None and len(fresh) > expected:
                state, reason = "withheld", "scope_conflict"
            elif full_proof and proof[0] == "association_conflict":
                state, reason = "withheld", "association_conflict"
            elif full_proof and proof[0] == "mismatch":
                state, reason = "withheld", "association_mismatch"
            elif full_proof and proof[0] == "confirmed":
                aligned = [r["clients"] for r in fresh]
                if type(proof[2]) is int and sum(aligned) == proof[2]:
                    values, state, reason = aligned, "confirmed", "association_cross_check"
                else:
                    state, reason = "withheld", "association_mismatch"
            elif not values and incompatible:
                state, reason = "withheld", incompatible
            elif values and (len(values) != len(rows) or expected is not None and len(values) < expected):
                state, reason = "partial", incompatible or ("radio_count_unaligned" if unaligned else "radio_count_missing")
            elif values:
                state, reason = "radio_sum", "same_round_observed_radios"
                if proof and proof[3] == at and proof[1] == len(values):
                    if proof[0] == "confirmed" and proof[2] == sum(values):
                        state, reason = "confirmed", "association_cross_check"
                    elif proof[0] == "mismatch":
                        state, reason = "withheld", "association_mismatch"
                checked = ap.get("_comparable_client_count")
                if not proof and checked is not None:
                    if checked == sum(values):
                        state, reason = "confirmed", "association_cross_check"
                    else:
                        state, reason = "withheld", "association_mismatch"
            elif unaligned:
                reason = "radio_count_unaligned"
        elif rows and any(r.get("observed_at") for r in rows):
            state, reason = "delayed", "no_current_count"
    # Derive per-band subtotals only from the very same fully admitted Radio
    # cohort, never the display-filtered maximum or missing/conflicting rows.
    clients_by_band = {}
    if state in ("confirmed", "radio_sum") and len(values) == len(rows) and rows:
        if all(row.get("band") in _READING_BANDS for row in rows):
            for row in rows:
                clients_by_band[row["band"]] = clients_by_band.get(row["band"], 0) + row["clients"]
    return {"total_clients": sum(values) if state in ("confirmed", "radio_sum") else None,
            "clients_by_band": clients_by_band,
            "partial_clients": sum(values) if state == "partial" else None,
            "client_total": {"state": state, "reason": reason, "valid_radios": len(values),
                             "expected_radios": expected, "observed_at": at}}


def _ap_operator_reading(ap, band, *, radio_channel=None, scoped=None, include_bands=True):
    """Scoped Radio maxima and paired readings; AP total ignores display filters."""
    rows = [r for r in (ap["_radios"] if scoped is None else scoped)
            if band_matches(r.get("band"), band)
            and (radio_channel is None or _reading_radio_channel(r) == radio_channel)]
    fresh = [r for r in rows if r.get("display_fresh")]
    channel_rows = fresh or rows

    def largest(key, upper=None):
        return max((r[key] for r in fresh
                    if isinstance(r.get(key), (int, float)) and not isinstance(r.get(key), bool)
                    and r[key] >= 0 and (upper is None or r[key] <= upper)), default=None)

    labels = list(dict.fromkeys(
        (r.get("band") or "대역 미확인") + (f" / {r['channel']}" if r.get("channel") is not None else "")
        for r in channel_rows
    ))
    attention = [r.get("observation_attention") or {} for r in fresh]
    statuses = [item.get("status") for item in attention]
    delta = trend = prior_normal = new_issue = recent_change_at = None
    if (rows and len(fresh) == len(rows) and len({r["controller"] for r in fresh if "controller" in r}) == 1
            and len({r.get("observed_at") for r in fresh}) == 1):
        comparisons = [r.get("_operator_baseline") for r in fresh]
        basis = [r.get("_operator_trend_basis") for r in fresh]

        def maxima(pairs):
            return tuple(max(v) if all(x is not None for x in v) else None for v in zip(*pairs))

        current = maxima((number(r.get("utilization"), 0, 100), r.get("clients")) for r in fresh)
        scope_index = 2 if band else 3
        comparable_older = all(item and item[scope_index] for item in basis)
        older = maxima(item[0] for item in basis) if comparable_older else None
        if all(c and c[1] for c in comparisons):
            previous = maxima(c[0] for c in comparisons)
            delta = operator_rf_delta(current, previous)
            if band or all(c[3] for c in comparisons):
                # Rank reference-level or Radio client changes, not physical Up/Down.
                # A partial, stale or changed cohort cannot establish a transition.
                if all(r.get("observation_status") == "observed"
                       and all(type(v) is int and 0 <= v <= (1 << 53) - 1
                               for v in (r.get("clients"), c[0][1]))
                       and len(c) > 4 and all(level is not None for level in c[4])
                       for r, c in zip(fresh, comparisons)):
                    before, after = zip(*(c[4] for c in comparisons))
                    if max(before) != max(after) or any(
                        r["clients"] != c[0][1] for r, c in zip(fresh, comparisons)
                    ):
                        recent_change_at = fresh[0]["observed_at"]
                abnormal = [r for r, status in zip(fresh, statuses) if status in ("watch", "danger")]
                if (abnormal and all(status in ("normal_reference", "watch", "danger") for status in statuses)
                        and all((r.get("observation_attention") or {}).get("complete_metrics") for r in fresh)
                        and all(r.get("_operator_new_issue") for r in abnormal)):
                    new_issue = {"first_abnormal_at": min(r["_operator_new_issue"]["first_abnormal_at"] for r in abnormal)}
                prior_normal = operator_rf_prior_normal(
                    current, previous, comparisons[0][2], older, basis[0][4] if comparable_older else None,
                )
        if comparable_older:
            trend = operator_rf_trend(older, maxima(item[1] for item in basis), current)
    reading = {"band_channels":labels, "utilization":largest("utilization",100),
            "interference":largest("interference",100), "concurrent_clients":largest("clients"),
            "level":"danger" if "danger" in statuses else "watch" if "watch" in statuses else
                    "normal_reference" if statuses and all(v == "normal_reference" for v in statuses)
                    and len(fresh)==len(rows) else None,
            "fresh_rows":len(fresh), "scope_rows":len(rows)}
    if recent_change_at is not None:
        reading["recent_change_at"] = recent_change_at
    reading["rf_grade"] = _ap_rf_grade(reading["level"], attention, len(fresh), len(rows))
    reading["review_incomplete"] = bool(ap.get("_client_owner_conflict") or
        any(not r.get("_review_current", False) for r in rows))
    reading["review_observed_at"] = max((r["observed_at"] for r in fresh if r.get("_review_current")), default=None)
    if not fresh and not ap.get("_client_owner_conflict"):
        # Never pair one Radio's maximum with another Radio's measurement time.
        latest = max((r for r in rows if r.get("_measurement_in_scope") and r.get("id") and
                      r.get("controller") == ap.get("controller")
                      and r.get("band") in _READING_BANDS and number(r.get("observed_at"),1,float("inf"))),
                     key=lambda r:(r["observed_at"],r["id"]),default=None)
        if latest:
            reading["last_measurement"] = dict(
                observed_at=latest["observed_at"], band=latest["band"], channel=_reading_radio_channel(latest),
                utilization=number(latest.get("utilization"),0,100),
                interference=number(latest.get("interference"),0,100),
                noise=number(latest.get("noise"),-130,0))
    reading["reference_candidate_count"] = sum(status in ("watch", "danger") for status in statuses)
    reading["review_rf_reasons"] = sorted(
        [dict(reason,band=r.get("band"),channel=r.get("channel"),radio_id=r["id"])
         for r in fresh if r.get("controller")==ap.get("controller")
         for reason in r.get("_incident_rf_reasons",())] if not ap.get("_client_owner_conflict") else [],
        key=lambda item:(item["kind"]!="rf_danger",item["metric"],item["band"],item["channel"] or 0,item["radio_id"]))
    # A partial cohort could be missing its busiest Radio. Do not report
    # headroom unless the selected cohort is complete and comparable.
    if (fresh and len(fresh) == len(rows)
            and all(r.get("observation_status") == "observed"
                    and r.get("client_count_basis") not in _UNALIGNED_CLIENT_COUNTS
                    and type(r.get("clients")) is int and 0 <= r["clients"] <= (1 << 53) - 1
                    and type(r.get("observed_at")) is int and r["observed_at"] > 0
                    and r.get("controller") for r in fresh)
            and len({(r["controller"], r["observed_at"]) for r in fresh}) == 1):
        reading["client_reference"] = {"clients": reading["concurrent_clients"],
                                       "observed_at": fresh[0]["observed_at"]}
        peak = [r for r in fresh if r["clients"] == reading["concurrent_clients"]]
        if len(peak) == 1:
            row = peak[0]
            channel = _reading_radio_channel(row)
            if row.get("band") in _READING_BANDS and channel is not None:
                reading["client_peak_radio"] = {"band": row["band"], "channel": channel}
    # The age label must describe this exact filtered band and its full span,
    # not another band's newer sample or the publication envelope.
    stamps = [number(r.get("observed_at"), 1, float("inf")) for r in rows]
    reading["oldest_observed_at"] = min(stamps) if stamps and all(at is not None for at in stamps) else None
    availability = {}
    for key, displayed in (("utilization", "utilization"), ("interference", "interference"),
                           ("clients", "concurrent_clients")):
        if reading[displayed] is not None or not rows:
            continue
        if len(fresh) == len(rows) and all(
            r.get("observation_status") == "observed" and key in r and r[key] is None for r in rows
        ):
            availability[key] = "device_omission"
        elif any(
            not r.get("display_fresh") and r.get("observation_status") in (
                "delayed", "publication_delayed", "failed", "storage_failed",
                "protection_withheld", "permission_denied",
            ) and number(r.get("observed_at"), 1, float("inf")) is not None for r in rows
        ):
            availability[key] = "refresh_delayed"
    reading["metric_availability"] = availability
    if delta:
        reading["delta"] = delta
    if trend:
        reading["trend"] = trend
    if prior_normal:
        reading["prior_normal"] = prior_normal
    if new_issue:
        reading["new_issue"] = new_issue
    reading.update(_client_total(ap))
    if include_bands:
        reading["band_readings"] = _band_readings(rows)
    return reading


_AP_STATS_METRICS = ("utilization", "interference", "clients")


def _ap_statistics_sample(radios, band):
    """One measured maximum per AP and metric, never a unique-client count."""
    rows = [row for row in radios if band_matches(row.get("band"), band)]
    if (not rows or any(not row.get("display_fresh") or row.get("observation_status") != "observed"
                        or not row.get("controller") or type(row.get("observed_at")) is not int
                        or row["observed_at"] <= 0 for row in rows)
            or len({(row["controller"], row["observed_at"]) for row in rows}) != 1):
        return {}
    sample = {}
    for field in _AP_STATS_METRICS:
        values = [row.get(field) for row in rows]
        if field == "clients":
            valid = all(type(value) is int and 0 <= value <= (1 << 53) - 1 for value in values)
        else:
            valid = all(number(value, 0, 100) is not None for value in values)
        if valid:
            sample[field] = max(values)
    return sample


def _filtered_ap_statistics(rows):
    counts = dict.fromkeys(_AP_STATS_METRICS, 0)
    totals = counts.copy()
    maximums = dict.fromkeys(_AP_STATS_METRICS)
    for row in rows:
        for field, value in row.get("statistics_sample", {}).items():
            counts[field] += 1
            totals[field] += value
            if maximums[field] is None or value > maximums[field]:
                maximums[field] = value
    return {"matched": len(rows), "metrics": {
        field: {"count":counts[field], "sum":totals[field] if counts[field] and totals[field] <= (1 << 53) - 1 else None,
                "average":totals[field]/counts[field] if counts[field] else None, "max":maximums[field]}
        for field in _AP_STATS_METRICS
    }}


def down_inventory(cache, *, source, controller="", query="", page=1, size=50, mode="current"):
    """Count physical devices separately from reports. Opaque keys stay on this side of HTTP."""
    validate_filters(controller, "")
    page, size = _parse_page_args(page, size, limit=200)
    if mode not in ("current", "hour"):
        raise ValueError("invalid Down inventory interval")
    threshold = 3600 if mode == "hour" else 0
    terms, macs = ap_search_terms(query)
    identities = {down_identity(mac) for mac in macs}
    text = query.strip().casefold()
    lookup = (cache or {}).get("down_inventory") if source == "desktop" else None
    slots = [s for s in (cache or {}).get("slots", {}) if not controller or s == controller]
    by_ap, missing, observed = {}, [], {}
    count = 0
    for slot in slots:
        try:
            snapshot = lookup(slot) if callable(lookup) else None
        except (OSError, RuntimeError, ValueError):
            snapshot = None
        if snapshot is None:
            missing.append(slot)
            continue
        rows, stamp = snapshot
        observed[slot] = stamp
        for identity, name, elapsed in rows:
            if elapsed < threshold or (text and not terms.matches(name)
                                       and identity not in identities and text not in slot.casefold()):
                continue
            by_ap.setdefault(identity, []).append((elapsed, name, slot, stamp))
            count += 1
    visible = []
    for reports in by_ap.values():
        elapsed, name, slot, stamp = max(reports)
        visible.append({"ap_name": name, "controller": slot, "elapsed_seconds": elapsed,
                        "observed_at": stamp, "controllers": sorted({r[2] for r in reports}),
                        "report_count": len(reports)})
    visible.sort(key=lambda r: (-r["elapsed_seconds"], r["ap_name"].casefold(), r["controller"]))
    offset = (page - 1) * size
    status = ("unsupported" if not callable(lookup) else "unavailable" if not observed
              else "partial" if missing else "complete")
    return {"source": source, "available": bool(observed), "status": status, "missing": missing,
            "observed_at": observed, "minimum_seconds": threshold, "page": page, "size": size,
            "total": len(visible) if observed else None, "report_count": count if observed else None,
            "rows": visible[offset:offset + size], "field_validated": False}


def _inventory_ap_panel(cache, *, lookup_key, controller, query, size, page, threshold, compatible):
    lookup = (cache or {}).get(lookup_key)
    if not callable(lookup):
        return None
    slots = (cache or {}).get("slots") or {}
    candidates = []
    if compatible:
        for slot in slots:
            if controller and slot != controller:
                continue
            candidates.extend((elapsed, name, slot) for name, elapsed in lookup(slot)
                              if elapsed >= threshold and (not query or
                                 query in name.casefold() or query in slot.casefold()))
    candidates.sort(key=lambda item: (-item[0], item[1].casefold(), item[1], item[2]))
    offset = (page - 1) * size
    return {"total": len(candidates), "rows": [
        {"controller": slot, "ap_name": name, "elapsed_seconds": elapsed}
        for elapsed, name, slot in candidates[offset:offset + size]
    ]}


def _ap_area_loss_panel(source, cache, service_refs, *, now, controller, query, impact_lookup=None):
    """Bounded AP-only reference from current registered, authenticated observations."""
    refs = service_refs
    if source == "desktop":
        lookup = (cache or {}).get("ap_area_loss_reports")
        refs = ((slot, label, count, stamp)
                for slot in (cache or {}).get("slots", ())
                if not controller or slot == controller
                for label, count, stamp in lookup(slot)) if callable(lookup) else ()
    rows = [
        {"controller": slot, "area_prefix": label, "ap_count": count,
         "observed_at": stamp, "reference_only": True}
        for slot, label, count, stamp in refs
        if (not controller or controller == slot)
        and isinstance(label, str) and area_prefix(label + "-1") == label
        and type(count) is int and count >= 3
        and type(stamp) is int and 0 <= now - stamp <= APAreaLoss.MAX_DISPLAY
        and (not query or query in label.casefold() or query in slot.casefold())
    ]
    rows.sort(key=lambda row: (-row["observed_at"], -row["ap_count"], row["controller"], row["area_prefix"]))
    rows = rows[:10]
    if callable(impact_lookup):
        for row in rows:
            value = _loss_reference(impact_lookup(row["controller"], row["area_prefix"]), now)
            if (value and value["observed_at"] == row["observed_at"]
                    and value["affected_aps"] >= row["ap_count"]):
                row["loss_reference"] = value
    return rows


def _loss_reference(value, now):
    if not isinstance(value, tuple) or len(value) != 5:
        return None
    clients, measured, affected, stamp, age = value
    if (type(measured) is not int or type(affected) is not int or not 0 <= measured <= affected <= 4096
            or affected == 0 or type(stamp) is not int or not 0 < stamp <= now
            or now - stamp > APAreaLoss.MAX_DISPLAY):
        return None
    if measured == affected:
        if type(clients) is not int or not 0 <= clients <= 50_000:
            return None
    elif clients is not None:
        return None
    if measured:
        if type(age) not in (int, float) or not 0 < age <= 600:
            return None
    elif age is not None:
        return None
    return {"clients": clients, "measured_aps": measured, "affected_aps": affected,
            "observed_at": stamp, "prior_age_seconds": age, "reference_only": True}


def _ap_loss_reference(ap, lookup, now):
    # Owner-bound collector lookup only returns a confirmed Up-to-Down event.
    # Historical RF rows identify the AP; they do not prove this transition.
    owner = ap.get("_loss_owner")
    if owner is None:
        return None
    result = _loss_reference(lookup(owner, ap["physical_id"].partition(":")[2]), now)
    return result if result and result["affected_aps"] == 1 else None


def _intermittent_projection(value, now):
    if (not isinstance(value, tuple) or len(value) != 2
            or type(value[0]) is not int or value[0] < APAreaLoss.INTERMITTENT_THRESHOLD
            or type(value[1]) is not int or not 0 < value[1] <= now
            or now - value[1] > APAreaLoss.INTERMITTENT_WINDOW):
        return None
    return {"transitions": value[0], "minimum_transitions": value[0], "window_hours": 24,
            "observed_at": value[1], "reference_only": True}


def _ap_intermittent_reference(ap, lookup, now):
    owner = ap.get("_loss_owner")
    return (_intermittent_projection(lookup(owner, ap["physical_id"].partition(":")[2]), now)
            if owner else None)


def _ap_client_surge_reference(ap, lookup, now):
    owner = ap["_client_surge_owner"]
    if not owner:
        return None
    wired = ap["physical_id"].partition(":")[2]
    sample = lookup(owner, wired)
    if not isinstance(sample, tuple) or len(sample) != 4 or not all(type(v) is int for v in sample):
        return None
    before, current, previous_at, observed_at = sample
    if (not 0 <= before <= current <= 50_000 or not APClientSurgeHistory._matches(before, current)
            or not 0 < previous_at < observed_at <= now
            or observed_at - previous_at > APClientSurgeHistory.WINDOW_SECONDS
            or now - observed_at > APClientSurgeHistory.WINDOW_SECONDS):
        return None
    return {"previous": before, "current": current, "previous_at": previous_at,
            "observed_at": observed_at, "reference_only": True}


_WIRED_EVENT_MAC = re.compile(r"(?:[a-f0-9]{2}:){5}[a-f0-9]{2}")


def _inventory_ap_event_rows(lookup, slots, mapped_macs, *, now, selected, query, intermittent=False):
    """Return recent inventory events without inventing a physical AP or RF mapping."""
    field = "intermittent_reference" if intermittent else "loss_reference"
    observations = []
    for slot in slots:
        sample = lookup(slot)
        if not isinstance(sample, tuple):
            continue
        for item in sample[:16]:
            if not isinstance(item, tuple) or len(item) != 3:
                continue
            mac, name, value = item
            if not isinstance(mac, str) or not _WIRED_EVENT_MAC.fullmatch(mac):
                continue
            observations.append((slot, mac, name.casefold() if safe_ap_loss_name(name) else None, name, value))
    by_mac = Counter(row[1] for row in observations)
    by_name = Counter(row[2] for row in observations if row[2] is not None)
    visible = []
    for slot, mac, label, name, value in observations:
        if (mac in mapped_macs or by_mac[mac] != 1 or label is None or by_name[label] != 1
                or (selected and selected != slot)
                or (query and query not in label and query not in slot.casefold())):
            continue
        ref = _intermittent_projection(value, now) if intermittent else _loss_reference(value, now)
        if ref is not None and (intermittent or ref["affected_aps"] == 1):
            visible.append({"controller": slot, "ap_name": name, field: ref})
    return sorted(visible, key=lambda row: (-row[field]["observed_at"],
                                           row["controller"], row["ap_name"]))[:10]


def operator_ap_event_evidence(records, slots, *, now, flap_events=None, down_events=None):
    """Project retained in-memory facts, not a complete 24-hour inventory history.

    Records are the host's unfiltered physical AP groups, and lookups only
    address registered, authorized WLC slots. Never map by display name alone.
    """
    slots = frozenset(slots)
    identities = defaultdict(list)
    labels = {}
    moves = []
    for ap in records:
        if ap.get("identity_verified") is not True:
            continue
        physical = ap["physical_id"]
        label = ap["ap_name"]
        slot = ap["controller"]
        mac = physical.partition(":")[2]
        if slot not in slots or not _WIRED_EVENT_MAC.fullmatch(mac):
            continue
        # Count even a disallowed label toward ambiguity for this wired MAC.
        if ap.get("_loss_owner") == slot:
            identities[(slot, mac)].append(physical)
        if not safe_ap_loss_name(label):
            continue
        labels[physical] = label
        move = ap.get("_wlc_move_reference")
        if not isinstance(move, dict) or move.get("reference_only") is not True:
            continue
        at, before = move.get("observed_at"), move.get("from")
        if (isinstance(before, str) and before in slots and before != slot and move.get("to") == slot
                and type(at) is int and 0 <= now - at < 86400):
            moves.append(TimelineEvent("ap_owner_change", at, slot, physical, from_controller=before))

    inventory = []
    inventory_available = False
    for lookup, kind, projection in (
        (flap_events, "ap_flap", _intermittent_projection),
        (down_events, "ap_down_observed", _loss_reference),
    ):
        if not callable(lookup):
            continue
        for slot in sorted(slots):
            sample = lookup(slot)
            if not isinstance(sample, tuple):
                continue
            inventory_available = True
            for item in sample[:16]:
                if not isinstance(item, tuple) or len(item) != 3:
                    continue
                mac, name, value = item
                if not isinstance(mac, str) or not safe_ap_loss_name(name):
                    continue
                matches = identities.get((slot, mac), ())
                if len(matches) != 1 or labels.get(matches[0]) != name:
                    continue
                ref = projection(value, now)
                if ref is not None and (kind == "ap_flap" or ref["affected_aps"] == 1):
                    inventory.append(TimelineEvent(kind, ref["observed_at"], slot, matches[0]))

    def feed(available, events):
        ordered = sorted(events, key=lambda e: (-e.at, e.controller, e.physical_ap, e.kind))
        return TimelineSource("partial" if available else "unavailable", None, tuple(ordered))

    return {
        "inventory": feed(inventory_available, inventory),
        "owner": feed(bool(moves), moves),
    }, labels


def scoped_operator_timeline(view, *, slots, target_controller="", ap_token="", radio_anchor="",
                             commands=None, flap_events=None, down_events=None):
    """Read an exact registered target; repeat proof before disclosing the result."""
    slots = frozenset(slots)
    if target_controller and target_controller not in slots:
        raise LookupError("unknown timeline target")
    with view.lock:
        now = int(view.clock())
        current_rows = view.rows
        ap_index = view.ap_index
        owner_refs = view._ap_owner_refs
        published_at = view.meta.get("published_at")
        paused = bool(view.meta.get("paused"))
        fresh = (bool(view.meta.get("available")) and not paused
                 and type(published_at) is int and 0 <= now - published_at <= 20)
        grouped = defaultdict(list)
        if fresh:
            for row in view.rows:
                physical = ap_index.get(row["id"])
                if physical:
                    grouped[physical].append(row)
        records = []
        target = None
        incident_scope = None
        inventory_slot = target_controller
        for physical, rows in grouped.items():
            # A conflicting current owner is disqualifying even when not in
            # the caller's allowed controller set. Never merge by display name.
            observed = [row for row in rows if row["freshness"] == "observed"]
            if not observed or len({row["controller"] for row in observed}) != 1:
                continue
            slot = observed[0]["controller"]
            names = {row["ap_name"] for row in observed}
            if slot not in slots or len(names) != 1 or not safe_ap_loss_name(observed[0]["ap_name"]):
                continue
            move = owner_refs.get(physical)
            row = dict(physical_id=physical, identity_verified=True, controller=slot,
                       ap_name=observed[0]["ap_name"],_loss_owner=slot)
            if (isinstance(move, tuple) and len(move) == 3 and move[1] == slot):
                row["_wlc_move_reference"] = dict(
                    observed_at=move[2], reference_only=True,
                    **{"from":move[0],"to":move[1]},
                )
            records.append(row)
            matched_ap = ap_token and view.token("obs-ap\0" + physical) == ap_token
            matching_radios = [row for row in observed if row["id"] == radio_anchor] if (
                radio_anchor and ap_index.get(radio_anchor) == physical) else ()
            if matched_ap or len(matching_radios) == 1:
                if target is not None:
                    raise LookupError("ambiguous timeline target")
                target, inventory_slot = physical, slot
                if matching_radios:
                    radio = matching_radios[0]
                    private_id = getattr(view, "index", {}).get(radio_anchor)
                    if private_id and radio.get("incident_id"):
                        incident_scope = (radio["incident_id"], private_id, slot, radio.get("band"))
        if (ap_token or radio_anchor) and target is None:
            raise LookupError("unknown timeline target")

    def narrow(lookup):
        return (lambda slot: lookup(slot) if slot == inventory_slot else None) if callable(lookup) else None

    sources, labels = operator_ap_event_evidence(records, slots, now=now,
        flap_events=narrow(flap_events) if fresh else None,
        down_events=narrow(down_events) if fresh else None,
    )
    if target_controller and not paused and callable(commands):
        source = commands(target_controller, now=now)
        if isinstance(source, TimelineSource):
            sources["command"] = source
    payload = operator_event_timeline(now=now,sources=sources,controllers=slots,labels=labels,
                                      target_ap=target or "",target_controller=target_controller)
    if radio_anchor:
        context = []
        if callable(commands):
            source = commands(inventory_slot, now=now)
            if isinstance(source, TimelineSource):
                wlc = operator_event_timeline(now=now, sources={"command":source},
                                               controllers={inventory_slot},labels={},limit=64)
                context.extend(dict(kind=row["kind"],at=row["at"],controller=row["controller"],
                                    command=row["command"],scope="wlc")
                               for row in wlc["events"] if row["kind"] == "command_delay")
        read = getattr(getattr(view, "incidents", None), "timeline_congestion_time", None)
        if incident_scope and callable(read):
            stamp = read(*incident_scope, start=payload["start"], end=payload["end"])
            if type(stamp) is int and payload["start"] <= stamp < payload["end"]:
                context.append(dict(kind="rf_congestion",at=stamp,controller=inventory_slot,scope="radio"))
        payload["chart_context"] = sorted(context,key=lambda row:(-row["at"],row["kind"],row.get("command","")))
    with view.lock:
        if (view.rows is not current_rows or view.ap_index is not ap_index
                or view._ap_owner_refs is not owner_refs
                or view.meta.get("published_at") != published_at or bool(view.meta.get("paused")) != paused
                or (fresh and not view.meta.get("available"))):
            return None
    return payload


def _ap_model_chips(view, matched, records, cache, selected):
    """Count existing verified AP rows, never infer a model from the display name."""
    models_by_wlc = (cache or {}).get("ap_model_identity") or {}
    identities = {row["id"]: (row["controller"], row["physical_id"].partition(":")[2])
                  for row in records}
    labels = {}
    counts = Counter()
    tokens = {}
    for row in matched:
        wlc, mac = identities[row["id"]]
        label = models_by_wlc.get(wlc, {}).get(mac)
        if isinstance(label, str) and len(label) <= 9 and AP_MODEL.fullmatch(label.strip()):
            normalized = label.strip().upper().removeprefix("AP").lstrip("- ")
            name = f"AP-{normalized}"
            if name not in tokens:
                tokens[name] = view.token("obs-ap-model\0" + name)
            token = tokens[name]
            labels[row["id"]] = token
            counts[(name, token)] += 1
    ordered = sorted(counts, key=lambda key: (-counts[key], key[0]))
    visible = ordered[:12]
    if selected and (chosen := next((key for key in ordered if key[1] == selected), None)) and chosen not in visible:
        visible[-1] = chosen
    return {
        "items": [{"id": token, "label": label, "total": counts[(label, token)]} for label, token in visible],
        "unknown": len(matched) - len(labels), "distinct": len(ordered), "selected": selected,
        "selection_unavailable": bool(selected and selected not in labels.values()),
    }, ([row for row in matched if labels.get(row["id"]) == selected] if selected else matched)


def _withhold_current_ap_counts(reading):
    # A stored, now-unidentified Radio already has a precise absence reason.
    # Keep it when projecting review/detail instead of replacing it with a
    # generic failure. Never carry forward its previous count or timestamp.
    prior = reading.get("client_total") or {}
    delayed = prior.get("state") == "delayed" and prior.get("reason") == "no_current_count"
    reading["review_rf_reasons"]=[]
    reading["total_clients"] = reading["partial_clients"] = None
    reading["clients_by_band"] = {}
    reading["client_total"] = {
        "state": "delayed" if delayed else "unmeasured",
        "reason": "no_current_count" if delayed else "current_observation_unavailable",
        "valid_radios": 0, "expected_radios": None, "observed_at": None,
    }


def summarize_aps(view, *, source, query="", controller="", band="", freshness="", risk_status="",
                  page=1, size=50, desktop_cache=None, interests=None, quick="", sort="", operator_summary=False, maintenance="",
                  areas=False, area="", channel=None, channel_at=None, ap_client_surge=None, ap_loss=None, ap_group_loss=None, ap_loss_events=None, ap_loss_service_slots=(), ap_intermittent=None, ap_intermittent_events=None, pins=(), pins_only=False,
                  area_chips=False, chip="", model_chips=False, model="", ap_locations=None, ap_location_search=None,
                  service_ap_alias_search=None,
                  ap_note_ref=None, observed_order="",
                  rf_list_reference=(DEFAULT_RF_POLICY, "standard"), observed_rf_basis="",
                  review_mode="", review_context=None, _all_review_rows=False, clusters=False):
    """Physical AP-centric list strictly separated from unidentified source-attributed observations."""
    rf_policy, rf_state = rf_list_reference
    rf_basis = rf_policy.policy_version if rf_policy is not None else "unverified"
    rf_display = {"state": rf_state, "basis": rf_basis, "sample": "current_radio_observation",
                  "thresholds": rf_policy.thresholds_dict() if rf_policy is not None else None}
    validate_filters(controller, band)
    terms, macs = ap_search_terms(query)
    q = query.strip()
    if freshness not in _FRESHNESS_STATES:
        raise ValueError("invalid freshness filter")
    if risk_status and risk_status not in _POLICY_STATES:
        raise ValueError("invalid risk_status filter")
    if quick not in ("", "attention", "high_utilization", "factory_name", "long_down", "intermittent") or sort not in ("", "name", "severity", "recent_change", "total_clients", "total_clients_asc", *OBSERVATION_METRIC_SORTS):
        raise ValueError("invalid AP quick filter or ordering")
    if (not isinstance(pins, (tuple, list)) or len(pins) > 20 or
            any(not isinstance(pin, str) or not re.fullmatch(r"[a-f0-9]{32}", pin) for pin in pins)
            or len(set(pins)) != len(pins)):
        raise ValueError("invalid AP pins")
    pin_rank = {pin: index for index, pin in enumerate(pins)}
    page, size = _parse_page_args(page, size, limit=200)
    if observed_rf_basis and observed_rf_basis != rf_basis:
        # Check input validity before dropping a previously displayed policy's order.
        observed_page([], (), page, size, observed_order)
        observed_order = ""
    maintenance_ids(maintenance)  # Validate the retired query parameter for old bookmarks.
    if (area and (not areas or not AREA_ID.fullmatch(area))) or (
            channel is not None and (not areas or not area or not controller
                                     or band not in _BAND_ORDER or type(channel) is not int or not 1<=channel<=233)
    ) or (channel_at is not None and (channel is None or type(channel_at) is not int or channel_at<0)):
        raise ValueError("invalid operator area scope")

    if (area_chips and (areas or quick == "long_down")) or (chip and (not area_chips or not AREA_ID.fullmatch(chip))):
        raise ValueError("invalid area chip scope")
    if (model_chips and quick == "long_down") or (model and (not model_chips or not AREA_ID.fullmatch(model))):
        raise ValueError("invalid AP model scope")
    effective_cache = desktop_cache if source == "desktop" else None
    if type(pins_only) is not bool or (pins_only and quick == "long_down"):
        raise ValueError("invalid AP interest filter")
    long_down = quick == "long_down"
    down_panel = _inventory_ap_panel(
        effective_cache, lookup_key="ap_down_reports", controller=controller, query=q.casefold(),
        size=size if long_down else 10, page=page if long_down else 1,
        threshold=0,
        compatible=(not band or band == "unknown") and not (risk_status or freshness or area or channel),
    ) if (not quick or long_down) and not (chip or model or pins_only) else None
    if long_down:
        # This scope is deliberately independent of physical AP and Radio.
        return {
            "source": source, "scope": "explicit_inventory_down_only",
            "registered_controllers": list((effective_cache or {}).get("slots", {})),
            "rows": [], "total": down_panel["total"] if down_panel is not None else 0,
            "page": page, "size": size, "field_validated": False,
            **({"down_inventory": down_panel} if down_panel is not None else {}),
        }
    idle_panel = _inventory_ap_panel(
        effective_cache, lookup_key="ap_idle_reports", controller=controller, query=q.casefold(),
        size=10, page=1, threshold=86400,
        compatible=not (band or risk_status or freshness or area or channel),
    ) if not (quick or chip or model or pins_only) else None
    with view.lock:
        now = int(view.clock())
        meta = dict(view.meta)
        available = bool(meta.get("available") and 0 <= now - meta.get("published_at", 0) <= 20)
        service_area_refs = getattr(view, "_ap_area_loss_refs", ()) if available else ()
        surge_enabled = (available and not meta.get("paused") and callable(ap_client_surge)
                         and not (band or channel is not None or query_channel(q.casefold()) is not None
                                  or freshness == "stale_or_unconfirmed"))
        transition_scope = (available and not meta.get("paused")
                            and not (band or channel is not None or query_channel(q.casefold()) is not None or freshness))
        loss_enabled = transition_scope and callable(ap_loss)
        intermittent_enabled = transition_scope and callable(ap_intermittent)
        pub_state, ctrl_map, ctrl_items, _, raw_unidentified = view._radio_observation_context(
            now, controller=controller, band=band, query=q.casefold(),
        )
        reg_ids, _, _ = view.cluster_continuity()
        ap_controllers = dict.fromkeys(r["controller"] for r in view.rows if view.ap_index.get(r["id"]) is not None)
        mapped_macs = {entry.partition(":")[2].lower() for entry in view.ap_index.values() if isinstance(entry, str)} if callable(ap_loss_events) or callable(ap_intermittent_events) else set()
        records, unid_stored, unid_desktop = _build_physical_ap_groups(
            view, now, available=available, pub_state=pub_state, ctrl_map=ctrl_map, desktop_cache=effective_cache,
            controller_filter=controller, include_client_surge=surge_enabled, include_loss=loss_enabled or intermittent_enabled,
            rf_reference=rf_policy, collection=review_context,
        )

        # The detail panel shows the first 16 hexadecimal digits. Match that
        # prefix or a longer ID, never a raw client MAC or an expired record.
        client_matches = set()
        client_query = source == "desktop" and bool(re.fullmatch(r"[a-fA-F0-9]{16,32}", q))
        if client_query and not meta.get("paused"):
            owners = view.client_ap_owners()
            for client in view.current_client_rows(now):
                if client["id"].lower().startswith(q.lower()) and band_matches(client["band"], band):
                    owner = owners.get((client["controller"], client["ap_name"]))
                    if owner and (not controller or client["controller"] == controller):
                        client_matches.add(owner)

    # Derive collisions on the authorized scope before search, status, pin or
    # page filtering. Never group or open physical APs by the display name.
    names = Counter(ap["ap_name"].strip().casefold() for ap in records)
    if review_mode:
        names.update(c["name"].strip().casefold() for c in (review_context or {}).get("ledger_only", ())
                     if not controller or c["controller"] == controller)
    cluster_summary = None
    if clusters:
        from .ap_cluster_summary import ClusterSummary
        cluster_summary = ClusterSummary(view.observation_scope, ctrl_map, records,
            dict(review_context or {}, available=available, paused=meta.get("paused")))
    # Opaque pins only narrow already-authorized physical records. Apply
    # them before summaries, groups and paging, never to a displayed page.
    if pins_only:
        pin_fingerprint = getattr(interests, "ap_fingerprint", None)
        records = [ap for ap in records if available and callable(pin_fingerprint) and
                   view.token("physical-ap\0" + pin_fingerprint(ap["physical_id"])) in pin_rank] if pin_rank else []
    registered_controllers = list(dict.fromkeys([
        *(reg_ids or ()),
        *((effective_cache or {}).get("slots") or {}).keys(),
        *ap_controllers,
    ]))

    folded = q.casefold()
    ap_matches = ap_name_matcher(q)
    channel_query = query_channel(folded)
    # Only an explicit AP text search reads the optional, bounded alias metadata.
    # The ordinary publication/list poll keeps the existing visible-page lookup.
    # The Service caller provides a private per-account lookup only for a
    # page-bound session. Never resolve its aliases for a cached publication.
    search_scope = (ap_location_search if source == "desktop" else service_ap_alias_search
                    if source == "service" and available and not meta.get("paused") else None)
    aliases = search_scope() if folded and channel_query is None and callable(search_scope) else None
    area_loss_panel = _ap_area_loss_panel(
        source, effective_cache, service_area_refs, now=now, controller=controller, query=folded,
        impact_lookup=ap_group_loss if not meta.get("paused") else None,
    ) if not (pins_only or band or risk_status or freshness or area or chip or model or channel_query or quick) else []
    inventory_loss, inventory_intermittent = [], []
    if (available and not pins_only and not meta.get("paused") and page == 1
            and not (band or risk_status or freshness or area or chip or model or channel is not None
                     or channel_query is not None or quick)):
        proven_slots = (ap_loss_service_slots if source == "service"
                        else tuple((effective_cache or {}).get("slots") or {}))
        if callable(ap_loss_events):
            inventory_loss = _inventory_ap_event_rows(
                ap_loss_events, proven_slots, mapped_macs, now=now, selected=controller, query=folded)
        if callable(ap_intermittent_events):
            inventory_intermittent = _inventory_ap_event_rows(
                ap_intermittent_events, proven_slots, mapped_macs, now=now, selected=controller,
                query=folded, intermittent=True)
    matched = []
    display_radios = {}
    with_reference = 0
    for ap in records:
        location = None
        if quick == "factory_name" and not ap["factory_name"]:
            continue
        if band:
            if band == "unknown":
                if ap["bands"] and not any(band_matches(b, "unknown") for b in ap["bands"]):
                    continue
            elif band not in ap["bands"]:
                continue
        if freshness and ap["freshness"] != freshness:
            continue
        if risk_status and ap["risk_status"] != risk_status:
            continue
        if folded:
            fields = (
                ap["ap_name"], *ap["observed_names"], *ap["controllers"], *ap["bands"],
                *ap["channels"], ap["model"] or "", ap["ap_group"] or "",
                *ap["ssids"], *ap["bssids"], ap["id"],
            )
            matching_channel = channel_query is not None and any(
                r["channel"] == channel_query and band_matches(r.get("band"), band) for r in ap["_radios"]
            )
            match_exact = matches_ap(terms,macs,(ap["ap_name"], *ap["observed_names"]),ap["physical_id"],ap["bssids"])
            if ap["physical_id"] in client_matches:
                match_exact = True
                ap["search_match"] = "client"
            elif any(folded in value.casefold() for value in ap["ssids"]):
                ap["search_match"] = "ssid"
            elif any(folded in value.casefold() for value in ap["bssids"]) or (
                    macs and matches_ap(terms, macs, (), "", ap["bssids"])):
                ap["search_match"] = "bssid"
            if not match_exact and (terms.bulk or macs):
                continue
            if not match_exact and not matching_channel and not any(folded in str(v).casefold() for v in fields):
                if callable(aliases) and (source == "desktop" or ap["display_fresh_radio_count"] > 0):
                    location = aliases(ap["physical_id"])
                if not isinstance(location,str) or (folded not in location.casefold() and not ap_matches(location)):
                    continue
        scoped = current_channel_rows(ap,band,channel,channel_at) if channel is not None else None
        if scoped == []:
            continue
        if channel_query is not None and not matching_channel:
            continue
        reading = _ap_operator_reading(ap, band, radio_channel=channel_query, scoped=scoped,
                                       include_bands=False)
        display_radios[ap["id"]] = [
            r for r in (ap["_radios"] if scoped is None else scoped)
            if band_matches(r.get("band"), band)
            and (channel_query is None or _reading_radio_channel(r) == channel_query)]
        with_reference += reading["level"] is not None
        ap_display_id = maintenance_id(view, ap["physical_id"])
        if scoped is not None:
            reading.pop("delta", None)  # Comparing maxima across channel membership changes is not valid.
            reading.pop("trend", None)
            reading.pop("prior_normal", None)
            reading.pop("new_issue", None)
            reading.pop("client_reference", None)  # A channel slice may omit other Radios.
        if rf_policy is None or rf_basis != DEFAULT_RF_POLICY.policy_version:
            # Transition context was created using the independent baseline.
            for key in ("new_issue", "prior_normal", "recent_change_at"):
                reading.pop(key, None)
        if not available or meta.get("paused"):
            _withhold_current_ap_counts(reading)
        if scoped is not None or not available or meta.get("paused"):
            reading.pop("recent_change_at", None)
        if not available or meta.get("paused"):
            reading.pop("client_reference", None)
            reading.pop("prior_normal", None)
            reading.pop("new_issue", None)
        if quick == "attention" and reading["level"] not in ("danger","watch"):
            continue
        if quick == "high_utilization" and (reading["utilization"] is None or reading["utilization"] < UTILIZATION_DANGER):
            continue
        # A quick filter needs evidence before ordering, totals and pagination.
        # Other views still resolve it lazily, only for displayed rows.
        intermittent = None
        if quick == "intermittent":
            if not intermittent_enabled:
                continue
            intermittent = _ap_intermittent_reference(ap, ap_intermittent, now)
            if intermittent is None:
                continue
        item = {k: v for k, v in ap.items() if not k.startswith("_") and k != "physical_id"}
        if intermittent is not None:
            item["intermittent_reference"] = intermittent
        if ap["_wlc_move_reference"]:
            item["wlc_move_reference"] = ap["_wlc_move_reference"]
        if "client_reference" not in reading:
            reading.pop("client_peak_radio", None)
        item["operator_reading"] = reading
        if location:item["location" if source=="desktop" else "operator_location_alias"] = location
        item["maintenance_id"] = ap_display_id
        if (operator_summary and available and not meta.get("paused")
                and channel_at is None):
            item["statistics_sample"] = _ap_statistics_sample(display_radios[ap["id"]], band)
        if scoped is not None:
            notes = [r["noise"] for r in scoped if number(r.get("noise"),-130,0) is not None]
            item.update(max_utilization=reading["utilization"],max_interference=reading["interference"],
                        worst_noise=max(notes, default=None),radio_count=len(scoped),fresh_radio_count=len(scoped))
        matched.append(item)

    if quick == "intermittent" and not sort:
        matched.sort(key=lambda ap: (
            -((ap.get("intermittent_reference") or {}).get("transitions") or 0),
            -((ap.get("intermittent_reference") or {}).get("observed_at") or 0),
            ap["ap_name"].casefold(), ap["id"],
        ))

    metric = {"utilization":"utilization", "interference":"interference", "clients":"concurrent_clients", "total_clients":"total_clients"}.get(
        sort.removesuffix("_asc"))
    if metric:
        direction = 1 if sort.endswith("_asc") else -1
        def rank(ap):
            value = ap["operator_reading"].get(metric)
            reading = ap["operator_reading"]
            incomplete = {"partial": 0, "unmeasured": 1, "delayed": 2, "withheld": 3}
            group = incomplete.get(reading["client_total"]["state"], 4) if metric == "total_clients" and value is None else 0
            return (value is None, group, 0 if value is None else direction * value,
                    ap["ap_name"].casefold(), ap["id"])
        matched.sort(key=rank)
    elif sort in ("severity", "recent_change"):
        matched.sort(key=lambda ap: (
            -(ap["operator_reading"].get("recent_change_at") or 0) if sort == "recent_change" else 0,
            reference_severity_rank(ap["operator_reading"]["level"]),
            ap["ap_name"].casefold(), ap["controller"], ap["id"],
        ))
    chip_data = None
    if area_chips:
        chip_data, matched = area_filter_chips(view, matched, {ap["id"]: ap for ap in records}, chip,
                                               available=available and not meta.get("paused"))
        if chip:
            with_reference = sum(row["operator_reading"]["level"] is not None for row in matched)
    model_data = None
    if model_chips:
        model_data, matched = _ap_model_chips(
            view, matched, records, effective_cache if available and not meta.get("paused") else None, model)
        if model:
            with_reference = sum(row["operator_reading"]["level"] is not None for row in matched)
    summary = None
    if operator_summary or quick:
        summary = {"inventory": len(records), "matched": len(matched),
                   "danger": sum(a["operator_reading"]["level"]=="danger" for a in matched) if with_reference else None,
                   "watch": sum(a["operator_reading"]["level"]=="watch" for a in matched) if with_reference else None,
                   "bands": sorted({b for ap in records for b in ap["bands"] if b in _BAND_ORDER}, key=_BAND_ORDER.__getitem__),
                   "reference_only": True}

    # Filter unidentified observations by the same scope without mixing them into physical APs.
    filtered_stored_unid = [
        r for r in unid_stored
        if (not controller or r["controller"] == controller)
        and band_matches(r.get("band"), band)
        and (not folded or terms.matches(r["ap_name"]) or
             not terms.bulk and any(folded in str(r.get(k) or "").casefold() for k in ("ap_name", "controller", "band", "channel")))
    ]
    filtered_desktop_unid = [
        r for r in unid_desktop
        if (not controller or r["controller"] == controller)
        and (not band or band == "unknown")
        and (not folded or terms.matches(r["ap_name"]) or
             not terms.bulk and any(folded in str(r.get(k) or "").casefold() for k in ("ap_name", "controller", "ap_group", "model")))
    ]

    area_data = None
    if areas:
        area_data, matched = area_groups(view, matched, {ap["id"]:ap for ap in records}, area,
                                         hidden=frozenset(), channel=channel, channel_at=channel_at)
    # Client-supplied tokens are presentation hints, not authorization. They
    # can only reprioritize already matched, verified rows, never admit one.
    fingerprint = getattr(interests, "ap_fingerprint", None)
    can_pin = available and callable(fingerprint)
    label_scope = source == "desktop" and callable(ap_locations)
    physical_by_token = {r["id"]: r["physical_id"] for r in records} if can_pin or label_scope or callable(ap_note_ref) else {}
    pin_tokens = {}

    def interest_token(row):
        if row["display_fresh_radio_count"] > 0:
            if row["id"] not in pin_tokens:
                pin_tokens[row["id"]] = view.token("physical-ap\0" + fingerprint(physical_by_token[row["id"]]))
            return pin_tokens[row["id"]]
        return None

    if can_pin and pin_rank:
        matched.sort(key=lambda row: pin_rank.get(interest_token(row), len(pin_rank)))
    review_summary = None
    if review_mode:
        from .ap_incident_review import project_ap_review
        context = review_context or {}
        # Ledger-only service APs cannot be admitted by a Radio, model, area
        # or interest predicate. For broad WLC/text scope, include the exact
        # separately verified inventory identity before totals and pagination.
        if not (band or channel is not None or area or areas or chip or model or pins_only
                or freshness or risk_status or quick or channel_query is not None):
            wired_search = {view.token("search-wired\0" + mac) for mac in macs}
            for connection in context.get("ledger_only",()):
                if controller and connection["controller"]!=controller:
                    continue
                if (folded and not terms.matches(connection["name"])
                        and connection.get("_wired_search") not in wired_search
                        and (macs or terms.bulk or folded not in connection["controller"].casefold())):
                    continue
                token=connection["ap_token"]
                matched.append(dict(id=token,ap_name=connection["name"],controller=connection["controller"],
                    controllers=[connection["controller"]],ledger_only=True,ledger_ref=connection["ref"],
                    maintenance_id=connection.get("maintenance_id"),
                    operator_reading={"level":None,"fresh_rows":0,"scope_rows":0,"review_rf_reasons":[],
                                      "client_total":{"state":"unmeasured"}},
                    display_fresh_radio_count=0,fresh_radio_count=0,radio_count=0,
                    observed_at=connection.get("last_valid"),observation_status="unavailable"))
                display_radios[token]=[]
        cohort_targets={(row["id"],row["controller"]) for row in matched}
        review_summary, matched = project_ap_review(
            matched, connections=context.get("connections",()), hangs=context.get("hangs",()),
            incidents=context.get("incidents",()), mode=review_mode,
            collection=dict(context, available=available and context.get("publication",meta.get("published_at"))==meta.get("published_at"),
                            paused=meta.get("paused")),
            on_status=cluster_summary.observe if cluster_summary else None,
            preserve_order=bool(sort and sort!="severity"),coverage=context.get("coverage"))
        # Ledger-only rows enter after the physical Radio filters, and
        # review can withhold current totals on Radio-backed Down APs.
        # Apply explicit metric ordering to the final displayed values
        # before pagination: absent measurements sort last, never as zero.
        # Review severity retains its reason-priority ordering.
        if metric or any(row.get("ledger_only") for row in matched):
            if sort == "name":
                matched.sort(key=lambda ap:(ap["ap_name"].casefold(), ap["controller"].casefold(), ap["id"]))
            elif metric:
                matched.sort(key=rank)
            elif sort == "recent_change" or sort == "severity" and review_mode == "all":
                matched.sort(key=lambda ap: (
                    -(ap["operator_reading"].get("recent_change_at") or 0) if sort == "recent_change" else 0,
                    reference_severity_rank(ap["operator_reading"]["level"]),
                    ap["ap_name"].casefold(), ap["controller"], ap["id"],
                ))
            if (review_mode=="all" or sort and sort!="severity") and can_pin and pin_rank:
                matched.sort(key=lambda ap: pin_rank.get(interest_token(ap), len(pin_rank)))
        review_summary["complete"] = bool(context.get("complete") and available and not meta.get("paused")
                                          and not review_summary["unknown"])
        review_summary["coverage"] = context.get("coverage",{})
        review_summary["unlinked_connection"] = context.get("unlinked_connection",0)
        review_summary["unlinked_cases"] = context.get("unlinked_cases",0)
        # Account for historical cases with an opaque target but no verified
        # current AP in this cohort. For narrow filters do not invent a count.
        if context.get("unlinked_cases") is not None and "case_rows" in context:
            review_summary["unlinked_cases"]=sum(bool(case.get("impact")) and
                (case.get("target"),case.get("controller")) not in cohort_targets
                for case in context.get("case_rows",()))
            if review_summary["unlinked_cases"]:
                review_summary["complete"]=False
        if summary is not None:
            summary["matched"] = len(matched)
    total = len(matched)
    if _all_review_rows and review_mode:
        # Private NOC projection needs the complete cohort before paging,
        # not detailed per-AP band, alias, or historical reference enrichment.
        return {"rows":matched,"review_summary":review_summary,"published_at":meta.get("published_at")}
    statistics = _filtered_ap_statistics(matched) if operator_summary else None
    indices, changed = observed_page(matched, (row["id"] for row in matched), page, size, observed_order)
    displayed = [matched[i] for i in indices]
    if label_scope and displayed:
        labels = ap_locations(tuple(physical_by_token[row["id"]] for row in displayed if row["id"] in physical_by_token))
        for row in displayed:
            if name := labels.get(physical_by_token.get(row["id"])):
                row["location"] = name
    if (surge_enabled or loss_enabled or intermittent_enabled) and displayed:
        by_id = {r["id"]: r for r in records if r["_client_surge_owner"] or r["_loss_owner"]}
        for row in displayed:
            ap = by_id.get(row["id"])
            if ap is not None:
                if surge_enabled:
                    reference = _ap_client_surge_reference(ap, ap_client_surge, now)
                    if reference is not None:
                        row["client_surge_reference"] = reference
                if loss_enabled:
                    reference = _ap_loss_reference(ap, ap_loss, now)
                    if reference is not None:
                        row["loss_reference"] = reference
                if (intermittent_enabled and quick != "intermittent"
                        and (reference := _ap_intermittent_reference(ap, ap_intermittent, now))):
                    row["intermittent_reference"] = reference
    if callable(ap_note_ref):
        for row in displayed:
            if row["id"] in physical_by_token and (token := ap_note_ref(physical_by_token[row["id"]])):
                row["operator_note_id"] = token
    if can_pin:
        # No additional row or raw identity is serialized.
        for row in displayed:
            if (token := interest_token(row)) is not None:
                row["interest_group_id"] = token
    for row in displayed:
        row["duplicate_name"] = names[row["ap_name"].strip().casefold()] > 1
        row["operator_reading"]["band_readings"] = _band_readings(display_radios[row["id"]])
    return {
        "source": source,
        "available": available,
        "paused": bool(meta.get("paused")),
        "published_at": meta.get("published_at"),
        "scope": "verified_physical_aps_only",
        **({"search_coverage": {
            "clients": bool(view.client_enabled and available and not meta.get("paused")),
            "bss": any(ap["bss_count"] for ap in records),
        }} if q and source == "desktop" else {}),
        # The page may contain only stale APs or no matches. Use the selected
        # controllers' last successful observations, never the request time.
        "radio_observation": {"controllers": {"items": [
            {key: item[key] for key in ("last_radio_success_at", "scheduled_radio_interval")}
            for item in ctrl_items
        ]}},
        "rf_reference": rf_display,
        "registered_controllers": registered_controllers,
        "total": total,
        "page": page,
        "size": size,
        "rows": displayed,
        **({"filtered_statistics": statistics} if statistics is not None else {}),
        "order_changed": changed,
        **({"operator_summary":summary} if summary is not None else {}),
        **({"review_summary":review_summary} if review_summary is not None else {}),
        **({"cluster_summary":cluster_summary.rows} if cluster_summary else {}),
        **({"down_inventory": down_panel} if down_panel is not None else {}),
        **({"idle_inventory": idle_panel} if idle_panel is not None else {}),
        **({"ap_area_loss": area_loss_panel} if area_loss_panel else {}),
        **({"ap_inventory_loss": inventory_loss} if inventory_loss else {}),
        **({"ap_inventory_intermittent": inventory_intermittent} if inventory_intermittent else {}),
        **({"areas":area_data} if area_data is not None else {}),
        **({"area_chips":chip_data} if chip_data is not None else {}),
        **({"model_chips":model_data} if model_data is not None else {}),
        **({} if chip or model or pins_only else {"unidentified": {
            "raw_radio_reference": raw_unidentified,
            "stored_without_physical_id": {
                "count": len(filtered_stored_unid),
                "truncated": len(filtered_stored_unid) > 50,
                "rows": filtered_stored_unid[:50],
            },
            "desktop_source_aps": {
                "count": len(filtered_desktop_unid),
                "truncated": len(filtered_desktop_unid) > 50,
                "rows": filtered_desktop_unid[:50],
            },
            "note": "물리 AP(Wired MAC·AAC) 식별이 확정되지 않은 출처별 원본 관측은 위 물리 AP 목록에 합치지 않고 별도 표시합니다.",
        }}),
        "field_validated": False,
    }


def recent_ap_labels(view, tokens, *, source, controller="", desktop_cache=None):
    """Resolve only explicitly supplied opaque tokens through the existing physical AP boundary."""
    validate_filters(controller, "")
    with view.lock:
        now = int(view.clock())
        meta = view.meta
        available = bool(meta.get("available") and 0 <= now - meta.get("published_at", 0) <= 20)
        if not available or meta.get("paused"):
            return []
        pub_state, ctrl_map, _, _, _ = view._radio_observation_context(now, controller=controller)
        records, _, _ = _build_physical_ap_groups(
            view, now, available=available, pub_state=pub_state, ctrl_map=ctrl_map,
            desktop_cache=desktop_cache if source=="desktop" else None, controller_filter=controller,
        )
        wanted = set(tokens)
        labels = {row["id"]: row["ap_name"] for row in records if row["id"] in wanted}
        return [{"id": token, "ap_name": labels[token]} for token in tokens if token in labels]


def _area_neighbors(view, target, records, excluded):
    """Bounded authorized shortcuts, not a finding of physical proximity."""
    area, _, controller = ap_area(view, target)
    if not controller or maintenance_id(view, target["physical_id"]) in excluded:
        return []
    candidates = []
    for record in records:
        if (record["id"] == target["id"] or ap_area(view, record)[0] != area
                or maintenance_id(view, record["physical_id"]) in excluded):
            continue
        reading = _ap_operator_reading(record, "")
        candidates.append({"id": record["id"], "ap_name":record["ap_name"], "level":reading["level"]})
    priority = {"danger":0, "watch":1}
    return sorted(candidates, key=lambda x:(priority.get(x["level"],2),x["ap_name"].casefold(),x["id"]))[:3]


def ap_as_of(view, ap_token, at, *, slots, controller=""):
    """Read bounded stored RF observations for an exact currently known physical AP."""
    validate_filters(controller,"")
    slots=set(slots)
    cap=8
    span=900
    response={"id":ap_token,"at":at,"basis":"stored_radio_observation","expected_radios":0,"rows":[],
              "ap_operational_state":None,"window_seconds":span,"status":"unmeasured","spread_seconds":None}
    with view.lock:
        now=int(view.clock())
        if type(at) is not int or at>now or at<1:
            raise ValueError("invalid historical AP time")
        if controller and controller not in slots:
            return None
        scoped={token:physical for token,physical in view.ap_index.items() if isinstance(physical,str)}
        physical=next((physical for physical in set(scoped.values())
                       if view.token("obs-ap\0"+physical)==ap_token),None)
        if physical is None:
            return None
        anchors=defaultdict(set)
        for row in view.rows:
            token,slot=row["id"],row["controller"]
            if scoped.get(token)==physical and slot in slots:
                anchors[token].add(slot)
        if controller:
            anchors={token:owners for token,owners in anchors.items() if controller in owners}
        if not anchors:
            return None
        response["expected_radios"]=len(anchors)
        if len(anchors)>cap or at<now-7*86400 or view.pending_writes_blocked:
            return response | {"status":"outside_retention" if at<now-7*86400 else "withheld"}
        revision=view.publication_revision
    oldest=max(0,at-span)
    rows=[]
    for ident, owners in sorted(anchors.items()):
        if len(owners)!=1:
            continue
        slot=next(iter(owners))
        try:
            history=view.history(ident,oldest,at+1,"raw",controller=slot)
        except (ValueError,RuntimeError,OSError,sqlite3.Error):
            return response | {"status":"withheld"}
        if history.get("radio_id")!=ident or history.get("truncated") or not isinstance(history.get("rows"),list):
            return response | {"status":"withheld"}
        candidates=[sample for sample in history["rows"] if sample.get("controller")==slot
                    and type(sample.get("observed_at")) is int and oldest<=sample["observed_at"]<=at
                    and sample.get("band") in ("2.4GHz","5GHz","6GHz")]
        if not candidates:
            continue
        sample=max(candidates,key=lambda row:row["observed_at"])
        observed=sample["observed_at"]
        channel=sample.get("channel")
        rows.append({"observed_at":observed,"age_seconds":at-observed,"controller":slot,
                     "band":sample["band"],"channel":channel if type(channel) is int and 1<=channel<=233 else None,
                     "utilization":number(sample.get("utilization"),0,100),
                     "interference":number(sample.get("interference"),0,100),"noise":number(sample.get("noise"),-130,0)})
    with view.lock:
        if (revision!=view.publication_revision or view.pending_writes_blocked
                or any(view.ap_index.get(token)!=physical for token in anchors)):
            return response | {"status":"withheld"}
    if rows:
        rows.sort(key=lambda row:(row["controller"],row["band"],row["channel"] or 0,-row["observed_at"]))
        times=[r["observed_at"] for r in rows]
        response.update(rows=rows,spread_seconds=max(times)-min(times),
                        status="observed" if len(rows)==len(anchors) else "partial")
    return response


def ap_capacity_candidates(view, owner, threshold, *, lookup, maintenance="", stability=False):
    """Resolve exact current, identifiable same-WLC APs and reveal no wired IDs."""
    field = "stability" if stability else "capacity"
    safe = {"wlc":owner,field:None}
    with view.lock:
        now = int(view.clock())
        meta = view.meta
        if (not meta.get("available") or not 0<=now-meta.get("published_at",0)<=20
                or meta.get("paused") or meta.get("storage_error") or view.pending_writes_blocked):
            return safe
        state,controllers,_,_,_=view._radio_observation_context(now,controller=owner)
        rows,_,_=_build_physical_ap_groups(
            view,now,available=True,pub_state=state,ctrl_map=controllers,
            controller_filter=owner,include_client_surge=True)
        excluded=maintenance_ids(maintenance)|view.hourly_rf_service_exclusions
        names=Counter(row["ap_name"].casefold() for row in rows)
        allowed, rf = {}, {}
        frame=(view._operator_rf_frames.get(owner) or (None,))[0] if stability else None
        for row in rows:
            physical=row["physical_id"]
            mac=physical.partition(":")[2]
            name=row["ap_name"]
            if (row["_client_surge_owner"]==owner and len(row["observed_names"])==1
                    and MAC.fullmatch(mac) and safe_ap_loss_name(name) and names[name.casefold()]==1
                    and maintenance_id(view,physical) not in excluded):
                if mac in allowed:
                    return safe
                allowed[mac]=name
                if len(allowed)>AP_STABILITY_AP_LIMIT:
                    return safe
                if frame and 0<=now-frame[0]<=150:
                    rf[mac]=view.operator_stability_rf.days(owner,physical,name,now)
        revision=view.publication_revision
    if stability:
        history=lookup(owner,allowed) or {}
        result=rank_weekly_stability(now,((name,*history.get(mac,({},{})),rf.get(mac,{}))
                                         for mac,name in allowed.items()))
    else:
        result=lookup(owner,allowed,threshold)
    with view.lock:
        if revision!=view.publication_revision or view.pending_writes_blocked:
            return safe
    return safe|{field:result}


def area_client_trend(view, area_id, *, slots, lookup, maintenance="", weekly=False):
    """Redeem a current area token without accepting caller-supplied AP IDs."""
    with view.lock:
        now = int(view.clock())
        meta = view.meta
        available = bool(meta.get("available") and 0 <= now-meta.get("published_at", 0) <= 20
                         and not meta.get("paused") and not meta.get("storage_error")
                         and not view.pending_writes_blocked)
        state, controllers, _, _, _ = view._radio_observation_context(now)
        rows, _, _ = _build_physical_ap_groups(
            view, now, available=available, pub_state=state, ctrl_map=controllers,
            include_client_surge=True)
        classified = [(ap_area(view,row),row) for row in rows]
        def _matches_area(group, row):
            token, lbl, sl = group
            if token == area_id:
                return True
            if sl and lbl:
                site = (row.get("physical_id") or "").partition(":")[0]
                if site and view.token("operator-area\0" + site + "\0" + sl + "\0" + lbl) == area_id:
                    return True
            return False
        cohort = [(group,row) for group,row in classified if _matches_area(group, row)]
        if not cohort:
            return None
        _, label, owner = cohort[0][0]
        if not owner or owner not in slots:
            return None
        field = "week" if weekly else "trend"
        safe = {"id":area_id, "label":label, field:None}
        excluded = maintenance_ids(maintenance) | view.hourly_rf_service_exclusions
        if not available:
            return safe
        selected = cohort
        if weekly:
            selected = [(group,row) for group,row in classified if group[2]==owner]
            for group,row in classified:
                if not group[2] and owner in row["controllers"] and any(
                    area_prefix(name) for name in row["observed_names"]
                ):
                    return safe  # A named area cannot be silently omitted on owner conflict.
        owned = {}
        for (token, name, _),row in selected:
            if row["_client_surge_owner"]!=owner or maintenance_id(view,row["physical_id"]) in excluded:
                return safe
            mac = row["physical_id"].partition(":")[2]
            if not MAC.fullmatch(mac):
                return safe
            members = owned.setdefault(name,(token,set()))
            if members[0]!=token or mac in members[1]:
                return safe
            members[1].add(mac)
        cohorts = {name:frozenset(members) for name,(_,members) in owned.items()}
        if len(cohorts)>AREA_LIMIT:
            return safe
        revision = view.publication_revision
    result = lookup(owner,cohorts) if weekly else lookup(owner,label,cohorts[label])
    with view.lock:
        if view.publication_revision != revision or view.pending_writes_blocked:
            return safe
    return safe | {field:result}


def ap_weekday_clients(view, ap_token, *, controller="", maintenance="", lookup=None):
    """Exact fresh physical-owner proof, then a narrow read of local scalars only."""
    validate_filters(controller,"")
    excluded=maintenance_ids(maintenance) | view.hourly_rf_service_exclusions
    with view.lock:
        now=int(view.clock())
        meta=view.meta
        available=bool(meta.get("available") and 0<=now-meta.get("published_at",0)<=20
                       and not meta.get("paused") and not meta.get("storage_error") and not view.pending_writes_blocked)
        state,controllers,_,_,_=view._radio_observation_context(now,controller=controller)
        rows,_,_=_build_physical_ap_groups(view,now,available=available,pub_state=state,ctrl_map=controllers,
                                             controller_filter=controller,include_client_surge=True)
        ap=next((r for r in rows if r["id"]==ap_token),None)
        if not ap:
            return None
        owner=ap["_client_surge_owner"] if available else None
        physical=ap["physical_id"]
        revision=view.publication_revision
        if not owner or maintenance_id(view,physical) in excluded or not callable(lookup):
            return {"id":ap_token,"pattern":None}
    raw=lookup(owner,physical.partition(":")[2])
    with view.lock:
        valid=revision==view.publication_revision
    return {"id":ap_token,"pattern":raw if valid else None}


def ap_detail(view, ap_token, *, source, role, desktop_cache=None, interests=None, controller="",
              area_reference=False, maintenance="", ap_client_surge=None, ap_loss=None, ap_intermittent=None, ap_note_ref=None, summary_only=False, review_rf_reference=DEFAULT_RF_POLICY, collection=None):
    """Detailed read model for one verified physical AP (inventory, radios/RF, SSID/BSSID, clients, history)."""
    validate_filters(controller, "")
    maintenance_ids(maintenance)  # Legacy bookmarks can still contain this validated hint.
    effective_cache = desktop_cache if source == "desktop" else None
    with view.lock:
        now = int(view.clock())
        meta = dict(view.meta)
        available = bool(meta.get("available") and 0 <= now - meta.get("published_at", 0) <= 20)
        pub_state, ctrl_map, _, _, _ = view._radio_observation_context(now, controller=controller)
        surge_enabled = available and not meta.get("paused") and callable(ap_client_surge)
        loss_enabled = available and not meta.get("paused") and callable(ap_loss)
        intermittent_enabled = available and not meta.get("paused") and callable(ap_intermittent)
        records, _, _ = _build_physical_ap_groups(
            view, now, available=available, pub_state=pub_state, ctrl_map=ctrl_map, desktop_cache=effective_cache,
            controller_filter=controller, include_client_surge=surge_enabled, include_loss=loss_enabled or intermittent_enabled,
            review_rf_reference=review_rf_reference, collection=collection,
        )
        target = next((r for r in records if r["id"] == ap_token), None)
        if target is None:
            return None
        controls = collection or {}
        current = (available and not meta.get("paused") and
                   target["controller"] not in controls.get("paused_controllers", ()) and
                   target["observed_at"] > controls.get("stopped_at", {}).get(target["controller"], 0))
        channel_reference = cochannel_reference(view, target, records,
            excluded=frozenset(), maintenance_id=maintenance_id
        ) if area_reference and current else None
        area_neighbors = _area_neighbors(view, target, records, frozenset()) if area_reference and current else []
        physical = target["physical_id"]
        if summary_only:
            from .ap_client_usage import ap_summary
            summary = ap_summary(target, meta, source=source, available=current,
                                 cache=effective_cache, now=now)
            current_reading = _ap_operator_reading(target, "", include_bands=False)
            counts = {key: current_reading.get(key) for key in ("total_clients","partial_clients","client_total","clients_by_band",
                "fresh_rows","scope_rows","oldest_observed_at","review_rf_reasons","review_observed_at","review_incomplete","rf_grade","level")}
            if summary["status"] != "current":
                counts = {"total_clients": None, "partial_clients": None, "clients_by_band": {},
                          "client_total": {"state": "delayed", "reason": "no_current_count",
                                           "valid_radios": 0, "expected_radios": None, "observed_at": None},
                          "fresh_rows":0,"scope_rows":current_reading["scope_rows"],"review_rf_reasons":[]}
            summary["maintained"] = False
            summary["operator_reading"] = counts
            return summary
        identity = interests.ap_fingerprint(physical) if (interests is not None and hasattr(interests, "ap_fingerprint")) else physical
        interest_group_id = view.token("physical-ap\x00" + identity)
        # Resolve exact owner/name pairs before limiting the result. Filtering
        # a text-search page afterwards drops AP-1 when AP-10 fills the page.
        owners = view.client_ap_owners()
        pairs = {(r["controller"], r["ap_name"]) for r in target["_radios"]}
        verified = {pair for pair in pairs if owners.get(pair) == physical}
        client_snapshot = view.clients_page(ap_pairs=verified, size=100)
        matched_clients = list({row["id"]:row for row in client_snapshot["rows"]}.values())
        client_refresh_after = client_snapshot["refresh_after"]
        # Extract anchor observations from the underlying stored rows if still fresh.
        anchors = []
        seen_anchor = set()
        for r in target["_radios"]:
            raw_row = next((x for x in view.rows if x["id"] == r["id"]), None)
            anc = (raw_row or {}).get("ap_anchor") if available and r["freshness"] == "observed" else None
            if not anc:
                continue
            for obs in anc.get("observations") or ():
                if now < obs.get("valid_until", 0) and 0 <= now - obs.get("observed_at", 0) <= 600:
                    key = (obs.get("source"), obs.get("kind"), tuple(obs.get("roles") or ()), obs.get("observed_at"))
                    if key not in seen_anchor:
                        seen_anchor.add(key)
                        anchors.append({k: v for k, v in obs.items() if k != "valid_until"})

    surge_reference = (_ap_client_surge_reference(target, ap_client_surge, now)
                       if surge_enabled and current
                       else None)
    loss_reference = (_ap_loss_reference(target, ap_loss, now)
                      if loss_enabled and current
                      else None)
    intermittent_reference = (_ap_intermittent_reference(target, ap_intermittent, now)
                              if intermittent_enabled and current
                              else None)
    inventory_flap, client_drop, inventory_recheck = None, None, None
    if source == "desktop" and current and isinstance(effective_cache, dict):
        lookup = effective_cache.get("ap_stability_evidence")
        if callable(lookup):
            # This identity was verified by the diagnostic view. Never join
            # an event to an AP by a display name or a potentially reused IP.
            inventory_flap, client_drop = lookup(target["controller"], physical.split(":", 1)[1]) or (None, None)

        owner = target["controller"]
        slot = effective_cache.get("slots", {}).get(owner, {})
        pending = effective_cache.get("desktop_inventory_status")
        if (callable(pending) and slot.get("running") is True and not slot.get("stale")
                and not target["_client_owner_conflict"]):
            inventory_recheck = pending(owner, now)

    radios = [{k: v for k, v in row.items() if not k.startswith("_")}
              for row in target["_radios"]]
    bsses = target["_bsses"]
    if source == "desktop":
        from .ap_client_usage import ap_summary
        group_summary = ap_summary(target,meta,source=source,cache=effective_cache,now=now,
            available=current)
        unique_name = not any(row is not target and target["controller"] in row["controllers"]
            and target["ap_name"].casefold() in {name.casefold() for name in row["observed_names"]}
            for row in records)
        grid = ssid_radio_grid(radios,bsses,(effective_cache or {}).get("slots",{}),
            owner=target["controller"],source=source,now=now,current=bool(current and unique_name and not target["_client_owner_conflict"]))
        impact_lookup=(effective_cache or {}).get("hang_packet_impact")
        if grid is not None and callable(impact_lookup):
            evidence=impact_lookup(target["controller"],physical)
            bss_sources=(effective_cache or {}).get("slots",{}).get(target["controller"],{}).get("sources",())
            receipt=[item for item in bss_sources if item.get("command")=="show ap bss-table"]
            if len(receipt)==1:
                grid=attach_packet_impact(grid,evidence,now=now,bss_at=receipt[0].get("last_success_at"))
        ssid_section = {
            "groups": group_summary["ssids"],
            **({"radio_grid":grid} if grid is not None else {}),
            "available": bool(bsses),
            "reason": "ok" if bsses else "no_cached_bss_for_ap",
            "scope": "desktop_cached_bss_and_association",
            "rows": bsses,
        }
    else:
        ssid_section = {
            "available": False,
            "reason": "service_raw_ssid_bssid_not_published",
            "scope": "service_redacted",
            "rows": [],
        }

    note_identity = ap_note_ref(physical) if callable(ap_note_ref) else None
    operator_reading = _ap_operator_reading(target, "", include_bands=False)
    if not current:
        _withhold_current_ap_counts(operator_reading)
        operator_reading.pop("client_reference", None)
        operator_reading.pop("client_peak_radio", None)
    operator_reading["band_readings"] = _band_readings(target["_radios"])
    return {
        "source": source,
        "available": available,
        "paused": bool(meta.get("paused")),
        "published_at": meta.get("published_at"),
        "id": target["id"],
        "operator_reading": operator_reading,
        **({"operator_note_id": note_identity} if note_identity else {}),
        "maintenance_id": maintenance_id(view, physical),
        **({"wlc_move_reference": target["_wlc_move_reference"]}
           if target["_wlc_move_reference"] and current
           else {}),
        **({"client_surge_reference": surge_reference} if surge_reference is not None else {}),
        **({"loss_reference": loss_reference} if loss_reference is not None else {}),
        **({"intermittent_reference": intermittent_reference} if intermittent_reference is not None else {}),
        **({"cochannel_reference":channel_reference} if channel_reference is not None else {}),
        **({"area_neighbors":area_neighbors} if area_neighbors else {}),
        "ap_name": target["ap_name"],
        "duplicate_name": any(ap is not target and ap["ap_name"].strip().casefold() == target["ap_name"].strip().casefold()
                              for ap in records),
        "observed_names": target["observed_names"],
        "controller": target["controller"],
        "controllers": target["controllers"],
        "identity_verified": True,
        "interest_group_id": interest_group_id,
        "anchor_radio_id": target["anchor_radio_id"],
        "inventory": {
            "ap_name": target["ap_name"],
            "observed_names": target["observed_names"],
            "controller": target["controller"],
            "controllers": target["controllers"],
            "model": target["model"],
            "ap_group": target["ap_group"],
            "inventory_status": target["inventory_status"],
            **({"inventory_recheck": inventory_recheck} if inventory_recheck else {}),
            **({"flap_threshold_met": True} if inventory_flap == 2 else {}),
            "active_listed": target["active_listed"],
            "inventory_at": target["inventory_at"],
            "active_at": target["active_at"],
            "inventory_source": "desktop_cached_inventory" if (source == "desktop" and target["inventory_status"] is not None) else "verified_radio_observation_only",
            "anchors": anchors,
        },
        "radios": radios,
        "ssids": ssid_section,
        "clients": {
            **({"recent_drop": {"previous": client_drop[0], "current": client_drop[1]}} if client_drop else {}),
            "general_association": {
                "available": target["assoc_clients_sum"] is not None or target["bss_clients_sum"] is not None,
                "assoc_clients_sum": target["assoc_clients_sum"],
                "bss_clients_sum": target["bss_clients_sum"],
                "raw_mac_exposed": False,
                "note": "개별 단말 MAC은 기본 수집에 노출하지 않습니다. BSS 연결 수와 show ap association 집계는 별도 기준입니다.",
            },
            "attested_detail": {
                "enabled": bool(client_snapshot.get("enabled")),
                "available": bool(client_snapshot.get("available")),
                "persistent_storage": False,
                "airtime_validated": False,
                "total": len(matched_clients),
                "ambiguous": pairs != verified,
                "truncated": client_snapshot["total"] > client_snapshot["size"],
                "rows": matched_clients,
                "refresh_after": client_refresh_after or 0,
            },
        },
        "history": {
            "anchor_radio_id": target["anchor_radio_id"],
            "radio_ids": [r["id"] for r in radios],
            "incident_ids": target["incident_ids"],
            "resolutions": ["raw", "5m", "1h"],
        },
        "field_validated": False,
    }


def _bss_warnings(slots, controllers):
    """Disclose only warning and matching capture metadata, never grant-only totals."""
    result = []
    for owner in sorted(controllers):
        for item in (slots.get(owner) or {}).get("sources", ()):
            if item.get("command") != "show ap bss-table" or item.get("status") != "parsed":
                continue
            diag = item.get("diagnostics") or {}
            trace = (diag.get("structure") or {}).get("trace") or {}
            if (diag.get("command_key") != item["command"] or trace.get("run_id") != item.get("run_id")
                    or "BSS_SECONDARY_TOTAL_MISMATCH" not in (diag.get("warning_codes") or ())):
                continue
            capture = item.get("capture") or {}
            binding = None
            if (capture.get("availability") == "available" and capture.get("relation") == "same_attempt"
                    and capture.get("snapshot_id") and item.get("run_id")
                    and capture.get("run_id") == item["run_id"] and type(capture.get("captured_at")) is int):
                binding = {key: capture[key] for key in ("run_id", "snapshot_id", "captured_at")}
            result.append({"controller": owner, "capture": binding})
    return result


def summarize_ssids(*, source, query="", controller="", band="", ssid="", ssid_kind="", page=1, size=50, desktop_cache=None):
    """AP auxiliary view: SSID aggregation & BSSID search (desktop cache only; service fails closed)."""
    validate_filters(controller, band)
    q = _validate_query(query)
    if not isinstance(ssid, str) or len(ssid) > 128 or any(ord(c) < 32 or ord(c) == 127 for c in ssid):
        raise ValueError("invalid ssid filter")
    if ssid_kind not in ("", "all", "exact"):
        raise ValueError("invalid ssid_kind filter")
    page, size = _parse_page_args(page, size)
    if ssid_kind == "exact":
        exact_filter = True
        exact_value = ssid
    elif ssid_kind == "all":
        exact_filter = False
        exact_value = None
    elif ssid == "__EMPTY__":
        exact_filter = True
        exact_value = ""
    elif ssid != "":
        exact_filter = True
        exact_value = ssid
    else:
        exact_filter = False
        exact_value = None

    if source != "desktop" or not isinstance(desktop_cache, dict):
        return {
            "source": source,
            "available": False,
            "reason": "service_raw_ssid_bssid_not_published",
            "scope": "service_redacted",
            "registered_controllers": [],
            "ssid_options": [],
            "selected_ssid": {"kind": "exact", "value": exact_value} if exact_filter else {"kind": "all"},
            "ssids": [],
            "ssid_total": 0,
            "bssids": [],
            "base_bssid_total": 0,
            "bssid_total": 0,
            "page": page,
            "size": size,
            "note": "서비스 공개 관측에는 원시 SSID/BSSID가 게시되지 않습니다. 관리자 권한의 승인된 단말 접속 이력은 운영 관리에서 조회할 수 있습니다.",
            "field_validated": False,
        }

    _, _, _, all_bsses = _index_desktop_aps_and_bsses(desktop_cache)
    folded = q.casefold()
    ap_matches = ap_name_matcher(q)
    scoped = []
    for row in all_bsses:
        if controller and row.get("controller") != controller:
            continue
        if not band_matches(row.get("band"), band):
            continue
        if folded:
            hay = (
                row.get("ssid") or "",
                row.get("bssid") or "",
                row.get("ap_name") or "",
                row.get("controller") or "",
                row.get("band") or "",
                str(row.get("channel") or ""),
            )
            if not any(folded in str(v).casefold() for v in hay) and not ap_matches(row.get("ap_name")):
                continue
        scoped.append(row)

    # Distinct exact SSID options computed after controller/band/query scope and before exact SSID filter.
    option_names = sorted({"" if row.get("ssid") is None else str(row.get("ssid")) for row in scoped})
    ssid_options = [{"kind": "exact", "value": name, "is_empty": name == ""} for name in option_names]

    filtered = [
        row for row in scoped
        if not exact_filter or ("" if row.get("ssid") is None else str(row.get("ssid"))) == exact_value
    ]

    # Group SSIDs preserving empty string "" and literal "미확인" distinctly!
    by_ssid = {}
    for row in filtered:
        key = row.get("ssid")
        key_str = "" if key is None else str(key)
        bucket = by_ssid.get(key_str)
        if bucket is None:
            bucket = {
                "ssid": key_str,
                "is_empty": key_str == "",
                "bssid_count": 0,
                "aps": set(),
                "wlcs": set(),
                "bands": set(),
                "bss_clients_sum": 0,
                "bss_clients_measured": False,
                "assoc_clients_sum": 0,
                "assoc_clients_measured": False,
            }
            by_ssid[key_str] = bucket
        bucket["bssid_count"] += 1
        if row.get("ap_name"):
            bucket["aps"].add((row.get("controller"), row["ap_name"]))
        if row.get("controller"):
            bucket["wlcs"].add(row["controller"])
        if row.get("band"):
            bucket["bands"].add(row["band"])
        if isinstance(row.get("bss_clients"), int):
            bucket["bss_clients_sum"] += row["bss_clients"]
            bucket["bss_clients_measured"] = True
        if isinstance(row.get("assoc_clients"), int):
            bucket["assoc_clients_sum"] += row["assoc_clients"]
            bucket["assoc_clients_measured"] = True

    ssid_rows = [
        {
            "ssid": b["ssid"],
            "is_empty": b["is_empty"],
            "bssid_count": b["bssid_count"],
            "ap_count": len(b["aps"]),
            "wlcs": sorted(b["wlcs"]),
            "bands": sorted(b["bands"], key=lambda x: (_BAND_ORDER.get(x, 3), x)),
            "bss_clients_sum": b["bss_clients_sum"] if b["bss_clients_measured"] else None,
            "assoc_clients_sum": b["assoc_clients_sum"] if b["assoc_clients_measured"] else None,
        }
        for b in by_ssid.values()
    ]
    ssid_rows.sort(key=lambda r: (-r["bssid_count"], r["ssid"].casefold(), r["ssid"]))
    filtered.sort(key=lambda r: (
        (r.get("ssid") or "").casefold(),
        (r.get("ap_name") or "").casefold(),
        (r.get("bssid") or "").casefold(),
        (r.get("controller") or "").casefold(),
    ))
    start = (page - 1) * size
    slots = desktop_cache.get("slots") or {}
    # Unfiltered controller results can legitimately have zero BSS rows
    # while the equipment still reports an inconsistent association total.
    owners = ({r["controller"] for r in filtered if r.get("controller")}
              if folded or band or exact_filter else {controller} if controller else set(slots))
    return {
        "source": source,
        "available": bool(all_bsses),
        "reason": "ok" if all_bsses else "no_cached_bss_observations",
        "scope": "desktop_cached_bss_and_association",
        "registered_controllers": list((desktop_cache.get("slots") or {}).keys()),
        "ssid_options": ssid_options,
        "selected_ssid": {"kind": "exact", "value": exact_value} if exact_filter else {"kind": "all"},
        "bss_warnings": _bss_warnings(slots, owners),
        "ssids": ssid_rows[:100],
        "ssid_total": len(ssid_rows),
        "bssids": filtered[start:start + size],
        "base_bssid_total": len(scoped),
        "bssid_total": len(filtered),
        "page": page,
        "size": size,
        "note": "로컬 캐시된 show ap bss-table / show ap association 기준입니다. BSS 연결 수 합계와 고유 단말 수는 별개이며 추가 SSH를 실행하지 않습니다.",
        "field_validated": False,
    }


def summarize_clients(view, overview_fn, *, source, role, query="", controller="", band="",
                      page=1, size=50, desktop_cache=None):
    """Client tab read model separating general Association counts from attested Health/SNR/Retry detail."""
    validate_filters(controller, band)
    q = _validate_query(query)
    page, size = _parse_page_args(page, size)
    overview = overview_fn(view, {k: v for k, v in (("controller", controller), ("band", band), ("q", q)) if v})
    attested = view.clients_page(q, page, size, controller=controller, band=band)
    admin_history_enabled = bool(view.association_history is not None) if (source == "service" and role == "admin") else False

    desktop_ap_assoc = []
    if source == "desktop" and isinstance(desktop_cache, dict):
        _, _, _, all_bsses = _index_desktop_aps_and_bsses(desktop_cache)
        by_ap = {}
        for row in all_bsses:
            if controller and row.get("controller") != controller:
                continue
            if not band_matches(row.get("band"), band):
                continue
            if q:
                hay = (row.get("ap_name") or "", row.get("ssid") or "", row.get("bssid") or "", row.get("controller") or "")
                if not any(q.casefold() in str(v).casefold() for v in hay):
                    continue
            key = (row.get("controller") or "", row.get("ap_name") or "")
            item = by_ap.setdefault(key, {
                "controller": key[0],
                "ap_name": key[1],
                "ssids": set(),
                "bssid_count": 0,
                "assoc_clients_sum": 0,
                "assoc_measured": False,
                "bss_clients_sum": 0,
                "bss_measured": False,
            })
            item["bssid_count"] += 1
            if row.get("ssid") is not None:
                item["ssids"].add(row["ssid"])
            if isinstance(row.get("assoc_clients"), int):
                item["assoc_clients_sum"] += row["assoc_clients"]
                item["assoc_measured"] = True
            if isinstance(row.get("bss_clients"), int):
                item["bss_clients_sum"] += row["bss_clients"]
                item["bss_measured"] = True
        desktop_ap_assoc = [
            {
                "controller": v["controller"],
                "ap_name": v["ap_name"],
                "ssids": sorted(v["ssids"]),
                "bssid_count": v["bssid_count"],
                "assoc_clients_sum": v["assoc_clients_sum"] if v["assoc_measured"] else None,
                "bss_clients_sum": v["bss_clients_sum"] if v["bss_measured"] else None,
            }
            for v in by_ap.values()
        ]
        desktop_ap_assoc.sort(key=lambda x: (-(x["assoc_clients_sum"] or -1), x["ap_name"].casefold(), x["controller"].casefold()))

    return {
        "source": source,
        "role": role,
        "available": bool(overview.get("available")),
        "paused": bool(overview.get("paused")),
        "published_at": overview.get("published_at"),
        "registered_controllers": [n["id"] for n in (overview.get("controllers") or ()) if isinstance(n, dict) and n.get("id")],
        "general_association": {
            "client_count": overview.get("client_count") or {},
            "desktop_ap_summary": desktop_ap_assoc[:50],
            "desktop_ap_summary_total": len(desktop_ap_assoc),
            "raw_mac_exposed": False,
        },
        "attested_detail": attested,
        "capability_disclosure": {
            "general_association": {
                "collected": True,
                "scope": "show ap association 고유 활성 단말 집계 (BSS 연결 수와 별개 · 원시 단말 MAC 비노출)",
                "persistent_storage": False,
            },
            "attested_health_snr": {
                "enabled": bool(attested.get("enabled")),
                "scope": "AP 정밀 조회(show ap debug client-table)의 임시 단말 관측 (Health · ACK SNR · 최근 PHY · 부분 점수)",
                "persistent_storage": False,
                "raw_mac_exposed": False,
            },
            "station_retry_stats": {
                "enabled": attested.get("station_enabled"),
                "requires_separate_approval": False,
                "scope": "Station Stats(show ap debug client-stats) 구간의 성공 프레임 재시도율 및 비교 단말 저하(RF03) 후보",
                "persistent_storage": False,
            },
            "client_airtime": {
                "supported": False,
                "collected": False,
                "reason": "field_unverified_not_collected",
                "note": "단말별 Airtime은 수집·저장·검증하지 않으며 추정하지 않습니다.",
            },
            "association_history": {
                "admin_only": True,
                "permitted": source == "service" and role == "admin",
                "enabled": admin_history_enabled,
                "note": ("최근 30일간 승인된 관측에서 단말 MAC으로 AP 이동을 조회합니다."
                         if admin_history_enabled else
                         "단말 로밍 이력 미측정. 관리자 인증을 거친 서비스의 운영 관리에서 승인된 저장 이력을 조회할 수 있습니다."),
            },
        },
        "field_validated": False,
    }


def summarize_diagnostics(view, overview_fn, *, controller="", desktop_cache=None):
    """Common collection diagnostics view accessible from top status bar and WLC/AP details."""
    validate_filters(controller, "")
    overview = overview_fn(view, {"controller": controller} if controller else {})
    radio_obs = overview.get("radio_observation") or {}
    client_count = overview.get("client_count") or {}
    load_ap = (overview.get("load") or {}).get("ap") or {}
    load_cl = (overview.get("load") or {}).get("client") or {}
    effective_cache = desktop_cache if overview.get("source") == "desktop" else None
    cache_slots = (effective_cache or {}).get("slots") or {}

    radio_by_ctrl = {
        c["controller"]: c for c in ((radio_obs.get("controllers") or {}).get("items") or ())
        if isinstance(c, dict) and c.get("controller")
    }
    client_by_ctrl = {
        c["controller"]: c for c in (client_count.get("controllers") or ())
        if isinstance(c, dict) and c.get("controller")
    }
    ap_diag_by_ctrl = {
        d["controller"]: d for d in (load_ap.get("command_diagnostics") or ())
        if isinstance(d, dict) and d.get("controller")
    }
    cl_diag_by_ctrl = {
        d["controller"]: d for d in (load_cl.get("command_diagnostics") or ())
        if isinstance(d, dict) and d.get("controller")
    }

    confirmed = {}
    for group in (overview.get("rf_clusters") or {}).get("groups") or ():
        if not group.get("stale"):
            for slot in group.get("member_slots") or ():
                confirmed[slot] = {"id":group["group"], "name":group["label"]}
    controllers = []
    scope = getattr(view, "observation_scope", None)
    for node in overview.get("controllers") or ():
        cid = node.get("id")
        if not cid or (scope is not None and cid not in scope.slots) or (controller and cid != controller):
            continue
        slot_cache = cache_slots.get(cid) or {}
        config = node.get("display_group")
        display_cluster = confirmed.get(cid)
        if (display_cluster is None and isinstance(config, dict) and config.get("type") == "cluster"
                and not node.get("display_group_error")):
            display_cluster = {"id":config["id"], "name":config["name"]}
        controllers.append({
            "controller": cid,
            "hostname": node.get("hostname"),
            "display_cluster": display_cluster,
            "status": node.get("status"),
            "ssh_connection": node.get("ssh_connection"),
            "cpu": node.get("cpu"),
            "last_success_at": node.get("last_success_at"),
            "next_due_at": node.get("next_due_at"),
            "recent_error": node.get("recent_error"),
            "radio": radio_by_ctrl.get(cid),
            "association": client_by_ctrl.get(cid),
            "cluster_load": {
                "ap": ap_diag_by_ctrl.get(cid),
                "client": cl_diag_by_ctrl.get(cid),
            },
            "collection_failures": node.get("collection_failures"),
            "desktop_sources": list(slot_cache.get("sources") or ()),
            "cluster_sources": list(slot_cache.get("cluster_sources") or ()),
            "desktop_slot_state": {
                "running": bool(slot_cache.get("running")),
                "stale": bool(slot_cache.get("stale")),
                "current_command": slot_cache.get("current_command"),
            } if slot_cache else None,
        })

    return {
        "source": overview.get("source"),
        "available": bool(overview.get("available")),
        "paused": bool(overview.get("paused")),
        "published_at": overview.get("published_at"),
        "publication": radio_obs.get("publication") or {},
        "storage": overview.get("storage") or {},
        "controller_filter": controller or None,
        "controllers": controllers,
        "raw_capture_supported": overview.get("source") == "desktop",
        "extra_ssh_triggered": False,
        "field_validated": False,
    }
