"""Read-only stage verification must not trust a lookalike or a stale file."""
from pathlib import Path
from dataclasses import replace
import os
from tempfile import TemporaryDirectory
import unittest

from awqm import data_reset_journal as journal
from awqm.data_reset import Mode, preview
from awqm.data_reset_fence import RecoveryRequired


@unittest.skipUnless(os.name == "posix", "POSIX descriptor identity; Windows ACL not qualified")
class StageReceipts(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(TemporaryDirectory())).resolve()
        self.root = root / "AWQM" / "desktop"
        self.root.mkdir(parents=True, mode=0o700)
        self.source = self.root / "devices.sqlite3"
        self.source.write_bytes(b"old fixture")
        self.plan = preview(self.root, "desktop", Mode.HISTORY)
        self.intent = journal.prepare_intent(self.plan, backup=False)
        self.stage = self.root / (".awqm-reset-stage-" + self.intent.id)
        self.stage.mkdir(mode=0o700)
        self.replacement = self.stage / "0001.sqlite"
        self.replacement.write_bytes(b"new fixture")
        self.replacement.chmod(0o600)

    def capture(self):
        self.assertTrue(hasattr(journal, "capture_stage_receipts"), "stage has no verified receipt")
        return journal.capture_stage_receipts(self.plan, self.intent)

    def test_receipt_matches_exact_copy_and_leaves_original_untouched(self):
        receipts = self.capture()
        journal.verify_stage_receipts(self.plan, self.intent, receipts)
        self.assertEqual(self.source.read_bytes(), b"old fixture")
        self.assertEqual(self.replacement.read_bytes(), b"new fixture")
        self.assertNotIn(str(self.root), repr(receipts))
        self.assertNotIn("old fixture", repr(receipts))

    def test_extra_and_public_stage_entries_stop_before_use(self):
        receipts = self.capture()
        extra = self.stage / "extra"
        extra.write_text("not in staged set")
        with self.assertRaises(RecoveryRequired):
            journal.verify_stage_receipts(self.plan, self.intent, receipts)
        extra.unlink()
        self.stage.chmod(0o755)
        with self.assertRaises(RecoveryRequired):
            self.capture()

    def test_sidecar_or_another_operations_receipts_are_not_admitted(self):
        receipts = self.capture()
        with self.assertRaises(RecoveryRequired):
            journal.verify_stage_receipts(self.plan, self.intent, replace(
                receipts, intent=replace(self.intent, id="0"*32)))
        sidecar = self.source.with_name("devices.sqlite3-wal")
        sidecar.write_bytes(b"uncheckpointed WAL fixture")
        with self.assertRaises(RecoveryRequired):
            self.capture()
        self.assertEqual(sidecar.read_bytes(), b"uncheckpointed WAL fixture")

    def test_stage_or_source_replacements_are_not_replayable(self):
        receipt = self.capture()
        candidate = self.root / "other"
        candidate.write_bytes(self.replacement.read_bytes())
        candidate.chmod(0o600)
        os.replace(candidate, self.replacement)
        with self.assertRaises(RecoveryRequired):
            journal.verify_stage_receipts(self.plan, self.intent, receipt)
        self.source.write_bytes(b"changed")
        with self.assertRaises(RecoveryRequired):
            self.capture()

    def test_symlink_hardlink_or_contents_change_is_rejected_without_writes(self):
        receipt = self.capture()
        self.replacement.write_bytes(b"NEW fixture")
        with self.assertRaises(RecoveryRequired):
            journal.verify_stage_receipts(self.plan, self.intent, receipt)
        self.replacement.unlink()
        self.replacement.symlink_to(self.source)
        with self.assertRaises(RecoveryRequired):
            self.capture()
        self.replacement.unlink()
        os.link(self.source, self.replacement)
        with self.assertRaises(RecoveryRequired):
            self.capture()
        self.assertEqual(self.source.read_bytes(), b"old fixture")


class UnsupportedStagePlatform(unittest.TestCase):
    def test_unknown_os_does_not_admit_a_receipt_from_mode_bits(self):
        from unittest.mock import patch
        self.assertTrue(hasattr(journal, "capture_stage_receipts"))
        with patch.object(journal.os, "name", "nt"), self.assertRaises(RecoveryRequired):
            journal.capture_stage_receipts(None, None)
