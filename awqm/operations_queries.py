"""Shared bounded, read-only queries for the desktop and authenticated service."""
import re
from urllib.parse import parse_qs, urlsplit

from .incident_reports import summary
from .observation_scope import SCOPE_KEYS, bind_scope, resolve_scope, scoped_cache, scoped_view
from .manual_investigation import InvestigationChanged, investigation_query
from .observations_view import (
    ap_detail,
    down_inventory,
    ap_capacity_candidates,
    area_client_trend,
    ap_as_of,
    ap_weekday_clients,
    recent_ap_labels,
    scoped_operator_timeline,
    summarize_aps,
    summarize_clients,
    summarize_diagnostics,
    summarize_ssids,
    summarize_wlcs,
)
from .rf_service import _validate_group_id, list_rf_groups, query_rf_radio_detail, query_rf_rankings
from .search_filters import maintenance_id, maintenance_ids, validate_filters


WLC_DAILY_COLLECTION = "/api/observations/wlc-daily-collection"
FLOOR_CLIENTS = "/api/observations/area-client-trend"
FLOOR_CLIENT_WEEK = "/api/observations/area-client-week"
AP_CAPACITY = "/api/observations/ap-capacity-candidates"
AP_STABILITY = "/api/observations/ap-weekly-stability"
CLIENT_ANALYSIS_PATHS = frozenset((FLOOR_CLIENTS,FLOOR_CLIENT_WEEK,AP_CAPACITY,AP_STABILITY))
AP_WEEKDAY_CLIENTS = "/api/observations/ap-client-weekdays"
AP_AS_OF = "/api/observations/ap-as-of"
OPERATOR_EVENT_TIMELINE = "/api/observations/event-timeline"
PREVIOUS_RF = "/api/rf/previous-comparison"
WEEKLY_RF = "/api/rf/weekly-heatmap"
WEEKLY_RF_COMPARISON = "/api/rf/weekly-comparison"
RECURRENT_RF = "/api/rf/recurrent-aps"
WEEKLY_RF_PATHS = frozenset({WEEKLY_RF,WEEKLY_RF_COMPARISON,RECURRENT_RF})

READ_PATHS = frozenset({
    "/api/publication", "/api/operations/command-periods", "/api/operations/overview", "/api/operations/preflight", "/api/radios", "/api/radio", "/api/ap-radios",
    "/api/neighbors", "/api/history", "/api/clients", "/api/client", "/api/incidents",
    "/api/incidents/as-of", "/api/incident", "/api/incident/summary", "/api/incident/evidence",
    "/api/incidents/manual-investigation", "/api/incidents/cases", "/api/incidents/targets",
    "/api/observations/wlcs", "/api/observations/aps", "/api/observations/ap",
    "/api/observations/ssids", "/api/observations/clients", "/api/observations/diagnostics",
    "/api/rf/groups", "/api/rf/rankings", "/api/rf/radio", "/api/rf/hourly",
})


def query_fields(path, required, optional=()):
    allowed = set(required) | set(optional)
    query = parse_qs(path.query, strict_parsing=True, keep_blank_values=True, max_num_fields=len(allowed))
    if not set(required) <= query.keys() <= allowed or any(len(values) != 1 for values in query.values()):
        raise ValueError("Unexpected query fields")
    return {key: values[0] for key, values in query.items()}


AP_PIN_SCOPE_FIELDS = SCOPE_KEYS | {"controller"}


def ap_pin_view(view, context, anchor, fields):
    """Recheck membership against a private publication before saving a scoped AP pin."""
    if not fields:
        return view  # Existing account-level actions carry no list selection.
    if ("service_scope" not in fields or not fields.keys() <= AP_PIN_SCOPE_FIELDS
            or any(not value for value in fields.values())):
        raise ValueError("Invalid AP pin scope")
    from .user_interests import InterestRejected
    scope = resolve_scope(view, fields, context)
    if scope.problem:
        raise InterestRejected("ap_scope_changed", 409)
    selected = scoped_view(view, scope)
    physical = selected.physical_interest_target(anchor)
    if not physical or physical in selected.outside_owner_conflicts:
        raise InterestRejected("ap_scope_changed", 409)
    return selected


def scoped_interests(path, view, context, read_account):
    """Preserve the account list for management, restrict scoped views to confirmed owners."""
    if not path.query:
        return read_account()
    fields = query_fields(path, ("service_scope",), ("cluster_group", "controller", "rf_group", "management_area", "scope_only"))
    only = fields.pop("scope_only", None)
    if only not in (None, "1"):
        raise ValueError("invalid scope request")
    scope = resolve_scope(view, fields, context)
    result = {"observation_scope": scope.public()}
    if only:
        return result
    if scope.problem:
        return {**result, "rows": [], "total": 0}
    data = read_account()
    radios = {row["id"] for row in data["rows"] if row["kind"] == "radios"}
    with view.lock:
        owners = {row["id"]: row["controller"] for row in view.rows if row["id"] in radios}
    rows = []
    for row in data["rows"]:
        slot = row.get("controller") if row["kind"] == "aps" else owners.get(row["id"])
        if slot in scope.slots:
            rows.append({**row, "controller": slot})
    return {**result, "rows": rows, "total": len(rows), "limit": data["limit"]}


def previous_rf_query(path):
    q = query_fields(path, {"id", "policy"}, ("maintenance",))
    policy = q["policy"]
    if policy not in ("yesterday", "previous_weekday"):
        raise ValueError("invalid RF comparison policy")
    return target_id(q["id"]), policy == "previous_weekday", q.get("maintenance", "")


def weekly_rf_response(path, view, *, slots, grant, endpoint_proofs=None):
    q = query_fields(path, {"group", "band"}, ("biz_hours",))
    group = _validate_group_id(q["group"])
    if q.get("biz_hours", "1") != "1" or q["band"] not in ("5GHz","2.4GHz"):
        raise ValueError("invalid weekly RF scope")
    if not slots:
        return 404, {"error":"weekly_rf_group_unavailable"}
    try:
        data = view.weekly_rf(group=group, band=q["band"], registered_slots=tuple(slots),
                              grant=grant, business_hours="biz_hours" in q, endpoint_proofs=endpoint_proofs,
                              comparison=path.path == WEEKLY_RF_COMPARISON, recurrent=path.path == RECURRENT_RF)
    except LookupError:
        return 404, {"error":"weekly_rf_group_unavailable"}
    return 200, data


def operator_timeline_response(path, view, *, slots, commands=None, flap_events=None, down_events=None):
    q = query_fields(path, (), ("wlc", "ap", "radio"))
    if len(q) != 1:
        raise ValueError("expected one timeline target")
    slot = q.get("wlc", "")
    ap = target_id(q["ap"]) if "ap" in q else ""
    radio = target_id(q["radio"]) if "radio" in q else ""
    validate_filters(slot)
    if "wlc" in q and not slot:
        raise ValueError("invalid WLC target")
    try:
        payload = scoped_operator_timeline(view,slots=slots,target_controller=slot,ap_token=ap,radio_anchor=radio,
            commands=commands,flap_events=flap_events,down_events=down_events)
    except LookupError:
        return 404, {"error":"timeline_target_unavailable"}
    return (409, {"error":"timeline_scope_changed"}) if payload is None else (200,payload)


def ap_asof_response(path, view, slots):
    q=query_fields(path,{"id","at"},("controller",))
    if not re.fullmatch(r"[0-9]{1,12}",q["at"]):
        raise ValueError("invalid historical AP time")
    result=ap_as_of(view,target_id(q["id"]),int(q["at"]),slots=slots,controller=q.get("controller",""))
    return (200,result) if result is not None else (404,{"error":"unknown_ap"})


def ap_stability_response(path, view, *, slots, lookup):
    q=query_fields(path,{"wlc"},("maintenance",))
    validate_filters(q["wlc"])
    if not q["wlc"] or q["wlc"] not in slots:
        return 404,{"error":"unknown_controller"}
    return 200,ap_capacity_candidates(view,q["wlc"],None,lookup=lookup,
                                      maintenance=q.get("maintenance",""),stability=True)


def ap_capacity_response(path, view, *, slots, lookup):
    q=query_fields(path,{"wlc","threshold"},("maintenance",))
    validate_filters(q["wlc"])
    if not q["wlc"] or not re.fullmatch(r"[1-9][0-9]{0,3}",q["threshold"]) or int(q["threshold"])>1000:
        raise ValueError("invalid capacity scope")
    if q["wlc"] not in slots:
        return 404,{"error":"unknown_controller"}
    result=ap_capacity_candidates(view,q["wlc"],int(q["threshold"]),lookup=lookup,
                                  maintenance=q.get("maintenance",""))
    return 200,result


def floor_client_response(path, view, *, slots, lookup):
    q = query_fields(path, {"id"}, ("maintenance",))
    result = area_client_trend(view,target_id(q["id"]),slots=slots,lookup=lookup,
                               maintenance=q.get("maintenance",""),weekly=path.path==FLOOR_CLIENT_WEEK)
    return (200,result) if result is not None else (404,{"error":"unknown_area"})


def ap_weekday_response(path, view, lookup):
    q=query_fields(path,{"id"},("controller","maintenance"))
    result=ap_weekday_clients(view,target_id(q["id"]),controller=q.get("controller",""),
                              maintenance=q.get("maintenance",""),lookup=lookup)
    return (200,result) if result is not None else (404,{"error":"unknown_ap"})


def wlc_daily_collection_scope(path):
    q = query_fields(path, {"id"}, ("days",))
    controller = q["id"]
    validate_filters(controller)
    if not controller or "days" in q and q["days"]!="7":
        raise ValueError("Invalid collection history scope")
    return controller, 7 if "days" in q else 1


def local_path(source):
    if (not isinstance(source, str) or len(source) > 8192 or not source.startswith("/api/")
            or any(ord(c) < 32 for c in source) or "#" in source):
        raise ValueError("Invalid operations query")
    path = urlsplit(source)
    if path.scheme or path.netloc or path.fragment:
        raise ValueError("Invalid operations origin")
    return path


def target_id(value):
    if not isinstance(value, str) or not re.fullmatch(r"[0-9a-f]{32}", value):
        raise ValueError("Invalid target")
    return value


def note_identity_payload(kind, note_ids):
    """A scoped list of display-only memo references, never device grants."""
    refs = {value for value in note_ids if isinstance(value, str) and re.fullmatch(r"[a-f0-9]{32}", value)}
    if kind not in ("ap", "wlc") or len(refs) > 12000:
        raise ValueError("invalid memo identity scope")
    return {"kind": kind, "refs": sorted(refs)}


def wlc_pin_identity_payload(note_ids):
    """Current slot to display-only binding, used as proof, not exported."""
    rows = [{"slot": slot, "ref": ref} for slot, ref in sorted(note_ids.items())
            if isinstance(slot,str) and re.fullmatch(r"[A-Za-z0-9_.-]{1,64}",slot)
            and isinstance(ref,str) and re.fullmatch(r"[a-f0-9]{32}",ref)]
    if len(rows)>200 or len({row["ref"] for row in rows})!=len(rows):
        raise ValueError("invalid WLC pin identity scope")
    return {"kind":"wlc-pins","bindings":rows}


def read_query(path, view, record, **options):
    if (path.path == "/api/observations/aps" and options.get("role", "operator") not in ("operator", "admin")
            and {"review", "clusters"}.intersection(parse_qs(path.query, keep_blank_values=True, max_num_fields=32))):
        # Scope errors can themselves include the WLC roster.
        return 403, {"error": "access_denied"}
    if (path.path in ("/api/incidents/cases", "/api/incidents/targets", "/api/incidents/manual-investigation")
            and options.get("role", "operator") not in ("operator", "admin")):
        return 403, {"error": "access_denied"}
    path, view, scope = bind_scope(path, view, options.get("rf_context"))
    if scope is not None:
        if scope.problem:
            if path.path == "/api/incidents/manual-investigation":
                return 409, {"error": "investigation_snapshot_changed"}
            return 200, {"available": False, "reason": scope.problem, "observation_scope": scope.public(),
                         "rows": [], "total": 0, "page": 1, "size": 50, "registered_controllers": []}
        cache = options.get("desktop_cache")
        if cache is not None:
            options["desktop_cache"] = scoped_cache(cache() if callable(cache) else cache, scope.slots)
        options["ap_loss_service_slots"] = tuple(s for s in options.get("ap_loss_service_slots", ()) if s in scope.slots)
        ctx = options.get("rf_context")
        options["rf_context"] = {**(ctx() if callable(ctx) else ctx or {}),
                                 "registered_controllers": view.registered_controllers}
    status, data = _read_query(path, view, record, **options)
    if scope is not None and status == 200:
        data = {**data, "observation_scope": scope.public()}
        if hasattr(view, "history_basis"):
            data["observation_scope"]["history_basis"] = data.get("history_basis", view.history_basis)
        if path.path == "/api/operations/overview":
            data["service_ap_monitoring"].update(cluster_groups=list(scope.groups), selected_group=scope.configured or None)
            if scope.observed:
                from .operations_overview import cluster_resource_summary
                data["cluster_resource_summary"] = cluster_resource_summary(
                    data.get("controllers", ()), scope.slots, scope.at)
                from .rf_store import RFStore
                try:
                    data["cluster_client_peak"] = RFStore(view.store).cluster_client_peak(
                        scope.observed, scope.slots, now=scope.at)
                except (OSError, sqlite3.Error, ValueError):
                    data["cluster_client_peak"] = None
        if "rf_groups" in data:
            data["rf_groups"] = [g for g in data["rf_groups"] if set(g["slots"]) <= set(scope.primary)]
    return status, data


def _read_query(path, view, record, *, interests=None, evidence=None, overview=None, preflight=None, incident_context=None,
               investigation_owner=None,
               source="service", role="operator", desktop_cache=None, manual_available=None, rf_context=None, command_periods=None, radio_location=None, ap_client_surge=None, ap_loss=None, ap_group_loss=None, ap_loss_events=None, ap_loss_service_slots=(), ap_intermittent=None, ap_intermittent_events=None, ap_locations=None, ap_location_search=None, service_ap_alias_search=None, wlc_note_ids=None, ap_note_ref=None, ap_rf_list_reference=None):
    """The caller authenticates the session and supplies its fail-closed audit callback."""
    route = path.path
    if route == "/api/publication":
        query_fields(path, ())
        return 200, view.notification()
    if route == "/api/operations/command-periods":
        query_fields(path, ())
        if command_periods is None:
            return 404, {"error": "periods_unavailable"}
        return 200, command_periods()
    if route == "/api/operations/overview":
        query = query_fields(path, (), ("q", "controller", "band", "freshness", "risk_status", "cluster_group", "rf_band", "candidate_page", "candidate_mode", "maintenance", "operator_notify", "rf_summary", "noc_current"))
        if query.get("operator_notify", "1") != "1":
            raise ValueError("invalid operator notification setting")
        if query.get("noc_current", "1") != "1":
            raise ValueError("invalid NOC current mode")
        if query.get("rf_summary", "omit") != "omit":
            raise ValueError("invalid RF summary mode")
        return 200, overview(view, query)
    if route == "/api/operations/preflight":
        query_fields(path, ())
        if preflight is not None:
            return 200, preflight()
        store = getattr(view, "store", None)
        if store is not None and getattr(store, "root", None) is not None:
            from .preflight import evaluate_preflight
            return 200, evaluate_preflight(store.root.parent)
        return 404, {"error": "preflight_unavailable"}
    if route == "/api/observations/wlcs":
        q = query_fields(path, (), ("q", "controller", "page", "size", "exceptions", "pins"))
        if q.get("exceptions", "1") != "1":
            raise ValueError("invalid WLC exception filter")
        pins = tuple(q["pins"].split(",")) if "pins" in q else ()
        cache = desktop_cache() if callable(desktop_cache) else desktop_cache
        data = summarize_wlcs(
            view, overview, source=source, role=role,
            query=q.get("q", ""), controller=q.get("controller", ""),
            page=int(q.get("page", 1)), size=int(q.get("size", 50)),
            desktop_cache=cache, exceptions="exceptions" in q, pins=pins,
        )
        if callable(wlc_note_ids) and data["rows"]:
            identities = wlc_note_ids(tuple((row["id"], row.get("management_ip")) for row in data["rows"]))
            for row in data["rows"]:
                token = identities.get(row["id"])
                if isinstance(token, str) and re.fullmatch(r"[a-f0-9]{32}", token):
                    row["operator_note_id"] = token
        return 200, data
    if route == "/api/observations/aps":
        q = query_fields(path, (), ("q", "controller", "band", "freshness", "risk_status", "page", "size", "quick", "down", "sort", "maintenance",
                                 "areas", "area", "channel", "channel_at", "recent", "pins", "pins_only", "area_chips", "chip", "model_chips", "model", "observed_order", "rf_basis", "review", "clusters"))
        if "clusters" in q:
            scope = getattr(view, "observation_scope", None)
            if role not in ("admin", "operator"):
                return 403, {"error": "access_denied"}
            if (q["clusters"] != "1" or "review" not in q or scope is None
                    or scope.configured or scope.observed or scope.management_area or scope.mode != "all"
                    or set(q) - {"clusters","review","page","size","sort","maintenance"}):
                raise ValueError("cluster summary requires full authorized AP scope")
        if "down" in q:
            if set(q) - {"q", "controller", "page", "size", "down"}:
                raise ValueError("invalid Down inventory filter")
            cache = desktop_cache() if callable(desktop_cache) else desktop_cache
            return 200, down_inventory(
                cache, source=source, controller=q.get("controller", ""), query=q.get("q", ""),
                page=int(q.get("page", 1)), size=int(q.get("size", 50)), mode=q["down"])
        if "recent" in q:
            tokens = q["recent"].split(",") if len(q["recent"]) <= 164 else []
            if set(q)-{"recent", "controller"} or not 1 <= len(tokens) <= 5 or len(set(tokens)) != len(tokens):
                raise ValueError("invalid recent AP selection")
            tokens = tuple(target_id(t) for t in tokens)
            cache = desktop_cache() if callable(desktop_cache) else desktop_cache
            return 200, {"rows": recent_ap_labels(
                view, tokens, source=source, controller=q.get("controller", ""), desktop_cache=cache)}
        if q.get("pins_only", "1") != "1" or ("pins_only" in q and q.get("quick") == "long_down"):
            raise ValueError("invalid AP interest filter")
        if q.get("areas", "1") != "1" or q.get("area_chips", "1") != "1":
            raise ValueError("invalid area grouping mode")
        if q.get("model_chips", "1") != "1":
            raise ValueError("invalid AP model mode")
        if "model" in q:
            target_id(q["model"])
        if "chip" in q:
            target_id(q["chip"])
        cache = desktop_cache() if callable(desktop_cache) else desktop_cache
        rf_basis = q.get("rf_basis", "")
        if rf_basis and ("observed_order" not in q or not re.fullmatch(r"rfp-v1-[0-9a-f]{12}|unverified", rf_basis)):
            raise ValueError("invalid AP RF basis")
        evidence = {"rf_list_reference": ap_rf_list_reference()} if callable(ap_rf_list_reference) else {}
        if "review" in q:
            from .ap_incident_review import REVIEW_MODES, load_review_context
            if role not in ("admin","operator"):
                return 403, {"error":"access_denied"}
            if q["review"] not in REVIEW_MODES:
                raise ValueError("invalid AP review mode")
            if q.get("quick")=="long_down":
                raise ValueError("review cannot modify explicit inventory scope")
            evidence.update(review_mode=q["review"],review_context=load_review_context(
                view,incident_context,controller=q.get("controller",""),
                narrow=any(q.get(k) for k in ("q","band","freshness","risk_status","area","chip",
                                              "model","channel","pins_only","quick"))))

        return 200, summarize_aps(
            view, source=source,
            query=q.get("q", ""), controller=q.get("controller", ""),
            band=q.get("band", ""), freshness=q.get("freshness", ""),
            risk_status=q.get("risk_status", ""),
            page=int(q.get("page", 1)), size=int(q.get("size", 50)),
            desktop_cache=cache, interests=interests, quick=q.get("quick",""), sort=q.get("sort",""),
            maintenance=q.get("maintenance",""),
            pins=tuple(q["pins"].split(",")) if "pins" in q else (),
            pins_only="pins_only" in q, operator_summary="sort" in q, areas="areas" in q, area=q.get("area",""),
            area_chips="area_chips" in q, chip=q.get("chip", ""),
            model_chips="model_chips" in q, model=q.get("model", ""),
            channel=int(q["channel"]) if "channel" in q else None,
            channel_at=int(q["channel_at"]) if "channel_at" in q else None, observed_order=q.get("observed_order",""),
            ap_client_surge=ap_client_surge, ap_loss=ap_loss, ap_group_loss=ap_group_loss,
            ap_loss_events=ap_loss_events, ap_loss_service_slots=ap_loss_service_slots,
            ap_intermittent=ap_intermittent, ap_intermittent_events=ap_intermittent_events,
            ap_locations=ap_locations if source=="desktop" else None,
            ap_location_search=ap_location_search if source=="desktop" else None,
            service_ap_alias_search=service_ap_alias_search if source=="service" else None,
            ap_note_ref=ap_note_ref, observed_rf_basis=rf_basis, clusters="clusters" in q, **evidence,
        )
    if route == "/api/observations/ap":
        q = query_fields(path, {"id"}, ("controller", "area_reference", "maintenance", "summary"))
        if "summary" in q and q["summary"] != "1":
            raise ValueError("invalid AP summary")
        if "area_reference" in q and q["area_reference"]!="1":
            raise ValueError("invalid area reference")
        ident = target_id(q["id"])
        record("ap_radio_view", ident)
        cache = desktop_cache() if callable(desktop_cache) else desktop_cache
        evidence = {"review_rf_reference": ap_rf_list_reference()[0]} if callable(ap_rf_list_reference) else {}
        detail = ap_detail(view, ident, source=source, role=role, desktop_cache=cache, interests=interests,
                           controller=q.get("controller", ""), area_reference="area_reference" in q,
                           maintenance=q.get("maintenance",""), ap_client_surge=ap_client_surge, ap_loss=ap_loss,
                           ap_intermittent=ap_intermittent, ap_note_ref=ap_note_ref, summary_only="summary" in q,
                           collection=incident_context, **evidence)
        if detail is not None and role in ("admin","operator") and incident_context is not None:
            from .ap_incident_review import load_review_context, project_ap_detail
            ctx = load_review_context(view, incident_context, controller=q.get("controller", ""))
            detail = project_ap_detail(detail, ctx)
        return (200, detail) if detail is not None else (404, {"error": "unknown_ap"})
    if route == "/api/observations/ssids":
        q = query_fields(path, (), ("q", "controller", "band", "ssid", "ssid_kind", "page", "size"))
        cache = desktop_cache() if callable(desktop_cache) else desktop_cache
        return 200, summarize_ssids(
            source=source,
            query=q.get("q", ""), controller=q.get("controller", ""),
            band=q.get("band", ""), ssid=q.get("ssid", ""),
            ssid_kind=q.get("ssid_kind", ""),
            page=int(q.get("page", 1)), size=int(q.get("size", 50)),
            desktop_cache=cache,
        )
    if route == "/api/observations/clients":
        q = query_fields(path, (), ("q", "controller", "band", "page", "size"))
        record("client_view")
        cache = desktop_cache() if callable(desktop_cache) else desktop_cache
        return 200, summarize_clients(
            view, overview, source=source, role=role,
            query=q.get("q", ""), controller=q.get("controller", ""),
            band=q.get("band", ""),
            page=int(q.get("page", 1)), size=int(q.get("size", 50)),
            desktop_cache=cache,
        )
    if route == "/api/observations/diagnostics":
        q = query_fields(path, (), ("controller",))
        cache = desktop_cache() if callable(desktop_cache) else desktop_cache
        return 200, summarize_diagnostics(
            view, overview,
            controller=q.get("controller", ""),
            desktop_cache=cache,
        )
    if route == "/api/radios":
        q = query_fields(path, {"q", "page"}, ("size", "controller", "band", "freshness", "risk_status", "sort", "rf_group", "quick", "maintenance", "observed_order"))
        slots = None
        groups = None
        if "sort" in q or q.get("rf_group"):
            from .cluster import MEMBERSHIP_MAX_AGE
            from .rf_store import RFStore
            now=int(view.clock())
            ctx=rf_context() if callable(rf_context) else (rf_context or {})
            from .rf_service import _match_display_group
            groups=[{"id":r["group"],"label":_match_display_group(
                       r["member_slots"],ctx.get("display_groups"),bool(ctx.get("display_group_error")),
                       ctx.get("registered_controllers") or ()) or r["label"],"slots":r["member_slots"]}
                    for r in RFStore(view.store).group_details() if 0<=now-r["last_at"]<=MEMBERSHIP_MAX_AGE and r["members"]>=2]
            if q.get("rf_group"):
                # A stale group selection returns no data rather than silently widening scope.
                slots=frozenset(next((r["slots"] for r in groups if r["id"]==q["rf_group"]),()))
        data=view.page(q["q"], int(q["page"]), int(q.get("size", 100)),
                       controller=q.get("controller", ""), band=q.get("band", ""),
                       freshness=q.get("freshness", ""), risk_status=q.get("risk_status", ""),
                       sort=q.get("sort",""), controller_scope=slots, location_lookup=radio_location,
                       quick=q.get("quick",""), operator_summary="sort" in q, maintenance=q.get("maintenance",""),
                       **({"observed_order": q["observed_order"]} if "observed_order" in q else {}))
        if groups is not None:
            data.update(rf_groups=groups,location_filter_available=radio_location is not None)
        return 200,data
    if route == "/api/clients":
        q = query_fields(path, {"q", "page"}, ("size", "controller", "band"))
        record("client_view")
        return 200, view.clients_page(q["q"], int(q["page"]), int(q.get("size", 100)),
                                      controller=q.get("controller", ""), band=q.get("band", ""))
    if route in {"/api/radio", "/api/client", "/api/neighbors", "/api/incident",
                 "/api/incident/summary", "/api/incident/evidence"}:
        query = query_fields(path, {"id"}, ("revision",) if route.endswith("/evidence") else ())
        ident = target_id(query["id"])
        revision = None
        if "revision" in query:
            if not re.fullmatch(r"[1-9][0-9]{0,8}", query["revision"]):
                raise ValueError("Invalid evidence revision")
            revision = int(query["revision"])
        if route == "/api/radio":
            rows = view.page(size=1, token=ident)["rows"]
            return (200, rows[0]) if rows else (404, {"error": "unknown_radio"})
        if route == "/api/client":
            record("client_view")
            result = view.clients_page(size=1, token=ident)
            if result["rows"]:
                return 200, {**result["rows"][0], "refresh_after": result["refresh_after"]}
            return 404, {"error": "client_unavailable"}
        if route == "/api/neighbors":
            record("neighbor_view", ident)
            return 200, view.neighbors(ident)
        record("incident_summary" if route.endswith("/summary") else "incident_detail", ident)
        detail = view.incident_detail(ident)
        if route.endswith("/evidence"):
            if revision is not None and revision != detail["revision"]:
                event = next((x for x in detail["timeline"] if x["revision"] == revision), None)
                if event is None:
                    return 200, {"available": False, "reason": "revision_unavailable"}
                detail = {**detail, "revision": revision, "evidence": event["evidence"]}
            return 200, (evidence(view, detail) if evidence else
                         {"available": False, "reason": "service_capture_not_available"})
        if route.endswith("/summary"):
            return 200, {"text": summary(detail), "service_impact": "unverified"}
        return 200, detail
    if route == "/api/ap-radios":
        q = query_fields(path, {"id", "page"}, ("controller",))
        ident = target_id(q["id"])
        record("ap_radio_view", ident)
        return 200, view.ap_radios(ident, int(q["page"]), ap_fingerprint=interests.ap_fingerprint if interests else None,
                                   controller=q.get("controller", ""))
    if route == "/api/history":
        q = query_fields(path, {"id", "start", "end"}, ("resolution", "controller"))
        ident = target_id(q["id"])
        record("history", ident)
        return 200, view.history(ident, int(q["start"]), int(q["end"]), q.get("resolution", "raw"),
                                 controller=q.get("controller", ""))
    if route in ("/api/incidents/targets", "/api/incidents/cases"):
        from .incident_workspace import target_page, cases
        if role not in ("operator", "admin"):
            return 403, {"error":"access_denied"}
        context = incident_context or {}
        if route == "/api/incidents/targets":
            q = query_fields(path, {"kind", "page"}, ("size", "q", "wanted", "controller"))
            return 200, target_page(view, kind=q["kind"], query=q.get("q",""), page=int(q["page"]),
                                    size=int(q.get("size", 50)), wanted=q.get("wanted",""),
                                    controller=q.get("controller",""), aliases=context.get("aliases"),
                                    registered=context.get("registered", ()))
        q = query_fields(path, {"section", "start", "end", "page"},
                         ("size", "kind", "q", "controller", "notes", "focus", "impact", "workflow",
                          "noc_cohort", "noc_q", "noc_band", "noc_freshness", "noc_risk_status", "noc_maintenance"))
        if any(q.get(key, "1") != "1" for key in ("notes", "focus")):
            raise ValueError("invalid incident filters")
        if "impact" in q and (q["impact"] != "confirmed" or q["section"] != "current"):
            raise ValueError("invalid incident impact scope")
        cohort={}
        noc_keys=("q","band","freshness","risk_status","maintenance")
        if "noc_cohort" in q or any("noc_"+key in q for key in noc_keys):
            if q.get("noc_cohort")!="1" or q["section"]!="current":
                raise ValueError("invalid NOC case cohort")
            from .ap_incident_review import noc_review_frame
            from .observations_view import DEFAULT_RF_POLICY
            filters={key:q["noc_"+key] for key in noc_keys if q.get("noc_"+key)}
            filters["controller"]=q.get("controller","")
            # Recompute against the same authenticated scoped view and
            # cached Desktop metadata as the counted NOC frame; never
            # trust a client-provided list of AP/incident identities.
            ref=ap_rf_list_reference() if callable(ap_rf_list_reference) else (DEFAULT_RF_POLICY,"standard")
            frame=noc_review_frame(view,context,filters,source=source,rf_list_reference=ref,
                desktop_cache=desktop_cache() if callable(desktop_cache) else desktop_cache,_include_case_keys=True)
            cohort={"_cohort_keys":frame["_case_keys"],"_cohort_complete":frame["cases"]["complete"]}
        return 200, cases(view, context, section=q["section"], start=int(q["start"]), end=int(q["end"]),
                          kind=q.get("kind", "all"), query=q.get("q",""), controller=q.get("controller",""),
                          page=int(q["page"]), size=int(q.get("size", 25)),
                          notes="notes" in q, focus="focus" in q, confirmed_only="impact" in q, workflow=q.get("workflow",""), **cohort)
    if route == "/api/incidents":
        q = query_fields(path, {"page", "status", "start", "end"}, ("q", "size", "controller", "band", "new_only"))
        if "new_only" in q and q["new_only"] != "1":
            raise ValueError("invalid new incident window")
        return 200, view.incident_list(int(q["page"]), q["status"], int(q["start"]), int(q["end"]),
                                       query=q.get("q", ""), size=int(q.get("size", 50)),
                                       controller=q.get("controller", ""), band=q.get("band", ""),
                                       **({"new_only": True} if "new_only" in q else {}))
    if route == "/api/incidents/as-of":
        q = query_fields(path, {"at", "page", "status"}, ("size", "controller"))
        record("incident_as_of")
        return 200, view.incidents_as_of(int(q["at"]), int(q["page"]), q["status"], int(q.get("size", 50)),
                                         controller=q.get("controller", ""))
    if route == "/api/incidents/manual-investigation":
        q = query_fields(path, {"target_kind", "target_id", "start", "end"},
                         ("resolution", "controller", "report_at", "batch", "snapshot", "all_wlcs"))
        target_kind = q["target_kind"]
        tid = q["target_id"]
        try:
            result = investigation_query(view, q, source=source, role=role,
                                         policy_reference=ap_rf_list_reference,
                                         manual_available=manual_available, owner=investigation_owner)
        except InvestigationChanged:
            return 409, {"error": "investigation_snapshot_changed"}
        record("manual_investigation", f"{target_kind}:{tid[:32]}")
        return 200, result
    if route == "/api/rf/hourly":
        q = query_fields(path, (), ("cluster_group", "controller", "band", "maintenance", "start", "page", "size", "biz_hours", "client_focus_at", "client_peak_days"))
        if q.get("biz_hours", "1") != "1":
            raise ValueError("invalid business hours filter")
        controller, band = q.get("controller", ""), q.get("band", "")
        validate_filters(controller, band)
        if band and band not in ("2.4GHz", "5GHz", "6GHz"):
            raise ValueError("invalid hourly RF band")
        if "start" not in q and ("page" in q or "size" in q):
            raise ValueError("hour required for history paging")
        group = q.get("cluster_group", "")
        ctx = rf_context() if callable(rf_context) else (rf_context or {})
        registered = ctx.get("registered_controllers")
        if registered is None:
            with view.lock:
                registered = view.registered_controllers or tuple(r["controller"] for r in view.rows)
        slots = set(registered)
        if group:
            labels = ctx.get("display_groups") or {}
            slots = {slot for slot in slots if isinstance(labels.get(slot), dict)
                     and labels[slot].get("type") == "cluster" and labels[slot].get("id") == group}
            if ctx.get("display_group_error") or len(slots) < 2 or controller and controller not in slots:
                raise ValueError("unknown configured hourly RF cluster scope")
        if controller:
            slots &= {controller}
        excluded = maintenance_ids(q.get("maintenance", "")) | view.hourly_rf_service_exclusions
        epoch = getattr(view, "operator_daily_peak_epoch", None)
        now = int(view.clock())
        business = "biz_hours" in q
        windows = getattr(view, "history_windows", None)
        historical_subset = windows is not None and view.history_basis != "recorded_controller"
        if "client_peak_days" in q:
            if q["client_peak_days"]!="30" or "start" in q or "client_focus_at" in q:
                raise ValueError("invalid client peak comparison")
            clients=getattr(view,"operator_daily_clients",None)
            comparison=(clients.compare_window(now,slots,business_hours=business)
                        if clients is not None and not (band or excluded or historical_subset) else None)
            if epoch!=getattr(view,"operator_daily_peak_epoch",None):
                comparison=None
            return 200,{"client_peak_comparison":comparison}
        if "client_focus_at" in q:
            raw = q["client_focus_at"]
            if "start" in q or not re.fullmatch(r"[0-9]{1,12}", raw):
                raise ValueError("invalid client peak focus")
            clients = getattr(view, "operator_daily_clients", None)
            focus = (clients.focus(now, slots, int(raw), business_hours=business)
                     if clients is not None and not (band or excluded or historical_subset) else None)
            if epoch != getattr(view, "operator_daily_peak_epoch", None):
                focus = None
            return 200, {"client_focus":focus}
        result = view.operator_hourly_rf.read(
            now, controllers=slots, band=band, excluded=excluded, business_hours=business,
            start=int(q["start"]) if "start" in q else None,
            page=int(q.get("page", "1")), size=int(q.get("size", "50")), include_anchor="start" not in q, windows=windows)
        if "start" not in q:
            peak = result.get("peak_utilization")
            candidate = peak.pop("_focus_candidate", None) if isinstance(peak, dict) else None
            if candidate:
                anchor, slot, physical_token = candidate
                with view.lock:
                    published = view.meta.get("published_at")
                    physical = view.ap_index.get(anchor)
                    if (slot in slots and physical and physical_token not in excluded
                            and maintenance_id(view, physical) == physical_token
                            and view.meta.get("available") is True and not view.meta.get("paused")
                            and not view.meta.get("storage_error") and type(published) is int
                            and 0 <= int(view.clock()) - published <= 20
                            and any(row.get("id")==anchor and row.get("controller")==slot
                                    and row.get("band")==peak["band"] and row.get("freshness")=="observed"
                                    and row.get("observed_at", -1)>=peak["at"] for row in view.rows)):
                        peak["focus"] = {"radio":anchor,"controller":slot,"at":peak["at"]}
            clients = getattr(view, "operator_daily_clients", None)
            unsupported = bool(band or excluded or historical_subset)
            result["peak_clients"] = (
                clients.read(now, slots, business_hours=business) if clients is not None and not unsupported else None
            )
            result["peak_clients_scope_unsupported"] = unsupported
            if epoch != getattr(view, "operator_daily_peak_epoch", None):
                result["peak_clients"] = result["peak_utilization"] = None
        return 200, result
    if route == "/api/rf/groups":
        q = query_fields(path, (), ("band", "window"))
        ctx = rf_context() if callable(rf_context) else (rf_context or {})
        band = q.get("band", "5GHz") or "5GHz"
        win_raw = q.get("window", "86400") or "86400"
        win_val = int(win_raw)
        if not 300 <= win_val <= 30 * 86400:
            raise ValueError("Invalid RF window")
        return 200, list_rf_groups(
            view,
            display_groups=ctx.get("display_groups"),
            display_group_error=bool(ctx.get("display_group_error")),
            controller_status=ctx.get("controller_status", ()),
            registered_controllers=ctx.get("registered_controllers"),
            band=band,
            window=win_val,
        )
    if route == "/api/rf/rankings":
        q = query_fields(
            path, {"group"},
            ("band", "preset", "start", "end", "top", "order", "controller", "channel", "location", "threshold", "biz_hours"),
        )
        if q.get("biz_hours","1") != "1":
            raise ValueError("invalid business hours filter")
        ctx = rf_context() if callable(rf_context) else (rf_context or {})
        return 200, query_rf_rankings(
            view,
            group=q["group"],
            band=q.get("band") or "5GHz",
            preset=q.get("preset") or "24h",
            start=q.get("start") if q.get("start") not in ("", None) else None,
            end=q.get("end") if q.get("end") not in ("", None) else None,
            top=q.get("top") or 10,
            order=q.get("order") or "max",
            controller=q.get("controller", ""),
            channel=q.get("channel", ""),
            location=q.get("location", ""),
            threshold=q.get("threshold") or 75,
            business_hours="biz_hours" in q,
            display_groups=ctx.get("display_groups"),
            display_group_error=bool(ctx.get("display_group_error")),
            controller_status=ctx.get("controller_status", ()),
            registered_controllers=ctx.get("registered_controllers"),
            role=role,
            source=source,
        )
    if route == "/api/rf/radio":
        q = query_fields(path, {"group", "id"}, ("band", "preset", "start", "end", "threshold"))
        ident = target_id(q["id"])
        ctx = rf_context() if callable(rf_context) else (rf_context or {})
        try:
            detail = query_rf_radio_detail(
                view,
                group=q["group"],
                radio_token=ident,
                band=q.get("band") or "5GHz",
                preset=q.get("preset") or "24h",
                start=q.get("start") if q.get("start") not in ("", None) else None,
                end=q.get("end") if q.get("end") not in ("", None) else None,
                threshold=q.get("threshold") or 75,
                display_groups=ctx.get("display_groups"),
                display_group_error=bool(ctx.get("display_group_error")),
                registered_controllers=ctx.get("registered_controllers"),
                role=role,
                source=source,
            )
        except LookupError:
            return 404, {"error": "unknown_rf_radio"}
        record("rf_radio_detail", ident)
        return 200, detail
    return 404, {"error": "unknown_query"}
