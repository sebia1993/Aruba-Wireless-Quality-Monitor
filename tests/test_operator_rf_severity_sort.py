import tempfile
import unittest
from pathlib import Path

from awqm.diagnostic_view import DiagnosticView
from awqm.model import Radio
from awqm.observations_view import summarize_aps
from awqm.storage import Store


class OperatorRFSeveritySortTests(unittest.TestCase):
    def setUp(self):
        self.now = 2000
        root = self.enterContext(tempfile.TemporaryDirectory())
        store = Store(Path(root), mode="diagnostic")
        self.view = DiagnosticView(store, lambda: self.now)
        for i, (name, utilization, interference, noise, clients) in enumerate([
            ("A-unknown", 0, None, None, 0),
            ("B-good", 29, 0, -98, 2),
            ("C-watch", 60, 1, -98, 14),
            ("D-busy", 31, 30, -98, 4),
        ], 1):
            ap = f"fixture:02:00:00:00:00:{i:02x}"
            store.save(Radio(ap + ":0", ap, name, "WLC-1", "5GHz", 44,
                             self.now, utilization, interference, noise, clients,
                             source="aos8-cli-unvalidated"))
        pipe = {"connected": True, "generation": 1, "commands": {"show ap radio-summary": {
            "status": "success", "last_success_at": self.now, "last_success_generation": 1,
            "sample_interval": 60, "scheduled_interval": 60}}}
        self.view.publish({"radio_observation": {"controllers": {"WLC-1": {
            "pipeline": pipe, "strict_fresh": True, "last_db_commit_at": self.now, "identified_count": 4}}}},
            current=[])

    def rows(self, kind, **filters):
        return (self.view.page(**filters) if kind == "radio" else
                summarize_aps(self.view, source="service", **filters))["rows"]

    def test_severity_before_paging_and_explicit_alternatives(self):
        for kind in ("radio", "ap"):
            with self.subTest(kind=kind):
                self.assertEqual([r["ap_name"] for r in self.rows(kind, sort="severity")],
                                 ["D-busy", "C-watch", "B-good", "A-unknown"])
                self.assertEqual(self.rows(kind, sort="severity", size=1)[0]["ap_name"], "D-busy")
                self.assertEqual(self.rows(kind, sort="utilization", size=1)[0]["ap_name"], "C-watch")
                self.assertEqual(self.rows(kind, sort="name", size=1)[0]["ap_name"], "A-unknown")
                self.assertEqual(self.rows(kind, sort="severity", band="2.4GHz"), [])

    def test_stale_and_maintenance_do_not_rank_as_current_exceptions(self):
        muted = self.rows("ap", sort="name")[-1]["maintenance_id"]
        for kind in ("radio", "ap"):
            self.assertEqual([r["ap_name"] for r in self.rows(kind, sort="severity", maintenance=muted)],
                             ["C-watch", "B-good", "A-unknown", "D-busy"])
        self.now += 21
        for kind in ("radio", "ap"):
            self.assertEqual(self.rows(kind, sort="severity", size=1)[0]["ap_name"], "A-unknown")
