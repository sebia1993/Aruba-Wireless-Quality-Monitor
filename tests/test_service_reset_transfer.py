"""Service transfer prefix/rollback and terminal proof (synthetic only)."""
from datetime import datetime,timezone
from dataclasses import replace
import unittest
from contextlib import contextmanager
from unittest.mock import patch
from types import SimpleNamespace
from awqm.data_reset import Mode,StalePlan
from awqm.data_reset_fence import RecoveryRequired
from awqm import service_reset_transfer as move
import test_service_reset_transaction as fixture


class ServiceTransferTests(unittest.TestCase):
    setUp=fixture.ServiceTransactionTests.setUp
    proof=fixture.ServiceTransactionTests.proof
    def manifest(self,mode):
        if mode is Mode.HISTORY:
            (self.root/'data/core.db').write_bytes(b'fixture mixed')
        proof=self.proof(mode)
        prepared=move.ServicePreparedReceipt(proof,(10,91),(10,92),(10,93))
        originals={name:(receipt,acl) for name,_,receipt,acl in proof.custody.file_proofs}
        replacements=()
        stage=None
        if mode is Mode.HISTORY:
            stage=(10,95)
            replacements=(('data/core.db',((10,96),4,datetime(2026,12,23,tzinfo=timezone.utc),'a'*64),
                           originals['data/core.db'][1]),)
        result=move.create_transfer_manifest(prepared,(10,94),stage,replacements)
        return result,originals

    def test_full_transfer_and_rollback_prefix(self):
        manifest,originals=self.manifest(Mode.FULL)
        observed=tuple((originals[n],None,None) for n in manifest.targets)
        phases=move.classify_service_transfer(manifest,observed)
        step=move.next_service_move(manifest,phases,rollback=False)
        self.assertEqual((step.index,step.action),(1,'hold_original'))
        self.assertEqual(move.native_target_leaf(manifest,step),'00001.service-original')
        after=move.classify_service_transfer(manifest,((None,originals[manifest.targets[0]],None),*observed[1:]))
        undo=move.next_service_move(manifest,after,rollback=True)
        self.assertEqual((undo.index,undo.action),(1,'restore_original'))
        self.assertEqual(move.native_target_leaf(manifest,undo),manifest.targets[0].split('/')[-1])
        with self.assertRaises(RecoveryRequired):
            move.classify_service_transfer(manifest,(observed[0],(None,originals[manifest.targets[1]],None),*observed[2:]))

    def test_history_mixed_original_and_replacement_prefix(self):
        manifest,originals=self.manifest(Mode.HISTORY)
        replaced=dict((name,(receipt,acl)) for name,receipt,acl in manifest.replacements)
        observed=((None,originals[manifest.targets[0]],None),
                  (originals[manifest.targets[1]],None,replaced[manifest.targets[1]]))
        phases=move.classify_service_transfer(manifest,observed)
        step=move.next_service_move(manifest,phases,rollback=False)
        self.assertEqual((step.index,step.action),(2,'hold_original'))
        next_phases=move.classify_service_transfer(manifest,(observed[0],
                    (None,originals[manifest.targets[1]],replaced[manifest.targets[1]])))
        copy=move.next_service_move(manifest,next_phases,rollback=False)
        self.assertEqual(copy.action,'publish_replacement')
        terminal=move.classify_service_transfer(manifest,(observed[0],
                   (replaced[manifest.targets[1]],originals[manifest.targets[1]],None)))
        self.assertIsNone(move.next_service_move(manifest,terminal,rollback=False))
        self.assertEqual(move.next_service_move(manifest,terminal,rollback=True).action,'unpublish_replacement')
        self.assertFalse(move.create_terminal(manifest,terminal,'commit').public()['can_execute'])

    def test_commit_cleanup_exact_prefix_and_directory_order(self):
        from awqm import service_reset_cleanup as cleanup
        manifest,originals=self.manifest(Mode.FULL)
        terminal=move.create_terminal(manifest,("held",)*len(manifest.targets),"commit")
        targets=cleanup.cleanup_targets(terminal)
        values=tuple((t.receipt,t.acl) for t in targets)
        dirs=(True,)
        self.assertEqual(cleanup.next_cleanup(terminal,values,dirs),("file",0))
        self.assertEqual(cleanup.next_cleanup(terminal,(None,*values[1:]),dirs),("file",1))
        with self.assertRaises(RecoveryRequired):
            cleanup.next_cleanup(terminal,(values[0],None,*values[2:]),dirs)
        with self.assertRaises(RecoveryRequired):
            cleanup.next_cleanup(terminal,values,(False,))
        self.assertEqual(cleanup.next_cleanup(terminal,(None,)*len(values),dirs),("directory",0))
        self.assertIsNone(cleanup.next_cleanup(terminal,(None,)*len(values),(False,)))

    def test_rollback_cleanup_only_replacement_copies(self):
        from awqm import service_reset_cleanup as cleanup
        manifest,_=self.manifest(Mode.HISTORY)
        terminal=move.create_terminal(manifest,("untouched","untouched"),"rollback")
        targets=cleanup.cleanup_targets(terminal)
        self.assertEqual(len(targets),1)
        self.assertEqual(targets[0].folder,'stage')
        value=(targets[0].receipt,targets[0].acl)
        self.assertEqual(cleanup.next_cleanup(terminal,(value,),(True,True)),("file",0))
        with self.assertRaises(RecoveryRequired):
            cleanup.next_cleanup(terminal,(None,),(True,False))

    def test_native_closeout_replay_retires_marker_last_without_config(self):
        from awqm import service_reset_cleanup as cleanup, windows_security, service_reset_seal
        from awqm.uninstall_scope import RESET_MARKER
        manifest,_=self.manifest(Mode.FULL)
        p=manifest.prepared; proof=p.proof; intent=proof.intent
        terminal=move.create_terminal(manifest,("held",)*len(manifest.targets),"commit")
        ids=(p.transaction_identity,p.seal_identity,(10,97),(10,98),p.marker_identity)
        payloads=(proof.bytes(),proof.seal.bytes(),manifest.bytes(),terminal.bytes(),intent.bytes())
        controls=tuple(zip(cleanup._control_leaves(intent),ids,payloads,strict=True))
        closeout=cleanup.ServiceCloseout(terminal,controls)
        raw=closeout.bytes()
        (self.root/'config/service.json').unlink()
        self.assertEqual(cleanup._decode_closeout(raw,self.root,self.root_id,self.owner,intent.id,"AWQM","commit"),closeout)
        with self.assertRaises(RecoveryRequired):
            cleanup._decode_closeout(raw,self.root,self.root_id,self.owner,intent.id,"AWQM","rollback")
        close_leaf=".awqm-reset-service-closeout-"+intent.id
        stored={name:(identity,data) for name,identity,data in controls}
        stored[close_leaf]=((10,99),raw)
        disposed=[]
        class Missing(Exception):
            winerror=2
        @contextmanager
        def hold(root,leaf,root_id,owner,*,include_identity=False,delete_access=False):
            self.assertEqual((root,root_id,owner),(self.root,self.root_id,self.owner))
            if leaf not in stored:
                raise Missing()
            identity,data=stored[leaf]
            yield (SimpleNamespace(identity=identity,leaf=leaf),data) if delete_access else (identity,data)
        def delete(target):
            self.assertIn(target.leaf,stored)
            del stored[target.leaf]
            disposed.append(target.leaf)
        with patch.object(windows_security,'current_sid',return_value=self.owner), \
             patch.object(windows_security,'_hold_windows_reset_evidence',side_effect=hold), \
             patch.object(windows_security,'_delete_held_terminal_receipt',side_effect=delete), \
             patch.object(service_reset_seal,'_require_native_seal_root'), \
             patch.object(cleanup,'_observe_cleanup',return_value=None), \
             patch.object(cleanup,'verify_service_registration',return_value=True):
            args=dict(operation_id=intent.id,root_id=self.root_id,owner=self.owner,registration_name="AWQM",
                      disposition="commit",authorized=lambda:True)
            self.assertEqual(cleanup._finish_closeout_locked(self.root,self.root,**args),"completed")
            self.assertEqual(disposed,list(cleanup._control_leaves(intent)))
            self.assertEqual(disposed[-1],RESET_MARKER)
            self.assertEqual(set(stored),{close_leaf})
            self.assertEqual(cleanup._finish_closeout_locked(self.root,self.root,**args),"completed")
            self.assertEqual(disposed,list(cleanup._control_leaves(intent)))

    def test_acl_changed_or_aliased_receipt_is_refused(self):
        manifest,originals=self.manifest(Mode.HISTORY)
        replaced=dict((name,(receipt,acl)) for name,receipt,acl in manifest.replacements)
        original=originals[manifest.targets[0]]
        with self.assertRaises(RecoveryRequired):
            move.classify_service_transfer(manifest,(((original[0],b'changed'),None,None),
                (originals[manifest.targets[1]],None,replaced[manifest.targets[1]])))
        with self.assertRaises(StalePlan):
            move.create_transfer_manifest(manifest.prepared,manifest.holding,manifest.stage,
                ((manifest.targets[1], originals[manifest.targets[1]][0], originals[manifest.targets[1]][1]),))


if __name__=='__main__':
    unittest.main()
