"""Resolve a bounded diagnostic export using the same renderer for both HTTP paths."""
from urllib.parse import urlsplit

from .incident_reports import incident_csv, incident_html
from .manual_investigation import manual_investigation_csv, manual_investigation_html, run_manual_investigation
from .reporting import cl02_page_report, csv_report, html_report


class ExportDenied(Exception):
    pass


def prepare_export(source, role, view, parse_query, *, host_source="service", manual_available=None):
    path = urlsplit(source)
    if path.scheme or path.netloc or path.fragment or not source.startswith("/api/"):
        raise ValueError("Local export required")
    route, separator, fmt = path.path.rpartition(".")
    if not separator or fmt not in ("csv", "html"):
        raise ValueError("Unknown export format")
    target = None
    if route == "/api/history":
        query = parse_query(path, {"id", "start", "end"}, ("resolution",))
        target = query["id"]
        start, end = int(query["start"]), int(query["end"])
        resolution = query.get("resolution", "raw")
        event, filename = "export_" + fmt, "awqm-diagnostic-history." + fmt

        def render():
            report = view.history(target, start, end, resolution)
            return csv_report(report) if fmt == "csv" else html_report(report)
    elif route == "/api/incident/report":
        target = parse_query(path, {"id"})["id"]
        event, filename = "incident_" + fmt, "awqm-incident-report." + fmt

        def render():
            report = view.incident_detail(target)
            return incident_csv(report) if fmt == "csv" else incident_html(report)
    elif route == "/api/incidents/manual-investigation":
        query = parse_query(path, {"target_kind", "target_id", "start", "end"}, ("resolution", "controller"))
        target_kind = query["target_kind"]
        target_id = query["target_id"]
        start, end = int(query["start"]), int(query["end"])
        resolution = query.get("resolution", "raw")
        # Validate eagerly so malformed requests return 400 before queueing a report job.
        preview = run_manual_investigation(
            view,
            target_kind=target_kind,
            target_id=target_id,
            controller=query.get("controller", ""),
            start=start,
            end=end,
            resolution=resolution,
            source=host_source,
            role=role,
            manual_available=manual_available,
        )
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
