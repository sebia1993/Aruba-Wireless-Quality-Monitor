"""Offline RF exports from the same *authorized* ranked snapshot as the UI."""
import csv
from datetime import datetime, timedelta, timezone
from html import escape
from io import BytesIO, StringIO
from math import isfinite
from xml.etree import ElementTree as ET
from zipfile import ZipFile, ZIP_DEFLATED

KST = timezone(timedelta(hours=9))
SHEET = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
DOCREL = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
PKGREL = "http://schemas.openxmlformats.org/package/2006/relationships"
CONTENT = "http://schemas.openxmlformats.org/package/2006/content-types"
HEAD = (
    "Radio", "표본 수", "종료 시점 최근값", "평균", "최대",
    "피크 시각(KST)", "당시 채널", "상대 지표", "상대 시각(KST)",
    "P95", "피크 관측 WLC", "피크 출처", "상대 출처", "혼잡 지속(초)", "관측 가능(초)",
)
SOURCE_LABELS = {
    "radio_summary": "radio-summary",
    "active_details": "active-details",
}


def _stamp(t):
    return datetime.fromtimestamp(t, KST).replace(tzinfo=None) if t is not None else None


def _clean_num(v):
    if isinstance(v, float) and isfinite(v):
        r = round(v, 2)
        return int(r) if r.is_integer() else r
    return v


def _col_ref(col_idx, row_idx):
    letters = []
    n = col_idx + 1
    while n > 0:
        n, rem = divmod(n - 1, 26)
        letters.append(chr(65 + rem))
    return "".join(reversed(letters)) + str(row_idx)


def _source_label(src):
    if not src:
        return None
    return SOURCE_LABELS.get(src, str(src))


def _sections(report, *, label, coverage, show_radios, show_controllers=None, extra_meta=()):
    """Only whitelisted report fields; callers decide how Radio is displayed."""
    start, end = report["start"], report["end"]
    meta = [
        ("클러스터", label),
        ("대역", report["band"]),
        ("시작(KST)", _stamp(start)),
        ("종료(KST, 미포함)", _stamp(end)),
        ("시간대", "KST (UTC+09:00)"),
        ("혼잡 기준(%)", _clean_num(report["threshold"])),
        ("확인 멤버", coverage.get("members")),
        ("RF 수집 멤버", coverage.get("observed_members")),
    ]
    for item in extra_meta or ():
        if isinstance(item, (tuple, list)) and len(item) == 2:
            k, v = item
            meta.append((str(k), _clean_num(v)))
    controllers_map = show_controllers or {}
    sections = [("조회 조건",meta)]
    for metric,title in (("utilization","채널 사용률(%)"),("clients","최대 동시 단말 수(대)"),
                         ("interference","채널 간섭률(%)")):
        if metric not in report:
            continue
        rows = [HEAD]
        for item in report[metric]:
            v = item[metric]
            peak = v["peak"]
            peer = peak.get("peer") if peak else None
            radio = show_radios.get(item["radio"], "비공개")
            ctrl_raw = peak.get("controller") if peak else None
            ctrl_disp = controllers_map.get(ctrl_raw, ctrl_raw) if ctrl_raw is not None else None
            rows.append((
                radio,
                v["count"],
                _clean_num(v["current"]),
                _clean_num(v["mean"]),
                _clean_num(v["max"]),
                _stamp(peak["at"]) if peak else None,
                peak["channel"] if peak else None,
                _clean_num(peer["value"]) if peer else None,
                _stamp(peer["at"]) if peer else None,
                _clean_num(v.get("p95")),
                ctrl_disp,
                _source_label(peak.get("source")) if peak else None,
                _source_label(peer.get("source")) if peer else None,
                item.get("congested_seconds"),
                item.get("observed_seconds"),
            ))
        sections.append((title,rows))
    return sections


def html_report(report, *, label, coverage, show_radios, show_controllers=None, extra_meta=()):
    parts = [
        '<!doctype html><html lang="ko"><meta charset="utf-8"><title>AWQM 클러스터 RF</title>',
        '<style>body{font:15px system-ui;margin:2rem;color:#123}table{border-collapse:collapse;margin-bottom:2rem;width:100%}'
        'th,td{border:1px solid #bdd;padding:.45rem .6rem;text-align:left;white-space:nowrap}th{background:#e8f4f6}</style>',
        '<h1>AWQM 클러스터 RF 분석</h1>',
    ]
    for title, rows in _sections(
        report, label=label, coverage=coverage, show_radios=show_radios,
        show_controllers=show_controllers, extra_meta=extra_meta,
    ):
        parts.append("<h2>" + escape(title) + "</h2><table>")
        for i, row in enumerate(rows):
            tag = "th" if i == 0 and title != "조회 조건" else "td"
            cells = []
            for v in row:
                if v is None:
                    text = "미측정"
                elif isinstance(v, datetime):
                    text = v.strftime("%Y-%m-%d %H:%M:%S")
                else:
                    text = str(v)
                cells.append(f"<{tag}>" + escape(text) + f"</{tag}>")
            parts.append("<tr>" + "".join(cells) + "</tr>")
        parts.append("</table>")
    return ("".join(parts) + "</html>").encode("utf-8")


def _sheet(rows):
    root = ET.Element("worksheet", xmlns=SHEET)
    data = ET.SubElement(root, "sheetData")
    for i, row in enumerate(rows, 1):
        node = ET.SubElement(data, "row", r=str(i))
        for j, v in enumerate(row):
            c = ET.SubElement(node, "c", r=_col_ref(j, i))
            if isinstance(v, datetime):
                c.set("s", "1")
                ET.SubElement(c, "v").text = str((v - datetime(1899, 12, 30)).total_seconds() / 86400)
            elif isinstance(v, (int, float)) and not isinstance(v, bool) and isfinite(v):
                ET.SubElement(c, "v").text = str(v)
            else:
                c.set("t", "inlineStr")
                inline = ET.SubElement(c, "is")
                # Writes never use formula elements, even for leading =, +, - or @.
                # Replace XML 1.0 disallowed control characters deterministically.
                value = "미측정" if v is None else str(v)
                ET.SubElement(inline, "t", {"xml:space": "preserve"}).text = "".join(
                    ch if ord(ch) in (9, 10, 13) or 32 <= ord(ch) <= 0xD7FF or 0xE000 <= ord(ch) <= 0xFFFD
                    or 0x10000 <= ord(ch) <= 0x10FFFF else "\ufffd" for ch in value)
    return _xml(root)


def _xml(root):
    return ET.tostring(root, encoding="utf-8", xml_declaration=True)


def xlsx_report(report, *, label, coverage, show_radios, show_controllers=None, extra_meta=()):
    sections = _sections(
        report, label=label, coverage=coverage, show_radios=show_radios,
        show_controllers=show_controllers, extra_meta=extra_meta,
    )
    return xlsx_sections(sections)


def xlsx_sections(sections):
    """Write trusted sheet names and value-only rows, with no formula cells."""
    book = ET.Element("workbook", {"xmlns": SHEET, "xmlns:r": DOCREL})
    sheets = ET.SubElement(book, "sheets")
    types = ET.Element("Types", xmlns=CONTENT)
    rels = ET.Element("Relationships", xmlns=PKGREL)
    rootrels = ET.Element("Relationships", xmlns=PKGREL)
    ET.SubElement(rootrels, "Relationship", Id="rId1", Type=DOCREL + "/officeDocument", Target="xl/workbook.xml")
    for ext, mime in (("rels", "application/vnd.openxmlformats-package.relationships+xml"), ("xml", "application/xml")):
        ET.SubElement(types, "Default", Extension=ext, ContentType=mime)
    prefix = "application/vnd.openxmlformats-officedocument.spreadsheetml."
    ET.SubElement(types, "Override", PartName="/xl/workbook.xml", ContentType=prefix + "sheet.main+xml")
    ET.SubElement(types, "Override", PartName="/xl/styles.xml", ContentType=prefix + "styles+xml")
    ET.SubElement(rels, "Relationship", Id="rIdStyles", Type=DOCREL + "/styles", Target="styles.xml")
    styles = f'''<styleSheet xmlns="{SHEET}">
    <numFmts count="1"><numFmt numFmtId="164" formatCode="yyyy-mm-dd hh:mm:ss &quot;KST&quot;"/></numFmts>
    <fonts count="1"><font><sz val="11"/><name val="Calibri"/></font></fonts>
    <fills count="2"><fill><patternFill patternType="none"/></fill><fill><patternFill patternType="gray125"/></fill></fills>
    <borders count="1"><border><left/><right/><top/><bottom/><diagonal/></border></borders>
    <cellStyleXfs count="1"><xf numFmtId="0" fontId="0" fillId="0" borderId="0"/></cellStyleXfs>
    <cellXfs count="2"><xf numFmtId="0" fontId="0" fillId="0" borderId="0" xfId="0"/>
    <xf numFmtId="164" fontId="0" fillId="0" borderId="0" xfId="0" applyNumberFormat="1"/></cellXfs>
    <cellStyles count="1"><cellStyle name="Normal" xfId="0" builtinId="0"/></cellStyles></styleSheet>'''
    output = BytesIO()
    with ZipFile(output, "w", compression=ZIP_DEFLATED) as z:
        for i, (name, rows) in enumerate(sections, 1):
            rel = f"rId{i}"
            file = f"worksheets/sheet{i}.xml"
            ET.SubElement(sheets, "sheet", name=name, sheetId=str(i), **{"r:id": rel})
            ET.SubElement(rels, "Relationship", Id=rel, Type=DOCREL + "/worksheet", Target=file)
            ET.SubElement(types, "Override", PartName="/xl/" + file, ContentType=prefix + "worksheet+xml")
            z.writestr("xl/" + file, _sheet(rows))
        for path, root in (("[Content_Types].xml", types), ("_rels/.rels", rootrels),
                           ("xl/workbook.xml", book), ("xl/_rels/workbook.xml.rels", rels)):
            z.writestr(path, _xml(root))
        z.writestr("xl/styles.xml", styles.encode())
    return output.getvalue()


def csv_report(report, *, label, coverage, show_radios, show_controllers=None, extra_meta=()):
    """Text-safe CSV of the same public columns; keep absolute KST after export."""
    out = StringIO(newline="")
    writer = csv.writer(out, lineterminator="\r\n", quoting=csv.QUOTE_ALL)

    def value(cell):
        if isinstance(cell, datetime):
            return cell.strftime("%Y-%m-%d %H:%M:%S KST")
        if cell is None:
            return "미측정"
        if isinstance(cell, str):
            cleaned = "".join(ch if ch.isprintable() else " " for ch in cell)
            if cleaned.lstrip().startswith(("=", "+", "-", "@", "＝", "＋", "－", "＠")):
                return "'" + cleaned
            return cleaned
        return cell

    for name, rows in _sections(report, label=label, coverage=coverage, show_radios=show_radios,
                                show_controllers=show_controllers, extra_meta=extra_meta):
        writer.writerow([value(name)])
        writer.writerows([value(cell) for cell in row] for row in rows)
    return out.getvalue().encode("utf-8-sig")
