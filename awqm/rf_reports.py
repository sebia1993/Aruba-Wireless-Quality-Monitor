"""Offline RF exports from the same *authorized* ranked snapshot as the UI."""
from datetime import datetime, timedelta, timezone
from html import escape
from io import BytesIO
from math import isfinite
from xml.etree import ElementTree as ET
from zipfile import ZipFile, ZIP_DEFLATED

KST=timezone(timedelta(hours=9))
SHEET="http://schemas.openxmlformats.org/spreadsheetml/2006/main"
DOCREL="http://schemas.openxmlformats.org/officeDocument/2006/relationships"
PKGREL="http://schemas.openxmlformats.org/package/2006/relationships"
CONTENT="http://schemas.openxmlformats.org/package/2006/content-types"
HEAD=("Radio","표본 수","종료 시점 최근값","평균","최대","피크 시각(KST)","당시 채널","상대 지표","상대 시각(KST)")


def _stamp(t):
    return datetime.fromtimestamp(t,KST).replace(tzinfo=None) if t is not None else None


def _sections(report, *, label, coverage, show_radios):
    """Only whitelisted report fields; callers decide how Radio is displayed."""
    start,end=report["start"],report["end"]
    meta=[("클러스터",label),("대역",report["band"]),("시작(KST)",_stamp(start)),("종료(KST, 미포함)",_stamp(end)),
          ("시간대","KST (UTC+09:00)"),("혼잡 기준(%)",report["threshold"]),
          ("확인 멤버",coverage.get("members")),("RF 수집 멤버",coverage.get("observed_members"))]
    for metric,title in (("utilization","채널 사용률(%)"),("clients","최대 동시 단말 수(대)")):
        rows=[HEAD]
        for item in report[metric]:
            v=item[metric]
            peak=v["peak"]
            peer=peak["peer"] if peak else None
            radio=show_radios.get(item["radio"],"비공개")
            rows.append((radio,v["count"],v["current"],v["mean"],v["max"],
                         _stamp(peak["at"]) if peak else None,
                         peak["channel"] if peak else None,peer["value"] if peer else None,
                         _stamp(peer["at"]) if peer else None))
        if metric=="utilization":
            utilization=(title,rows)
        else:
            clients=(title,rows)
    return [("조회 조건",meta),utilization,clients]


def html_report(report, *, label, coverage, show_radios):
    parts=['<!doctype html><html lang="ko"><meta charset="utf-8"><title>AWQM 클러스터 RF</title>',
           '<style>body{font:16px system-ui;margin:2rem;color:#123}table{border-collapse:collapse;margin-bottom:2rem}'
           'th,td{border:1px solid #bdd;padding:.5rem;text-align:left}th{background:#e8f4f6}</style>',
           '<h1>AWQM 클러스터 RF 분석</h1>']
    for title,rows in _sections(report,label=label,coverage=coverage,show_radios=show_radios):
        parts.append("<h2>"+escape(title)+"</h2><table>")
        for i,row in enumerate(rows):
            tag="th" if i==0 and title!="조회 조건" else "td"
            parts.append("<tr>"+"".join(f"<{tag}>"+escape("미측정" if v is None else str(v))+f"</{tag}>" for v in row)+"</tr>")
        parts.append("</table>")
    return ("".join(parts)+"</html>").encode()


def _sheet(rows):
    root=ET.Element("worksheet",xmlns=SHEET)
    data=ET.SubElement(root,"sheetData")
    for i,row in enumerate(rows,1):
        node=ET.SubElement(data,"row",r=str(i))
        for j,v in enumerate(row):
            c=ET.SubElement(node,"c",r=f"{chr(65+j)}{i}")
            if isinstance(v,datetime):
                c.set("s","1")
                ET.SubElement(c,"v").text=str((v-datetime(1899,12,30)).total_seconds()/86400)
            elif isinstance(v,(int,float)) and not isinstance(v,bool) and isfinite(v):
                ET.SubElement(c,"v").text=str(v)
            else:
                c.set("t","inlineStr")
                inline=ET.SubElement(c,"is")
                # Writes never use formula elements, even for leading =, +, - or @.
                # Replace XML 1.0 disallowed control characters deterministically.
                value="미측정" if v is None else str(v)
                ET.SubElement(inline,"t",{"xml:space":"preserve"}).text="".join(
                    ch if ord(ch) in (9,10,13) or 32<=ord(ch)<=0xD7FF or 0xE000<=ord(ch)<=0xFFFD
                    or 0x10000<=ord(ch)<=0x10FFFF else "\ufffd" for ch in value)
    return _xml(root)


def _xml(root):
    return ET.tostring(root,encoding="utf-8",xml_declaration=True)


def xlsx_report(report, *, label, coverage, show_radios):
    sections=_sections(report,label=label,coverage=coverage,show_radios=show_radios)
    book=ET.Element("workbook",{"xmlns":SHEET,"xmlns:r":DOCREL})
    sheets=ET.SubElement(book,"sheets")
    types=ET.Element("Types",xmlns=CONTENT)
    rels=ET.Element("Relationships",xmlns=PKGREL)
    rootrels=ET.Element("Relationships",xmlns=PKGREL)
    ET.SubElement(rootrels,"Relationship",Id="rId1",Type=DOCREL+"/officeDocument",Target="xl/workbook.xml")
    for ext,mime in (("rels","application/vnd.openxmlformats-package.relationships+xml"),("xml","application/xml")):
        ET.SubElement(types,"Default",Extension=ext,ContentType=mime)
    prefix="application/vnd.openxmlformats-officedocument.spreadsheetml."
    ET.SubElement(types,"Override",PartName="/xl/workbook.xml",ContentType=prefix+"sheet.main+xml")
    ET.SubElement(types,"Override",PartName="/xl/styles.xml",ContentType=prefix+"styles+xml")
    ET.SubElement(rels,"Relationship",Id="rId4",Type=DOCREL+"/styles",Target="styles.xml")
    styles=f'''<styleSheet xmlns="{SHEET}">
    <numFmts count="1"><numFmt numFmtId="164" formatCode="yyyy-mm-dd hh:mm:ss"/></numFmts>
    <fonts count="1"><font><sz val="11"/><name val="Calibri"/></font></fonts>
    <fills count="2"><fill><patternFill patternType="none"/></fill><fill><patternFill patternType="gray125"/></fill></fills>
    <borders count="1"><border><left/><right/><top/><bottom/><diagonal/></border></borders>
    <cellStyleXfs count="1"><xf numFmtId="0" fontId="0" fillId="0" borderId="0"/></cellStyleXfs>
    <cellXfs count="2"><xf numFmtId="0" fontId="0" fillId="0" borderId="0" xfId="0"/>
    <xf numFmtId="164" fontId="0" fillId="0" borderId="0" xfId="0" applyNumberFormat="1"/></cellXfs>
    <cellStyles count="1"><cellStyle name="Normal" xfId="0" builtinId="0"/></cellStyles></styleSheet>'''
    output=BytesIO()
    with ZipFile(output,"w",compression=ZIP_DEFLATED) as z:
        for i,(name,rows) in enumerate(sections,1):
            rel=f"rId{i}"
            file=f"worksheets/sheet{i}.xml"
            ET.SubElement(sheets,"sheet",name=name,sheetId=str(i),**{"r:id":rel})
            ET.SubElement(rels,"Relationship",Id=rel,Type=DOCREL+"/worksheet",Target=file)
            ET.SubElement(types,"Override",PartName="/xl/"+file,ContentType=prefix+"worksheet+xml")
            z.writestr("xl/"+file,_sheet(rows))
        for path,root in (("[Content_Types].xml",types),("_rels/.rels",rootrels),
                          ("xl/workbook.xml",book),("xl/_rels/workbook.xml.rels",rels)):
            z.writestr(path,_xml(root))
        z.writestr("xl/styles.xml",styles.encode())
    return output.getvalue()
