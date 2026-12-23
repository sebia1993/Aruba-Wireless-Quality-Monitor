"""Portable binding fixtures; no operating profile or Windows write."""
from dataclasses import replace
from pathlib import Path, PureWindowsPath
from tempfile import TemporaryDirectory
import unittest

from awqm.data_reset import Mode, preview
from awqm.data_reset_fence import RecoveryRequired
from awqm.data_reset_journal import PendingReset
from awqm.windows_reset_backup import WindowsResetBackupReceipt, WindowsResetBackupReview
from awqm.windows_reset_backup_seal import (
    decode_windows_reset_backup_seal as decode, encode_windows_reset_backup_seal as encode,
    require_backed_history_matches_custody,
)
from awqm.windows_security import _reset_evidence_limit


class ResetBackupSeal(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(TemporaryDirectory()))/"AWQM"/"desktop"
        (root/"data").mkdir(parents=True)
        self.name = "data/radio_5m_202612.db"
        (root/self.name).write_bytes(b"fixture")
        self.plan = preview(root,"desktop",Mode.HISTORY)
        self.owner = "S-1-5-21-1000"
        self.intent = PendingReset("a"*32,"desktop",Mode.HISTORY,(10,20),self.plan.signature,1,True,native=True)
        review = WindowsResetBackupReview(self.plan.signature,self.owner,(10,20),PureWindowsPath("D:/Backup"),(30,40),"b"*32)
        self.receipt = WindowsResetBackupReceipt(review,(30,41),(30,42),
                       ((self.name,"0001.db",(10,21),7,"c"*64,"c"*64,(30,43)),))

    def test_canonical_round_trip_exact_custody_and_evidence_name(self):
        raw = encode(self.plan,self.intent,self.receipt)
        self.assertEqual(decode(raw,self.plan,self.intent,self.owner),self.receipt)
        self.assertEqual(_reset_evidence_limit(".awqm-reset-backup-seal-"+"a"*32),256*1024)
        with self.assertRaises(ValueError):
            _reset_evidence_limit(".awqm-reset-backup-seal-"+"a"*31)
        records = ((self.name, "ignored-parent-id", ((10,21),7,100,"c"*64)),)
        require_backed_history_matches_custody(self.receipt,records)
        with self.assertRaises(RecoveryRequired):
            require_backed_history_matches_custody(self.receipt,((self.name,None,((10,21),7,100,"d"*64)),))

    def test_backup_only_receipt_never_authorizes_complete_custody_even_if_rows_match(self):
        from awqm.reset_backup_logical import review_reset_backup_coverage
        review=replace(self.receipt.review,partial_coverage=review_reset_backup_coverage(self.plan))
        partial=replace(self.receipt,review=review)
        with self.assertRaises(RecoveryRequired):
            encode(self.plan,self.intent,partial)
        with self.assertRaises(RecoveryRequired):
            require_backed_history_matches_custody(partial,
                ((self.name,None,((10,21),7,100,"c"*64)),))

    def test_reject_bad_seal_and_other_owner_or_intent(self):
        raw = encode(self.plan,self.intent,self.receipt)
        for blob in (raw+b"\n", raw.replace(b'"format":1',b'"format":1,"format":1'), raw[:20], raw.replace(b"c"*64,b"d"*64,1)):
            with self.subTest(blob=blob[:20]), self.assertRaises(RecoveryRequired):
                decode(blob,self.plan,self.intent,self.owner)
        with self.assertRaises(RecoveryRequired):
            decode(raw,self.plan,self.intent,"S-1-5-21-1001")
        for change in ({"id":"d"*32},{"backup":False},{"native":False},{"target_count":2}):
            with self.subTest(change=change), self.assertRaises(RecoveryRequired):
                decode(raw,self.plan,replace(self.intent,**change),self.owner)

    def test_reject_copy_alias_and_alternate_stream(self):
        review = self.receipt.review
        for bad in (replace(self.receipt, manifest=self.receipt.directory),
                    replace(self.receipt,review=replace(review,destination=PureWindowsPath("D:/Backup:streams")))):
            with self.assertRaises(RecoveryRequired):
                encode(self.plan,self.intent,bad)

    def test_full_backed_plan_is_exact_allowlist_and_unbacked_or_unsealed_dispatch_denied(self):
        from awqm.windows_full_reset import (
            _full_reset_sources_for_intent, resume_windows_desktop_full_reset,
        )
        plan = preview(self.plan.root,"desktop",Mode.FULL)
        intent = replace(self.intent,mode=Mode.FULL,plan_signature=plan.signature)
        self.assertEqual(_full_reset_sources_for_intent(plan,intent),((self.name,7),))
        with self.assertRaises(RecoveryRequired):
            resume_windows_desktop_full_reset(plan,intent,phase="sealed",disposition="commit",
                                             authorized=lambda:True)
        from awqm.windows_full_reset import resume_windows_desktop_backed_full_reset
        with self.assertRaises(RecoveryRequired):
            resume_windows_desktop_backed_full_reset(plan,intent,phase="sealed",disposition="commit",
                                                    authorized=lambda:True)
        (self.plan.root/"secrets").mkdir()
        (self.plan.root/"secrets"/"control-cred-desktop.json").write_bytes(b"synthetic forbidden")
        changed = preview(self.plan.root,"desktop",Mode.FULL)
        self.assertNotEqual(changed.signature,plan.signature)
        with self.assertRaises(RecoveryRequired):
            _full_reset_sources_for_intent(changed,replace(intent,plan_signature=changed.signature,
                                                           target_count=len(changed.purge_files)))

    def test_backed_prearm_faults_never_publish_marker_before_bound_controls(self):
        from contextlib import nullcontext
        from unittest.mock import patch
        from awqm import data_reset_quiescence as native, windows_reset_backup as wbackup
        from awqm import windows_reset_backup_seal as mod, windows_reset_plan as planio
        from awqm import windows_security as win
        from awqm.data_reset_fence import require_startup_clear
        from awqm.uninstall_scope import RESET_MARKER

        for fail_at in ("plan", "seal", "stage", "promote", "after_promote", "none"):
            with self.subTest(fail_at=fail_at), TemporaryDirectory() as temp:
                root=Path(temp)/"AWQM"/"desktop"
                (root/"data").mkdir(parents=True)
                (root/self.name).write_bytes(b"fixture")
                plan=preview(root,"desktop",Mode.HISTORY)
                receipt=replace(self.receipt,review=replace(self.receipt.review,plan_signature=plan.signature))
                names={}
                def write(leaf, payload, authorized, stage):
                    assert authorized() is True
                    (root/leaf).write_bytes(payload if stage!=fail_at else payload[:1])
                    if stage==fail_at:
                        raise RecoveryRequired()
                    names[leaf]=(root/leaf).read_bytes()
                def plan_write(p,i,o,*,stat_root,authorized):
                    write(planio._plan_leaf(i),planio.encode_windows_reset_plan(p,i,o,stat_root=stat_root),authorized,"plan")
                def seal_write(p,i,r,*,authorized):
                    write(mod._leaf_for(i),encode(p,i,r),authorized,"seal")
                def stage_write(root_,leaf,native_id,owner,payload,*,authorized):
                    assert len(names)==2 and not (root/RESET_MARKER).exists()
                    write(leaf,payload,authorized,"stage")
                    return (10,91)
                def read(root_,leaf,native_id,owner,*,inserting_child=False):
                    # The private files remain opened share-read only. The
                    # exact root must not block the single held marker insertion.
                    self.assertTrue(inserting_child)
                    return nullcontext(names[leaf])
                def promote(root_,intent,staged,owner,*,authorized):
                    assert authorized() is True
                    assert len(names)==3 and staged==(10,91)
                    if fail_at=="promote":
                        raise RecoveryRequired()
                    (root/mod._arm_leaf_for(intent)).rename(root/RESET_MARKER)
                    if fail_at=="after_promote":
                        raise RecoveryRequired()
                with patch.object(native,"_is_windows",return_value=True), \
                     patch.object(native,"_native_scope_root",return_value=root), \
                     patch.object(native,"_desktop_scm_state",return_value="missing"), \
                     patch.object(mod,"current_sid",return_value=self.owner), \
                     patch.object(wbackup,"_hold_verified_windows_reset_backup",return_value=nullcontext(receipt)), \
                     patch.object(planio,"persist_original_windows_reset_plan",side_effect=plan_write), \
                     patch.object(mod,"persist_windows_reset_backup_seal",side_effect=seal_write), \
                     patch.object(mod,"_hold_windows_reset_evidence",side_effect=read), \
                     patch.object(mod,"_write_held_desktop_reset_evidence", side_effect=stage_write), \
                     patch.object(win,"promote_windows_backed_reset_marker", side_effect=promote,create=True), \
                     patch.object(win,"read_held_windows_reset_marker",side_effect=lambda *a:(root/RESET_MARKER).read_bytes()):
                    if fail_at=="none":
                        intent=mod.prepare_windows_backup_bound_reset_intent(plan,receipt,authorized=lambda:True)
                        self.assertEqual((root/RESET_MARKER).read_bytes(),intent.bytes())
                    else:
                        with self.assertRaises(RecoveryRequired):
                            mod.prepare_windows_backup_bound_reset_intent(plan,receipt,authorized=lambda:True)
                        if fail_at=="after_promote":
                            from awqm.data_reset_journal import _decode_bound
                            received=_decode_bound((root/RESET_MARKER).read_bytes(),"desktop",(10,20),native=True)
                            self.assertEqual(planio.decode_windows_reset_plan(
                                (root/planio._plan_leaf(received)).read_bytes(),root,received,self.owner),plan)
                            self.assertEqual(decode((root/mod._leaf_for(received)).read_bytes(),
                                                    plan,received,self.owner),receipt)
                        else:
                            require_startup_clear(root)
                self.assertEqual((root/self.name).read_bytes(),b"fixture")


    def test_prearm_backup_proof_pins_root_with_insertion_sharing_only(self):
        from contextlib import nullcontext
        from types import SimpleNamespace
        from unittest.mock import patch
        from awqm import windows_reset_backup as backup
        review=replace(self.receipt.review,destination=self.plan.root.parent/"backup")
        calls=[]
        def root_guard(root, *, inserting_child=False):
            calls.append((root,inserting_child))
            return nullcontext((self.plan.root,SimpleNamespace(identity=review.root)))
        with patch.object(backup,"current_sid",return_value=self.owner), \
             patch.object(backup,"windows_reset_guard",return_value=nullcontext(lambda:True)), \
             patch.object(backup,"_hold_approved_reset_root",side_effect=root_guard), \
             patch.object(backup,"_holding_destination",return_value=nullcontext(
                 (review.destination,SimpleNamespace(identity=review.destination_identity)))), \
             patch.object(backup,"_held_sources",return_value=nullcontext(())):
            with backup._held_review(self.plan,review,lambda:True):
                pass
            with backup._held_review(self.plan,review,lambda:True,fenced_postcondition=lambda:True):
                pass
        self.assertEqual(calls,[(self.plan.root,False),(self.plan.root,True)])

    def test_native_rename_packet_accepts_only_fixed_unqualified_marker_leaf(self):
        from awqm.uninstall_scope import RESET_MARKER
        from awqm.windows_security import _reset_rename_request
        packet=_reset_rename_request(1,RESET_MARKER,backed_arm=True)
        self.assertEqual(packet[:8],b"\0"*8)  # ReplaceIfExists disabled, padding clear.
        self.assertEqual(packet[20:-4],RESET_MARKER.encode("utf-16-le"))
        with self.assertRaises(ValueError):
            _reset_rename_request(1,RESET_MARKER)
        for other in ("devices.sqlite3", "dir/"+RESET_MARKER):
            with self.assertRaises(ValueError):
                _reset_rename_request(1,other,backed_arm=True)
