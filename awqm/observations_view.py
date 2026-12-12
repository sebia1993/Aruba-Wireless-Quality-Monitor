"""Object-centric read-only observation models for WLC, AP, Client, SSID/BSSID, and Diagnostics.

Shared across Desktop and authenticated Service hosts without triggering SSH,
weakening attestation/privacy boundaries, or merging unidentified source rows
into verified physical AP records.
"""
from collections import defaultdict
import re

from .observation_list import ap_search_terms, matches_ap, observed_page
from .diagnostic_view import _BAND_ORDER, _quality_visible, operator_rf_delta
from .model import number
from .operator_ap_areas import AREA_ID, ap_area, area_groups, cochannel_reference, current_channel_rows
from .radio_attention import evaluate_radio_observation_attention, UTILIZATION_DANGER
from .radio_observation_status import classify_radio_row
from .search_filters import maintenance_id, maintenance_ids, band_matches, matches, validate_filters, query_channel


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


def summarize_wlcs(view, overview_fn, *, source="service", role="operator", query="", controller="", page=1, size=50, desktop_cache=None):
    """WLC tab read model: registration, SSH/collection, membership, and load per controller."""
    validate_filters(controller, "")
    q = _validate_query(query)
    page, size = _parse_page_args(page, size)
    overview = overview_fn(view, {})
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
        cc = client_by_ctrl.get(cid)
        slot_cache = cache_slots.get(cid) or {}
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
            "next_due_at": node.get("next_due_at"),
            "recent_error": node.get("recent_error"),
            "ap_load": _wlc_load_for(load_ap, cid),
            "client_load": _wlc_load_for(load_client, cid),
            "radio_observation": rc,
            "client_count": cc,
            "cluster_diagnostics": {
                "ap": ap_diag_by_ctrl.get(cid),
                "client": cl_diag_by_ctrl.get(cid),
            },
            "desktop_sources_count": len(slot_cache.get("sources") or ()),
            "outage_inferred": False,
        })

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


def _build_physical_ap_groups(view, now, *, available, pub_state, ctrl_map, desktop_cache=None, controller_filter=""):
    """Group stored view.rows strictly by verified physical AP identity (site:wired_mac).

    Never groups rows lacking a verified physical AP ID; those are returned
    separately under unidentified_stored so they are never merged by display name/IP.
    """
    ap_meta_map, source_ap_list, bsses_by_ctrl_ap, _ = _index_desktop_aps_and_bsses(desktop_cache)
    groups = defaultdict(list)
    unidentified_stored = []

    for row in view.rows:
        # Bound identity, alias selection and RF extrema to the same controller before grouping.
        if controller_filter and row["controller"] != controller_filter:
            continue
        current = available and row["freshness"] == "observed"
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
        obs_att = evaluate_radio_observation_attention(
            row,
            eligible=available and bool(row_cls.get("display_fresh")),
            unavailable_reason=row_cls.get("observation_reason"),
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
            "_operator_baseline": view._operator_rf_baseline(row, bool(row_cls.get("display_fresh"))),
        }
        physical = view.ap_index.get(row["id"])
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

        physical_records.append({
            "physical_id": physical,
            "id": ap_token,
            "anchor_radio_id": freshest["id"],
            "ap_name": ap_name,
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


def _ap_operator_reading(ap, band):
    """Current Radio maxima for the selected band, not unique AP client counts."""
    rows = [r for r in ap["_radios"] if band_matches(r.get("band"), band)]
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
    statuses = [(r.get("observation_attention") or {}).get("status") for r in fresh]
    delta = None
    if (rows and len(fresh) == len(rows) and len({r["controller"] for r in fresh if "controller" in r}) == 1
            and len({r.get("observed_at") for r in fresh}) == 1):
        comparisons = [r.get("_operator_baseline") for r in fresh]
        if all(c and c[1] for c in comparisons):
            def pair(metric, column):
                current_values = [number(r.get(metric), 0, 100) if metric == "utilization"
                                  else r.get(metric) for r in fresh]
                previous_values = [c[0][column] for c in comparisons]
                both = [max(values) if all(v is not None for v in values) else None
                        for values in (current_values, previous_values)]
                return both
            util, old_util = pair("utilization", 0)
            clients, old_clients = pair("clients", 1)
            delta = operator_rf_delta((util, clients), (old_util, old_clients))
    reading = {"band_channels":labels, "utilization":largest("utilization",100),
            "interference":largest("interference",100), "concurrent_clients":largest("clients"),
            "level":"danger" if "danger" in statuses else "watch" if "watch" in statuses else
                    "normal_reference" if statuses and all(v == "normal_reference" for v in statuses)
                    and len(fresh)==len(rows) else None,
            "fresh_rows":len(fresh), "scope_rows":len(rows)}
    if delta:
        reading["delta"] = delta
    return reading


def summarize_aps(view, *, source, query="", controller="", band="", freshness="", risk_status="",
                  page=1, size=50, desktop_cache=None, interests=None, quick="", sort="", operator_summary=False, maintenance="",
                  areas=False, area="", channel=None, channel_at=None, observed_order=""):
    """Physical AP-centric list strictly separated from unidentified source-attributed observations."""
    validate_filters(controller, band)
    terms, macs = ap_search_terms(query)
    q = query.strip()
    if freshness not in _FRESHNESS_STATES:
        raise ValueError("invalid freshness filter")
    if risk_status and risk_status not in _POLICY_STATES:
        raise ValueError("invalid risk_status filter")
    if quick not in ("", "attention", "high_utilization") or sort not in ("", "name", "utilization", "interference", "clients"):
        raise ValueError("invalid AP quick filter or ordering")
    page, size = _parse_page_args(page, size, limit=200)
    paused_aps = maintenance_ids(maintenance)
    if (area and (not areas or not AREA_ID.fullmatch(area))) or (
            channel is not None and (not areas or not area or not controller
                                     or band not in _BAND_ORDER or type(channel) is not int or not 1<=channel<=233)
    ) or (channel_at is not None and (channel is None or type(channel_at) is not int or channel_at<0)):
        raise ValueError("invalid operator area scope")

    effective_cache = desktop_cache if source == "desktop" else None
    with view.lock:
        now = int(view.clock())
        meta = dict(view.meta)
        available = bool(meta.get("available") and 0 <= now - meta.get("published_at", 0) <= 20)
        pub_state, ctrl_map, _, _, raw_unidentified = view._radio_observation_context(
            now, controller=controller, band=band, query=q.casefold(),
        )
        reg_ids, _, _ = view.cluster_continuity()
        ap_controllers = dict.fromkeys(r["controller"] for r in view.rows if view.ap_index.get(r["id"]) is not None)
        records, unid_stored, unid_desktop = _build_physical_ap_groups(
            view, now, available=available, pub_state=pub_state, ctrl_map=ctrl_map, desktop_cache=effective_cache,
            controller_filter=controller,
        )

    registered_controllers = list(dict.fromkeys([
        *(reg_ids or ()),
        *((effective_cache or {}).get("slots") or {}).keys(),
        *ap_controllers,
    ]))

    folded = q.casefold()
    channel_query = query_channel(folded)
    matched = []
    with_reference = 0
    hidden_ids = set()
    for ap in records:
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
            if not matches_ap(terms, macs, ap["observed_names"], ap["physical_id"], ap["bssids"]) and (
                len(terms) > 1 or not matching_channel and not any(folded in str(v).casefold() for v in fields)
            ):
                continue
        scoped = current_channel_rows(ap,band,channel,channel_at) if channel is not None else None
        if scoped == []:
            continue
        reading = _ap_operator_reading(ap if scoped is None else {"_radios":scoped}, band)
        with_reference += reading["level"] is not None
        ap_display_id = maintenance_id(view, ap["physical_id"])
        if scoped is not None:
            reading.pop("delta", None)  # Comparing maxima across channel membership changes is not valid.
        if ap_display_id in paused_aps:
            reading.pop("delta", None)
            hidden_ids.add(ap_display_id)
            if quick:
                continue
        if quick == "attention" and reading["level"] not in ("danger","watch"):
            continue
        if quick == "high_utilization" and (reading["utilization"] is None or reading["utilization"] < UTILIZATION_DANGER):
            continue
        item = {k: v for k, v in ap.items() if not k.startswith("_") and k != "physical_id"}
        item["operator_reading"] = reading
        item["maintenance_id"] = ap_display_id
        if scoped is not None:
            notes = [r["noise"] for r in scoped if number(r.get("noise"),-130,0) is not None]
            item.update(max_utilization=reading["utilization"],max_interference=reading["interference"],
                        worst_noise=max(notes, default=None),radio_count=len(scoped),fresh_radio_count=len(scoped))
        matched.append(item)

    metric = {"utilization":"utilization", "interference":"interference", "clients":"concurrent_clients"}.get(sort)
    if metric:
        def rank(ap):
            value = ap["operator_reading"][metric]
            return (value is None, 0 if value is None else -value, ap["ap_name"].casefold(), ap["id"])
        matched.sort(key=rank)
    if hidden_ids:
        matched.sort(key=lambda item: item["maintenance_id"] in hidden_ids)
    summary = None
    if operator_summary or quick:
        summary = {"inventory": len(records), "matched": len(matched),
                   "danger": sum(a["operator_reading"]["level"]=="danger" and a["maintenance_id"] not in hidden_ids for a in matched) if with_reference else None,
                   "watch": sum(a["operator_reading"]["level"]=="watch" and a["maintenance_id"] not in hidden_ids for a in matched) if with_reference else None,
                   "bands": sorted({b for ap in records for b in ap["bands"] if b in _BAND_ORDER}, key=_BAND_ORDER.__getitem__),
                   "reference_only": True}
        if paused_aps:
            summary["maintenance_aps"] = len(hidden_ids)

    # Filter unidentified observations by the same scope without mixing them into physical APs.
    filtered_stored_unid = [
        r for r in unid_stored
        if (not controller or r["controller"] == controller)
        and band_matches(r.get("band"), band)
        and (not folded or r["ap_name"].casefold() in terms or
             len(terms) == 1 and any(folded in str(r.get(k) or "").casefold() for k in ("ap_name", "controller", "band", "channel")))
    ]
    filtered_desktop_unid = [
        r for r in unid_desktop
        if (not controller or r["controller"] == controller)
        and (not band or band == "unknown")
        and (not folded or r["ap_name"].casefold() in terms or
             len(terms) == 1 and any(folded in str(r.get(k) or "").casefold() for k in ("ap_name", "controller", "ap_group", "model")))
    ]

    area_data = None
    if areas:
        area_data, matched = area_groups(view, matched, {ap["id"]:ap for ap in records}, area,
                                         hidden=hidden_ids, channel=channel, channel_at=channel_at)
    total = len(matched)
    indices, changed = observed_page(matched, (row["id"] for row in matched), page, size, observed_order)
    displayed = [matched[i] for i in indices]
    if callable(getattr(interests, "ap_fingerprint", None)) and available:
        physical_by_token = {r["id"]: r["physical_id"] for r in records}
        # Expose only the existing opaque interests token, for this page of
        # admitted APs. The write path still verifies the exact anchor.
        for row in displayed:
            if row["display_fresh_radio_count"] > 0:
                fingerprint = interests.ap_fingerprint(physical_by_token[row["id"]])
                row["interest_group_id"] = view.token("physical-ap\0" + fingerprint)
    return {
        "source": source,
        "available": available,
        "paused": bool(meta.get("paused")),
        "published_at": meta.get("published_at"),
        "scope": "verified_physical_aps_only",
        "registered_controllers": registered_controllers,
        "total": total,
        "page": page,
        "size": size,
        "rows": displayed,
        "order_changed": changed,
        **({"operator_summary":summary} if summary is not None else {}),
        **({"areas":area_data} if area_data is not None else {}),
        "unidentified": {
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
        },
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


def ap_detail(view, ap_token, *, source, role, desktop_cache=None, interests=None, controller="",
              area_reference=False, maintenance=""):
    """Detailed read model for one verified physical AP (inventory, radios/RF, SSID/BSSID, clients, history)."""
    validate_filters(controller, "")
    effective_cache = desktop_cache if source == "desktop" else None
    with view.lock:
        now = int(view.clock())
        meta = dict(view.meta)
        available = bool(meta.get("available") and 0 <= now - meta.get("published_at", 0) <= 20)
        pub_state, ctrl_map, _, _, _ = view._radio_observation_context(now, controller=controller)
        records, _, _ = _build_physical_ap_groups(
            view, now, available=available, pub_state=pub_state, ctrl_map=ctrl_map, desktop_cache=effective_cache,
            controller_filter=controller,
        )
        target = next((r for r in records if r["id"] == ap_token), None)
        if target is None:
            return None
        channel_reference = cochannel_reference(view, target, records,
            excluded=maintenance_ids(maintenance), maintenance_id=maintenance_id
        ) if area_reference and available and not meta.get("paused") else None
        area_neighbors = _area_neighbors(view, target, records, maintenance_ids(maintenance)
                                        ) if area_reference and available and not meta.get("paused") else []
        physical = target["physical_id"]
        identity = interests.ap_fingerprint(physical) if (interests is not None and hasattr(interests, "ap_fingerprint")) else physical
        interest_group_id = view.token("physical-ap\x00" + identity)
        # Look up attested live client detail rows scoped to this exact AP's (controller, ap_name) pairs.
        ap_name_set = set(target["observed_names"]) | {target["ap_name"]}
        ctrl_set = set(target["controllers"])
        seen_clients = set()
        matched_clients = []
        client_snapshot = None
        for ctrl in target["controllers"]:
            for name in dict.fromkeys([target["ap_name"], *target["observed_names"]]):
                snap = view.clients_page(query=name, page=1, size=100, controller=ctrl)
                if client_snapshot is None:
                    client_snapshot = snap
                for c in snap.get("rows") or ():
                    if c.get("controller") in ctrl_set and c.get("ap_name") in ap_name_set and c.get("id") not in seen_clients:
                        seen_clients.add(c.get("id"))
                        matched_clients.append(c)
        if client_snapshot is None:
            client_snapshot = view.clients_page(query="", page=1, size=1, controller=target["controller"])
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

    radios = [{k: v for k, v in row.items() if k != "_operator_baseline"}
              for row in target["_radios"]]
    bsses = target["_bsses"]
    if source == "desktop":
        ssid_section = {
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

    return {
        "source": source,
        "available": available,
        "paused": bool(meta.get("paused")),
        "published_at": meta.get("published_at"),
        "id": target["id"],
        "maintenance_id": maintenance_id(view, physical),
        **({"cochannel_reference":channel_reference} if channel_reference is not None else {}),
        **({"area_neighbors":area_neighbors} if area_neighbors else {}),
        "ap_name": target["ap_name"],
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
            "active_listed": target["active_listed"],
            "inventory_at": target["inventory_at"],
            "active_at": target["active_at"],
            "inventory_source": "desktop_cached_inventory" if (source == "desktop" and target["inventory_status"] is not None) else "verified_radio_observation_only",
            "anchors": anchors,
        },
        "radios": radios,
        "ssids": ssid_section,
        "clients": {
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
                "rows": matched_clients,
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
            if not any(folded in str(v).casefold() for v in hay):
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
    for node in overview.get("controllers") or ():
        cid = node.get("id")
        if not cid or (controller and cid != controller):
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
