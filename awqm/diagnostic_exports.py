"""Resolve a bounded diagnostic export using the same renderer for both HTTP paths."""
from urllib.parse import urlsplit

from .incident_reports import incident_csv, incident_html
from .observation_scope import bind_scope
from .manual_investigation import (InvestigationChanged, investigation_query, manual_investigation_csv,
                                   manual_investigation_html)
from .reporting import cl02_page_report, csv_report, html_report
from .rf_service import query_rf_rankings, render_rf_report


class ExportDenied(Exception):
    pass


def prepare_export(source, role, view, parse_query, *, host_source="service", manual_available=None, rf_context=None,
                   investigation_owner=None, ap_rf_list_reference=None):
    path = urlsplit(source)
    if path.scheme or path.netloc or path.fragment or not source.startswith("/api/"):
        raise ValueError("Local export required")
    route, separator, fmt = path.path.rpartition(".")
    if not separator or fmt not in ("csv", "html", "xlsx"):
        raise ValueError("Unknown export format")
    if route != "/api/rf/export" and fmt == "xlsx":
        raise ValueError("Unknown export format")
    if route == "/api/incidents/manual-investigation" and role not in ("operator", "admin"):
        raise ExportDenied("Operator required")
    path, view, selection = bind_scope(path, view, rf_context)
    if selection is not None and selection.problem:
        if route == "/api/incidents/manual-investigation":
            raise InvestigationChanged
        raise ExportDenied("Observation scope unavailable")
    target = None
    if route == "/api/rf/export":
        q = parse_query(
            path, {"group"},
            ("band", "preset", "start", "end", "top", "order", "controller", "channel", "location", "threshold", "scope", "biz_hours"),
        )
        if q.get("biz_hours","1") != "1":
            raise ValueError("invalid business hours filter")
        scope = q.get("scope")
        if "scope" in q and scope not in ("filtered", "all"):
            raise ValueError("invalid RF export scope")
        ctx = rf_context() if callable(rf_context) else (rf_context or {})
        if selection is not None:
            ctx = {**ctx, "registered_controllers": view.registered_controllers}
        ranked = query_rf_rankings(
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
            source=host_source,
            export_scope=scope,
            business_hours="biz_hours" in q,
        )
        event, filename = "rf_export_" + fmt, "awqm-cluster-rf-report." + fmt
        mime = ("application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
                if fmt == "xlsx" else f"text/{fmt}; charset=utf-8")
        return event, None, lambda: (mime, filename, render_rf_report(ranked, fmt))
    if route == "/api/history":
        query = parse_query(path, {"id", "start", "end"}, ("resolution", "controller"))
        target = query["id"]
        start, end = int(query["start"]), int(query["end"])
        resolution = query.get("resolution", "raw")
        event, filename = "export_" + fmt, "awqm-diagnostic-history." + fmt

        def render():
            report = view.history(target, start, end, resolution,
                                  **({"controller": query["controller"]} if "controller" in query else {}))
            return csv_report(report) if fmt == "csv" else html_report(report)
    elif route == "/api/incident/report":
        target = parse_query(path, {"id"})["id"]
        event, filename = "incident_" + fmt, "awqm-incident-report." + fmt

        def render():
            report = view.incident_detail(target)
            return incident_csv(report) if fmt == "csv" else incident_html(report)
    elif route == "/api/incidents/manual-investigation":
        query = parse_query(path, {"target_kind", "target_id", "start", "end"},
                            ("resolution", "controller", "report_at", "snapshot", "all_wlcs"))
        # Validate eagerly so malformed requests return 400 before queueing a report job.
        preview = investigation_query(view, query, source=host_source, role=role, exporting=True,
                                      policy_reference=ap_rf_list_reference,
                                      manual_available=manual_available, owner=investigation_owner)
        event, filename = "manual_investigation_" + fmt, "awqm-manual-investigation." + fmt

        def render():
            return manual_investigation_csv(preview) if fmt == "csv" else manual_investigation_html(preview)
    elif route == "/api/admin/cl02-history":
        if role != "admin":
            raise ExportDenied("Administrator required")
        query = parse_query(path, {"start", "end"}, ("page", "size"))
        start, end = int(query["start"]), int(query["end"])
        page, size = int(query.get("page", 1)), int(query.get("size", 20))
        event, filename = "cl02_" + fmt, "awqm-cl02-history-page." + fmt

        def render():
            report = view.cluster_transition_history(start, end, page, size)
            return cl02_page_report(report, start, end, fmt)
    else:
        raise ValueError("Unknown export")

    if target is not None and (len(target) != 32 or any(c not in "0123456789abcdef" for c in target)):
        raise ValueError("Invalid report identifier")
    mime = "text/" + fmt + "; charset=utf-8"
    return event, target, lambda: (mime, filename, render())
