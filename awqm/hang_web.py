"""AP incident queries and operator writes shared by the two authenticated hosts."""
import sqlite3

from .operations_queries import query_fields, target_id
from .hang_store import HangConflict, HangStore
from .hang_support import public_measurements


READS = {"/api/hang/incidents", "/api/hang/detail", "/api/hang/ap", "/api/hang/summary",
         "/api/hang/export"}
ACTION_FIELDS = {"request_id", "action_type", "anchor", "incident_id", "base_revision",
                 "symptom_type", "action_utc", "retest_result", "original_ap", "bssid",
                 "last_ok_step", "first_fail_step", "neighbor_check", "note"}


def node_status(root, slot, owner, gate, policy):
    from .hang_site_failure import node_demotion, node_setting
    paths = node_setting(root, owner)
    return {"id": slot, **gate.status(slot, owner), **paths, "demotion": node_demotion(root, owner),
            "bulk_allowed": policy.allow_bulk_assoc_failure,
            "targeted_allowed": policy.allow_targeted_detail}


def set_paths(root, owner, gate, policy, fields, audit):
    from .hang_site_failure import set_node_opt_in
    if not isinstance(fields, dict) or set(fields) != {"id", "bulk", "targeted"} or any(
            fields[key] not in ("true", "false") for key in ("bulk", "targeted")):
        raise ValueError("invalid path selection")
    if owner is None or gate is None:
        return 409, {"error": "hang_role_unavailable"}
    bulk, targeted = fields["bulk"] == "true", fields["targeted"] == "true"
    if (bulk or targeted) and (not policy.enabled or gate.status(fields["id"], owner)["role"] != "MD_CONFIRMED"):
        return 409, {"error": "hang_scope_unverified"}
    if bulk and not policy.allow_bulk_assoc_failure or targeted and not policy.allow_targeted_detail:
        return 409, {"error": "hang_scope_unverified"}
    audit("hang_policy")
    try:
        saved = set_node_opt_in(root, owner, bulk=bulk, targeted=targeted)
    except ValueError:
        return 409, {"error": "hang_scope_unverified"}
    return 200, saved


def _header(row, view):
    # A stored private AP key may contain the wired MAC. Browser-facing rows use
    # the same display label as the current publication or an incident handle.
    keys = ("incident_id", "stage", "service_impact", "entry_reason", "symptom_flags",
            "diag_class", "close_reason", "first_auto_utc", "first_report_utc",
            "first_registered_utc", "first_observed_utc", "service_recovered_utc",
            "recovered_utc", "closed_utc", "current_revision", "updated_utc", "lead_class")
    result = {key: row.get(key) for key in keys}
    result["shared_service"] = (row.get("ap_key") or "").startswith("service-group:")
    result["ap_name"] = "공통 서비스" if result["shared_service"] else None
    with view.lock:
        for item in view.rows:
            if view.ap_index.get(item["id"]) == row.get("ap_key") and row.get("ap_key"):
                result["ap_name"] = item.get("ap_name")
                break
    return result


def read(path, view, audit, *, owners=None):
    ledger = HangStore(view.store, readonly=True)
    if path.path == "/api/hang/summary":
        query_fields(path, ())
        result = {"groups":ledger.summary()}
        counts = ledger.lead_counts()
        if counts:
            result["lead_counts"] = counts
        return 200,result
    if path.path in {"/api/hang/detail", "/api/hang/export"}:
        q = query_fields(path, {"id"}, {"revision"} if path.path.endswith("/detail") else ())
        audit("hang_detail" if path.path.endswith("/detail") else "hang_export")
        try:
            if path.path.endswith("/export"):
                return 200, ledger.export(q["id"])
            item = ledger.detail(q["id"], revision=int(q["revision"]) if "revision" in q else None)
        except KeyError:
            return 404, {"error": "hang_incident_unknown"}
        if not item:
            return 404, {"error": "hang_incident_unknown"}
        result = _header(item, view)
        result["lead_seconds"] = item.get("lead_seconds")
        state = item.get("ap_state") or {}
        snapshot = state.get("snapshot") or {}
        result["ap_name"] = result["ap_name"] or snapshot.get("ap_name")
        result["observation_quality"] = state.get("observation_quality", "UNKNOWN")
        result["last_valid_utc"] = state.get("last_valid_utc")
        result["owner_label"] = (owners or {}).get(state.get("owner_wlc_ip"))
        result["new_join_quality"] = snapshot.get("new_join_quality", "UNKNOWN")
        result["wait_reason"] = snapshot.get("investigation_wait_reason")
        result["sample_counts"] = {k: v for k, v in (snapshot.get("source_sample_counts") or {}).items()
                                   if k in {"active","radio","bss","association"} and type(v) is int and 0 <= v <= 2**31}
        result["packet_stall_quality"] = snapshot.get("packet_stall_quality", "UNKNOWN")
        result["events"] = []
        for event in item.get("events", ()):
            values = event.get("evidence") or {}
            public = {key: event.get(key) for key in
                      ("revision", "event_type", "source_cmd", "observed_utc", "raw_expired")}
            public["evidence"] = public_measurements(values)
            result["events"].append(public)
        result["actions"] = [{key: action.get(key) for key in
                              ("action_type", "symptom_type", "action_utc", "created_utc", "bssid",
                               "last_ok_step", "first_fail_step", "neighbor_check", "note",
                               "retest_result", "original_ap")}
                             for action in item.get("actions", ())]
        return 200, result
    ap_key = None
    if path.path == "/api/hang/ap":
        q = query_fields(path, {"anchor"}, {"offset"})
        ap_key = view.physical_interest_target(target_id(q["anchor"]))
        if not ap_key:
            return 404, {"error": "hang_ap_unverified"}
    else:
        q = query_fields(path, (), {"offset", "cluster_group"})
    offset = int(q.get("offset", 0))
    if not 0 <= offset <= 1000000:
        raise ValueError("invalid hang history offset")
    rows = ledger.list_incidents(limit=26, offset=offset, ap_key=ap_key,
                                 cluster_group=q.get("cluster_group"))
    result = {"rows": [_header(row, view) for row in rows[:25]], "offset": offset,
              "has_next": len(rows) > 25}
    if ap_key:
        state = ledger.ap_summary(ap_key)
        result["observation_quality"] = (state or {}).get("observation_quality", "UNKNOWN")
        result["last_valid_utc"] = (state or {}).get("last_valid_utc")
    return 200, result


ROW_ROUTES = {"/api/radios": "id", "/api/observations/aps": "anchor_radio_id"}


def mark_rows(view, route, data, root, base=None):
    from .service_config import load_hang_policy
    try:
        if not load_hang_policy(root, base).enabled:
            return
        rows = data.get("rows", ())
        with view.lock:
            keys = [view.ap_index.get(row.get(ROW_ROUTES[route])) for row in rows]
        statuses = HangStore(view.store, readonly=True).page_status(key for key in keys if key)
        for row, key in zip(rows, keys):
            if key:
                row["hang_status"] = statuses.get(key, {"quality": "UNKNOWN", "stage": None})
    except (sqlite3.Error, OSError, ValueError):
        # Keep the regular observation list available when optional state cannot be read.
        return


def overview(view, root, base=None):
    from .service_config import load_hang_policy
    try:
        if not load_hang_policy(root, base).enabled:
            return {}
        if getattr(view, "hang_storage_problem", lambda: False)():
            return {"hang_write_unavailable": True}
        return {"hang_groups": HangStore(view.store, readonly=True).summary()}
    except (sqlite3.Error, OSError, ValueError):
        # An unreadable optional ledger must not hide the regular NOC overview.
        return {"hang_summary_unavailable": True}


def record_action(store, view, fields, actor, audit):
    if not isinstance(fields, dict) or fields.keys() - ACTION_FIELDS:
        raise ValueError("invalid hang action")
    data = dict(fields)
    if "anchor" in data:
        ap = view.physical_interest_target(target_id(data.pop("anchor")))
        if not ap:
            return 409, {"error": "hang_ap_unverified"}
        data["ap_key"] = ap
    if "base_revision" in data:
        data["base_revision"] = int(data["base_revision"])
    if "original_ap" in data:
        if data["original_ap"] not in ("true", "false"):
            raise ValueError("invalid retest target")
        data["original_ap"] = data["original_ap"] == "true"
    try:
        audit("hang_operator_action")
        row = store.hang.operator_action(data, actor=actor)
    except HangConflict:
        return 409, {"error": "hang_revision_conflict"}
    except KeyError:
        return 404, {"error": "hang_incident_unknown"}
    except (sqlite3.Error, OSError):
        return 503, {"error": "hang_write_unavailable"}
    return 200, _header(row, view)
