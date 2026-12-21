"""The common offline stage never commits partial mixed-store changes."""
from contextlib import closing
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import unittest

from awqm.ap_focus_history import APFocusHistory
from awqm.data_reset import Mode, StalePlan, preview
from awqm import data_reset_stage
from awqm.storage import Store
from awqm.uninstall_scope import ScopeUnsafe


class StagedHistory(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = (Path(temp.name) / "AWQM" / "desktop").resolve()
        data = self.root / "data"
        with closing(Store(data, recover=False)):
            pass
        APFocusHistory(data / "ap-focus.db", lambda: 100)
        self.core = self.connect(data / "core.db")
        self.focus = self.connect(data / "ap-focus.db")
        self.core.execute("INSERT INTO latest VALUES ('fixture',1,'{}','ok')")
        self.core.execute("INSERT INTO metadata VALUES ('operator-setting','keep')")
        for ident in (1, 2):
            self.focus.execute("""INSERT INTO episode(id,fingerprint,label,location,band,started,
                provider_generation,provider_epoch,final_down,final_up,final_at)
                VALUES (?,?,?,?,?,42,2,'epoch',1.0,2.0,88)""",
                (ident, f"fixture-{ident}", f"AP-{ident}", "example", "5GHz"))
        self.focus.execute("INSERT INTO note(episode_id,text,impact,created) "
                           "VALUES (1,'operator note','unknown',50)")
        self.core.commit()
        self.focus.commit()
        self.db = {"data/core.db":self.core, "data/ap-focus.db":self.focus}

    def connect(self, path):
        db = sqlite3.connect(path)
        self.addCleanup(db.close)
        db.execute("PRAGMA foreign_keys=ON")
        return db

    def approve_and_lock(self):
        plan = preview(self.root, "desktop", Mode.HISTORY)
        for db in self.db.values():
            db.execute("BEGIN IMMEDIATE")
        return plan

    def test_stage_all_known_partitions_leaves_actual_commit_to_caller(self):
        plan = self.approve_and_lock()
        self.assertEqual(data_reset_stage.stage_mixed_history(plan, self.db), 2)
        self.assertFalse(self.core.execute("SELECT 1 FROM latest").fetchone())
        self.assertEqual(self.core.execute("SELECT value FROM metadata WHERE key='operator-setting'").fetchone(),
                         ("keep",))
        self.assertEqual(self.focus.execute("SELECT id,final_down FROM episode").fetchall(), [(1,None)])
        self.assertEqual(self.focus.execute("SELECT text FROM note").fetchone(), ("operator note",))
        # Opening a separate read connection cannot observe staged work.
        with closing(sqlite3.connect(self.root / "data/core.db")) as reader:
            self.assertEqual(reader.execute("SELECT COUNT(*) FROM latest").fetchone(), (1,))
        self.core.rollback()
        self.focus.rollback()
        self.assertEqual(self.core.execute("SELECT COUNT(*) FROM latest").fetchone(), (1,))
        self.assertEqual(self.focus.execute("SELECT COUNT(*) FROM episode").fetchone(), (2,))

    def test_late_schema_failure_rolls_back_earlier_staged_store_only(self):
        self.focus.execute("CREATE TRIGGER unexpected AFTER DELETE ON episode BEGIN DELETE FROM note; END")
        self.focus.commit()
        plan = self.approve_and_lock()
        # An unrelated preexisting caller change remains, proving rollback is
        # to this stage, not a commitment to mutate or roll back the caller.
        self.core.execute("UPDATE metadata SET value='staged-before' WHERE key='operator-setting'")
        with self.assertRaises(ScopeUnsafe):
            data_reset_stage.stage_mixed_history(plan, self.db)
        self.assertEqual(self.core.execute("SELECT COUNT(*) FROM latest").fetchone(), (1,))
        self.assertEqual(self.core.execute("SELECT value FROM metadata WHERE key='operator-setting'").fetchone(),
                         ("staged-before",))
        self.assertEqual(self.focus.execute("SELECT COUNT(*) FROM episode").fetchone(), (2,))
        self.assertTrue(all(c.in_transaction for c in self.db.values()))

    def test_future_core_table_and_wrong_path_fail_without_any_stage(self):
        self.core.execute("CREATE TABLE future_telemetry(id TEXT)")
        self.core.commit()
        plan = self.approve_and_lock()
        with self.assertRaises(ScopeUnsafe):
            data_reset_stage.stage_mixed_history(plan, self.db)
        self.assertEqual(self.core.execute("SELECT COUNT(*) FROM latest").fetchone(), (1,))
        other = self.connect(self.root/"other.db")
        other.execute("BEGIN IMMEDIATE")
        with self.assertRaises(StalePlan):
            data_reset_stage.stage_mixed_history(plan, {**self.db, "data/ap-focus.db":other})
        with self.assertRaises(StalePlan):
            data_reset_stage.stage_mixed_history(plan, {"data/core.db":self.core})

    def test_new_file_at_confirmed_name_and_missing_transaction_are_rejected(self):
        plan = self.approve_and_lock()
        self.focus.rollback()
        with self.assertRaises(ScopeUnsafe):
            data_reset_stage.stage_mixed_history(plan, self.db)
        self.focus.close()
        path = self.root / "data/ap-focus.db"
        path.rename(path.with_suffix(".old"))
        APFocusHistory(path, lambda: 200)
        new_focus = self.connect(path)
        new_focus.execute("BEGIN IMMEDIATE")
        with self.assertRaises(StalePlan):
            data_reset_stage.stage_mixed_history(plan, {**self.db,"data/ap-focus.db":new_focus})

    def test_third_real_store_active_investigation_blocks_all_until_closed(self):
        from awqm.hang_investigation import HangInvestigationManager
        manager = HangInvestigationManager(self.root, clock=lambda: 100)
        report = manager.register_manual_report(
            physical_ap_id="fixture-ap", ap_name="fixture-ap", owner_wlc_id="fixture",
            note="operator report", actor="operator",
        )
        job = manager.approve_and_queue(
            report["incident_id"], physical_ap_id="fixture-ap", ap_name="fixture-ap",
            owner_wlc_id="fixture", idempotency_key="fixture-request", actor="operator",
        )
        investigation = self.connect(manager.db_path)
        self.db["data/hang-investigations.sqlite3"] = investigation
        plan = self.approve_and_lock()
        with self.assertRaises(ScopeUnsafe):
            data_reset_stage.stage_mixed_history(plan, self.db)
        self.assertTrue(self.core.execute("SELECT 1 FROM latest").fetchone())
        self.assertEqual(self.focus.execute("SELECT COUNT(*) FROM episode").fetchone(), (2,))
        for db in self.db.values():
            db.rollback()
        manager.complete_investigation(job["job_id"], result={"raw":"synthetic observation"})
        plan = self.approve_and_lock()
        self.assertEqual(data_reset_stage.stage_mixed_history(plan, self.db), 3)
        self.assertFalse(investigation.execute("SELECT 1 FROM hang_investigations").fetchone())
        records = investigation.execute("SELECT payload FROM reset_hang_investigation_archive").fetchall()
        self.assertTrue(any("operator report" in r[0] for r in records))
        self.assertTrue(all("synthetic observation" not in r[0] for r in records))
