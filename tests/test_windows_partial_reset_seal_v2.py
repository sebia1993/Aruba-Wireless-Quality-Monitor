"""Private V2 partial proof: separate complete custody and selected backup rows."""
from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path, PureWindowsPath
import json
from unittest import TestCase
from awqm.data_reset import Mode,ResetPlan
from awqm.data_reset_fence import RecoveryRequired
from awqm.data_reset_journal import PendingReset
from awqm.reset_backup_logical import review_reset_backup_coverage
from awqm.windows_reset_backup import WindowsResetBackupReview,WindowsResetBackupReceipt
from awqm.windows_reset_backup_seal import encode_windows_reset_backup_seal
from awqm.windows_reset_manifest import WindowsTransferManifest
from awqm.windows_history_purge import WindowsHistoryPurgeProof,HistoryCustodySeal
from awqm.windows_reset_terminal import terminal_reset_evidence,terminal_cleanup_inventory

class PartialV2(TestCase):
    def setUp(self):
        from awqm.windows_partial_reset_seal import bind_partial_reset_consent
        self.owner='S-1-5-21-10-20-30-1001'
        self.selected='data/radio_5m_202612.db'
        self.omitted='data/association.db'
        self.mixed='data/core.db'
        self.plan=ResetPlan(Path(r'C:\Fixture\AWQM\desktop'),'desktop',Mode.HISTORY,
            (self.omitted,self.selected),(self.mixed,),'a'*64,
            ((self.omitted,(1,2,7,1,0)),(self.mixed,(1,3,9,1,0)),(self.selected,(1,4,8,1,0))),15,True,0,0)
        self.intent=PendingReset('b'*32,'desktop',Mode.HISTORY,(7,10),'a'*64,3,True,True,True)
        stamp=datetime(2026,12,22,tzinfo=timezone.utc)
        self.history=WindowsHistoryPurgeProof(self.intent,self.owner,(
            (self.omitted,(7,20),((7,30),7,stamp,'c'*64)),
            (self.selected,(7,20),((7,31),8,stamp,'f'*64)),))
        self.custody=HistoryCustodySeal(self.history,(7,70))
        self.transfer=WindowsTransferManifest(self.intent,self.owner,(7,50),(7,60),(
            (self.mixed,(7,20),((7,40),9,stamp,'d'*64),((7,41),8,stamp,'e'*64)),))
        coverage=review_reset_backup_coverage(self.plan)
        review=WindowsResetBackupReview(self.plan.signature,self.owner,(7,10),PureWindowsPath('D:/Backup'),(8,1),'c'*32,coverage)
        self.receipt=WindowsResetBackupReceipt(review,(8,2),(8,3),(
            (self.mixed,'0001.core-timing.json',(7,40),9,'d'*64,'9'*64,(8,4)),
            (self.selected,'0002.db',(7,31),8,'f'*64,'f'*64,(8,5)),))
        self.records=self.history.records+tuple(row[:3] for row in self.transfer.records)
        self.approval=bind_partial_reset_consent(self.plan,self.receipt,owner_session='session',reset_receipt='r'*32,job='j'*32,
                       partial_acknowledged=True,final_confirmed=True)

    def test_roundtrip_and_strict_v1_separation(self):
        from awqm.windows_partial_reset_seal import encode_partial_reset_seal,decode_partial_reset_seal
        raw=encode_partial_reset_seal(self.plan,self.intent,self.receipt,self.approval,self.records)
        proof=decode_partial_reset_seal(raw,self.plan,self.intent,self.owner)
        self.assertEqual(proof.receipt,self.receipt)
        self.assertEqual(len(proof.originals),3)
        self.assertNotIn(b'session',raw)
        self.assertNotIn(b'r'*32,raw)
        with self.assertRaises(RecoveryRequired):encode_windows_reset_backup_seal(self.plan,self.intent,self.receipt)
        for blob in (raw+b'\n',raw.replace(b'"format":2',b'"format":1'),raw.replace(b'"unsupported":["data/association.db"]',b'"unsupported":[]')):
            with self.assertRaises(RecoveryRequired):decode_partial_reset_seal(blob,self.plan,self.intent,self.owner)
        with self.assertRaises(RecoveryRequired):decode_partial_reset_seal(raw,self.plan,self.intent,'S-1-5-21-2')

    def test_never_accepts_subset_as_complete_custody_or_modified_copy(self):
        from awqm.windows_partial_reset_seal import encode_partial_reset_seal,bind_partial_reset_consent
        for rec in (self.records[1:],self.records[:-1],self.records+(self.records[0],)):
            with self.assertRaises(RecoveryRequired):encode_partial_reset_seal(self.plan,self.intent,self.receipt,self.approval,rec)
        changed=replace(self.receipt,rows=(self.receipt.rows[0],(*self.receipt.rows[1][:4],'0'*64,*self.receipt.rows[1][5:])))
        with self.assertRaises(RecoveryRequired):encode_partial_reset_seal(self.plan,self.intent,changed,self.approval,self.records)
        for partial,final in ((False,True),(True,False),(1,True)):
            with self.assertRaises(RecoveryRequired):bind_partial_reset_consent(self.plan,self.receipt,owner_session='session',reset_receipt='r'*32,job='j'*32,partial_acknowledged=partial,final_confirmed=final)

    def test_same_original_parent_path_cannot_claim_two_native_directories(self):
        from awqm.windows_partial_reset_seal import encode_partial_reset_seal
        alias=(self.records[0][0],(7,99),self.records[0][2])
        records=(alias,*self.records[1:])
        with self.assertRaises(RecoveryRequired):
            encode_partial_reset_seal(self.plan,self.intent,self.receipt,self.approval,records)

    def test_terminal_binds_full_originals_and_exact_v2_seal_without_live_route(self):
        from awqm.windows_partial_reset_seal import encode_partial_reset_seal
        raw=encode_partial_reset_seal(self.plan,self.intent,self.receipt,self.approval,self.records)
        args=dict(history_raw=self.history.bytes(),custody_raw=self.custody.bytes(),mixed_raw=self.transfer.bytes(),history_phases=('held','held'),mixed_phases=('replacement_present',),disposition='commit')
        with self.assertRaises(RecoveryRequired):terminal_reset_evidence(self.plan,self.intent,self.owner,**args)
        terminal=terminal_reset_evidence(self.plan,self.intent,self.owner,partial_seal_raw=raw,**args)
        self.assertEqual(len(terminal.partial_backup_digest),64)
        changed=replace(self.history,records=((self.omitted,(7,20),((7,30),7,self.records[0][2][2],'0'*64)),self.history.records[1]))
        with self.assertRaises(RecoveryRequired):terminal_reset_evidence(self.plan,self.intent,self.owner,partial_seal_raw=raw,**{**args,'history_raw':changed.bytes(),'custody_raw':replace(self.custody,proof=changed).bytes()})
        cleanup={k:v for k,v in args.items() if not k.endswith('_phases')}
        with self.assertRaises(RecoveryRequired):terminal_cleanup_inventory(self.plan,self.intent,self.owner,terminal_raw=terminal.bytes(),**cleanup)
        inv=terminal_cleanup_inventory(self.plan,self.intent,self.owner,terminal_raw=terminal.bytes(),partial_seal_raw=raw,**cleanup)
        self.assertEqual(len(inv.targets),3)

    def test_closeout_requires_independently_retained_exact_v2_seal(self):
        from awqm.windows_partial_reset_seal import encode_partial_reset_seal
        from awqm.windows_reset_terminal import terminal_closeout_bytes,decode_terminal_closeout,terminal_control_leaves
        raw=encode_partial_reset_seal(self.plan,self.intent,self.receipt,self.approval,self.records)
        terminal=terminal_reset_evidence(self.plan,self.intent,self.owner,partial_seal_raw=raw,
            history_raw=self.history.bytes(),custody_raw=self.custody.bytes(),mixed_raw=self.transfer.bytes(),
            history_phases=('held','held'),mixed_phases=('replacement_present',),disposition='commit')
        payloads=(self.history.bytes(),self.custody.bytes(),self.transfer.bytes(),terminal.bytes(),self.intent.bytes())
        controls=tuple((leaf,(7,100+i),payload) for i,(leaf,payload) in enumerate(zip(terminal_control_leaves(self.plan,self.intent),payloads,strict=True)))
        closeout,inventory=terminal_closeout_bytes(self.plan,self.intent,self.owner,'commit',controls,partial_seal_raw=raw)
        self.assertEqual(decode_terminal_closeout(closeout,self.plan,self.intent,self.owner,'commit',partial_seal_raw=raw),(controls,inventory))
        with self.assertRaises(RecoveryRequired):decode_terminal_closeout(closeout,self.plan,self.intent,self.owner,'commit')
        other=raw.replace(self.approval.approval_digest.encode(),b'1'*64)
        with self.assertRaises(RecoveryRequired):decode_terminal_closeout(closeout,self.plan,self.intent,self.owner,'commit',partial_seal_raw=other)

    def test_startup_discovery_reuses_exact_held_partial_closeout_seal(self):
        from contextlib import nullcontext
        from unittest.mock import patch
        from awqm.windows_partial_reset_seal import encode_partial_reset_seal,decode_partial_reset_seal
        from awqm.windows_reset_terminal import terminal_closeout_bytes,terminal_control_leaves
        from awqm.desktop_reset_recovery import _inspect_partial_finalizing_reset,FinalizingReset
        raw=encode_partial_reset_seal(self.plan,self.intent,self.receipt,self.approval,self.records)
        terminal=terminal_reset_evidence(self.plan,self.intent,self.owner,partial_seal_raw=raw,
            history_raw=self.history.bytes(),custody_raw=self.custody.bytes(),mixed_raw=self.transfer.bytes(),
            history_phases=('held','held'),mixed_phases=('replacement_present',),disposition='commit')
        payloads=(self.history.bytes(),self.custody.bytes(),self.transfer.bytes(),terminal.bytes(),self.intent.bytes())
        controls=tuple((leaf,(7,100+i),payload) for i,(leaf,payload) in enumerate(zip(terminal_control_leaves(self.plan,self.intent),payloads,strict=True)))
        closeout,inventory=terminal_closeout_bytes(self.plan,self.intent,self.owner,'commit',controls,partial_seal_raw=raw)
        def gate():return True
        gate.partial_proof=decode_partial_reset_seal(raw,self.plan,self.intent,self.owner)
        gate.partial_seal_raw=raw
        gate.partial_plan=self.plan
        with (patch("awqm.uninstall_scope.owned_file",side_effect=lambda root,name:object() if "closeout" in name else None),
              patch("awqm.windows_partial_reset_coordinator.load_partial_reset_candidate",return_value=(self.plan,self.intent)),
              patch("awqm.windows_security.current_sid",return_value=self.owner),
              patch("awqm.data_reset_quiescence.read_windows_desktop_recovery_intent",side_effect=lambda *a,**k:nullcontext(gate)),
              patch("awqm.windows_security._hold_windows_reset_evidence",side_effect=lambda *a,**k:nullcontext(((7,999),closeout))),
              patch("awqm.windows_security.observe_windows_terminal_cleanup",return_value=None),
              patch("awqm.windows_security.observe_windows_terminal_control_cleanup",return_value=None),
              patch("awqm.windows_partial_reset_coordinator.resume_partial_reset_candidate") as resume):
            self.assertEqual(_inspect_partial_finalizing_reset(self.plan.root,self.intent,self.owner),
                FinalizingReset(self.intent.id,self.plan.mode,'commit',phase='closeout',partial=True))
            resume.assert_not_called()
            for seal in (None,raw+b'\n',raw.replace(self.approval.approval_digest.encode(),b'1'*64)):
                gate.partial_seal_raw=seal
                with self.assertRaises(RecoveryRequired):
                    _inspect_partial_finalizing_reset(self.plan.root,self.intent,self.owner)
            resume.assert_not_called()

    def test_partial_rollback_proves_all_originals_without_backup_copy_read(self):
        from awqm.windows_partial_reset_seal import encode_partial_reset_seal
        raw=encode_partial_reset_seal(self.plan,self.intent,self.receipt,self.approval,self.records)
        args=dict(history_raw=self.history.bytes(),custody_raw=self.custody.bytes(),mixed_raw=self.transfer.bytes(),
                  history_phases=('untouched','untouched'),mixed_phases=('untouched',),disposition='rollback')
        terminal=terminal_reset_evidence(self.plan,self.intent,self.owner,partial_seal_raw=raw,**args)
        inv=terminal_cleanup_inventory(self.plan,self.intent,self.owner,
            history_raw=args['history_raw'],custody_raw=args['custody_raw'],mixed_raw=args['mixed_raw'],
            terminal_raw=terminal.bytes(),partial_seal_raw=raw,disposition='rollback')
        self.assertEqual(len(inv.targets),1)
        self.assertEqual(inv.targets[0].receipt,self.transfer.records[0][3])
        self.assertTrue(all(receipt is not None for _,receipt in inv.live))
        for phases in (('held','untouched'),('untouched',)):
            with self.assertRaises(RecoveryRequired):
                terminal_reset_evidence(self.plan,self.intent,self.owner,partial_seal_raw=raw,**{**args,'history_phases':phases})

    def test_candidate_terminal_observer_rechecks_actual_phases_and_rollback_does_not_open_backup(self):
        from contextlib import nullcontext
        from unittest.mock import patch
        from awqm import windows_partial_reset_terminal as candidate
        from awqm import data_reset_quiescence as native
        from awqm.windows_partial_reset_seal import encode_partial_reset_seal,decode_partial_reset_seal
        raw=encode_partial_reset_seal(self.plan,self.intent,self.receipt,self.approval,self.records)
        proof=decode_partial_reset_seal(raw,self.plan,self.intent,self.owner)
        with patch.object(native,'_is_windows',return_value=True), \
             patch.object(native,'_native_scope_root',return_value=self.plan.root), \
             patch.object(native,'_desktop_scm_state',return_value='stopped'), \
             patch.object(candidate,'_root',return_value=self.plan.root), \
             patch('awqm.collection_owner.collection_lease',return_value=nullcontext()), \
             patch('awqm.control_ledger.settings_restore_guard',return_value=nullcontext()), \
             patch('awqm.windows_security.current_sid',return_value=self.owner), \
             patch('awqm.windows_security.read_held_windows_reset_marker',return_value=self.intent.bytes()), \
             patch('awqm.windows_security.hold_windows_history_purge_proof',return_value=nullcontext(self.history.bytes())), \
             patch('awqm.windows_security.hold_windows_history_custody',return_value=nullcontext(self.custody.bytes())), \
             patch('awqm.windows_security.hold_windows_reset_transfer_manifest',return_value=nullcontext(self.transfer.bytes())), \
             patch('awqm.windows_security.observe_windows_history_custody',return_value=('untouched','untouched')) as h, \
             patch('awqm.windows_security.observe_windows_mixed_reset_group',return_value=('untouched',)) as m, \
             patch.object(native,'_check_terminal_retained_paths'), \
             patch.object(candidate,'hold_private_partial_reset_seal',side_effect=RecoveryRequired) as external, \
             patch.object(candidate,'hold_partial_rollback_seal',return_value=nullcontext((raw,proof,lambda:True))):
            value=candidate.inspect_partial_terminal_candidate(self.plan,self.intent,disposition='rollback',authorized=lambda:True)
            self.assertEqual(value.disposition,'rollback'); external.assert_not_called()
            self.assertEqual((h.call_count,m.call_count),(2,2))
            h.side_effect=[('untouched','untouched'),('untouched','held')]
            with self.assertRaises(RecoveryRequired):
                candidate.inspect_partial_terminal_candidate(self.plan,self.intent,disposition='rollback',authorized=lambda:True)

    def test_native_group_boundary_rejects_backup_subset_or_missing_omitted_target(self):
        from awqm.windows_partial_reset_seal import encode_partial_reset_seal,decode_partial_reset_seal
        from awqm.data_reset_quiescence import _check_partial_group
        raw=encode_partial_reset_seal(self.plan,self.intent,self.receipt,self.approval,self.records)
        proof=decode_partial_reset_seal(raw,self.plan,self.intent,self.owner)
        gate=lambda:True
        gate.partial_proof=proof
        _check_partial_group(self.intent,gate,self.history.records,self.plan.purge_files)
        _check_partial_group(self.intent,gate,tuple(row[:3] for row in self.transfer.records),self.plan.mixed_databases)
        with self.assertRaises(RecoveryRequired):
            _check_partial_group(self.intent,gate,self.history.records[1:],self.plan.purge_files)
        with self.assertRaises(RecoveryRequired):
            _check_partial_group(self.intent,gate,self.history.records,self.plan.mixed_databases)

    def test_full_custody_selection_is_all_deletion_targets_not_portable_subset(self):
        from awqm.windows_full_reset import _full_reset_sources_for_intent
        from awqm.windows_reset_backup import _approved_sources
        plan=replace(self.plan,mode=Mode.FULL,purge_files=(self.omitted,self.mixed,self.selected),mixed_databases=())
        intent=replace(self.intent,mode=Mode.FULL)
        self.assertEqual({name for name,_ in _full_reset_sources_for_intent(plan,intent)},set(plan.purge_files))
        self.assertEqual(tuple(name for name,_ in _approved_sources(plan,partial_coverage=review_reset_backup_coverage(plan))),(self.selected,))
