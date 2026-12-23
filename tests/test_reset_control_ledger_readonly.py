"""Destructive reset admission must not itself change the reviewed SQLite inventory."""
import sqlite3
from contextlib import nullcontext
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from awqm.control_ledger import ControlRestoreBlocked, settings_restore_guard
from awqm.data_reset import Mode, preview


class StrictResetLedgerReadOnly(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory())).resolve() / "AWQM" / "desktop"
        self.path = self.root / "control" / "control-ledger.db"
        self.path.parent.mkdir(parents=True)
        # Emulate the Windows global mutex without a POSIX lock file.
        self.enterContext(patch("awqm.control_ledger.cross_session_mutex", return_value=nullcontext()))
        with sqlite3.connect(self.path) as db:
            db.executescript(
                "PRAGMA journal_mode=WAL; CREATE TABLE control_locks(a);"
                "CREATE TABLE control_actions(state); CREATE TABLE control_meta(key,value);"
            )
        db.close()

    def test_clean_checkpointed_wal_mode_never_creates_sidecars_or_changes_plan(self):
        before = preview(self.root, "desktop", Mode.FULL)
        self.assertFalse(Path(str(self.path) + "-wal").exists())
        self.assertFalse(Path(str(self.path) + "-shm").exists())
        for _ in range(2):
            with settings_restore_guard(self.root, strict_global=True):
                self.assertEqual(preview(self.root, "desktop", Mode.FULL), before)
        self.assertEqual(preview(self.root, "desktop", Mode.FULL), before)

    def test_unmerged_wal_cannot_hide_an_unconfirmed_control_action(self):
        db = sqlite3.connect(self.path)
        try:
            db.execute("INSERT INTO control_actions VALUES('OUTCOME_UNCONFIRMED')")
            db.commit()
            self.assertGreater(Path(str(self.path) + "-wal").stat().st_size, 0)
            before = preview(self.root, "desktop", Mode.FULL)
            with self.assertRaises(ControlRestoreBlocked):
                with settings_restore_guard(self.root, strict_global=True):
                    self.fail("current control state was not proven safe")
            self.assertEqual(preview(self.root, "desktop", Mode.FULL), before)
        finally:
            db.close()

    def test_checkpointed_unconfirmed_control_action_remains_blocked(self):
        with sqlite3.connect(self.path) as db:
            db.execute("INSERT INTO control_actions VALUES('SENDING')")
        db.close()
        before = preview(self.root, "desktop", Mode.FULL)
        with self.assertRaises(ControlRestoreBlocked):
            with settings_restore_guard(self.root, strict_global=True):
                self.fail("current control state was not proven safe")
        self.assertEqual(preview(self.root, "desktop", Mode.FULL), before)

    def test_nonempty_rollback_journal_is_never_bypassed(self):
        journal = Path(str(self.path) + "-journal")
        journal.write_bytes(b"unresolved synthetic rollback journal")
        before = preview(self.root, "desktop", Mode.FULL)
        with self.assertRaises(ControlRestoreBlocked):
            with settings_restore_guard(self.root, strict_global=True):
                self.fail("pending rollback was ignored")
        self.assertEqual(preview(self.root, "desktop", Mode.FULL), before)

    def test_missing_base_with_orphan_recovery_log_is_not_an_empty_ledger(self):
        self.path.unlink()
        wal=Path(str(self.path) + "-wal")
        wal.write_bytes(b"orphan synthetic transaction")
        before=preview(self.root, "desktop", Mode.FULL)
        with self.assertRaises(ControlRestoreBlocked):
            with settings_restore_guard(self.root, strict_global=True):
                self.fail("orphan recovery log was ignored")
        self.assertEqual(preview(self.root, "desktop", Mode.FULL), before)
