"""Reset the automatic Hang ledger without losing a manual incident report."""
from contextlib import closing
import json
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import unittest

from awqm import data_reset_history
from awqm.hang_store import HangStore
from awqm.storage import Store
from awqm.uninstall_scope import ScopeUnsafe
from test_hang_store import AP, OTHER, sample


class HangCoreHistory(unittest.TestCase):
    def setUp(self):
        tmp=TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root=Path(tmp.name)
        with closing(Store(self.root,recover=False)) as store:
            hang=HangStore(store,clock=lambda:150)
            hang.record_observation(sample())
            hang.record_observation(sample(run="other",ap_key=OTHER))
            hang.operator_action(dict(request_id="manual-report",action_type="REPORT",ap_key=AP,
                                      symptom_type="DATA_STALL",note="synthetic operator note",
                                      last_ok_step="manual check",action_utc=101),actor="fixture")
        self.db=sqlite3.connect(self.root/"core.db")
        self.addCleanup(self.db.close)
        self.db.execute("PRAGMA foreign_keys=ON")
        self.db.execute("INSERT INTO hang_alert_cooldown VALUES('example',150)")
        self.db.commit()

    def archive(self):
        reset=getattr(data_reset_history,"clear_core_hang_history",None)
        self.assertTrue(callable(reset),"the mixed Hang archive partition is missing")
        reset(self.db)

    def test_archives_only_operator_data_and_explicitly_removes_automatic_evidence(self):
        db=self.db
        db.execute("BEGIN IMMEDIATE")
        self.archive()
        self.archive()
        kept=db.execute("SELECT kind,request_id,target,action,actor,note,details FROM reset_retained_actions").fetchall()
        self.assertEqual(len(kept),1)
        self.assertEqual(kept[0][:6],("hang","manual-report",AP,"REPORT","fixture","synthetic operator note"))
        details=json.loads(kept[0][6])
        self.assertEqual(details["last_ok_step"],"manual check")
        self.assertEqual(details["action_utc"],101.)
        self.assertNotIn("before",details)
        self.assertNotIn("after",details)
        for table in ("hang_events","hang_operator_actions","hang_ap_state","hang_incidents","hang_alert_cooldown"):
            self.assertEqual(db.execute(f"SELECT COUNT(*) FROM {table}").fetchone(),(0,),table)
        self.assertEqual(db.execute("PRAGMA foreign_key_check").fetchall(),[])
        db.rollback()
        self.assertEqual(db.execute("SELECT COUNT(*) FROM hang_incidents").fetchone(),(2,))
        self.assertEqual(db.execute("SELECT COUNT(*) FROM hang_operator_actions").fetchone(),(1,))

    def test_refuses_unknown_dependent_hang_ledger_without_archiving_or_removing_rows(self):
        db=self.db
        db.execute("""CREATE TABLE future_hang_notes(incident TEXT REFERENCES hang_incidents(incident_id)
                   ON DELETE CASCADE, note TEXT)""")
        db.execute("BEGIN IMMEDIATE")
        with self.assertRaises(ScopeUnsafe):
            self.archive()
        self.assertEqual(db.execute("SELECT COUNT(*) FROM hang_incidents").fetchone(),(2,))
        self.assertIsNone(db.execute("SELECT 1 FROM main.sqlite_schema WHERE name='reset_retained_actions'").fetchone())

    def test_late_retry_of_pre_reset_report_cannot_create_an_active_incident(self):
        self.db.execute("BEGIN IMMEDIATE")
        self.archive()
        self.db.commit()
        from awqm.hang_store import HangConflict
        with closing(Store(self.root,recover=False)) as store:
            hang=HangStore(store,clock=lambda:155)
            with self.assertRaises(HangConflict):
                hang.operator_action(dict(request_id="manual-report",action_type="REPORT",ap_key=AP,
                                          symptom_type="DATA_STALL",note="synthetic operator note",
                                          last_ok_step="manual check",action_utc=101),actor="fixture")
            self.assertEqual(hang.list_incidents(),[])
            new=hang.operator_action(dict(request_id="new-report",action_type="REPORT",ap_key=AP,
                                          symptom_type="DATA_STALL",action_utc=154),actor="fixture")
            self.assertEqual(len(hang.list_incidents()),1)
            self.assertTrue(new["incident_id"])
