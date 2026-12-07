"""Cluster load distribution analytics, verified Active AP fallback, and overview builder.

Official cluster load (show lc-cluster load distribution ap/client) is always
primary. When unavailable for APs, verified Active-owned APs from
show ap active details + show ap database long may be summarized without
duplication as an explicit auxiliary view:
- never treated as official Cluster Total,
- never estimates Standby APs or Client counts,
- never sums unaligned sources across different timestamps or incomplete coverage,
- never exposes raw IP addresses, MAC addresses, or CLI text.
"""
from collections import Counter, defaultdict
from copy import deepcopy


def enrich_load_rows(rows, *, active_denominator=None, standby_denominator=None):
    """Add per-WLC Active/Standby share percentages while distinguishing 0 from None."""
    out = []
    for row in rows or ():
        active = row.get("active")
        standby = row.get("standby")
        if isinstance(active, int) and not isinstance(active, bool) and isinstance(active_denominator, int) and not isinstance(active_denominator, bool):
            if active_denominator > 0:
                a_pct = round(active * 100.0 / active_denominator, 1)
            elif active_denominator == 0 and active == 0:
                a_pct = 0.0
            else:
                a_pct = None
        else:
            a_pct = None
        if isinstance(standby, int) and not isinstance(standby, bool) and isinstance(standby_denominator, int) and not isinstance(standby_denominator, bool):
            if standby_denominator > 0:
                s_pct = round(standby * 100.0 / standby_denominator, 1)
            elif standby_denominator == 0 and standby == 0:
                s_pct = 0.0
            else:
                s_pct = None
        else:
            s_pct = None
        item = dict(row)
        item["active_share_percent"] = a_pct
        item["standby_share_percent"] = s_pct
        out.append(item)
    return out


def compute_spread(rows, field):
    """Compute max/min/spread only when every row supplies an exact integer measurement."""
    if not rows:
        return {"max": None, "min": None, "spread": None, "max_controllers": [], "min_controllers": []}
    values = []
    for row in rows:
        val = row.get(field)
        if not isinstance(val, int) or isinstance(val, bool):
            return {"max": None, "min": None, "spread": None, "max_controllers": [], "min_controllers": []}
        values.append((row.get("controller"), val))
    hi = max(v for _, v in values)
    lo = min(v for _, v in values)
    return {
        "max": hi,
        "min": lo,
        "spread": hi - lo,
        "max_controllers": [c for c, v in values if v == hi and c],
        "min_controllers": [c for c, v in values if v == lo and c],
    }


def verified_active_ap_fallback(snapshots, expected_controllers, now, *, site="default", identity_only=(), max_skew=30):
    """Deduplicate verified Active-owned ('A') APs from fresh show ap active details + inventory.

    Applies the same physical AP identity and AAC ownership conflict checks as
    aos8.merge_radios:
    - Each AP must have unique local (name, ip) <-> wired MAC and cross-WLC agreement.
    - Competing 'A' claims across controllers are excluded (never double-counted).
    - Standby counts are always None; Client counts are never estimated.
    - A combined verified_active_total is emitted ONLY when all expected controllers
      have fresh observations within max_skew seconds (default 30s).
    """
    expected_list = tuple(dict.fromkeys(expected_controllers or ()))
    fresh = [
        s for s in (snapshots or ())
        if s is not None
        and s.anchor_at is not None and 0 <= now - s.anchor_at <= 150
        and s.inventory_at is not None and 0 <= now - s.inventory_at <= 660
    ]
    if not fresh:
        return {
            "available": False,
            "source": "show ap active details",
            "official_cluster_total": False,
            "standby_estimated": False,
            "client_estimated": False,
            "reason": "no_fresh_active_ap_observations",
            "coverage": 0,
            "expected_controllers": len(expected_list),
            "observed_controllers": [],
            "missing_controllers": list(expected_list),
            "aligned": False,
            "time_span_seconds": None,
            "verified_active_total": None,
            "total_withheld_reason": "no_fresh_active_ap_observations",
            "excluded_ambiguous_or_conflicting": 0,
            "rows": [],
            "active_spread": compute_spread([], "active"),
            "standby_spread": compute_spread([], "standby"),
        }

    complete_names = {s.controller for s in fresh}
    identity_sources = fresh + [
        s for s in (identity_only or ())
        if s is not None and s.controller not in complete_names
    ]

    inventory_by_name = {}
    names_by_mac = defaultdict(set)
    ips_by_mac = defaultdict(set)
    ips_by_name = defaultdict(set)
    names_by_ip = defaultdict(set)
    local = {}
    for s in identity_sources:
        by_key = defaultdict(list)
        names = Counter()
        ips = Counter()
        macs = Counter()
        for a in s.inventory:
            name, address = a.get("name"), a.get("ip")
            key = (name, address)
            if name:
                names[name] += 1
            if address:
                ips[address] += 1
            if name and address:
                ips_by_name[name].add(address)
                names_by_ip[address].add(name)
            wired = a.get("mac")
            if not wired:
                continue
            inventory_by_name.setdefault(key, set()).add(wired)
            if name:
                names_by_mac[wired].add(name)
            if address:
                ips_by_mac[wired].add(address)
            by_key[key].append(wired)
            macs[wired] += 1
        local[s.controller] = (
            by_key, names, ips, macs,
            Counter(a.get("name") for a in s.active),
            Counter(a.get("ip") for a in s.active),
        )

    owners = {}
    for s in identity_sources:
        for a in s.active:
            if "A" in (a.get("roles") or ()):
                name, address = a.get("name"), a.get("ip")
                owners.setdefault((name, address), []).append((s, a))
                if name and address:
                    ips_by_name[name].add(address)
                    names_by_ip[address].add(name)

    physical_owners = {}
    for key, claims in owners.items():
        for ident in inventory_by_name.get(key, set()):
            physical_owners.setdefault(ident, []).extend((s.controller, key) for s, _ in claims)

    fresh_by_ctrl = {s.controller: s for s in fresh}
    ordered_observed = [c for c in expected_list if c in fresh_by_ctrl] + [
        c for c in sorted(fresh_by_ctrl) if c not in expected_list
    ]
    missing_controllers = [c for c in expected_list if c not in fresh_by_ctrl]

    verified_aps_by_ctrl = {c: set() for c in ordered_observed}
    excluded_by_ctrl = {c: 0 for c in ordered_observed}
    total_excluded = 0

    for ctrl in ordered_observed:
        s = fresh_by_ctrl[ctrl]
        by_key, names, ips, local_macs, active_names, active_ips = local[ctrl]
        for a in s.active:
            if "A" not in (a.get("roles") or ()):
                continue
            key = (a.get("name"), a.get("ip"))
            if not key[0] or not key[1]:
                excluded_by_ctrl[ctrl] += 1
                total_excluded += 1
                continue
            macs_for_key = inventory_by_name.get(key, set())
            claims = owners.get(key, [])
            if len(macs_for_key) != 1:
                excluded_by_ctrl[ctrl] += 1
                total_excluded += 1
                continue
            wired = next(iter(macs_for_key))
            if len(claims) != 1 or len(physical_owners.get(wired, ())) != 1:
                excluded_by_ctrl[ctrl] += 1
                total_excluded += 1
                continue
            if claims[0][0].controller != ctrl:
                continue
            if (by_key.get(key) != [wired] or names[key[0]] != 1 or ips[key[1]] != 1
                    or local_macs[wired] != 1 or active_names[key[0]] != 1 or active_ips[key[1]] != 1):
                excluded_by_ctrl[ctrl] += 1
                total_excluded += 1
                continue
            if (len(names_by_mac[wired]) != 1 or len(ips_by_mac[wired]) != 1
                    or len(ips_by_name[key[0]]) != 1 or len(names_by_ip[key[1]]) != 1):
                excluded_by_ctrl[ctrl] += 1
                total_excluded += 1
                continue
            verified_aps_by_ctrl[ctrl].add(f"{site}:{wired}")

    anchor_times = [fresh_by_ctrl[c].anchor_at for c in ordered_observed]
    span = max(anchor_times) - min(anchor_times) if anchor_times else None
    aligned = span is not None and span <= max_skew
    full_coverage = bool(expected_list) and len(missing_controllers) == 0 and len(ordered_observed) == len(expected_list)
    if full_coverage and aligned:
        verified_total = sum(len(verified_aps_by_ctrl[c]) for c in ordered_observed)
        total_withheld_reason = None
    elif not full_coverage:
        verified_total = None
        total_withheld_reason = "incomplete_coverage"
    else:
        verified_total = None
        total_withheld_reason = "time_unaligned_sources"

    raw_rows = [
        {
            "controller": ctrl,
            "active": len(verified_aps_by_ctrl[ctrl]),
            "standby": None,
            "observed_at": fresh_by_ctrl[ctrl].anchor_at,
            "excluded_ambiguous_or_conflicting": excluded_by_ctrl[ctrl],
        }
        for ctrl in ordered_observed
    ]
    rows = enrich_load_rows(
        raw_rows,
        active_denominator=verified_total,
        standby_denominator=None,
    )
    return {
        "available": True,
        "source": "show ap active details",
        "official_cluster_total": False,
        "standby_estimated": False,
        "client_estimated": False,
        "reason": "verified_active_ap_owner_only",
        "coverage": len(ordered_observed),
        "expected_controllers": len(expected_list) if expected_list else len(ordered_observed),
        "observed_controllers": ordered_observed,
        "missing_controllers": missing_controllers,
        "aligned": aligned,
        "time_span_seconds": span,
        "observed_at": min(anchor_times) if aligned and anchor_times else None,
        "verified_active_total": verified_total,
        "total_withheld_reason": total_withheld_reason,
        "excluded_ambiguous_or_conflicting": total_excluded,
        "rows": rows,
        "active_spread": compute_spread(rows, "active") if aligned else compute_spread([], "active"),
        "standby_spread": compute_spread([], "standby"),
    }


def _enrich_group(group, visible_slots, *, controller_filter="", is_filtered=False):
    raw_rows = [dict(r) for r in (group.get("rows") or ()) if r.get("controller") in visible_slots]
    scope = group.get("registration_scope") or "complete"
    a_denom = group.get("cluster_total_active")
    if a_denom is None:
        a_denom = group.get("active_total")
    s_denom = group.get("cluster_total_standby")
    if s_denom is None:
        s_denom = group.get("standby_total")
    enriched_all = enrich_load_rows(raw_rows, active_denominator=a_denom, standby_denominator=s_denom)
    display_rows = [r for r in enriched_all if r["controller"] == controller_filter] if (is_filtered and controller_filter) else enriched_all
    return {
        **group,
        "rows": display_rows,
        "active_spread": compute_spread(enriched_all, "active") if scope == "complete" and not is_filtered else compute_spread([], "active"),
        "standby_spread": compute_spread(enriched_all, "standby") if scope == "complete" and not is_filtered else compute_spread([], "standby"),
        "is_filtered_slice": bool(is_filtered),
    }


def _enrich_last_valid(last_valid, visible_slots, *, controller_filter="", is_filtered=False, stale=True):
    if not isinstance(last_valid, dict):
        return None
    lv = deepcopy(last_valid)
    lv["stale"] = bool(stale)
    if lv.get("registration_scope") == "multi_cluster" and isinstance(lv.get("groups"), list):
        groups = [
            _enrich_group(g, visible_slots, controller_filter=controller_filter, is_filtered=is_filtered)
            for g in lv["groups"]
            if not (is_filtered and controller_filter) or controller_filter in (g.get("controllers") or ())
        ]
        lv["groups"] = groups
        lv["rows"] = []
        lv["active_spread"] = compute_spread([], "active")
        lv["standby_spread"] = compute_spread([], "standby")
        return lv
    raw_rows = [dict(r) for r in (lv.get("rows") or ()) if r.get("controller") in visible_slots]
    a_denom = lv.get("cluster_total_active") if lv.get("cluster_total_active") is not None else lv.get("active_total")
    s_denom = lv.get("cluster_total_standby") if lv.get("cluster_total_standby") is not None else lv.get("standby_total")
    enriched_all = enrich_load_rows(raw_rows, active_denominator=a_denom, standby_denominator=s_denom)
    display_rows = [r for r in enriched_all if r["controller"] == controller_filter] if (is_filtered and controller_filter) else enriched_all
    scope = lv.get("registration_scope") or "complete"
    lv["rows"] = display_rows
    lv["active_spread"] = compute_spread(enriched_all, "active") if scope == "complete" and not is_filtered else compute_spread([], "active")
    lv["standby_spread"] = compute_spread(enriched_all, "standby") if scope == "complete" and not is_filtered else compute_spread([], "standby")
    if isinstance(lv.get("groups"), list):
        lv["groups"] = [
            _enrich_group(g, visible_slots, controller_filter=controller_filter, is_filtered=is_filtered)
            for g in lv["groups"]
            if not (is_filtered and controller_filter) or controller_filter in (g.get("controllers") or ())
        ]
    return lv


def _attach_capture_sidecars(command_diagnostics, capture_lookup):
    if not isinstance(command_diagnostics, list):
        return []
    out = []
    for entry in command_diagnostics:
        if not isinstance(entry, dict):
            continue
        item = dict(entry)
        if capture_lookup is not None and item.get("controller") and item.get("command"):
            try:
                item["capture"] = capture_lookup(
                    item["controller"], item["command"], item.get("status"), item.get("source_run_id")
                )
            except Exception:
                item["capture"] = None
        out.append(item)
    return out


def _filter_fallback(fallback, visible_slots, *, controller_filter="", is_filtered=False):
    if not isinstance(fallback, dict) or not fallback.get("available"):
        return None
    fb = deepcopy(fallback)
    rows = [r for r in (fb.get("rows") or ()) if r.get("controller") in visible_slots]
    if is_filtered and controller_filter:
        rows = [r for r in rows if r.get("controller") == controller_filter]
        fb["rows"] = rows
        fb["verified_active_total"] = None
        fb["total_withheld_reason"] = "single_controller_filter"
        fb["active_spread"] = compute_spread([], "active")
        fb["standby_spread"] = compute_spread([], "standby")
        fb["is_filtered_slice"] = True
        if not rows:
            fb["available"] = False
            fb["reason"] = "controller_not_in_fallback"
            return None
        return fb
    fb["rows"] = rows
    fb["is_filtered_slice"] = False
    return fb if rows else None


def build_overview_load(
    cluster,
    *,
    available,
    paused,
    pub_reason,
    visible_slots,
    limited,
    population_filter,
    controller_filter,
    last_cluster_load=None,
    active_ap_fallback=None,
    capture_lookup=None,
):
    """Build enriched overview['load'] for AP and Client distributions."""
    cluster_load = (cluster.get("load") or {}) if (available and isinstance(cluster, dict)) else {}
    last_map = last_cluster_load if isinstance(last_cluster_load, dict) else {}
    result = {}

    for kind in ("ap", "client"):
        if population_filter:
            result[kind] = {
                "status": "scope_unsupported",
                "reason": "filter_not_supported_for_cluster_load",
                "data_source": "unavailable",
                "official_cluster_total": False,
                "registration_scope": "filtered_unsupported",
                "filter_scope": "population_filter_unsupported",
                "source": None,
                "observed_at": None,
                "membership_at": None,
                "rows": [],
                "groups": [],
                "active_total": None,
                "standby_total": None,
                "registered_active_subtotal": None,
                "registered_standby_subtotal": None,
                "cluster_total_active": None,
                "cluster_total_standby": None,
                "unregistered_member_count": 0,
                "active_spread": compute_spread([], "active"),
                "standby_spread": compute_spread([], "standby"),
                "last_valid": None,
                "fallback": None,
                "command_diagnostics": [],
            }
            continue

        is_ctrl_filter = bool(controller_filter)
        raw = cluster_load.get(kind) if isinstance(cluster_load.get(kind), dict) else None
        diag_list = _attach_capture_sidecars(
            (raw or {}).get("command_diagnostics") or [],
            capture_lookup,
        )
        if is_ctrl_filter:
            diag_list = [d for d in diag_list if d.get("controller") == controller_filter]

        last_valid_raw = (raw or {}).get("last_valid") if isinstance((raw or {}).get("last_valid"), dict) else last_map.get(kind)
        status = (raw or {}).get("status") if (available and raw is not None) else ("paused" if paused else "unknown")
        reason = (raw or {}).get("reason") if (available and raw is not None) else ("paused" if paused else (pub_reason or "publication_unavailable"))
        reg_scope = (raw or {}).get("registration_scope") or "unknown"

        has_official = bool(
            available and raw is not None and status in ("single_source", "crosschecked", "multi_cluster")
            and (
                (status == "multi_cluster" and any(g.get("rows") for g in (raw.get("groups") or ())))
                or (status != "multi_cluster" and raw.get("rows"))
            )
        )

        if has_official:
            if status == "multi_cluster":
                groups = [
                    _enrich_group(g, visible_slots, controller_filter=controller_filter, is_filtered=is_ctrl_filter)
                    for g in (raw.get("groups") or ())
                    if not is_ctrl_filter or controller_filter in (g.get("controllers") or ())
                ]
                result[kind] = {
                    "status": "multi_cluster",
                    "reason": raw.get("reason") or "multi_cluster_separated",
                    "data_source": "cluster_load",
                    "official_cluster_total": False,
                    "registration_scope": "multi_cluster",
                    "filter_scope": "single_controller" if is_ctrl_filter else "all_registered",
                    "filter_controller": controller_filter or None,
                    "source": None,
                    "observed_at": None,
                    "membership_at": None,
                    "rows": [],
                    "groups": groups,
                    "active_total": None,
                    "standby_total": None,
                    "registered_active_subtotal": None,
                    "registered_standby_subtotal": None,
                    "cluster_total_active": None,
                    "cluster_total_standby": None,
                    "unregistered_member_count": sum(int(g.get("unregistered_member_count") or 0) for g in groups),
                    "active_spread": compute_spread([], "active"),
                    "standby_spread": compute_spread([], "standby"),
                    "last_valid": _enrich_last_valid(last_valid_raw, visible_slots, controller_filter=controller_filter, is_filtered=is_ctrl_filter, stale=False),
                    "fallback": None,
                    "command_diagnostics": diag_list,
                }
            else:
                raw_rows = [dict(r) for r in (raw.get("rows") or ()) if r.get("controller") in visible_slots]
                a_denom = raw.get("cluster_total_active") if raw.get("cluster_total_active") is not None else raw.get("active_total")
                s_denom = raw.get("cluster_total_standby") if raw.get("cluster_total_standby") is not None else raw.get("standby_total")
                enriched_all = enrich_load_rows(raw_rows, active_denominator=a_denom, standby_denominator=s_denom)
                display_rows = [r for r in enriched_all if r["controller"] == controller_filter] if is_ctrl_filter else enriched_all
                groups = [
                    _enrich_group(g, visible_slots, controller_filter=controller_filter, is_filtered=is_ctrl_filter)
                    for g in (raw.get("groups") or ())
                    if not is_ctrl_filter or controller_filter in (g.get("controllers") or ())
                ]
                complete = reg_scope == "complete"
                result[kind] = {
                    "status": status,
                    "reason": raw.get("reason") or "ok",
                    "data_source": "cluster_load",
                    "official_cluster_total": bool(complete and not is_ctrl_filter),
                    "registration_scope": reg_scope,
                    "filter_scope": "single_controller" if is_ctrl_filter else "all_registered",
                    "filter_controller": controller_filter or None,
                    "source": raw.get("source"),
                    "observed_at": raw.get("observed_at"),
                    "membership_at": raw.get("membership_at"),
                    "rows": display_rows,
                    "groups": groups,
                    "active_total": raw.get("active_total") if not is_ctrl_filter else None,
                    "standby_total": raw.get("standby_total") if not is_ctrl_filter else None,
                    "registered_active_subtotal": (
                        sum(r["active"] for r in display_rows if isinstance(r.get("active"), int))
                        if is_ctrl_filter else raw.get("registered_active_subtotal", raw.get("active_total"))
                    ),
                    "registered_standby_subtotal": (
                        sum(r["standby"] for r in display_rows if isinstance(r.get("standby"), int))
                        if is_ctrl_filter else raw.get("registered_standby_subtotal", raw.get("standby_total"))
                    ),
                    "cluster_total_active": a_denom,
                    "cluster_total_standby": s_denom,
                    "unregistered_member_count": int(raw.get("unregistered_member_count") or 0),
                    "active_spread": compute_spread(enriched_all, "active") if (complete and not is_ctrl_filter) else compute_spread([], "active"),
                    "standby_spread": compute_spread(enriched_all, "standby") if (complete and not is_ctrl_filter) else compute_spread([], "standby"),
                    "last_valid": _enrich_last_valid(last_valid_raw, visible_slots, controller_filter=controller_filter, is_filtered=is_ctrl_filter, stale=False),
                    "fallback": None,
                    "command_diagnostics": diag_list,
                }
            continue

        # Official cluster load is currently unavailable or conflicting.
        fallback = None
        if kind == "ap" and available and not paused:
            fallback = _filter_fallback(active_ap_fallback, visible_slots, controller_filter=controller_filter, is_filtered=is_ctrl_filter)
        last_valid = _enrich_last_valid(last_valid_raw, visible_slots, controller_filter=controller_filter, is_filtered=is_ctrl_filter, stale=True)
        if fallback is not None:
            data_source = "active_ap_fallback"
        elif last_valid is not None:
            data_source = "last_valid_cluster_load"
        else:
            data_source = "unavailable"
        result[kind] = {
            "status": status,
            "reason": reason,
            "data_source": data_source,
            "official_cluster_total": False,
            "registration_scope": reg_scope,
            "filter_scope": "single_controller" if is_ctrl_filter else "all_registered",
            "filter_controller": controller_filter or None,
            "source": (raw or {}).get("source") if available else None,
            "observed_at": (raw or {}).get("observed_at") if available else None,
            "membership_at": (raw or {}).get("membership_at") if available else None,
            "rows": [],
            "groups": [],
            "active_total": None,
            "standby_total": None,
            "registered_active_subtotal": None,
            "registered_standby_subtotal": None,
            "cluster_total_active": None,
            "cluster_total_standby": None,
            "unregistered_member_count": int((raw or {}).get("unregistered_member_count") or 0) if available else 0,
            "active_spread": compute_spread([], "active"),
            "standby_spread": compute_spread([], "standby"),
            "last_valid": last_valid,
            "fallback": fallback,
            "command_diagnostics": diag_list,
        }

    return result
