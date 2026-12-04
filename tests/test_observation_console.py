import csv
import io
import tempfile
import unittest
from pathlib import Path

from awqm.diagnostic_exports import prepare_export
from awqm.diagnostic_view import DiagnosticView
from awqm.model import Radio
from awqm.operations_queries import local_path, query_fields, read_query
from awqm.storage import Store


class ObservationConsoleTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        store = Store(Path(temporary.name), mode="diagnostic")
        self.view = DiagnosticView(store, lambda: 2000, key=b"fixture")
        rows = []
        for suffix, label, controller, band, channel, use, physical in [
            ("0", "=A", "WLC-1", "5GHz", 44, 20, 1), ("1", "alias", "WLC-1", "5GHz", 44, 35, 1),
            ("0", "B", "WLC-2", "5GHz", 44, 50, 2), ("0", "C", "WLC-1", "2.4GHz", 6, 90, 3),
        ]:
            ap = f"lab:02:00:00:00:00:{physical:02d}"
            rows.append(Radio(ap + ":" + suffix, ap, label, controller, band, channel, 2000,
                              use, 2, -93, source="aos8-cli-unvalidated"))
        store.save_batch(rows)
        self.view.publish({"coherent_controllers":2, "expected_controllers":2, "mapped_radios":4},
                          [(r.radio_id, r.observed_at) for r in rows])

    def test_scope_sort_before_paging_and_dedup_only_by_physical_identity(self):
        path = "/api/radios?q=&page=1&size=1&band=5GHz&controller=WLC-1&channel=44&sort=utilization"
        query = lambda address: read_query(local_path(address), self.view, lambda *a: None)[1]
        first = query(path)
        self.assertEqual((first["total"], first["rows"][0]["ap_name"]), (2, "alias"))
        self.assertEqual(query(path.replace("page=1", "page=2"))["rows"][0]["ap_name"], "=A")
        self.assertEqual(query(path + "&grain=ap")["total"], 1)
        self.assertEqual(query(path + "&freshness=stale_or_unconfirmed")["total"], 0)
        with self.assertRaises(ValueError):
            query(path.replace("channel=44", "channel=9999"))
        with self.assertRaises(ValueError):
            query(path.replace("size=1", "size=5000"))

    def test_authenticated_export_reuses_scope_order_and_escapes_spreadsheet_text(self):
        event, target, render = prepare_export(
            "/api/observed-radios.csv?q=&band=5GHz&controller=WLC-1&channel=44&sort=utilization",
            "operator", self.view, query_fields)
        self.assertEqual((event, target), ("export_csv", None))
        mime, filename, payload = render()
        self.assertEqual(filename, "awqm-observed-radios.csv")
        self.assertIn("text/csv", mime)
        rows = list(csv.DictReader(io.StringIO(payload.decode("utf-8-sig"))))
        self.assertEqual([r["AP"] for r in rows], ["alias", "'=A"])
        self.assertTrue(all(r["전체 일치 행"] == r["내보낸 행"] == "2" for r in rows))
        self.assertNotIn(b"02:00:", payload)

    def test_attention_scope_respects_current_attestation_and_excludes_resolved(self):
        for row, status in zip(self.view.rows, ("PERSISTENT", "WATCH", "RESOLVED", "DETECTED")):
            row.update(risk_status=status, approval_until=1999 if status=="WATCH" else 2050)
        result = self.view.page(risk_status="attention")
        self.assertEqual({r["risk_status"] for r in result["rows"]}, {"PERSISTENT", "DETECTED"})
        self.view.clock = lambda: 2060
        self.assertEqual(self.view.page(risk_status="attention")["total"], 0)
