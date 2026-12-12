"""Shared bounded, read-only queries for the desktop and authenticated service."""
import re
from urllib.parse import parse_qs, urlsplit

from .incident_reports import summary
from .manual_investigation import run_manual_investigation
from .observations_view import (
    ap_detail,
    recent_ap_labels,
    summarize_aps,
    summarize_clients,
    summarize_diagnostics,
    summarize_ssids,
    summarize_wlcs,
)
from .rf_service import list_rf_groups, query_rf_radio_detail, query_rf_rankings
from .search_filters import maintenance_ids, validate_filters


READ_PATHS = frozenset({
    "/api/publication", "/api/operations/command-periods", "/api/operations/overview", "/api/operations/preflight", "/api/radios", "/api/radio", "/api/ap-radios",
    "/api/neighbors", "/api/history", "/api/clients", "/api/client", "/api/incidents",
    "/api/incidents/as-of", "/api/incident", "/api/incident/summary", "/api/incident/evidence",
    "/api/incidents/manual-investigation",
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


def read_query(path, view, record, *, interests=None, evidence=None, overview=None, preflight=None,
               source="service", role="operator", desktop_cache=None, manual_available=None, rf_context=None, command_periods=None, radio_location=None):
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
        query = query_fields(path, (), ("q", "controller", "band", "freshness", "risk_status", "cluster_group", "rf_band", "candidate_page", "candidate_mode", "maintenance", "operator_notify"))
        if query.get("operator_notify", "1") != "1":
            raise ValueError("invalid operator notification setting")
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
        q = query_fields(path, (), ("q", "controller", "page", "size"))
        cache = desktop_cache() if callable(desktop_cache) else desktop_cache
        return 200, summarize_wlcs(
            view, overview, source=source, role=role,
            query=q.get("q", ""), controller=q.get("controller", ""),
            page=int(q.get("page", 1)), size=int(q.get("size", 50)),
            desktop_cache=cache,
        )
    if route == "/api/observations/aps":
        q = query_fields(path, (), ("q", "controller", "band", "freshness", "risk_status", "page", "size", "quick", "sort", "maintenance",
                                 "areas", "area", "channel", "channel_at", "recent", "observed_order"))
        if "recent" in q:
            tokens = q["recent"].split(",") if len(q["recent"]) <= 164 else []
            if set(q)-{"recent", "controller"} or not 1 <= len(tokens) <= 5 or len(set(tokens)) != len(tokens):
                raise ValueError("invalid recent AP selection")
            tokens = tuple(target_id(t) for t in tokens)
            cache = desktop_cache() if callable(desktop_cache) else desktop_cache
            return 200, {"rows": recent_ap_labels(
                view, tokens, source=source, controller=q.get("controller", ""), desktop_cache=cache)}
        if "areas" in q and q["areas"]!="1":
            raise ValueError("invalid area grouping mode")
        cache = desktop_cache() if callable(desktop_cache) else desktop_cache
        return 200, summarize_aps(
            view, source=source,
            query=q.get("q", ""), controller=q.get("controller", ""),
            band=q.get("band", ""), freshness=q.get("freshness", ""),
            risk_status=q.get("risk_status", ""),
            page=int(q.get("page", 1)), size=int(q.get("size", 50)),
            desktop_cache=cache, interests=interests, quick=q.get("quick",""), sort=q.get("sort",""),
            maintenance=q.get("maintenance",""),
            operator_summary="sort" in q, areas="areas" in q, area=q.get("area",""),
            channel=int(q["channel"]) if "channel" in q else None,
            channel_at=int(q["channel_at"]) if "channel_at" in q else None, observed_order=q.get("observed_order",""),
        )
    if route == "/api/observations/ap":
        q = query_fields(path, {"id"}, ("controller", "area_reference", "maintenance"))
        if "area_reference" in q and q["area_reference"]!="1":
            raise ValueError("invalid area reference")
        ident = target_id(q["id"])
        record("ap_radio_view", ident)
        cache = desktop_cache() if callable(desktop_cache) else desktop_cache
        detail = ap_detail(view, ident, source=source, role=role, desktop_cache=cache, interests=interests,
                           controller=q.get("controller", ""), area_reference="area_reference" in q,
                           maintenance=q.get("maintenance",""))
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
    if route == "/api/incidents":
        q = query_fields(path, {"page", "status", "start", "end"}, ("q", "size", "controller", "band"))
        return 200, view.incident_list(int(q["page"]), q["status"], int(q["start"]), int(q["end"]),
                                       query=q.get("q", ""), size=int(q.get("size", 50)),
                                       controller=q.get("controller", ""), band=q.get("band", ""))
    if route == "/api/incidents/as-of":
        q = query_fields(path, {"at", "page", "status"}, ("size", "controller"))
        record("incident_as_of")
        return 200, view.incidents_as_of(int(q["at"]), int(q["page"]), q["status"], int(q.get("size", 50)),
                                         controller=q.get("controller", ""))
    if route == "/api/incidents/manual-investigation":
        q = query_fields(path, {"target_kind", "target_id", "start", "end"}, ("resolution", "controller"))
        target_kind = q["target_kind"]
        tid = q["target_id"]
        result = run_manual_investigation(
            view,
            target_kind=target_kind,
            target_id=tid,
            controller=q.get("controller", ""),
            start=int(q["start"]),
            end=int(q["end"]),
            resolution=q.get("resolution", "raw"),
            source=source,
            role=role,
            manual_available=manual_available,
        )
        record("manual_investigation", f"{target_kind}:{tid[:32]}")
        return 200, result
    if route == "/api/rf/hourly":
        q = query_fields(path, (), ("cluster_group", "controller", "band", "maintenance", "start", "page", "size"))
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
        return 200, view.operator_hourly_rf.read(
            int(view.clock()), controllers=slots, band=band, excluded=excluded,
            start=int(q["start"]) if "start" in q else None,
            page=int(q.get("page", "1")), size=int(q.get("size", "50")))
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
            ("band", "preset", "start", "end", "top", "order", "controller", "channel", "location", "threshold"),
        )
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
