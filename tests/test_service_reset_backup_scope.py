"""Service-only portable backup disclosure must not export configured secrets."""
from unittest import TestCase
import test_service_reset_transaction as fixture_module
from awqm.data_reset import Mode
from awqm.data_reset_fence import RecoveryRequired

class ServiceResetBackupScope(TestCase):
    def fixture(self, mode):
        fixture=fixture_module.ServiceTransactionTests()
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        (fixture.root/'data/radio_5m_202612.db').write_bytes(b'synthetic')
        return fixture.proof(mode)

    def test_history_only_explicit_exportable_targets(self):
        from awqm.service_reset_backup_scope import review_service_backup_coverage
        proof=self.fixture(Mode.HISTORY)
        coverage=review_service_backup_coverage(proof)
        self.assertEqual(coverage.selected,('data/radio_5m_202612.db',))
        self.assertEqual(coverage.credentials,())
        self.assertEqual(coverage.unsupported,('data/association.db',))

    def test_full_configured_refs_and_credentials_never_export(self):
        from awqm.service_reset_backup_scope import review_service_backup_coverage
        proof=self.fixture(Mode.FULL)
        coverage=review_service_backup_coverage(proof)
        self.assertEqual(coverage.selected,('data/radio_5m_202612.db',))
        self.assertEqual(coverage.credentials,('config/service.json','secrets/device.dpapi','secrets/fixture-hosts'))
        self.assertFalse(set(coverage.selected)&set(proof.service_refs))

    def test_stale_or_forged_proof_refused(self):
        from dataclasses import replace
        from awqm.service_reset_backup_scope import review_service_backup_coverage
        proof=self.fixture(Mode.FULL)
        with self.assertRaises(RecoveryRequired):
            review_service_backup_coverage(replace(proof,service_refs=()))
        with self.assertRaises(RecoveryRequired):
            review_service_backup_coverage(proof.plan)

    def test_external_receipt_binds_exact_custody_and_distinct_destination(self):
        from dataclasses import replace
        from awqm.service_reset_backup_scope import bind_service_backup_review,validate_service_backup_receipt
        from awqm.windows_reset_backup import WindowsResetBackupReceipt
        proof=self.fixture(Mode.HISTORY)
        review=bind_service_backup_review(proof, destination=r'E:\external',destination_identity=(20,21),
                                          snapshot_id='a'*32,partial_acknowledged=True)
        receipt=next(row[2] for row in proof.custody.file_proofs if row[0]==review.partial_coverage.selected[0])
        row=(review.partial_coverage.selected[0],'0001.db',receipt[0],receipt[1],receipt[3],receipt[3],(20,24))
        exact=WindowsResetBackupReceipt(review,(20,22),(20,23),(row,))
        self.assertEqual(validate_service_backup_receipt(proof,review,exact),exact)
        with self.assertRaises(RecoveryRequired):
            validate_service_backup_receipt(proof,review,replace(exact,rows=(row[:4]+('e'*64,)+row[5:],)))
        with self.assertRaises(RecoveryRequired):
            validate_service_backup_receipt(proof,review,replace(exact,manifest=(20,24)))
        with self.assertRaises(RecoveryRequired):
            bind_service_backup_review(proof,destination=r'E:\external',destination_identity=proof.intent.root_identity,
                                       snapshot_id='a'*32,partial_acknowledged=True)
        with self.assertRaises(RecoveryRequired):
            bind_service_backup_review(proof,destination=r'E:\external',destination_identity=(20,21),
                                       snapshot_id='a'*32,partial_acknowledged=False)

    def test_external_destination_excludes_machine_and_all_profiles(self):
        from awqm.service_reset_backup_native import _external_destination
        roots=(r'C:\ProgramData',r'C:\Program Files',r'C:\Users',r'D:\moved-profile')
        for value in (r'C:\Users\admin\backup',r'D:\moved-profile\AWQM',r'C:\ProgramData\AWQM',r'C:\Program Files\backup',r'C:\Users',r'\\server\share\backup'):
            with self.subTest(value=value),self.assertRaises(RecoveryRequired):
                _external_destination(value,roots)
        self.assertEqual(str(_external_destination(r'E:\backups',roots)),r'E:\backups')
        self.assertEqual(str(_external_destination(r'C:\isolated-backup',roots)),r'C:\isolated-backup')

    def test_new_storage_outcome_files_full_not_history(self):
        fixture=fixture_module.ServiceTransactionTests()
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        names=('config/manual-backup-outcome.json','config/observation-restore-outcome.json')
        for name in names:(fixture.root/name).write_text('{}')
        full=fixture.proof(Mode.FULL)
        history=fixture.proof(Mode.HISTORY)
        self.assertTrue(set(names)<=set(full.plan.purge_files))
        self.assertFalse(set(names)&set(history.plan.purge_files))
        self.assertTrue(set(names)<=dict(history.plan.identities).keys())

    def test_backed_transaction_roundtrip_and_explicit_consent(self):
        from awqm.service_reset_backup_scope import bind_service_backup_review
        from awqm.windows_reset_backup import WindowsResetBackupReceipt
        from awqm.service_reset_transaction import (bind_backed_service_transaction,decode_transaction_proof,ServiceTransactionConsent)
        from awqm.service_reset_admission import Operation
        from awqm.data_reset import StalePlan
        proof=self.fixture(Mode.HISTORY)
        review=bind_service_backup_review(proof,destination=r'E:\external',destination_identity=(20,21),
            snapshot_id='a'*32,partial_acknowledged=True)
        name=review.partial_coverage.selected[0]
        record=next(row[2] for row in proof.custody.file_proofs if row[0]==name)
        receipt=WindowsResetBackupReceipt(review,(20,22),(20,23),
            ((name,'0001.db',record[0],record[1],record[3],record[3],(20,24)),))
        backed=bind_backed_service_transaction(proof,receipt)
        self.assertTrue(backed.intent.backup)
        self.assertEqual(backed.backup_receipt,receipt)
        self.assertEqual(decode_transaction_proof(backed.bytes(),proof.plan.root,backed.intent,backed.seal),backed)
        with self.assertRaises(StalePlan):
            decode_transaction_proof(backed.bytes(),proof.plan.root,proof.intent,proof.seal)
        authority=ServiceTransactionConsent()
        with self.assertRaises(StalePlan):
            authority.issue(backed,admin=proof.seal.administrator_sid,operation=Operation.RESET,
                mode=Mode.HISTORY,confirmed=True,backup=False)
        token=authority.issue(backed,admin=proof.seal.administrator_sid,operation=Operation.RESET,
            mode=Mode.HISTORY,confirmed=True,backup=True)
        self.assertTrue(authority.consume(token,backed,admin=proof.seal.administrator_sid,authorized=lambda:True))
