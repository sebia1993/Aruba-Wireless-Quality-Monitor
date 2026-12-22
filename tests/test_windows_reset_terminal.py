"""Terminal evidence combines independent native histories and mixed-store proofs."""
from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path
import unittest

from awqm.data_reset import Mode, ResetPlan
from awqm.data_reset_journal import PendingReset
from awqm.data_reset_fence import RecoveryRequired
from awqm.windows_reset_manifest import WindowsTransferManifest
from awqm.windows_history_purge import WindowsHistoryPurgeProof, HistoryCustodySeal
from awqm.windows_reset_terminal import terminal_reset_evidence, decode_terminal_reset_evidence

class TerminalEvidence(unittest.TestCase):
    def setUp(self):
        self.owner='S-1-5-21-10-20-30-1001'
        self.plan=ResetPlan(Path(r'C:\Fixture\AWQM\desktop'),'desktop',Mode.HISTORY,
            ('data/association.db',),('data/core.db',),'a'*64,
            (('data/association.db',(1,2,7,1,0)),('data/core.db',(1,3,9,1,0))),7,True,0,0)
        self.intent=PendingReset('b'*32,'desktop',Mode.HISTORY,(7,10),'a'*64,2,False,True)
        stamp=datetime(2026,12,22,tzinfo=timezone.utc)
        self.proof=WindowsHistoryPurgeProof(self.intent,self.owner,(
            ('data/association.db',(7,20),((7,30),7,stamp,'c'*64)),))
        self.custody=HistoryCustodySeal(self.proof,(7,70))
        self.mixed=WindowsTransferManifest(self.intent,self.owner,(7,50),(7,60),(
            ('data/core.db',(7,20),((7,40),9,stamp,'d'*64),((7,41),8,stamp,'e'*64)),))

    def evidence(self,**extra):
        params=dict(history_raw=self.proof.bytes(),custody_raw=self.custody.bytes(),
                    mixed_raw=self.mixed.bytes(),history_phases=('held',),mixed_phases=('replacement_present',),
                    disposition='commit')
        params.update(extra)
        return terminal_reset_evidence(self.plan,self.intent,self.owner,**params)

    def test_complete_only_and_canonical_roundtrip(self):
        value=self.evidence(); self.assertEqual(value.disposition,'commit')
        self.assertEqual(decode_terminal_reset_evidence(value.bytes(),value),value)
        with self.assertRaises(RecoveryRequired):decode_terminal_reset_evidence(value.bytes()+b'\n',value)
        with self.assertRaises(RecoveryRequired):decode_terminal_reset_evidence(value.bytes(),replace(value,owner='other'))
        for kwargs in ({'history_phases':('untouched',)}, {'mixed_phases':('original_held',)},
                       {'mixed_raw':None}, {'custody_raw':None}, {'history_phases':()},
                       {'disposition':'rollback'}):
            with self.subTest(kwargs=kwargs),self.assertRaises(RecoveryRequired):self.evidence(**kwargs)

    def test_rollback_only_after_both_groups_restored(self):
        value=self.evidence(history_phases=('untouched',),mixed_phases=('untouched',),disposition='rollback')
        self.assertEqual(value.disposition,'rollback')
        with self.assertRaises(RecoveryRequired):self.evidence(history_phases=('untouched',),disposition='rollback')

    def test_cross_group_identity_alias_must_not_be_admitted(self):
        for identity in ((7,50),(7,60),(7,40),(7,41)):
            with self.subTest(identity=identity),self.assertRaises(RecoveryRequired):
                self.evidence(custody_raw=replace(self.custody,holding=identity).bytes())
        path,parent,original,replacement=self.mixed.records[0]
        wrong=replace(self.mixed,records=((path,(7,21),original,replacement),))
        with self.assertRaises(RecoveryRequired):self.evidence(mixed_raw=wrong.bytes())
        wrong=replace(self.mixed,records=((path,parent,((7,30),*original[1:]),replacement),))
        with self.assertRaises(RecoveryRequired):self.evidence(mixed_raw=wrong.bytes())

    def test_backup_requested_has_no_commit_admission_without_verified_backup(self):
        intent=replace(self.intent,backup=True)
        proof=replace(self.proof,intent=intent);custody=replace(self.custody,proof=proof)
        mixed=replace(self.mixed,intent=intent)
        params=dict(history_raw=proof.bytes(),custody_raw=custody.bytes(),mixed_raw=mixed.bytes(),
                    history_phases=('held',),mixed_phases=('replacement_present',),disposition='commit')
        with self.assertRaises(RecoveryRequired):terminal_reset_evidence(self.plan,intent,self.owner,**params)
        params.update(history_phases=('untouched',),mixed_phases=('untouched',),disposition='rollback')
        self.assertEqual(terminal_reset_evidence(self.plan,intent,self.owner,**params).disposition,'rollback')

    def test_coordinator_observes_both_groups_under_gate_twice_and_rechecks_retained(self):
        from contextlib import contextmanager
        from unittest.mock import patch
        from awqm import data_reset_quiescence as gate
        active=[]
        @contextmanager
        def guarded(plan,intent,*,authorized):
            active.append(True)
            try:yield lambda:bool(active) and authorized()
            finally:active.clear()
        @contextmanager
        def held(raw):
            self.assertTrue(active);yield raw
        def observe_history(*args):
            self.assertTrue(active);return ('held',)
        def observe_mixed(*args,**kwargs):
            self.assertTrue(active);return ('replacement_present',)
        with patch.object(gate,'read_windows_desktop_recovery_intent',side_effect=guarded), \
             patch('awqm.windows_security.current_sid',return_value=self.owner), \
             patch('awqm.windows_security.hold_windows_history_purge_proof',side_effect=lambda *a:held(self.proof.bytes())), \
             patch('awqm.windows_security.hold_windows_history_custody',side_effect=lambda *a:held(self.custody.bytes())), \
             patch('awqm.windows_security.hold_windows_reset_transfer_manifest',side_effect=lambda *a:held(self.mixed.bytes())), \
             patch('awqm.windows_security.observe_windows_history_custody',side_effect=observe_history) as h, \
             patch('awqm.windows_security.observe_windows_mixed_reset_group',side_effect=observe_mixed) as m, \
             patch.object(gate,'_check_terminal_retained_paths') as preserved:
            result=gate.inspect_windows_desktop_terminal(self.plan,self.intent,disposition='commit',authorized=lambda:True)
            self.assertEqual(result,self.evidence());self.assertEqual((h.call_count,m.call_count,preserved.call_count),(2,2,2))
            h.side_effect=[('held',),('untouched',)]
            with self.assertRaises(RecoveryRequired):
                gate.inspect_windows_desktop_terminal(self.plan,self.intent,disposition='commit',authorized=lambda:True)
        self.assertEqual(active,[])

    def test_retained_path_change_and_mixed_sidecar_refuse_terminal(self):
        from tempfile import TemporaryDirectory
        from awqm.data_reset import preview
        from awqm.data_reset_quiescence import _check_terminal_retained_paths
        with TemporaryDirectory() as temp:
            root=Path(temp).resolve()/'AWQM'/'desktop';(root/'data').mkdir(parents=True)
            keep=root/'data'/'interests.db';keep.write_bytes(b'preserve')
            (root/'data'/'core.db').write_bytes(b'mixed')
            plan=preview(root,'desktop',Mode.HISTORY)
            _check_terminal_retained_paths(plan)
            keep.write_bytes(b'changed and bigger')
            with self.assertRaises(RecoveryRequired):_check_terminal_retained_paths(plan)
            plan=preview(root,'desktop',Mode.HISTORY)
            (root/'data'/'core.db-wal').write_bytes(b'new sidecar')
            with self.assertRaises(RecoveryRequired):_check_terminal_retained_paths(plan)

    def test_durable_commit_requires_repeat_evidence_and_readback_under_gates(self):
        from contextlib import contextmanager
        from unittest.mock import patch
        from awqm import data_reset_quiescence as gate
        active=[]
        stored=[]
        @contextmanager
        def guarded(plan,intent,*,authorized):
            active.append(True)
            try:yield lambda:bool(active) and authorized()
            finally:active.clear()
        @contextmanager
        def held(raw):
            self.assertTrue(active);yield raw
        def absent(*args):
            self.assertTrue(active)
            if stored:raise RecoveryRequired()
            return True
        def write(*args,authorized):
            self.assertTrue(active)
            self.assertTrue(authorized())
            stored.append(args[-1])
        with patch.object(gate,'read_windows_desktop_recovery_intent',side_effect=guarded), \
             patch('awqm.windows_security.current_sid',return_value=self.owner), \
             patch('awqm.windows_security.hold_windows_history_purge_proof',side_effect=lambda *a,**kw:held(self.proof.bytes())), \
             patch('awqm.windows_security.hold_windows_history_custody',side_effect=lambda *a,**kw:held(self.custody.bytes())), \
             patch('awqm.windows_security.hold_windows_reset_transfer_manifest',side_effect=lambda *a,**kw:held(self.mixed.bytes())), \
             patch('awqm.windows_security.observe_windows_history_custody',return_value=('held',)), \
             patch('awqm.windows_security.observe_windows_mixed_reset_group',return_value=('replacement_present',)), \
             patch.object(gate,'_check_terminal_retained_paths'), \
             patch('awqm.windows_security.require_windows_reset_terminal_absent',side_effect=absent), \
             patch('awqm.windows_security.write_held_windows_reset_terminal',side_effect=write), \
             patch('awqm.windows_security.hold_windows_reset_terminal',side_effect=lambda *args,**kw:held(stored[0])):
            result=gate.persist_windows_desktop_terminal(self.plan,self.intent,disposition='commit',authorized=lambda:True)
            self.assertEqual(result,self.evidence())
            self.assertEqual(stored,[result.bytes()])
            with self.assertRaises(RecoveryRequired):
                gate.persist_windows_desktop_terminal(self.plan,self.intent,disposition='commit',authorized=lambda:True)
        self.assertEqual(active,[])
