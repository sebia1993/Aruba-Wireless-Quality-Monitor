"""Partial external copies never become deletion authority."""
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock
from awqm.data_reset import Mode, StalePlan, preview
from awqm.data_reset_fence import RecoveryRequired
from awqm.desktop_reset_backup_review import DesktopResetBackupReview
from awqm.reset_backup_logical import review_reset_backup_coverage
from awqm.windows_reset_backup import (_approved_sources, _admit, _payload,
    WindowsResetBackupReceipt, WindowsResetBackupReview)

class ExplicitPartialBackup(TestCase):
    def setUp(self):
        self.root=Path(self.enterContext(TemporaryDirectory()))/'AWQM'/'desktop'
        for folder in ('data','secrets'):(self.root/folder).mkdir(parents=True,exist_ok=True)
        (self.root/'data/radio_5m_202612.db').write_bytes(b'fixture')
        (self.root/'data/core.db').write_bytes(b'not-exported')
        (self.root/'secrets/control-cred-desktop.json').write_bytes(b'never-exported')
        self.plan=preview(self.root,'desktop',Mode.FULL)
        self.coverage=review_reset_backup_coverage(self.plan)
        self.dest=self.root.parent.parent/'external'
        self.kw=dict(owner='session',reset_receipt='r'*32,authorized=lambda:True)

    def test_native_subset_is_explicit_and_bound_to_exact_coverage(self):
        with self.assertRaises(RecoveryRequired):_approved_sources(self.plan)
        expected=(('data/radio_5m_202612.db',7),)
        self.assertEqual(_approved_sources(self.plan,partial_coverage=self.coverage),expected)
        with self.assertRaises(RecoveryRequired):
            _approved_sources(self.plan,partial_coverage=replace(self.coverage,credentials=()))
        with self.assertRaises(RecoveryRequired):
            _approved_sources(self.plan,partial_coverage=replace(self.coverage,selected=self.coverage.selected+self.coverage.credentials))
        native=WindowsResetBackupReview(self.plan.signature,'S-1-5-21-1',(1,2),self.dest,(3,4),'f'*32,self.coverage)
        self.assertEqual(_admit(self.plan,native,lambda:True),expected)
        self.assertIn(b'partial-backup-only',_payload(native,(3,5),()))
        self.assertNotIn(b'control-cred',_payload(native,(3,5),()))

    def test_explicit_extra_ack_partial_copy_never_grants_reset(self):
        native=WindowsResetBackupReview(self.plan.signature,'S-1-5-21-1',(1,2),self.dest,(3,4),'f'*32,self.coverage)
        probe=Mock(return_value=native)
        writer=Mock(return_value=WindowsResetBackupReceipt(native,(3,5),(3,6),(('fixture',),)))
        controller=DesktopResetBackupReview(probe=probe,writer=writer)
        blocked=controller.review(self.plan,self.dest,**self.kw)
        self.assertFalse(blocked['destination_verified']);probe.assert_not_called()
        reviewed=controller.review(self.plan,self.dest,partial=True,**self.kw)
        self.assertTrue(reviewed['destination_verified']);self.assertFalse(reviewed['can_queue'])
        approval=dict(self.kw,backup_receipt=reviewed['backup_receipt'],acknowledged=True)
        with self.assertRaises(StalePlan):controller.queue_backup_only(self.plan,**approval)
        started=controller.queue_backup_only(self.plan,partial_acknowledged=True,**approval)
        controller._job_thread.join(2)
        status=controller.status('session',started['job'])
        self.assertEqual(status['state'],'verified_partial'); self.assertFalse(status['reset_queued'])
        with self.assertRaises(StalePlan):controller.take_verified_for_drained_handoff(self.plan,**self.kw,job=started['job'],final_confirmed=True)
        self.assertEqual((self.root/'secrets/control-cred-desktop.json').read_bytes(),b'never-exported')
        self.assertFalse((self.root/'.awqm-reset-pending.json').exists())

    def test_partial_receipt_cannot_be_serialized_as_complete_seal(self):
        from awqm.data_reset_journal import PendingReset
        from awqm.windows_reset_backup_seal import encode_windows_reset_backup_seal
        intent=PendingReset('a'*32,'desktop',Mode.FULL,(1,2),self.plan.signature,len(self.plan.purge_files),True,native=True)
        native=WindowsResetBackupReview(self.plan.signature,'S-1-5-21-1',(1,2),self.dest,(3,4),'f'*32,self.coverage)
        receipt=WindowsResetBackupReceipt(native,(3,5),(3,6),(('fixture',),))
        with self.assertRaises(RecoveryRequired):encode_windows_reset_backup_seal(self.plan,intent,receipt)
