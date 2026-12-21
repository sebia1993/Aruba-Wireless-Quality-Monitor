"""A persisted staging seal must not permit replay or retire startup fencing."""
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from awqm import data_reset_journal as journal
from awqm.data_reset import Mode, preview
from awqm.data_reset_fence import RecoveryRequired, require_startup_clear


@unittest.skipUnless(os.name == "posix", "requires POSIX file descriptor guards")
class TestStageSeal(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory())).resolve() / "AWQM" / "desktop"
        self.root.mkdir(parents=True, mode=0o700)
        self.source = self.root / "devices.sqlite3"
        self.source.write_bytes(b"old fixture")
        self.plan = preview(self.root, "desktop", Mode.HISTORY)
        self.intent = journal.prepare_intent(self.plan, backup=False)
        stage = self.root / (".awqm-reset-stage-" + self.intent.id)
        stage.mkdir(mode=0o700)
        self.replacement = stage / "0001.sqlite"
        self.replacement.write_bytes(b"new fixture")
        self.replacement.chmod(0o600)
        self.receipts = journal.capture_stage_receipts(self.plan, self.intent)
        self.seal = self.root / (".awqm-reset-seal-" + self.intent.id)

    def read(self):
        return journal.verify_stage_seal(self.plan, self.intent)

    def write(self):
        journal.seal_stage(self.plan, self.intent, self.receipts)

    def test_restart_like_read_requires_complete_matching_private_seal(self):
        with self.assertRaises(RecoveryRequired):
            self.read()
        self.write()
        self.assertEqual(self.read(), self.receipts)
        self.assertEqual(self.seal.stat().st_mode & 0o777, 0o600)
        with self.assertRaises(RecoveryRequired):
            self.write()
        with self.assertRaises(RecoveryRequired):
            require_startup_clear(self.root)

    def test_same_size_changes_or_torn_seal_do_not_pass(self):
        self.write()
        good = self.seal.read_bytes()
        self.seal.write_bytes(good[:-1])
        with self.assertRaises(RecoveryRequired):
            self.read()
        self.seal.write_bytes(good)
        self.replacement.write_bytes(b"NEW fixture")
        with self.assertRaises(RecoveryRequired):
            self.read()
        self.assertEqual(self.source.read_bytes(), b"old fixture")

    def test_flush_error_preserves_fence(self):
        with patch.object(journal.os, "fsync", side_effect=OSError("fixture flush error")):
            with self.assertRaises(RecoveryRequired):
                self.write()
        with self.assertRaises(RecoveryRequired):
            require_startup_clear(self.root)
        self.assertEqual(self.source.read_bytes(), b"old fixture")

    def test_symlink_and_public_seal_not_admitted(self):
        self.write()
        self.seal.chmod(0o644)
        with self.assertRaises(RecoveryRequired):
            self.read()
        self.seal.unlink()
        original = self.source.read_bytes()
        self.seal.symlink_to(self.source)
        with self.assertRaises(RecoveryRequired):
            self.read()
        self.assertEqual(self.source.read_bytes(), original)
