from contextlib import closing
import json
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import unittest

from awqm import data_reset_history
from awqm.hang_investigation import HangInvestigationManager
from awqm.uninstall_scope import ScopeUnsafe


class HangInvestigationReset(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        root = Path(folder.name)
        self.manager = HangInvestigationManager(root, clock=lambda: 1000)
        self.path = self.manager.db_path
        self.db = sqlite3.connect(self.path)
        self.addCleanup(self.db.close)
        self.db.execute("PRAGMA foreign_keys=ON")

    def auto(self, ap, **kwargs):
        return self.manager.record_auto_candidate(physical_ap_id=ap, ap_name=ap,
                                                  owner_wlc_id="fixture", **kwargs)[0]

    def approval(self, inc, key):
        return self.manager.approve_and_queue(inc["incident_id"], physical_ap_id=inc["physical_ap_id"],
                                              ap_name=inc["ap_name"], owner_wlc_id="fixture",
                                              idempotency_key=key, actor="operator-fixture")

    def test_automatic_evidence_removed_while_manual_notes_actions_and_receipts_remain(self):
        auto = self.auto("AP-A", symptom_type="comm_stall", evidence={"raw":"private-auto"})
        self.auto("AP-B", evidence={"raw":"other-observation"})
        man = self.manager.register_manual_report(physical_ap_id="AP-A", ap_name="AP-A",
                owner_wlc_id="fixture", note="checked by operator", actor="operator-fixture")
        self.assertEqual(man["incident_id"], auto["incident_id"])
        job = self.approval(man, "retry-once")
        self.manager.complete_investigation(job["job_id"], result={"raw":"private-collected"})
        self.manager.record_recovery(man["incident_id"])
        self.db.execute("BEGIN IMMEDIATE")
        data_reset_history.clear_hang_investigation_history(self.db)
        self.db.commit()
        self.assertIsNone(self.manager.get_incident(auto["incident_id"]))
        self.assertEqual(self.manager.list_investigations(), [])
        records = self.db.execute("SELECT kind,payload FROM reset_hang_investigation_archive").fetchall()
        self.assertEqual({kind for kind,_ in records}, {"incident","approval"})
        records = {kind:json.loads(value) for kind,value in records}
        self.assertEqual(records["incident"]["manual_reports"][0]["note"], "checked by operator")
        self.assertEqual(records["incident"]["service_recovered_at"], 1000)
        self.assertEqual(records["approval"]["actor"], "operator-fixture")
        self.assertEqual(records["approval"]["state"], "COMPLETED")
        self.assertNotIn("private-auto",repr(records))
        self.assertNotIn("private-collected",repr(records))
        new = self.auto("AP-A")
        self.assertNotEqual(new["incident_id"], auto["incident_id"])
        with self.assertRaises(ValueError):
            self.approval(new, "retry-once")
        self.assertEqual(self.manager.list_investigations(), [])
        before = self.db.execute("SELECT * FROM reset_hang_investigation_archive ORDER BY kind").fetchall()
        self.db.execute("BEGIN IMMEDIATE")
        data_reset_history.clear_hang_investigation_history(self.db)
        self.db.commit()
        self.assertEqual(self.db.execute(
            "SELECT * FROM reset_hang_investigation_archive ORDER BY kind").fetchall(), before)

    def test_active_job_and_corrupt_report_evidence_block_without_partial_archive(self):
        inc = self.auto("AP-C")
        job = self.approval(inc, "unused")
        self.db.execute("BEGIN IMMEDIATE")
        with self.assertRaises(ScopeUnsafe):
            data_reset_history.clear_hang_investigation_history(self.db)
        self.db.rollback()
        self.assertIsNotNone(self.manager.get_incident(inc["incident_id"]))
        self.manager.cancel_investigation(job["job_id"])
        with closing(sqlite3.connect(self.path)) as other, other:
            other.execute("UPDATE hang_incidents_v15 SET evidence_json=?", ('{"manual_reports":false}',))
        self.db.execute("BEGIN IMMEDIATE")
        with self.assertRaises(ScopeUnsafe):
            data_reset_history.clear_hang_investigation_history(self.db)
        self.db.rollback()
        self.assertIsNone(self.db.execute(
            "SELECT 1 FROM sqlite_schema WHERE name='reset_hang_investigation_archive'").fetchone())
