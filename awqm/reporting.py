"""Bounded diagnostic Radio history and safe, offline exports.

No operational client identity or raw CLI output is exported. Never infer
service impact from radio samples. Numeric cells retain numeric semantics;
untrusted text is escaped against spreadsheet formula execution and HTML.
"""
import csv,io,html
from datetime import datetime,timezone,timedelta

KST=timezone(timedelta(hours=9))
WINDOWS={"raw":7*86400,"5m":30*86400,"1h":365*86400}

def resolution_label(value):
    labels={"raw":"원본 측정값","5m":"5분","1h":"1시간","1d":"1일"}
    return " + ".join(labels.get(part,"미확인") for part in (value or "raw").split("+"))

def cell(value):
    if value is None:return ""
    if type(value) in (int,float):return value
    s=str(value)
    # Leading whitespace/control characters cannot hide a formula prefix.
    if s.lstrip().startswith(("=","+","-","@")) or s.startswith(("\t","\r","\n")):
        return "'"+s
    return s

def timestamp(t):
    return datetime.fromtimestamp(t,KST).isoformat(timespec="seconds")

def _diagnostic_history_metadata(report):
    """Metadata for returned observations only, not expected RF coverage."""
    if report.get("mode")!="diagnostic":
        raise ValueError("diagnostic history required")
    coverage=report["coverage"]
    return {
        "query_radio_token":report["radio_id"],
        "returned_rows":report["count"],
        "row_limit":report["limit"],
        "returned_observed_samples":coverage["observed_samples"],
        "returned_valid_samples":coverage["valid_samples"],
        "first_returned_at_kst":timestamp(coverage["first_at"]) if coverage["first_at"] is not None else None,
        "last_returned_at_kst":timestamp(coverage["last_at"]) if coverage["last_at"] is not None else None,
        "complete_days_only":coverage["complete_days_only"],
        "coverage_scope":"returned_rows_only",
        **({"history_basis":report["history_basis"]} if "history_basis" in report else {}),
        "service_impact":"unverified",
    }


def csv_report(report):
    meta=_diagnostic_history_metadata(report)
    out=io.StringIO(newline="")
    writer=csv.writer(out)
    # Preserve existing observation columns and numeric cell semantics.
    header=["mode","field_validated","range_start_kst","range_end_kst","resolution","truncated"]+report["fields"]
    prefix=[report["mode"],False,timestamp(report["start"]),timestamp(report["end"]),report["resolution"],report["truncated"]]
    values=[cell(v) for v in meta.values()]
    writer.writerow(header+["record_type",*meta])
    for r in report["rows"]:
        writer.writerow(prefix+[cell(r[k]) for k in report["fields"]]+["observation",*values])
    # An empty successful diagnostic query must still identify its bounds,
    # coverage and limitations. This row is not an observation.
    if not report["rows"]:
        writer.writerow(prefix+[""]*len(report["fields"])+["query_metadata",*values])
    return ("\ufeff"+out.getvalue()).encode("utf-8")

def html_report(report):
    metadata=_diagnostic_history_metadata(report)
    esc=lambda x:html.escape("" if x is None else str(x),quote=True)
    rows="".join("<tr>"+"".join("<td>"+esc(r[k])+"</td>" for k in report["fields"])+"</tr>" for r in report["rows"])
    headers="".join("<th>"+esc(k)+"</th>" for k in report["fields"])
    heading="AWQM 무선 진단 이력 보고서"
    notice="저장된 자료로 분석한 결과입니다. 실제 이용 영향과 원인은 현장에서 확인해야 합니다."
    metadata["coverage_scope"]="조회된 기록만"
    metadata["service_impact"]="미확인"
    metadata["complete_days_only"]="예" if metadata["complete_days_only"] else "아니요"
    if "history_basis" in metadata:
        metadata["history_basis"]={"recorded_controller":"기록 당시의 WLC","current_membership":"현재 소속",
                                   "confirmed_intervals":"소속이 확인된 기간","membership_unconfirmed":"소속 미확인"}.get(metadata["history_basis"],"미확인")
    labels={
        "query_radio_token":"조회 Radio 토큰", "returned_rows":"반환된 행 수",
        "row_limit":"최대 반환 행 수", "returned_observed_samples":"반환된 관측 표본 수",
        "returned_valid_samples":"반환된 유효 표본 수",
        "first_returned_at_kst":"최초 반환 시각(KST)", "last_returned_at_kst":"최종 반환 시각(KST)",
        "complete_days_only":"완료된 집계 날짜만 조회", "coverage_scope":"집계 범위", "history_basis":"당시 소속 근거",
        "service_impact":"서비스 영향",
    }
    coverage_html="<h2>조회 결과의 관측 범위</h2><p>반환된 행만 집계합니다. 전체 기간의 수집 성공률이 아닙니다. 빈 결과 및 미관측 구간은 정상화 또는 장애의 증거가 아닙니다.</p><table border='1'>"
    coverage_html+="".join("<tr><th>"+esc(labels[k])+"</th><td>"+esc(v if v is not None else "미확인")+"</td></tr>" for k,v in metadata.items())+"</table>"
    return ("<!doctype html><html lang='ko'><meta charset='utf-8'><meta name='viewport' content='width=device-width,initial-scale=1'>"
        "<title>"+esc(heading)+"</title><h1>"+esc(heading)+"</h1>"
        "<p>"+esc(notice)+" 필드 의미 및 호환성은 검증 전입니다.</p>"
        "<p>Radio: "+esc(report["radio_id"])+"</p><p>조회 범위(KST): "+esc(timestamp(report["start"]))+
        " ~ "+esc(timestamp(report["end"]))+" (종료 시각 제외)</p><p>자료 집계 간격: "+esc(resolution_label(report["resolution"]))+
        " · 관측 행: "+esc(report["count"])+" · 표시 한도 초과: "+("예" if report["truncated"] else "아니요")+"</p>"
        "<p>"+esc(report["note"])+"</p>"+coverage_html+"<table border='1'><thead><tr>"+headers+"</tr></thead><tbody>"+rows+"</tbody></table></html>").encode("utf-8")


def cl02_page_report(result, start, end, fmt):
    """Export one freshly validated historical page, not a full snapshot.

    Only consume the server-side history_page projection. Explicit fixed
    columns prevent private archive fields from reaching either format.
    A metadata record survives a genuinely empty available page.
    """
    if not result["available"]:
        raise RuntimeError("CL02 history unavailable")
    meta = {
        "scope": "historical_observation_only", "time_basis": "current_end",
        "range_start_kst": timestamp(start), "range_end_exclusive_kst": timestamp(end),
        "disclosure_floor_kst": timestamp(result["disclosure_floor"]),
        "disclosure_days": result["disclosure_days"],
        "disclosure_limited": result["disclosure_limited"],
        "page": result["page"], "page_size": result["size"],
        "page_rows": len(result["rows"]), "has_next_page": result["next_page"] is not None,
        "snapshot": False, "field_validated": False,
        "cause_assessment": "withheld_epoch_change", "service_impact": "unverified",
    }
    coverage = ("prior_accepted_radio_count", "current_accepted_radio_count",
                "prior_only_radio_count", "current_only_radio_count",
                "incompatible_radio_count", "ambiguous_radio_count", "comparable_radio_count")
    outcomes = ("normal_to_normal", "normal_to_risk", "risk_to_normal", "risk_to_risk")
    groups = ("aac_changed", "aac_unchanged")
    times = ("captured_at", "prior_start", "prior_end", "current_start", "current_end")
    fields = ["status", *(k + "_kst" for k in times), *coverage,
              *(group + "_" + k for group in groups for k in outcomes)]
    rows = [[r["status"], *(timestamp(r[k]) for k in times),
             *(r["comparison_coverage"][k] for k in coverage),
             *(r["comparison_outcomes"][group][k] for group in groups for k in outcomes)]
            for r in result["rows"]]
    if fmt == "csv":
        out = io.StringIO(newline="")
        writer = csv.writer(out)
        writer.writerow(["record_type", *meta, *fields])
        values = [cell(v) for v in meta.values()]
        writer.writerow(["page_metadata", *values, *([""] * len(fields))])
        for row in rows:
            writer.writerow(["receipt", *values, *(cell(v) for v in row)])
        return ("\ufeff" + out.getvalue()).encode("utf-8")
    if fmt != "html":
        raise ValueError("invalid CL02 export format")
    def esc(v):
        return html.escape(str(v), quote=True)
    headers = "".join("<th>" + esc(k) + "</th>" for k in fields)
    metadata = "".join("<tr><th>" + esc(k) + "</th><td>" + esc(v) + "</td></tr>"
                       for k, v in meta.items())
    body = "".join("<tr>" + "".join("<td>" + esc(v) + "</td>" for v in row) + "</tr>"
                   for row in rows)
    return ("<!doctype html><html lang='ko'><meta charset='utf-8'>"
            "<title>AWQM CL02 이력 페이지</title><h1>AWQM CL02 이력 페이지</h1>"
            "<p>과거 수락 Radio 집계만 표시합니다. 실제 서비스 영향·원인·정상화 미검증. "
            "요청 범위 종료 시각 제외. 내보내기 시점의 한 페이지이며 전체 조회 또는 스냅샷이 아닙니다. "
            "빈 페이지는 수집 누락이나 장애 여부를 의미하지 않습니다.</p>"
            "<table border='1'>" + metadata + "</table><table border='1'><thead><tr>"
            + headers + "</tr></thead><tbody>" + body + "</tbody></table></html>").encode("utf-8")
