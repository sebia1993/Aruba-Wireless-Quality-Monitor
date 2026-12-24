"""Canonical Service registration evidence; all SCM and files are synthetic."""
from datetime import datetime, timezone
from unittest.mock import patch
import unittest
from pathlib import Path

from awqm.data_reset import Mode, ResetPlan, StalePlan
from awqm.service_reset_admission import Operation, ServiceScopeReview
from awqm.service_reset_custody import ServiceScopeCustody
from awqm import service_reset_seal as seal


class ServiceSealTest(unittest.TestCase):
    def setUp(self):
        self.review = ServiceScopeReview(Operation.RESET,
            ResetPlan(Path('/fixture/ProgramData/AWQM'), 'service', Mode.FULL,
                      ('config/service.json',), (), 'a'*64,
                      (('config/service.json',(10,3,5,7,9)),),5,False,0,0),
            'S-1-5-21-1','S-1-5-21-2',(10,2),b'c'*32)
        self.custody = ServiceScopeCustody(self.review,
            (('',(10,2),b'd'*32),('config',(10,4),b'e'*32)),
            (('config/service.json',(10,4),
              ((10,3),5,datetime(2026,12,23,tzinfo=timezone.utc),'f'*64),b'g'*32),))
        self.installed = Path('/fixture/Program Files/AWQM')
        self.registration = seal.RegistrationProof('AWQM', self.review.service_sid, 'stopped', 'b'*64)

    def test_seal_is_canonical_and_binds_custody(self):
        proof = seal.make_service_seal(self.custody, self.registration, intent_id='1'*32)
        self.assertEqual(seal.decode_service_seal(proof.bytes(), expected_id='1'*32,
                        expected_root=self.review.ntfs_identity, expected_admin=self.review.administrator_sid), proof)
        self.assertNotIn('config/service.json', proof.bytes().decode('ascii'))
        self.assertNotIn(str(self.review.plan.root), proof.bytes().decode('ascii'))
        self.assertFalse(proof.public()['can_execute'])
        with self.assertRaises(StalePlan):
            seal.decode_service_seal(proof.bytes().replace(b'"scope":"service"',b'"scope":"desktop"'),
                    expected_id='1'*32, expected_root=self.review.ntfs_identity,
                    expected_admin=self.review.administrator_sid)

    def test_revalidation_uses_sealed_sid_not_removed_config(self):
        proof = seal.make_service_seal(self.custody, self.registration, intent_id='1'*32)
        with patch.object(seal,'read_registration',return_value=self.registration) as query:
            self.assertTrue(seal.verify_service_registration(proof, self.installed,
                            current_admin=self.review.administrator_sid))
            query.assert_called_once_with('AWQM',self.installed,self.review.service_sid,
                                          expected_state='stopped')
        with patch.object(seal,'read_registration',return_value=seal.RegistrationProof(
                      'AWQM',self.review.service_sid,'stopped','d'*64)):
            with self.assertRaises(StalePlan):
                seal.verify_service_registration(proof,self.installed,current_admin=self.review.administrator_sid)

    def test_wrong_registration_or_scope_never_seals(self):
        for wrong in (seal.RegistrationProof('AWQM','S-1-5-21-9','stopped','b'*64),
                      seal.RegistrationProof('AWQM',self.review.service_sid,'missing','b'*64)):
            with self.assertRaises(StalePlan):
                seal.make_service_seal(self.custody,wrong,intent_id='1'*32)


if __name__ == '__main__':
    unittest.main()
