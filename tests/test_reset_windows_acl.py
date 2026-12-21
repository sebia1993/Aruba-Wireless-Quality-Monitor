"""Contract for reading reset staging ACLs from an already-held Windows handle."""
from types import SimpleNamespace
import sys
import unittest
from unittest.mock import patch

from awqm import windows_security

OWNER = "S-1-5-21-123-456-789-1001"
SYSTEM = "S-1-5-18"
EVERYONE = "S-1-1-0"


class ResetWindowsAcl(unittest.TestCase):
    def check(self, entries, *, owner=OWNER, protected=True, required=True):
        acl = (None if entries is None else SimpleNamespace(
            GetAceCount=lambda: len(entries), GetAce=lambda index: entries[index]))
        sd = SimpleNamespace(GetSecurityDescriptorOwner=lambda: owner,
                             GetSecurityDescriptorDacl=lambda: acl,
                             GetSecurityDescriptorControl=lambda: (0x1000 if protected else 0, 1))
        handle = object()
        def security_info(obj, object_type, flags):
            self.assertIs(obj, handle)
            self.assertEqual((object_type, flags), (1, 5))
            return sd
        security = SimpleNamespace(SE_FILE_OBJECT=1, OWNER_SECURITY_INFORMATION=1,
                                   DACL_SECURITY_INFORMATION=4, SE_DACL_PROTECTED=0x1000,
                                   GetSecurityInfo=security_info, ConvertSidToStringSid=lambda sid: sid)
        with patch.dict(sys.modules, win32security=security):
            return windows_security.check_reset_stage_handle_acl(
                handle, OWNER, require_protected=required)

    def test_same_held_handle_owner_and_known_admin_only(self):
        self.check([((0,0),0x1f01ff,OWNER), ((0,0),0x1f01ff,SYSTEM)])
        self.check([((0,16),0x1f01ff,OWNER)], protected=False, required=False)

    def test_wrong_owner_public_grant_and_nonprotected_directory_fail(self):
        self.assertRaises(ValueError, self.check, [], owner=EVERYONE)
        self.assertRaises(ValueError, self.check, [((0,0),1,EVERYONE)])
        self.assertRaises(ValueError, self.check, [((0,8),1,EVERYONE)])
        self.assertRaises(ValueError, self.check, [], protected=False)

    def test_missing_unrecognized_and_malformed_acl_fail(self):
        self.assertRaises(ValueError,self.check,None)
        self.assertRaises(ValueError,self.check,[((42,0),1,OWNER)])
        self.assertRaises(ValueError,self.check,[()])
        self.assertRaises(ValueError,self.check,["invalid"])
