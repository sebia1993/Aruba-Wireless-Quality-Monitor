"""AP incident queries and operator writes shared by the two authenticated hosts."""
import math
import re
import sqlite3
import time
from urllib.parse import parse_qsl, urlencode

from .operations_queries import query_fields, target_id
from .hang_store import HangConflict, HangStore, optional_evidence_max_age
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


def noc_hang_projection(view, eligible_rows, *, owner_addresses, admin, review=False):
    """Join already-eligible current Hang ledger rows to the live scoped AP view.

    The caller must gate the ledger by authorized owner/time windows. This
    projection never resolves owners by labels, reads transport, or grants
    access to an incident. Raw AP IDs, addresses and evidence stay private.
    """
    if (type(owner_addresses) is not dict or not owner_addresses or len(owner_addresses) > 128
            or any(type(slot) is not str or not slot or type(addr) is not str or not addr
                   for slot,addr in owner_addresses.items())
            or len(set(owner_addresses.values())) != len(owner_addresses)
            or type(eligible_rows) not in (tuple,list) or len(eligible_rows) > 128):
        return []
    slots = {addr:slot for slot,addr in owner_addresses.items()}
    with view.lock:
        now = int(view.clock())
        stamp = view.meta.get("published_at")
        if (view.meta.get("available") is not True or view.meta.get("paused")
                or type(stamp) not in (int,float) or not 0 <= now-stamp <= 20):
            return []
        known = {}
        conflicts = getattr(view, "outside_owner_conflicts", ())
        for row in eligible_rows:
            ap = row.get("ap_key")
            if (type(ap) is not str or not ap or ap in conflicts or ap.startswith("service-group:")
                    or row.get("stage") not in ("SUSPECTED","SUSTAINED")):
                continue
            known.setdefault(ap,[]).append(row)
        active = {}
        for row in view.rows:
            ap = view.ap_index.get(row.get("id"))
            if ap in known and row.get("freshness") == "observed":
                active.setdefault(ap,[]).append(row)
        output = []
        for ap, entries in known.items():
            if len(entries) != 1:
                continue
            evidence = entries[0]
            slot = slots.get(evidence.get("owner_wlc_ip"))
            at = evidence.get("last_valid_utc")
            observed = active.get(ap,())
            if (not slot or type(at) not in (int,float) or not 0 <= now-at <= 660
                    or at != int(at)
                    or {row.get("controller") for row in observed} != {slot}):
                continue
            fresh = [row for row in observed if type(row.get("observed_at")) in (int,float)
                     and 0 <= now-row["observed_at"] < 180 and not row.get("maintenance_active")]
            if not fresh:
                continue
            token = view.token("noc-ap-owner\0" + ap + "\0" + slot)
            names = {row["ap_name"] for row in fresh if type(row.get("ap_name")) is str and row["ap_name"]}
            name = next(iter(names)) if admin and len(names)==1 else "AP-" + token[:8]
            public = {"noc_match":token,"state":"hang_suspected","controller":slot,
                      "name":name,"observed_at":int(at)}
            if review:
                public["ap_token"] = view.token("obs-ap\0" + ap)
                first=evidence.get("first_observed_utc")
                if type(first) is int and 0<=first<=at:
                    public["first_observed_at"]=first
                    # The interval between two accepted observations does
                    # not establish continuous client/service impact.
                    public["observed_seconds"]=int(at)-first
            incident = evidence.get("active_incident_id")
            if type(incident) is str and re.fullmatch(r"[a-f0-9]{32}", incident):
                public["incident_id"] = incident
            output.append(public)
        return output


def noc_current(view, root, filters, *, owners, admin, base=None, review=False):
    """Optional read for the detailed NOC on an already authorized host."""
    from .observation_scope import _history_windows
    from .service_config import load_hang_policy

    unknown = {"hang_noc": {"state":"unavailable","rows":[]}}
    if filters.get("noc_current") != "1":
        return {}
    # Do not reuse a differently filtered aggregate for an AP-level display.
    if any(filters.get(key) for key in ("q","band","freshness","risk_status","cluster_group","maintenance")):
        return unknown
    try:
        if not load_hang_policy(root, base).enabled or getattr(view, "hang_storage_problem", lambda:False)():
            return unknown
        with view.lock:
            now = int(view.clock())
            scope = getattr(view, "observation_scope", None)
            slots = set(scope.slots if scope is not None else owners)
            if filters.get("controller"):
                slots &= {filters["controller"]}
            selected = {slot:owners[slot] for slot in slots if owners.get(slot)}
            if not 0 < len(slots) <= 128 or set(selected) != slots or len(set(selected.values())) != len(slots):
                return unknown
            if scope is None:
                raw = [(slot,0 if review else max(0,now-660),now+1) for slot in sorted(slots)]
            else:
                raw,basis = _history_windows(view,scope)
                # The ungrouped all-services scope is the explicitly current
                # registered controller set, not a historical group filter.
                # Permit only the review projection's exact current physical
                # AP/owner join; narrower membership still requires intervals.
                global_review = (review and basis=="recorded_controller"
                    and scope.mode=="all" and not (scope.configured or scope.observed or scope.management_area))
                if basis != "confirmed_intervals" and not global_review:
                    return unknown
            windows = []
            for slot,start,end in raw:
                if (slot in slots and type(start) in (float,int) and type(end) in (float,int)
                        and math.isfinite(start) and math.isfinite(end) and start <= now < end):
                    windows.append((selected[slot],max(math.ceil(start),0 if review else now-660,0),min(math.ceil(end),now+1)))
            if len(windows)!=len(slots) or {owner for owner,_,_ in windows} != set(selected.values()):
                return unknown
            eligible = HangStore(view.store,readonly=True).noc_current_rows(
                now=now,owner_windows=windows,**({"review":True} if review else {}))
            if eligible is None:
                return unknown
            rows = noc_hang_projection(view,eligible,owner_addresses=selected,admin=admin,review=review)
        # Absence is not complete monitoring. Legacy aggregate coverage still
        # independently determines all-clear, not this list of proven APs.
        return {"hang_noc":{"state":"ready","rows":rows}}
    except (OSError,sqlite3.Error,ValueError,OverflowError,TypeError):
        return unknown


def _report_radios(view, fields, allowed_owners=None):
    """Resolve old representative-Radio keys only from the current physical AP and owner."""
    anchor, owner = target_id(fields.get("anchor")), fields.get("owner_wlc_id")
    with view.lock:
        physical = view.current_physical_alias_target(anchor)
        if (not physical or physical in getattr(view, "outside_owner_conflicts", ())
                or view.token("obs-ap\0" + physical) != target_id(fields.get("physical_ap_id"))
                or not owner or (allowed_owners is not None and owner not in allowed_owners)):
            return ()
        rows = [r for r in view.rows if view.ap_index.get(r["id"]) == physical]
        live = [r for r in rows if r.get("freshness") == "observed"]
        if {r["controller"] for r in live} != {owner} or not any(r["id"] == anchor for r in live):
            return ()
        return tuple(sorted(r["id"] for r in rows if r["controller"] == owner))


def read_physical_incidents(path, view, manager, *, allowed_owners=None):
    q = query_fields(path, {"physical_ap_id", "owner_wlc_id", "anchor"}, {"offset"})
    radios = _report_radios(view, q, allowed_owners)
    if not radios:
        return 409, {"error": "hang_ap_scope_unverified"}
    page = manager.ap_history_page(q["physical_ap_id"], q["owner_wlc_id"], int(q.get("offset", "0")),
                                   radio_tokens=radios)
    if radios != _report_radios(view, q, allowed_owners):
        return 409, {"error": "hang_ap_scope_unverified"}
    return 200, page


def scoped_incident_action(view, manager, fields):
    """Recheck the owner on click. Keep the original stored key for approval and recovery."""
    case = manager.get_incident(str(fields.get("incident_id") or ""))
    if not case or case["owner_wlc_id"] != fields.get("owner_wlc_id"):
        return None
    radios = _report_radios(view, fields)
    if not radios or case["physical_ap_id"] not in (fields["physical_ap_id"], *radios):
        return None
    return {**fields, "physical_ap_id": case["physical_ap_id"]}


_SCOPE_FIELDS = {"scope_management_area": "management_area", "scope_rf_group": "rf_group", "scope_display_group": "cluster_group",
                 "scope_controller": "controller", "scope_service": "service_scope"}
_SCOPED_HISTORY_ROUTES = {"/api/hang/incidents", "/api/hang/detail", "/api/hang/export"}


def history_scope(path, view, context, owners):
    """Resolve an independent request filter; never change the existing Hang-group key."""
    pairs = parse_qsl(path.query, strict_parsing=True, keep_blank_values=True, max_num_fields=12)
    scoped = {key: value for key, value in pairs if key in _SCOPE_FIELDS}
    if not scoped:
        return path, view, None
    if len(dict(pairs)) != len(pairs) or path.path not in _SCOPED_HISTORY_ROUTES:
        raise ValueError("invalid Hang history scope")
    if not context or not owners:
        return path, view, ()
    from .observation_scope import resolve_scope, scoped_view, _history_windows
    scope = resolve_scope(view, {_SCOPE_FIELDS[key]: value for key, value in scoped.items()}, context)
    stripped = path._replace(query=urlencode([(key, value) for key, value in pairs if key not in scoped]))
    if scope.problem:
        return stripped, view, ()
    by_slot = {}
    for host, slot in owners.items():
        if host and slot in scope.slots:
            by_slot.setdefault(slot, []).append(host)
    if set(by_slot) != scope.slots or any(len(hosts) != 1 for hosts in by_slot.values()):
        return stripped, view, ()
    windows, basis = _history_windows(view, scope)
    if scope.configured or scope.observed or scope.management_area:
        if basis != "confirmed_intervals":
            return stripped, view, ()
    # Current controller-specific views can retain proven recorded-owner scope.
    # Standalone/unconfirmed modes have no historical proof and return empty.
    bounded = tuple((by_slot[slot][0], lo, hi) for slot, lo, hi in windows if slot in by_slot)
    return stripped, scoped_view(view, scope), bounded if len(bounded) <= 256 else ()



def _current_optional(item, state, field, now):
    # A read-only historical scope intentionally has no current AP state.
    sample = (state.get("snapshot") or {}).get("optional_evidence", {}).get(field) or {}
    stamp = sample.get("observed_utc")
    if sample.get("incident_id") != item["incident_id"] or type(stamp) is not int:
        return "UNKNOWN", "EVIDENCE_UNAVAILABLE", None
    if not 0 <= now - stamp <= optional_evidence_max_age(field):
        return "UNKNOWN", "EVIDENCE_EXPIRED", None
    if state.get("observation_quality") != "OBSERVED":
        return "UNKNOWN", "EVIDENCE_UNAVAILABLE", None
    return sample["quality"], sample["reason"], stamp

def read(path, view, audit, *, owners=None, scope_context=None):
    path, view, owner_windows = history_scope(path, view, scope_context, owners)
    if owner_windows == ():
        return 409, {"error": "hang_scope_unverified"}

    ledger = HangStore(view.store, readonly=True)
    if path.path == "/api/hang/summary":
        query_fields(path, ())
        result = {"groups":ledger.summary(now=int(time.time()))}
        counts = ledger.lead_counts()
        if counts:
            result["lead_counts"] = counts
        return 200,result
    if path.path in {"/api/hang/detail", "/api/hang/export"}:
        q = query_fields(path, {"id"}, {"revision"} if path.path.endswith("/detail") else ())
        audit("hang_detail" if path.path.endswith("/detail") else "hang_export")
        try:
            if path.path.endswith("/export"):
                return 200, ledger.export(q["id"], owner_windows=owner_windows)
            item = ledger.detail(q["id"], revision=int(q["revision"]) if "revision" in q else None,
                                 owner_windows=owner_windows)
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
        result["owner_label"] = (owners or {}).get(item.get("owner_wlc_ip") if owner_windows is not None
                                                     else state.get("owner_wlc_ip"))
        now = int(time.time())
        for field in ("new_join", "packet_stall"):
            quality, reason, stamp = _current_optional(item, state, field, now)
            result[field + "_quality"] = quality
            result[field + "_reason"] = reason
            result[field + "_observed_utc"] = stamp
        result["wait_reason"] = snapshot.get("investigation_wait_reason")
        result["sample_counts"] = {k: v for k, v in (snapshot.get("source_sample_counts") or {}).items()
                                   if k in {"active","radio","bss","association"} and type(v) is int and 0 <= v <= 2**31}
        result["events"] = []
        for event in item.get("events", ()):
            values = event.get("evidence") or {}
            public = {key: event.get(key) for key in
                      ("revision", "event_type", "source_cmd", "observed_utc", "raw_expired")}
            public["evidence"] = public_measurements(values)
            result["events"].append(public)
        result["actions"] = [{key: action.get(key) for key in
                              ("action_type", "symptom_type", "action_utc", "created_utc", "revision", "bssid",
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
                                 cluster_group=q.get("cluster_group"), owner_windows=owner_windows)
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
            data["hang_observation"] = {"state": "disabled"}
            return
        if getattr(view, "hang_storage_problem", lambda: False)():
            data["hang_observation"] = {"state": "storage_unavailable"}
            return
        rows = data.get("rows", ())
        with view.lock:
            keys = [view.ap_index.get(row.get(ROW_ROUTES[route])) for row in rows]
        statuses = HangStore(view.store, readonly=True).page_status((key for key in keys if key), now=int(time.time()))
        observed = 0
        for row, key in zip(rows, keys):
            status = dict(statuses.get(key, {"quality": "UNKNOWN", "stage": None, "badge": None}))
            if row.get("maintenance_active") or data.get("paused") or data.get("available") is False:
                status["badge"] = None
            elif status["quality"] == "OBSERVED" and status.get("coverage") != "stale":
                observed += 1
            if key:
                row["hang_status"] = status
        data["hang_observation"] = {
            "state": ("paused" if data.get("paused") else "limited"
                      if data.get("available") is False or observed < len(keys) or not keys else "observed"),
            "observed_on_page": observed, "rows_on_page": len(keys),
        }
    except (sqlite3.Error, OSError, ValueError):
        # Keep the regular observation list available when optional state cannot be read.
        data["hang_observation"] = {"state": "read_unavailable"}


def overview(view, root, base=None, *, scope_owners=None):
    from .service_config import load_hang_policy
    try:
        if not load_hang_policy(root, base).enabled:
            return {}
        if getattr(view, "hang_storage_problem", lambda: False)():
            return {"hang_write_unavailable": True}
        scope = getattr(view, "observation_scope", None)
        owner_windows = None
        if scope is not None:
            # Current owner must still belong to a proven interval, and older
            # samples preceding that interval must not inflate current counts.
            from .observation_scope import _history_windows
            if not (scope.configured or scope.observed or scope.management_area):
                return {}
            windows, basis = _history_windows(view, scope)
            owners = scope_owners or {}
            owner_windows = [(owners[slot], start, end) for slot, start, end in windows
                             if owners.get(slot) and start <= scope.at < end]
            if (basis != "confirmed_intervals"
                    or len(owner_windows) != len({ip for ip, _, _ in owner_windows})
                    or len(owner_windows) != len(scope.slots)):
                return {"hang_summary_unavailable": True}
        return {"hang_groups": HangStore(view.store, readonly=True).summary(
            now=scope.at if scope is not None else int(time.time()), owner_windows=owner_windows)}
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
