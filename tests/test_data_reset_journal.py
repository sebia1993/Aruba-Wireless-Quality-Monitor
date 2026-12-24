"""Verify the reset recovery intent in disposable state only."""
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from awqm.data_reset import Mode, StalePlan, preview
from awqm.data_reset_fence import RecoveryRequired, require_startup_clear
from awqm.uninstall_scope import RESET_MARKER


class ResetJournalTests(unittest.TestCase):
    def setUp(self):
        folder=Path(self.enterContext(TemporaryDirectory())).resolve()
        self.root=folder/"AWQM"/"desktop"
        self.root.mkdir(parents=True)
        self.observation=self.root/"data"/"association.db"
        self.observation.parent.mkdir()
        self.observation.write_bytes(b"synthetic-observation-data")

    def test_prepared_marker_carries_only_verified_intent_not_local_paths(self):
        from awqm.data_reset_journal import prepare_intent, read_pending
        plan=preview(self.root,"desktop",Mode.HISTORY)
        saved=prepare_intent(plan,backup=False)
        self.assertEqual(read_pending(self.root,"desktop"),saved)
        self.assertIs(saved.mode,Mode.HISTORY)
        self.assertEqual(saved.plan_signature,plan.signature)
        self.assertEqual(saved.target_count,1)
        self.assertFalse(saved.backup)
        marker=self.root/RESET_MARKER
        self.assertNotIn(str(self.root).encode(),marker.read_bytes())
        self.assertNotIn(self.observation.name.encode(),marker.read_bytes())
        self.assertNotIn(b"synthetic-observation-data",marker.read_bytes())
        self.assertEqual(self.observation.read_bytes(),b"synthetic-observation-data")
        with self.assertRaises(RecoveryRequired):
            require_startup_clear(self.root)

    def test_second_or_stale_intent_never_replaces_checkpoint(self):
        from awqm.data_reset_journal import prepare_intent
        plan=preview(self.root,"desktop",Mode.HISTORY)
        changed=b"new observation since user review"
        self.observation.write_bytes(changed)
        with self.assertRaises(StalePlan):
            prepare_intent(plan,backup=False)
        marker=self.root/RESET_MARKER
        self.assertFalse(marker.exists())
        plan=preview(self.root,"desktop",Mode.HISTORY)
        prepare_intent(plan,backup=True)
        first=marker.read_bytes()
        with self.assertRaises(RecoveryRequired):
            prepare_intent(plan,backup=False)
        self.assertEqual(marker.read_bytes(),first)
        self.assertEqual(self.observation.read_bytes(),changed)

    def test_root_transplant_and_malformed_intents_remain_blocked(self):
        from awqm.data_reset_journal import prepare_intent, read_pending
        plan=preview(self.root,"desktop",Mode.FULL)
        prepare_intent(plan,backup=False)
        original=(self.root/RESET_MARKER).read_bytes()
        other=self.root.parent.parent/"Other"/"AWQM"/"desktop"
        other.mkdir(parents=True)
        (other/RESET_MARKER).write_bytes(original)
        with self.assertRaises(RecoveryRequired):
            read_pending(other,"desktop")
        with self.assertRaises(RecoveryRequired):
            read_pending(self.root,"service")
        marker=self.root/RESET_MARKER
        for invalid in (b"",original[:-1],original+b"{}",b" "*10000,
                        original.replace(b'"backup":false',b'"backup":true,"backup":false')):
            with self.subTest(size=len(invalid)):
                marker.write_bytes(invalid)
                with self.assertRaises(RecoveryRequired):
                    read_pending(self.root,"desktop")
                self.assertEqual(marker.read_bytes(),invalid)

    def test_marker_durability_failure_does_not_clear_fence_or_mutate_data(self):
        from awqm.data_reset_journal import prepare_intent
        plan=preview(self.root,"desktop",Mode.HISTORY)
        with patch("awqm.data_reset_journal.os.fsync",side_effect=OSError("simulated flush failure")):
            with self.assertRaises(RecoveryRequired):
                prepare_intent(plan,backup=False)
        with self.assertRaises(RecoveryRequired):
            require_startup_clear(self.root)
        self.assertEqual(self.observation.read_bytes(),b"synthetic-observation-data")
