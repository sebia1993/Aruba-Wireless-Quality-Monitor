"""Resolve a bounded diagnostic export using the same renderer for both HTTP paths."""
import csv
import io
from urllib.parse import urlsplit

from .incident_reports import incident_csv, incident_html
from .reporting import cell, cl02_page_report, csv_report, html_report, timestamp


class ExportDenied(Exception):
    pass


def prepare_export(source, role, view, parse_query):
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
    elif route == "/api/observed-radios" and fmt == "csv":
        query = parse_query(path, {"q"}, ("controller", "band", "freshness", "risk_status", "channel", "sort"))
        event, filename = "export_csv", "awqm-observed-radios.csv"

        def render():
            filters = {key: value for key, value in query.items() if key != "q"}
            result = view.page(query["q"], 1, 5000, export=True, **filters)
            out = io.StringIO(newline="")
            writer = csv.writer(out)
            writer.writerow(["AP", "WLC", "대역", "채널", "사용률(%)", "간섭률(%)", "Noise(dBm)",
                             "관측 상태", "정책 상태", "관측 시각(KST)", "전체 일치 행", "내보낸 행"])
            counts = [result["total"], len(result["rows"])]
            for row in result["rows"]:
                values = [row[key] for key in ("ap_name","controller","band","channel","utilization",
                                               "interference","noise","freshness","risk_status")]
                when = timestamp(row["observed_at"]) if row["observed_at"] is not None else ""
                writer.writerow([*(cell(value) for value in values), when, *counts])
            return ("\ufeff" + out.getvalue()).encode("utf-8")
    elif route == "/api/incident/report":
        target = parse_query(path, {"id"})["id"]
        event, filename = "incident_" + fmt, "awqm-incident-report." + fmt

        def render():
            report = view.incident_detail(target)
            return incident_csv(report) if fmt == "csv" else incident_html(report)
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
