import tempfile,unittest,csv,io
from awqm.diagnostic_view import DiagnosticView
from awqm.reporting import csv_report,html_report,cell
from awqm.storage import Store
from awqm.model import Radio

class ReportTests(unittest.TestCase):
    def test_history_export(self):
        with tempfile.TemporaryDirectory() as root:
            s=Store(root)
            s.save_batch([Radio("id","ap","=FORMULA","w","5GHz",44,1000,90,5,-94,source="aos8-cli-unvalidated"),
                          Radio("id","ap","<script>alert(1)</script>","w","5GHz",44,1060,None,5,-94,source="aos8-cli-unvalidated")])
            view=DiagnosticView(s,lambda:1100,key=b"test")
            view.publish({},[])
            token=view.token("id")
            r=view.history(token,900,1100)
            self.assertEqual(r["count"],2)
            self.assertFalse(r["field_validated"])
            self.assertIsNone(r["rows"][1]["utilization"])
            data=list(csv.reader(io.StringIO(csv_report(r).decode("utf-8-sig"))))
            self.assertIn("'=FORMULA",data[1])
            self.assertIn("-94",data[1])
            self.assertNotIn("<script>",html_report(r).decode())
            self.assertIn("&lt;script&gt;",html_report(r).decode())
            self.assertEqual(cell("  =1"),"'  =1")
            with self.assertRaises(ValueError):view.history(token,0,8*86400)
            with self.assertRaises(ValueError):view.history(view.token("unknown"),900,1100)
            self.assertEqual(view.history(token,0,100)["count"],0)
    def test_reject_demo_report(self):
        for export in (csv_report,html_report):
            with self.assertRaisesRegex(ValueError,"diagnostic history required"):
                export({"mode":"demo"})
