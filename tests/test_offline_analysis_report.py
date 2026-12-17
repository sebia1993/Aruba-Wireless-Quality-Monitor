from io import BytesIO
from unittest import TestCase
from zipfile import ZipFile
from xml.etree import ElementTree as ET

from awqm.offline_analysis_package import PackageError, RAW_RADIO_UNIT, encode_package
from awqm.offline_analysis_report import render_comparison_report, render_offline_report
from awqm.offline_analysis_workspace import OfflineAnalysisWorkspace
from test_offline_analysis_package import START, sample


class OfflineAnalysisReportTests(TestCase):
    def test_static_output_retains_mask_and_does_not_interpret_file_strings(self):
        manifest, sections = sample()
        sections["wlc"][0]["name"] = "=1+1 <em>fixture</em>"
        workspace = OfflineAnalysisWorkspace()
        g = workspace.open(encode_package(manifest, sections, password="fixture-secret"),
                           password="fixture-secret")["generation"]
        mime, name, html = render_offline_report(workspace,g,"wlc",fmt="html",query="fixture")
        self.assertEqual((mime,name), ("text/html","AWQM-offline-analysis.html"))
        self.assertIn(b"<meta http-equiv=",html)
        self.assertIn(b"=1+1 &lt;em&gt;fixture&lt;/em&gt;",html)
        self.assertNotIn(b"<em>",html)
        self.assertNotIn(b"192.0.2.1",html)
        self.assertNotIn(b"fixture-secret",html)
        mime, name, book = render_offline_report(workspace,g,"wlc",fmt="xlsx",start=START)
        self.assertTrue(name.endswith(".xlsx"))
        with ZipFile(BytesIO(book)) as z:
            root = ET.fromstring(z.read("xl/worksheets/sheet2.xml"))
            self.assertIsNone(root.find(".//{*}f"))
            text = [cell.findtext("./{*}is/{*}t") for cell in root.findall(".//{*}c") if cell.get("t") == "inlineStr"]
            self.assertIn("=1+1 <em>fixture</em>", text)
            self.assertNotIn("192.0.2.1", text)
            self.assertFalse(any("externalLink" in file for file in z.namelist()))
        with self.assertRaises(PackageError):
            render_offline_report(workspace,g,"wlc",fmt="html",filters={"wlc_id":"not-in-file"})

    def test_reports_distinguish_requested_from_observed_period_and_retain_coverage(self):
        manifest, sections = sample()
        requested = "2025-12-31T23:30:00+09:00"
        manifest["requested_start"] = requested
        manifest["items"]["radio"] = {"unit":"radio","status":"not_collected"}
        sections["radio"] = []
        workspace = OfflineAnalysisWorkspace()
        generation = workspace.open(encode_package(manifest, sections, password="synthetic"),
                                    password="synthetic")["generation"]
        for fmt in ("html","xlsx"):
            _, _, report = render_offline_report(workspace,generation,"wlc",fmt=fmt)
            if fmt == "xlsx":
                with ZipFile(BytesIO(report)) as book:
                    body = book.read("xl/workbook.xml") + b"".join(book.read(f"xl/worksheets/sheet{i}.xml") for i in (1,2,3))
            else:
                body = report
            for item in ("파일 요청 기간",requested,"파일 관측 기간",START,"기록 기준 시각",
                         "주소 마스킹","파일 관측 범위","not_collected"):
                self.assertIn(item.encode(),body)
            self.assertNotIn(b"192.0.2.1",body)
            self.assertNotIn(b"00:11:22:33:44:55",body)

    def test_comparison_report_receipt_freezes_windows_and_safe_numeric_evidence(self):
        manifest,_=sample()
        manifest["items"]={"radio":{"unit":RAW_RADIO_UNIT,"status":"partial_raw"}}
        point=dict(wlc_id="wlc-1",ap_id="ap-1",radio="=1+1 <script>no</script>",
                   band="5GHz",channel=44)
        def at(hour):
            return f"2026-01-01T{hour:02d}:00:00+09:00"
        data=encode_package(manifest,{"radio":[dict(point,at=at(0),utilization=0),
            dict(point,at=at(1),utilization=None)]},password="히든")
        w=OfflineAnalysisWorkspace()
        g=w.open(data,password="히든")["generation"]
        args=dict(generation=g,target=0,before_start=at(0),before_end=at(1),
                  after_start=at(1),after_end=at(2))
        receipt=w.confirm_comparison(**args)["receipt"]
        mime,name,html=render_comparison_report(w,g,receipt,fmt="html")
        self.assertEqual((mime,name),("text/html","AWQM-offline-comparison.html"))
        self.assertIn(b"=1+1 &lt;script&gt;no&lt;/script&gt;",html)
        self.assertIn(b">0</td>",html)
        self.assertNotIn(b"<script>",html)
        self.assertIn("유효값 미확인 건수".encode(),html)
        self.assertIn("미측정".encode(),html)
        self.assertIn("암호화가 적용되지 않습니다".encode(),html)
        self.assertNotIn("히든".encode(),html)
        _,name,result=render_comparison_report(w,g,receipt,fmt="xlsx")
        self.assertEqual(name,"AWQM-offline-comparison.xlsx")
        with ZipFile(BytesIO(result)) as book:
            self.assertFalse(any("externalLink" in f or "vbaProject" in f for f in book.namelist()))
            for n in range(1,4):
                self.assertIsNone(ET.fromstring(book.read(f"xl/worksheets/sheet{n}.xml")).find(".//{*}f"))
        latest=w.confirm_comparison(**dict(args,after_start=at(2),after_end=at(3)))["receipt"]
        with self.assertRaises(PackageError):
            render_comparison_report(w,g,receipt,fmt="html")
        w.open(data,password="히든")
        with self.assertRaises(PackageError):
            render_comparison_report(w,g,latest,fmt="html")
