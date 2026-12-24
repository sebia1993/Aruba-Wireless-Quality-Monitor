"""Synthetic Service transaction proof and explicit one-use admission tests."""
from datetime import datetime, timezone
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from contextlib import contextmanager
from unittest.mock import patch

from awqm.data_reset import Mode, StalePlan, _identity, _preview_inventory
from awqm.service_config import load_config
from awqm import service_reset_admission as admission
from awqm import service_reset_custody as custody
from awqm import service_reset_seal as seal
from awqm import service_reset_transaction as tx


class ServiceTransactionTests(unittest.TestCase):
    def setUp(self):
        self.root=Path(self.enterContext(TemporaryDirectory())).resolve()/'AWQM'
        for name in ('config','secrets','data','backup','logs'):
            (self.root/name).mkdir(parents=True)
        (self.root/'config/service.json').write_text(json.dumps({
            'version':1,'mode':'diagnostic','windows_account':'fixture-service','site':'fixture',
            'known_hosts':'secrets/fixture-hosts','controllers':[{'id':'WLC1','ip':'192.0.2.1',
            'username':'fixture','credential':'secrets/device.dpapi'}]}))
        for name in ('secrets/fixture-hosts','secrets/device.dpapi','data/association.db'):
            (self.root/name).write_bytes(b'synthetic')
        self.owner='S-1-5-21-1'
        self.sid='S-1-5-21-2'
        self.root_id=(10,20)

    def proof(self,mode=Mode.FULL):
        cfg=load_config(self.root)
        plan=_preview_inventory(self.root,'service',mode,admission._service_inventory(cfg))
        review=admission.ServiceScopeReview(admission.Operation.RESET,plan,self.owner,self.sid,
                                            self.root_id,admission._config_binding(self.root))
        dirs=(('',self.root_id,b'a'*32),('config',(10,21),b'b'*32),
              ('data',(10,22),b'c'*32),('secrets',(10,23),b'd'*32))
        ids=dict((name,identity) for name,identity,_ in dirs)
        records=[]
        for i,(name,meta) in enumerate(plan.identities):
            records.append((name,ids[name.split('/')[0] if '/' in name else ''],((10,30+i),meta[2],
                            datetime(2026,12,23,tzinfo=timezone.utc),'f'*64),b'e'*32))
        observed=custody.ServiceScopeCustody(review,dirs,tuple(records))
        reg=seal.RegistrationProof('AWQM',self.sid,'stopped','7'*64)
        return tx.build_transaction_proof(observed,reg,stat_root=_identity(self.root)[:2],
                                          service_refs=tx._configured_refs(cfg),intent_id='8'*32)

    def test_full_original_proof_decodes_without_live_config(self):
        proof=self.proof()
        raw=proof.bytes()
        (self.root/'config/service.json').unlink()
        recovered=tx.decode_transaction_proof(raw,self.root,proof.intent,proof.seal)
        self.assertEqual(recovered,proof)
        self.assertIn('secrets/device.dpapi',recovered.plan.purge_files)
        self.assertIn('secrets/fixture-hosts',recovered.plan.purge_files)
        self.assertFalse(recovered.public()['can_execute'])

    def test_history_original_proof_uses_shared_classification(self):
        proof=self.proof(Mode.HISTORY)
        self.assertEqual(proof.plan.purge_files,('data/association.db',))
        self.assertNotIn('secrets/device.dpapi',proof.plan.purge_files)
        self.assertIn('secrets/device.dpapi',dict(proof.plan.identities))
        self.assertEqual(tx.decode_transaction_proof(proof.bytes(),self.root,proof.intent,proof.seal),proof)

    def test_tampered_custody_or_reference_refused(self):
        proof=self.proof()
        obj=json.loads(proof.bytes())
        obj['custody']['files'][0][5]='a'*64
        with self.assertRaises(StalePlan):
            tx.decode_transaction_proof(tx._canonical(obj),self.root,proof.intent,proof.seal)
        obj=json.loads(proof.bytes())
        obj['service_refs']=['config/service.json']
        with self.assertRaises(StalePlan):
            tx.decode_transaction_proof(tx._canonical(obj),self.root,proof.intent,proof.seal)

    def test_marker_first_and_native_recovery_after_config_disappears(self):
        from awqm import windows_security, service_reset_seal
        from awqm.uninstall_scope import RESET_MARKER
        proof=self.proof()
        consent=tx.ServiceTransactionConsent()
        token=consent.issue(proof,admin=self.owner,operation=admission.Operation.RESET,
                            mode=Mode.FULL,confirmed=True,backup=False)
        stored={}; writes=[]
        def write(root,leaf,expected_root,owner,data,*,authorized):
            self.assertEqual((root,expected_root,owner),(self.root,self.root_id,self.owner))
            self.assertTrue(authorized())
            self.assertNotIn(leaf,stored)
            stored[leaf]=((10,100+len(stored)),data)
            writes.append(leaf)
            return stored[leaf][0]
        @contextmanager
        def hold(root,leaf,expected_root,owner,*,include_identity=False):
            self.assertEqual((root,expected_root,owner),(self.root,self.root_id,self.owner))
            yield stored[leaf] if include_identity else stored[leaf][1]
        with patch.object(windows_security,'current_sid',return_value=self.owner), \
             patch.object(service_reset_seal,'_require_native_seal_root'), \
             patch.object(service_reset_seal,'verify_service_registration',return_value=True), \
             patch.object(windows_security,'_write_private_reset_evidence',side_effect=write), \
             patch.object(windows_security,'_hold_windows_reset_evidence',side_effect=hold):
            receipt=tx._persist_native_preparation(proof,installed=Path('/fixture/not-installed'),
                       consent=consent,token=token,authorized=lambda:True,live_proof=lambda:proof)
            self.assertEqual(writes,[RESET_MARKER,'.awqm-reset-service-seal-'+proof.intent.id,
                                     '.awqm-reset-service-transaction-'+proof.intent.id])
            self.assertFalse(receipt.public()['can_execute'])
            (self.root/'config/service.json').unlink()
            self.assertEqual(tx._read_native_preparation(self.root,Path('/fixture/not-installed'),
                       operation_id=proof.intent.id,root_identity=self.root_id,owner=self.owner,
                       registration_name='AWQM',authorized=lambda:True),receipt)
            late=self.root/'config/observation-restore-pointer.json'
            late.write_bytes(b'{"phase":"pending"}')
            with self.assertRaises(admission.SelectedServiceStorageNotAdmitted):
                tx._read_native_preparation(self.root,Path('/fixture/not-installed'),
                       operation_id=proof.intent.id,root_identity=self.root_id,owner=self.owner,
                       registration_name='AWQM',authorized=lambda:True)
            self.assertEqual(late.read_bytes(),b'{"phase":"pending"}')
            self.assertEqual(stored[RESET_MARKER][1],proof.intent.bytes())

    def test_host_admin_executor_is_hard_disabled_before_native_qualification(self):
        from awqm import service_reset_host_backend as backend
        from unittest.mock import patch
        proof=self.proof()
        consent=tx.ServiceTransactionConsent()
        token=consent.issue(proof,admin=self.owner,operation=admission.Operation.RESET,
                            mode=Mode.FULL,confirmed=True,backup=False)
        with patch.object(backend,'REGISTERED_RESET_NO_BACKUP_QUALIFIED',False), patch.object(backend,'_arm_reviewed_service_preparation') as arm:
            with self.assertRaises(StalePlan):
                backend.execute_approved_service_transaction(proof,consent,token,authorized=lambda:True)
            arm.assert_not_called()
        with patch.object(backend,'REGISTERED_RESET_NO_BACKUP_RECOVERY_QUALIFIED',False), patch.object(backend,'_resume_native_service_transaction',return_value='blocked') as resume:
            backend.recover_approved_service_transaction(proof.intent.id,'rollback',authorize=lambda *_:True)
            self.assertFalse(resume.call_args.kwargs['permit'](proof))
        self.assertTrue(backend._recovery_proof_qualified(proof,'commit'))
        self.assertTrue(backend._recovery_proof_qualified(proof,'rollback'))
        self.assertFalse(backend._recovery_proof_qualified(proof,'invalid'))

    def test_exact_product_operation_qualification_matrix(self):
        from awqm import service_reset_host_backend as backend
        for op in (admission.Operation.RESET,admission.Operation.UNINSTALL):
            for mode in (Mode.HISTORY,Mode.FULL):
                self.assertTrue(backend.execution_qualified(op,mode))
                self.assertTrue(backend.execution_qualified(op,mode,backup=True))
                self.assertEqual(backend.recovery_dispositions(op,mode,backup=True,allowed=('commit','rollback')),('commit','rollback'))
                self.assertEqual(backend.recovery_dispositions(op,mode,backup=False,allowed=('commit','rollback')),
                    ('commit','rollback'))
        self.assertFalse(backend.execution_qualified('uninstall',Mode.FULL))
        self.assertEqual(backend.recovery_dispositions(admission.Operation.UNINSTALL,Mode.FULL,
            backup=False,allowed=([],)),())

    def test_inherited_acl_refused_before_any_external_destination_admission(self):
        from awqm import service_reset_backup_native as native,service_reset_transfer as transfer
        from awqm.data_reset_fence import RecoveryRequired
        (self.root/'data/radio_5m_202612.db').write_bytes(b'synthetic aggregate')
        proof=self.proof(Mode.HISTORY)
        @contextmanager
        def held(*args,**kwargs):yield lambda:proof.intent.root_identity
        with patch.object(native.admission,'_held_service',side_effect=held), \
             patch.object(native,'_native_installed',return_value=self.root), \
             patch.object(native,'_snapshot_under_guard',return_value=proof), \
             patch.object(transfer,'_protected_acl',side_effect=StalePlan("inherited ACL requires qualification")) as acl, \
             patch.object(native,'_hold_external_destination') as dest:
            with self.assertRaises(RecoveryRequired):
                native.review_service_external_backup(proof,r'E:\parent\external',
                    authorized=lambda:True,partial_acknowledged=True)
            acl.assert_called_once()
            dest.assert_not_called()

    def test_backed_history_preserves_mixed_database_and_roundtrips_receipt(self):
        from awqm.service_reset_backup_scope import bind_service_backup_review
        from awqm.windows_reset_backup import WindowsResetBackupReceipt
        (self.root/'data/association.db').unlink()
        (self.root/'data/radio_5m_202612.db').write_bytes(b'synthetic aggregate')
        import sqlite3
        from contextlib import closing
        from awqm.reset_management_capsule import render_management_continuity,decode_management_continuity
        from awqm.data_reset_fence import RecoveryRequired
        path=self.root/'devices.sqlite3'
        with closing(sqlite3.connect(path)) as db:
            db.executescript("CREATE TABLE management_area_windows(area,slot,host,lo,hi);"
                "INSERT INTO management_area_windows VALUES('fixture','one','synthetic',1,2);")
            db.commit()
        with self.assertRaises(RecoveryRequired):render_management_continuity(path)
        with closing(sqlite3.connect(path)) as db:
            db.executescript("DROP TABLE management_area_windows;"
                "CREATE TABLE management_area_windows(area TEXT NOT NULL,slot TEXT NOT NULL,host TEXT NOT NULL,"
                "lo INTEGER NOT NULL,hi INTEGER NOT NULL,PRIMARY KEY(area,slot,host,lo));"
                "INSERT INTO management_area_windows VALUES('fixture','one','synthetic',1,2);"
                "CREATE TABLE retained_config(key,value);INSERT INTO retained_config VALUES('fixture','keep');")
            db.commit()
        capsule=render_management_continuity(path)
        self.assertEqual(decode_management_continuity(capsule)['intervals'],[[1,1,1,1,2]])
        self.assertNotIn(b'fixture',capsule);self.assertNotIn(b'synthetic',capsule);self.assertNotIn(b'keep',capsule)
        proof=self.proof(Mode.HISTORY)
        self.assertEqual(proof.plan.mixed_databases,('devices.sqlite3',))
        reviewed=bind_service_backup_review(proof,destination=r'E:\parent\external',
            destination_identity=(20,21),snapshot_id='a'*32,partial_acknowledged=True)
        self.assertEqual(reviewed.partial_coverage.selected,('data/radio_5m_202612.db','devices.sqlite3'))
        from hashlib import sha256
        record,registry=(next(row[2] for row in proof.custody.file_proofs if row[0]==name)
                         for name in reviewed.partial_coverage.selected)
        receipt=WindowsResetBackupReceipt(reviewed,(20,22),(20,23),
            (('data/radio_5m_202612.db','0001.db',record[0],record[1],record[3],record[3],(20,24)),
             ('devices.sqlite3','0002.continuity.json',registry[0],registry[1],registry[3],sha256(capsule).hexdigest(),(20,25))))
        backed=tx.bind_backed_service_transaction(proof,receipt)
        self.assertEqual(backed.plan,proof.plan)
        self.assertEqual(tx.decode_transaction_proof(backed.bytes(),self.root,backed.intent,backed.seal),backed)

    def test_consent_is_single_use_exact_scope_and_mode(self):
        proof=self.proof()
        authority=tx.ServiceTransactionConsent(clock=lambda:100)
        with self.assertRaises(StalePlan):
            authority.issue(proof,admin=self.owner,operation=admission.Operation.RESET,
                            mode=Mode.HISTORY,confirmed=True,backup=False)
        token=authority.issue(proof,admin=self.owner,operation=admission.Operation.RESET,
                              mode=Mode.FULL,confirmed=True,backup=False)
        with self.assertRaises(StalePlan):
            authority.consume(token,proof,admin='S-1-5-21-9',authorized=lambda:True)
        token=authority.issue(proof,admin=self.owner,operation=admission.Operation.RESET,
                              mode=Mode.FULL,confirmed=True,backup=False)
        self.assertTrue(authority.consume(token,proof,admin=self.owner,authorized=lambda:True))
        with self.assertRaises(StalePlan):
            authority.consume(token,proof,admin=self.owner,authorized=lambda:True)


if __name__=='__main__':
    unittest.main()
