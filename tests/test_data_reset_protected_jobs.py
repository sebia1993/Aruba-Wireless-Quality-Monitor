"""Exercise history reset against the actual protected service journal."""
from contextlib import closing
import sqlite3
from tempfile import TemporaryDirectory
import unittest

from awqm import data_reset_history
from awqm.durable_jobs import ProtectedJobs
from awqm.storage import Store
from awqm.uninstall_scope import ScopeUnsafe


COMMAND = "show ap debug client-table"


class ResetProtectedJobs(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.store = Store(temp.name, mode="diagnostic")
        self.queue = ProtectedJobs(self.store, "w1", 100)
        self.db = sqlite3.connect(self.store.root / "core.db")
        self.addCleanup(self.db.close)
        self.db.execute("PRAGMA foreign_keys=ON")

    def _rows(self):
        return tuple(self.db.execute("SELECT * FROM " + name + " ORDER BY 1,2").fetchall()
                     for name in ("protected_jobs", "protected_job_requests"))

    def test_only_terminal_automatic_jobs_with_no_manual_alias_are_removed(self):
        auto = self.queue.submit("auto-1", COMMAND, "AP1", 101)
        self.queue.submit("auto-duplicate", COMMAND, "AP1", 101)
        shared = self.queue.submit("auto-2", COMMAND, "AP2", 101)
        joined = self.queue.submit("manual-ref", COMMAND, "AP2", 101, receipt={"actor": "fixture"})
        self.assertEqual(joined.job_id, shared.job_id)
        manual = self.queue.submit("manual-other", COMMAND, "AP3", 101, receipt={"actor": "fixture"})
        for job in (auto, shared, manual):
            self.queue.cancel(job.job_id, 102)
        before = self._rows()
        self.db.execute("BEGIN IMMEDIATE")
        data_reset_history.clear_protected_job_history(self.db)
        self.assertEqual(self._rows(), (
            [row for row in before[0] if row[1] != auto.job_id],
            [row for row in before[1] if row[2] != auto.job_id],
        ))
        self.db.commit()
        restored = ProtectedJobs(self.store, "w1", 103)
        self.assertIsNone(restored.by_request("auto-1"))
        self.assertEqual(restored.by_request("manual-ref").job_id, shared.job_id)
        self.assertEqual(restored.by_request("manual-other").job_id, manual.job_id)
        self.assertEqual(restored.pending(103), [])

    def test_active_record_in_another_scope_blocks_all_cleanup(self):
        auto = self.queue.submit("auto-1", COMMAND, "AP1", 101)
        self.queue.cancel(auto.job_id, 102)
        other = ProtectedJobs(self.store, "w2", 103)
        other.submit("manual-ref", COMMAND, "AP2", 104)
        before = self._rows()
        self.db.execute("BEGIN IMMEDIATE")
        with self.assertRaises(ScopeUnsafe):
            data_reset_history.clear_protected_job_history(self.db)
        self.assertEqual(self._rows(), before)
        self.db.rollback()

    def test_trigger_and_orphan_block_cleanup_and_caller_can_rollback(self):
        auto = self.queue.submit("auto-1", COMMAND, "AP1", 101)
        self.queue.cancel(auto.job_id, 102)
        before = self._rows()
        for sql in (
            "CREATE TEMP TRIGGER unexpected AFTER DELETE ON main.protected_jobs BEGIN SELECT 1; END",
            "UPDATE protected_job_requests SET job='missing'",
        ):
            with self.subTest(sql=sql):
                self.db.execute("BEGIN IMMEDIATE")
                self.db.execute(sql)
                with self.assertRaises(ScopeUnsafe):
                    data_reset_history.clear_protected_job_history(self.db)
                self.db.rollback()
                self.assertEqual(self._rows(), before)
        self.db.execute("BEGIN IMMEDIATE")
        data_reset_history.clear_protected_job_history(self.db)
        self.assertEqual(self._rows(), ([], []))
        self.db.rollback()
        self.assertEqual(self._rows(), before)

    def test_uninitialized_journal_is_not_created(self):
        with TemporaryDirectory() as root:
            store = Store(root, mode="diagnostic")
            with closing(sqlite3.connect(store.root / "core.db")) as db:
                db.execute("PRAGMA foreign_keys=ON")
                db.execute("BEGIN IMMEDIATE")
                data_reset_history.clear_protected_job_history(db)
                self.assertIsNone(db.execute("SELECT 1 FROM sqlite_schema WHERE name='protected_jobs'").fetchone())
