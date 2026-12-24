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


class TerminalCleanupAdmission(TerminalEvidence):
    def cleanup(self, disposition="commit", **extra):
        from awqm.windows_reset_terminal import terminal_cleanup_inventory
        params=dict(history_raw=self.proof.bytes(),custody_raw=self.custody.bytes(),
                    mixed_raw=self.mixed.bytes())
        ev=self.evidence(disposition=disposition,
            history_phases=("held" if disposition=="commit" else "untouched",),
            mixed_phases=("replacement_present" if disposition=="commit" else "untouched",))
        params.update(terminal_raw=ev.bytes())
        params.update(extra)
        return terminal_cleanup_inventory(self.plan,self.intent,self.owner,
                                           disposition=disposition,**params)

    def test_commit_and_rollback_select_only_private_receipts(self):
        commit=self.cleanup()
        hid=self.intent.id
        self.assertEqual([(row.folder,row.leaf,row.receipt[0]) for row in commit.targets],[
            (".awqm-reset-history-originals-"+hid,"00001.history-original",(7,30)),
            (".awqm-reset-originals-"+hid,"0001.original",(7,40))])
        self.assertEqual(dict(commit.live),{"data/association.db":None,
                                             "data/core.db":self.mixed.records[0][3]})
        rollback=self.cleanup("rollback")
        self.assertEqual([(row.folder,row.leaf,row.receipt[0]) for row in rollback.targets],[
            (".awqm-reset-stage-"+hid,"0001.sqlite",(7,41))])
        self.assertEqual(dict(rollback.live),{
            "data/association.db":self.proof.records[0][2],"data/core.db":self.mixed.records[0][2]})
        self.assertEqual(dict(commit.live_parents),{"data/association.db":(7,20),"data/core.db":(7,20)})
        self.assertEqual(len(commit.directories),3)
        self.assertEqual(len(rollback.directories),3)

    def test_seal_mismatch_and_other_disposition_never_authorize_cleanup(self):
        with self.assertRaises(RecoveryRequired):self.cleanup(terminal_raw=b"")
        with self.assertRaises(RecoveryRequired):self.cleanup("rollback",terminal_raw=self.evidence().bytes())
        with self.assertRaises(RecoveryRequired):self.cleanup(mixed_raw=None)

    def test_observed_prefix_only_and_live_receipts_never_change(self):
        from awqm.windows_reset_terminal import next_terminal_cleanup
        inventory=self.cleanup()
        live=dict(inventory.live)
        folders={name:(identity,{}) for name,identity in inventory.directories}
        for item in inventory.targets:
            folders[item.folder][1][item.leaf]=item.receipt
        first,second=inventory.targets
        self.assertEqual(next_terminal_cleanup(inventory,live,folders),first)
        # A crash after exactly one verified removal permits the second.
        del folders[first.folder][1][first.leaf]
        self.assertEqual(next_terminal_cleanup(inventory,live,folders),second)
        del folders[second.folder][1][second.leaf]
        self.assertIsNone(next_terminal_cleanup(inventory,live,folders))
        # A gap or unexpected object, changed identity, or missing live file
        # blocks the entire transaction rather than searching the filesystem.
        folders[first.folder][1][first.leaf]=first.receipt
        with self.assertRaises(RecoveryRequired):next_terminal_cleanup(inventory,live,folders)
        folders[second.folder][1][second.leaf]=second.receipt
        folders[first.folder][1]["unrelated"]=first.receipt
        with self.assertRaises(RecoveryRequired):next_terminal_cleanup(inventory,live,folders)
        del folders[first.folder][1]["unrelated"]
        folders[first.folder]=((7,999),folders[first.folder][1])
        with self.assertRaises(RecoveryRequired):next_terminal_cleanup(inventory,live,folders)
        folders[first.folder]=(dict(inventory.directories)[first.folder],folders[first.folder][1])
        with self.assertRaises(RecoveryRequired):next_terminal_cleanup(inventory,{"data/association.db":None,"data/core.db":None},folders)

    def test_empty_directory_cleanup_allows_only_exact_contiguous_prefix(self):
        from awqm.windows_reset_terminal import next_terminal_directory_cleanup
        inventory=self.cleanup()
        live=dict(inventory.live)
        first,second,third=inventory.directories
        folders={folder:(identity,{}) for folder,identity in inventory.directories}
        self.assertEqual(next_terminal_directory_cleanup(inventory,live,folders),first)
        folders[second[0]]=None
        with self.assertRaises(RecoveryRequired):
            next_terminal_directory_cleanup(inventory,live,folders)
        folders[second[0]]=(second[1],{"unexpected":None})
        with self.assertRaises(RecoveryRequired):
            next_terminal_directory_cleanup(inventory,live,folders)
        folders[second[0]]=((7,999),{})
        with self.assertRaises(RecoveryRequired):
            next_terminal_directory_cleanup(inventory,live,folders)
        folders[second[0]]=(second[1],{})
        for removed,following in ((first,second),(second,third),(third,None)):
            folders[removed[0]]=None
            self.assertEqual(next_terminal_directory_cleanup(inventory,live,folders),following)
        with self.assertRaises(RecoveryRequired):
            next_terminal_directory_cleanup(inventory,{},folders)

    def test_closeout_reconstitutes_after_old_receipts_gone_and_rejects_drift(self):
        from dataclasses import replace
        from awqm.windows_reset_terminal import (terminal_control_leaves,terminal_closeout_bytes,
                                                 decode_terminal_closeout)
        leaves=terminal_control_leaves(self.plan,self.intent)
        terminal=self.evidence().bytes()
        raw=(self.proof.bytes(),self.custody.bytes(),self.mixed.bytes(),terminal,self.intent.bytes())
        controls=tuple((leaf,(7,100+i),data) for i,(leaf,data) in enumerate(zip(leaves,raw)))
        payload,inventory=terminal_closeout_bytes(self.plan,self.intent,self.owner,"commit",controls)
        self.assertEqual(decode_terminal_closeout(payload,self.plan,self.intent,self.owner,"commit"),
                         (controls,inventory))
        for candidate,plan,owner,disposition in (
                (payload+b"\n",self.plan,self.owner,"commit"),
                (payload.replace(b'"controls":[',b'"junk":null,"controls":['),self.plan,self.owner,"commit"),
                (payload,self.plan,self.owner,"rollback"),
                (payload,replace(self.plan,signature="c"*64),self.owner,"commit"),
                (payload,self.plan,self.owner+"3","commit")):
            with self.assertRaises(RecoveryRequired):
                decode_terminal_closeout(candidate,plan,self.intent,owner,disposition)
        for changed in ((controls[1],controls[0],*controls[2:]),
                        ((leaves[0],(7,101),raw[0]),*controls[1:]),
                        (*controls[:-1],(leaves[-1],(7,999),b"foreign"))):
            with self.assertRaises(RecoveryRequired):
                terminal_closeout_bytes(self.plan,self.intent,self.owner,"commit",changed)

    def test_control_retirement_exact_prefix_marker_never_selected(self):
        from awqm.uninstall_scope import RESET_MARKER
        from awqm.windows_reset_terminal import next_terminal_control_cleanup
        controls=(("proof-a",(7,101),b"a"),("proof-b",(7,102),b"b"),
                  (RESET_MARKER,(7,103),b"marker"))
        seen={name:(identity,raw) for name,identity,raw in controls}
        self.assertEqual(next_terminal_control_cleanup(controls,seen),"proof-a")
        seen["proof-b"]=None
        with self.assertRaises(RecoveryRequired):
            next_terminal_control_cleanup(controls,seen)
        seen["proof-b"]=((7,999),b"b")
        seen["proof-a"]=None
        with self.assertRaises(RecoveryRequired):
            next_terminal_control_cleanup(controls,seen)
        seen["proof-b"]=controls[1][1:]
        self.assertEqual(next_terminal_control_cleanup(controls,seen),"proof-b")
        seen["proof-b"]=None
        self.assertIsNone(next_terminal_control_cleanup(controls,seen))
        seen[RESET_MARKER]=None
        with self.assertRaises(RecoveryRequired):
            next_terminal_control_cleanup(controls,seen)

    def test_final_marker_requires_no_old_proofs_and_exact_original_marker(self):
        from awqm.uninstall_scope import RESET_MARKER
        from awqm.windows_reset_terminal import terminal_marker_state
        controls=(("proof-a",(7,101),b"a"),(RESET_MARKER,(7,102),b"marker"))
        seen={name:(identity,raw) for name,identity,raw in controls}
        with self.assertRaises(RecoveryRequired):
            terminal_marker_state(controls,seen)
        seen[RESET_MARKER]=None
        with self.assertRaises(RecoveryRequired):
            terminal_marker_state(controls,seen)
        seen["proof-a"]=None
        self.assertEqual(terminal_marker_state(controls,seen),"completed")
        seen[RESET_MARKER]=((7,999),b"marker")
        with self.assertRaises(RecoveryRequired):
            terminal_marker_state(controls,seen)
        seen[RESET_MARKER]=controls[-1][1:]
        self.assertEqual(terminal_marker_state(controls,seen),"ready")
