from contextlib import nullcontext
from pathlib import Path, PureWindowsPath
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch

from awqm import windows_reset_prearm_disarm as subject
from awqm.data_reset import Mode, _identity, preview
from awqm.data_reset_fence import RecoveryRequired
from awqm.data_reset_journal import PendingReset
from awqm.uninstall_scope import RESET_MARKER
from awqm.windows_reset_backup import WindowsResetBackupReceipt, WindowsResetBackupReview
from awqm.windows_reset_backup_seal import _leaf_for
from awqm.windows_reset_plan import _plan_leaf, encode_windows_reset_plan


class DisarmProofTests(TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory())) / "AWQM" / "desktop"
        (self.root / "data").mkdir(parents=True)
        self.name = "data/radio_5m_202612.db"
        (self.root / self.name).write_bytes(b"fixture")
        self.plan = preview(self.root, "desktop", Mode.HISTORY)
        self.intent = PendingReset("d"*32,"desktop",Mode.HISTORY,(10,20),self.plan.signature,1,True,True)
        self.owner = "S-1-5-21-1000"
        review=WindowsResetBackupReview(self.plan.signature,self.owner,(10,20),PureWindowsPath("D:/Backup"),(30,40),"a"*32)
        self.receipt=WindowsResetBackupReceipt(review,(30,41),(30,42),
                ((self.name,"0001.db",(10,25),7,"a"*64,"a"*64,(30,43)),))
        self.stage = SimpleNamespace(identity=(10,25),size=7)
        self.marker = SimpleNamespace(identity=(10,29),handle=778)
        self.accepted = lambda op, phase, change: (op,phase,change)==(self.intent.id,"pre_custody","disarm")
        (self.root/RESET_MARKER).write_bytes(self.intent.bytes())
        (self.root/_plan_leaf(self.intent)).write_bytes(encode_windows_reset_plan(
            self.plan,self.intent,self.owner,stat_root=_identity(self.root)[:2]))
        (self.root/_leaf_for(self.intent)).write_bytes(b"synthetic seal; native verifier tested separately")
        for k,v in dict(_is_windows=True,_native_scope_root=self.root,_desktop_scm_state="missing",
                        current_sid=self.owner).items():
            setattr(self,k,self.enterContext(patch.object(subject,k,return_value=v)))
        self.enterContext(patch.object(subject,"collection_lease",side_effect=nullcontext))
        self.enterContext(patch.object(subject,"settings_restore_guard",side_effect=lambda *a,**k:nullcontext()))
        self.enterContext(patch.object(subject,"_hold_approved_reset_root",
                            return_value=nullcontext((self.root,SimpleNamespace(identity=(10,20))))))
        self.enterContext(patch.object(subject,"_held_sources",
                            return_value=nullcontext(((self.name,self.root/self.name,self.stage),))))
        self.external=self.enterContext(patch.object(subject,"hold_windows_reset_backup_seal",
                            return_value=nullcontext((self.receipt,lambda:True))))
        def evidence(root,leaf,native_id,owner,**opts):
            raw=(root/leaf).read_bytes()
            if leaf==RESET_MARKER:
                return nullcontext((self.marker,raw) if opts.get("delete_access") else (self.marker.identity,raw))
            return nullcontext(raw)
        self.native_open=self.enterContext(patch.object(subject,"_hold_windows_reset_evidence",side_effect=evidence))
        self.hash=self.enterContext(patch.object(subject,"_read_reset_content_receipt",
                            return_value=((10,25),7,None,"a"*64)))
        self.enterContext(patch.object(subject,"_reset_handle_metadata",return_value=self.marker))
        self.enterContext(patch.object(subject,"check_reset_stage_handle_acl"))
        self.dispose=self.enterContext(patch.object(subject,"_delete_held_terminal_receipt",
                            side_effect=lambda held:(self.root/RESET_MARKER).unlink()))

    def disarm(self, **kwargs):
        return subject.disarm_backed_reset_before_custody(self.plan,self.intent,authorize=self.accepted,**kwargs)

    def test_exact_read_only_review_and_one_approved_native_marker_disposition(self):
        self.assertEqual(self.disarm(finish=False),"available")
        self.dispose.assert_not_called()
        self.assertEqual(self.disarm(finish=True),"disarmed")
        self.dispose.assert_called_once_with(self.marker)
        self.assertEqual((self.root/self.name).read_bytes(),b"fixture")
        self.assertTrue((self.root/_plan_leaf(self.intent)).is_file())
        self.assertTrue((self.root/_leaf_for(self.intent)).is_file())
        with self.assertRaises(RecoveryRequired):
            self.disarm(finish=True)

    def test_refuse_existing_custody_with_same_intent(self):
        for leaf in (".awqm-reset-terminal-", ".awqm-reset-history-originals-", ".awqm-reset-history-purge-"):
            evidence=self.root/(leaf+self.intent.id)
            evidence.touch()
            with self.assertRaises(RecoveryRequired):
                self.disarm(finish=True)
            evidence.unlink()
        self.dispose.assert_not_called()

    def test_refuse_modified_source_backup_owner_and_wrong_approval(self):
        self.hash.return_value=((10,25),7,None,"b"*64)
        with self.assertRaises(RecoveryRequired):
            self.disarm(finish=True)
        self.hash.return_value=((10,25),7,None,"a"*64)
        self.external.side_effect=RecoveryRequired()
        with self.assertRaises(RecoveryRequired):
            self.disarm(finish=True)
        self.external.side_effect=None
        self.current_sid.return_value="S-1-5-21-1001"
        with self.assertRaises(RecoveryRequired):
            self.disarm(finish=True)
        self.current_sid.return_value=self.owner
        self.accepted=lambda *_:False
        with self.assertRaises(RecoveryRequired):
            self.disarm(finish=True)
        self.dispose.assert_not_called()
        self.assertTrue((self.root/RESET_MARKER).is_file())
