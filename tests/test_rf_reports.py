from io import BytesIO
import unittest
from xml.etree import ElementTree as ET
from zipfile import ZipFile

from awqm.rf_metrics import rankings
from awqm.rf_reports import SHEET, html_report, xlsx_report
from test_rf_cluster_analysis import row


class ReportTests(unittest.TestCase):
    def test_html_and_workbook_match_authorized_rankings(self):
        state=rankings([row("utilization",87,100),row("clients",0,100),
                        row("utilization",99,100,group="B",radio="b:3",controller="B2")],
                       group="A",start=0,end=110)
        display={"a:1":"=<sample>","b:3":"foreign"}
        args=dict(label="팀 <A>",coverage={"members":4,"observed_members":3},show_radios=display)
        html=html_report(state,**args).decode()
        self.assertIn("=&lt;sample&gt;",html)
        self.assertIn("<td>87</td>",html)
        self.assertIn("<td>0</td>",html)
        self.assertNotIn("foreign",html)
        ns={"x":SHEET}
        with ZipFile(BytesIO(xlsx_report(state,**args))) as z:
            self.assertIsNone(z.testzip())
            for i,value in ((2,"87"),(3,"0")):
                sheet=ET.fromstring(z.read(f"xl/worksheets/sheet{i}.xml"))
                self.assertEqual(sheet.find(".//x:c[@r='A2']/x:is/x:t",ns).text,"=<sample>")
                self.assertEqual(sheet.find(".//x:c[@r='E2']/x:v",ns).text,value)
                self.assertEqual(sheet.find(".//x:c[@r='F2']",ns).get("s"),"1")
                self.assertIsNone(sheet.find(".//x:f",ns))
