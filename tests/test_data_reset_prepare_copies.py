"""Prepare a scrubbed replacement only, keeping every original unchanged."""
import os
from contextlib import closing
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import unittest

from awqm import data_reset_journal as journal
from awqm.data_reset import Mode, preview
from awqm.data_reset_fence import RecoveryRequired, require_startup_clear


@unittest.skipUnless(os.name == "posix", "rehearses POSIX descriptor-rooted staging")
class PreparedCopies(unittest.TestCase):
    def setup_plan(self, *, bad_schema=False):
        self.root = Path(self.enterContext(TemporaryDirectory())).resolve() / "AWQM" / "desktop"
        self.root.mkdir(parents=True, mode=0o700)
        self.db = self.root / "devices.sqlite3"
        with closing(sqlite3.connect(self.db)) as db:
            db.execute("CREATE TABLE profiles(id TEXT)")
            db.execute("INSERT INTO profiles VALUES('synthetic enrolled controller')")
            fields = "area,slot,host,lo" if bad_schema else "area,slot,host,lo,hi"
            db.execute("CREATE TABLE management_area_windows(" + fields + ")")
            db.execute("INSERT INTO management_area_windows VALUES("
                       + ",".join("42" for _ in fields.split(",")) + ")")
            db.commit()
        self.raw = self.db.read_bytes()
        self.plan = preview(self.root, "desktop", Mode.HISTORY)
        self.intent = journal.prepare_intent(self.plan, backup=False)
        self.stage = self.root / (".awqm-reset-stage-" + self.intent.id)

    def test_real_sqlite_copy_clears_history_but_preserves_profile_and_original(self):
        self.setup_plan()
        receipt = journal.prepare_history_copies(self.plan, self.intent)
        self.assertEqual(receipt, journal.verify_stage_seal(self.plan, self.intent))
        with closing(sqlite3.connect(self.stage / "0001.sqlite")) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM management_area_windows").fetchone(), (0,))
            self.assertEqual(db.execute("SELECT * FROM profiles").fetchall(),
                             [("synthetic enrolled controller",)])
        self.assertEqual(self.db.read_bytes(), self.raw)
        with self.assertRaises(RecoveryRequired):
            require_startup_clear(self.root)

    def test_failure_or_existing_stage_never_overwrites_original_or_restarts(self):
        self.setup_plan(bad_schema=True)
        with self.assertRaises(RecoveryRequired):
            journal.prepare_history_copies(self.plan, self.intent)
        with self.assertRaises(RecoveryRequired):
            journal.verify_stage_seal(self.plan, self.intent)
        contents = (self.stage / "0001.sqlite").read_bytes()
        with self.assertRaises(RecoveryRequired):
            journal.prepare_history_copies(self.plan, self.intent)
        self.assertEqual((self.stage / "0001.sqlite").read_bytes(), contents)
        self.assertEqual(self.db.read_bytes(), self.raw)
