"""Desktop AP comparisons must reflect the same raw observation and identity."""
from contextlib import closing
import csv
from dataclasses import replace
import json
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from awqm.diagnostic_view import DiagnosticView
from awqm.manual_history_plan import PlanRejected
from awqm.manual_history_raw_review import _raw_rows
from awqm.manual_investigation import manual_investigation_csv, manual_investigation_html, run_manual_investigation
from awqm.model import Radio
from awqm.storage import Store, day_for


class HistoryCountBasis(TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.store = self.enterContext(Store(self.root))
        self.at = 1_700_050_000
        ap = "site:02:00:00:00:09:01"
        self.radio = Radio(ap+":0", ap, "current", "WLC-1", "5GHz", 44, self.at, 88, 2, -95, 12,
                           source="aos8-cli-unvalidated", client_count_basis="radio_summary")
        self.path = self.store._raw_path(day_for(self.at))

    def report(self, *, now=None, source="desktop"):
        view = DiagnosticView(self.store, lambda: now or self.at)
        view.publish({"registered_controllers":["WLC-1"]}, [(self.radio.radio_id, now or self.at)])
        return run_manual_investigation(view, target_kind="wlc", target_id="WLC-1", source=source,
                                        start=self.at-60, end=self.at+60, report_at=self.at)

    def test_known_zero_missing_and_fallback_in_same_query(self):
        self.store.save_batch([
            replace(self.radio, clients=0, observed_at=self.at-5),
            replace(self.radio, client_count_basis="active_fallback"),
            replace(self.radio, clients=None, observed_at=self.at+5),
        ])
        result = self.report(now=self.at+5)
        row = result["findings"][0]
        before, at, after = row["report_samples"]
        self.assertEqual(before["clients"], 0)
        self.assertTrue(at["client_count_unconfirmed"])
        self.assertNotIn("clients", at)
        for point in (after, row["recent"]):
            self.assertNotIn("clients", point)
            self.assertNotIn("client_count_unconfirmed", point)
        exported = csv.reader(manual_investigation_csv(result).decode("utf-8-sig").splitlines())
        self.assertEqual([r[6] for r in exported if r[3:4] in (["발생 전"],["발생 시각"],["발생 후"])],
                         ["0","확인 불가","미측정"])
        self.assertIn("<td>확인 불가</td>", manual_investigation_html(result).decode())
        for point in self.report(source="service")["findings"][0]["report_samples"]:
            self.assertNotIn("clients", point)
            self.assertNotIn("client_count_unconfirmed", point)

    def test_recover_existing_raw_preserves_receipts_and_never_upgrades_missing_evidence(self):
        with patch.object(self.store, "_recover_latest_chunk", side_effect=RuntimeError("interrupted")):
            with self.assertRaisesRegex(RuntimeError,"interrupted"):
                self.store.save(self.radio)
        self.assertEqual(self.store.recover(), 1)
        self.assertFalse(self.store.save(self.radio))
        row = self.report()["findings"][0]
        self.assertEqual([r["clients"] for r in [*row["report_samples"], row["recent"]]], [12,12])
        with closing(sqlite3.connect(self.path)) as db, db:
            self.assertEqual(list(_raw_rows(db))[0][3], 1)
            db.execute("UPDATE radio_raw SET payload=payload||' '")
            with self.assertRaises(PlanRejected):
                list(_raw_rows(db))
        for legacy in (False,True):
            if legacy:
                with closing(sqlite3.connect(self.path)) as db, db:
                    db.execute("DROP TABLE radio_client_basis_v1")
                    self.assertEqual(len(list(_raw_rows(db))[0]), 3)
            row = self.report()["findings"][0]
            for point in [*row["report_samples"], row["recent"]]:
                self.assertNotIn("clients", point)
                self.assertTrue(point["client_count_unconfirmed"])

    def test_name_and_count_stay_with_authorized_physical_sample_after_restart(self):
        with patch.object(self.store, "recover", side_effect=RuntimeError("staged")):
            with self.assertRaisesRegex(RuntimeError,"staged"):
                self.store.save(replace(self.radio, ap_name="<old>", client_count_basis="active_fallback"))
        self.store.close()
        self.store = self.enterContext(Store(self.root))
        self.store.save_batch([
            replace(self.radio, observed_at=self.at-1, controller="WLC-2", ap_name="outside"),
            replace(self.radio, observed_at=self.at+1, ap_id="site:02:00:00:00:09:02", ap_name="foreign"),
            replace(self.radio, observed_at=self.at+90, clients=0),
        ])
        result = self.report(now=self.at+90)
        row = result["findings"][0]
        self.assertEqual(row["previous_ap_names"], ["<old>"])
        self.assertEqual(row["recent"]["clients"], 0)
        self.assertEqual(row["metric_peaks"]["utilization"]["ap_name"], "<old>")
        self.assertTrue(row["report_samples"][0]["client_count_unconfirmed"])
        self.assertEqual(row["report_samples"][0]["ap_name"], "<old>")
        self.assertNotIn("outside", json.dumps(result))
        self.assertNotIn("foreign", json.dumps(result))
        self.assertIn("당시 <old> · 현재 current", manual_investigation_csv(result).decode("utf-8-sig"))
        html = manual_investigation_html(result).decode()
        self.assertNotIn("<old>",html)
        self.assertIn("당시 &lt;old&gt; · 현재 current",html)
