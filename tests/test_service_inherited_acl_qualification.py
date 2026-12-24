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

    def test_fixture_move_leaves_use_existing_strict_native_target_abi(self):
        from awqm.windows_security import _reset_rename_request
        for leaf in ("0001.original","0002.sqlite","devices.sqlite3"):
            payload=_reset_rename_request(123,leaf)
            self.assertIn(leaf.encode("utf-16-le"),payload)
        for unsupported in ("00001.original","00002.sqlite","arbitrary.txt","../devices.sqlite3"):
            with self.assertRaises(ValueError):
                _reset_rename_request(123,unsupported)
