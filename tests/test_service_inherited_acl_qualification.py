"""Only structural logic runs locally; no Service or native file moves."""
from unittest import TestCase
from dataclasses import replace
from tools.hosted_service_inherited_acl import AclObservation,require_equivalent_parents
from awqm.data_reset_fence import RecoveryRequired

class InheritedAclQualification(TestCase):
    def test_equivalent_parent_requires_exact_inheritance_identity_and_control(self):
        source=AclObservation((10,100),0x8404,3,0,'a'*64)
        stage=replace(source,identity=(10,101))
        require_equivalent_parents(source,stage)
        for mismatch in (source,replace(stage,identity=(11,101)),replace(stage,control=0x8004),
                         replace(stage,acl_digest='b'*64),replace(stage,inherited_count=0),
                         replace(stage,explicit_count=1)):
            with self.subTest(mismatch=mismatch),self.assertRaises(RecoveryRequired):
                require_equivalent_parents(source,mismatch)
