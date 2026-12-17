"""Static, evidence-bounded exports from a validated offline workspace only."""
from html import escape

from .offline_analysis_package import PackageError
from .rf_reports import xlsx_sections

_WARNING = "이 출력 파일에는 원본 분석 파일의 암호화가 적용되지 않습니다."
_LABELS = {"wlc":"WLC", "ap_availability":"AP 가용성", "radio":"Radio",
           "hourly_quality":"시간별 품질", "ap_incidents":"AP 장애",
           "ap_hang":"AP Hang", "area_quality":"구역 품질", "client_totals":"단말 집계", "hourly_client_peaks":"Radio별 시간대 단말 피크"}


def render_offline_report(workspace, generation, name, *, fmt, start=None, end=None, query="", filters=None):
    if fmt not in ("html", "xlsx"):
        raise PackageError("Invalid analysis output format")
    summary, data = workspace.report(generation, name, start=start, end=end, query=query, filters=filters)
    manifest = summary["manifest"]
    facets = summary["facets"].get(name,{})
    if any(not any(item["id"] == value for item in facets.get(key,{}).get("options",()))
           for key,value in (filters or {}).items()):
        raise PackageError("Report filters must be selected from the opened file")
    rows = data["rows"]
    included = [row.get("at") for row in rows if row.get("at")]
    metadata = [
        ("제목", "AWQM 오프라인 분석"), ("보호", _WARNING), ("자료 출처", "열린 검증 파일만 사용"),
        ("생성 앱", manifest["app_version"]), ("파일 생성 시각", manifest["created_at"]),
        ("파일 시간대", manifest["timezone"]),
        ("파일 요청 기간", manifest["requested_start"]+" ~ "+manifest["requested_end"]),
        ("파일 관측 기간", manifest["actual_start"]+" ~ "+manifest["actual_end"]),
        ("기록 기준 시각", manifest["cutoff"]), ("선택 시작 (포함)", start or "제한 없음"),
        ("선택 종료 (제외)", end or "제한 없음"), ("첫 포함 기록 (시작 시각)", included[0] if included else "해당 없음"),
        ("마지막 포함 기록 (시작 시각)", included[-1] if included else "해당 없음"),
        ("항목", _LABELS[name]), ("파일 항목 상태", data["status"]), ("단위", data["unit"]),
        ("포함 건수", data["total"] if data["available"] else "조회 불가"),
        ("포함 WLC 수", len({r["wlc_id"] for r in rows if r.get("wlc_id")})),
        ("포함 AP 수", len({r["ap_id"] for r in rows if r.get("ap_id")})),
        ("주소 마스킹", "적용" if manifest["masked"] else "미적용"),
        ("그룹 출처", manifest["group_source"]), ("정책 출처", manifest["policy_source"]),
        ("검색", "적용 (입력한 문자열은 기록하지 않음)" if query.strip() else "제한 없음"),
        *(("필터 "+key, value) for key, value in sorted((filters or {}).items())),
    ]
    fields=sorted({key for row in rows for key in row}, key=lambda key:(key!="at",key))
    readings=[tuple(fields), *(tuple(row.get(key) for key in fields) for row in rows)] if rows else [
        ("조회 결과",), ("측정 자료 0건" if data["available"] else "파일 내 자료 없음",)]
    coverage=[("구분","파일 항목 상태","파일 건수","단위"),
              *((_LABELS[k],item["status"],item["count"],item["unit"])
                for k,item in sorted(manifest["items"].items()))]
    tables=(("조회 조건",metadata),("선택 기록",readings),("파일 관측 범위",coverage))
    result = _render(fmt, "AWQM 오프라인 분석", "AWQM-offline-analysis", tables)
    workspace.summary(generation)  # Reject a late export after replacement/close.
    return result


def render_comparison_report(workspace, generation, receipt, *, fmt):
    if fmt not in ("html","xlsx"):
        raise PackageError("Invalid analysis output format")
    summary,data=workspace.comparison_report(generation,receipt)
    m=summary["manifest"]
    scope=data["scope"]
    metadata=[
        ("제목","AWQM 오프라인 Radio 사용률 전후 비교"),("보호",_WARNING),
        ("출처","열린 분석 파일의 검증된 형식의 원시 Radio 관측만 사용"),
        ("원시 자료 상태","일부 원시 자료" if data["source_status"]=="partial_raw" else "원시 자료"),
        ("단위","채널 사용률 % / 변화량 %p"),("입력 시간대","KST (UTC+09:00)"),
        ("출력 시간대","UTC · 시작 포함, 종료 제외"),("같은 길이 (초)",data["duration_seconds"]),
        ("파일 기준 시각",data["cutoff"]),
        ("파일 요청 기간",m["requested_start"]+" ~ "+m["requested_end"]),
        ("파일 관측 기간",m["actual_start"]+" ~ "+m["actual_end"]),
        ("주소 마스킹","적용" if m["masked"] else "미적용"),
        ("WLC",scope["wlc_id"]),("AP",scope["ap_id"]),("Radio",scope["radio"]),
        ("대역",scope["band"]),("채널",scope["channel"]),
        ("해석","실시간 값이나 장애 원인 판정이 아닙니다. 미측정은 0이 아니며 기록 누락 원인은 확인할 수 없습니다."),
    ]
    rows=[("구간","시작 UTC 포함","종료 UTC 제외","첫 관측 UTC","마지막 관측 UTC",
           "관측 건수","유효 건수","유효값 미확인 건수","평균 %","최대 %")]
    for label,name in (("전","before"),("후","after")):
        item=data[name]
        rows.append((label,item["start"],item["end"],item["first_observed"],item["last_observed"],
                     item["observed"],item["valid"],item["observed"]-item["valid"],item["average"],item["maximum"]))
    delta=data["average_difference_pp"]
    changes=[("후−전 평균 %p",delta if delta is not None else "비교 불가: 유효값 없음")]
    report=_render(fmt,"AWQM 오프라인 Radio 사용률 전후 비교","AWQM-offline-comparison",
                   (("비교 조건",metadata),("전후 구간",rows),("변화",changes)))
    workspace.comparison_report(generation,receipt)  # A replaced file or comparison cannot escape late.
    return report


def _render(fmt, heading, filename, tables):
    if fmt == "xlsx":
        result = ("application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                  filename+".xlsx", xlsx_sections(tables))
    else:
        sections = ['<!doctype html><html lang="ko"><meta charset="utf-8">',
                    '<meta http-equiv="Content-Security-Policy" content="default-src \'none\'; base-uri \'none\'; form-action \'none\'">',
                    '<title>'+escape(heading)+'</title><h1>'+escape(heading)+'</h1>']
        for title, entries in tables:
            sections.append("<h2>"+escape(title)+"</h2><table>")
            for row in entries:
                cells = "".join("<td>"+escape("미측정" if value is None else str(value))+"</td>" for value in row)
                sections.append("<tr>"+cells+"</tr>")
            sections.append("</table>")
        result = ("text/html", filename+".html", ("".join(sections)+"</html>").encode("utf-8"))
    return result
