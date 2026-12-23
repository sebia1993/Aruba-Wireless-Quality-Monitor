"""The actual core schema must preserve settings when raw state is reset."""
from contextlib import closing
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import unittest

from awqm import data_reset_history
from awqm.quality_ledger import QualityLedger
from awqm.storage import Store
from awqm.uninstall_scope import ScopeUnsafe


class CoreMixedLedger(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        with closing(Store(root, recover=False)) as store:
            QualityLedger(store)
        db = sqlite3.connect(root / "core.db")
        self.db = db
        self.addCleanup(db.close)
        db.execute("PRAGMA foreign_keys=ON")
        db.executemany("INSERT INTO metadata VALUES(?,?)",
                       [("ap_stability_policy", '{"enabled":true}'), ("operator_marker", "keep")])
        db.execute("INSERT INTO latest VALUES('fixture',1,'{}','OK')")
        db.execute("INSERT INTO pending VALUES('fixture',2,'{}','20260101')")
        db.execute("INSERT INTO radio_client_provenance_v1 VALUES('fixture',1,'fixture')")
        db.execute("INSERT INTO aggregate_manifest(day,revision) VALUES('20260101',1)")
        db.execute("INSERT INTO radio_quality_latest VALUES('fixture',1,'ok','test','{}',1)")
        db.execute("INSERT INTO radio_quality_events VALUES('fixture',1,'ok','test','OK',1)")
        db.commit()

    def test_history_is_cleared_and_metadata_is_preserved_in_caller_transaction(self):
        db = self.db
        original = db.execute("SELECT * FROM metadata ORDER BY key").fetchall()
        db.execute("BEGIN IMMEDIATE")
        clear = getattr(data_reset_history, "clear_core_radio_history", None)
        self.assertTrue(callable(clear), "core Radio history classification is not implemented")
        clear(db)
        clear(db)
        for table in ("latest", "pending", "radio_client_provenance_v1", "aggregate_manifest",
                      "radio_quality_latest", "radio_quality_events"):
            self.assertEqual(db.execute(f"SELECT COUNT(*) FROM {table}").fetchone(), (0,), table)
        self.assertEqual(db.execute("SELECT * FROM metadata ORDER BY key").fetchall(), original)
        db.rollback()
        self.assertEqual(db.execute("SELECT radio_id FROM latest").fetchall(), [("fixture",)])

    def test_unrecognized_column_blocks_before_any_rows_are_removed(self):
        db = self.db
        db.execute("ALTER TABLE pending ADD COLUMN author_comment TEXT")
        db.execute("BEGIN IMMEDIATE")
        with self.assertRaises(ScopeUnsafe):
            data_reset_history.clear_core_radio_history(db)
        self.assertEqual(db.execute("SELECT COUNT(*) FROM latest").fetchone(), (1,))
        self.assertEqual(db.execute("SELECT COUNT(*) FROM pending").fetchone(), (1,))

    def test_unknown_dependent_table_cannot_cascade_the_users_notes(self):
        db = self.db
        db.execute("CREATE TABLE future_notes(id TEXT REFERENCES latest(radio_id) ON DELETE CASCADE)")
        db.execute("INSERT INTO future_notes VALUES('fixture')")
        db.commit()
        db.execute("BEGIN IMMEDIATE")
        with self.assertRaises(ScopeUnsafe):
            data_reset_history.clear_core_radio_history(db)
        self.assertEqual(db.execute("SELECT id FROM future_notes").fetchall(), [("fixture",)])
        self.assertEqual(db.execute("SELECT COUNT(*) FROM latest").fetchone(), (1,))

    def test_unreviewed_trigger_on_late_target_prevents_earlier_delete(self):
        db = self.db
        db.execute("""CREATE TEMP TRIGGER future AFTER DELETE ON main.pending
                   BEGIN DELETE FROM metadata; END""")
        db.execute("BEGIN IMMEDIATE")
        with self.assertRaises(ScopeUnsafe):
            data_reset_history.clear_core_radio_history(db)
        self.assertEqual(db.execute("SELECT COUNT(*) FROM latest").fetchone(), (1,))
        self.assertEqual(db.execute("SELECT value FROM metadata WHERE key='operator_marker'").fetchone(),
                         ("keep",))
