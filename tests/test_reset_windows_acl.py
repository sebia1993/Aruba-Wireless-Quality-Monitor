"""Contract for reading reset staging ACLs from an already-held Windows handle."""
from types import SimpleNamespace
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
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

    def test_only_inherited_owner_rights_alias_for_exact_existing_file(self):
        owner_rights="S-1-3-4"
        self.check([((0,16),0x1f01ff,owner_rights),((0,16),0x1f01ff,SYSTEM)],
                   protected=False,required=False)
        for kwargs in ({"owner":EVERYONE,"protected":False,"required":False},
                       {"required":True}, {"protected":False,"required":True}):
            with self.assertRaises(ValueError):
                self.check([((0,16),0x1f01ff,owner_rights)],**kwargs)
        with self.assertRaises(ValueError):
            self.check([((0,0),0x1f01ff,owner_rights)],protected=False,required=False)
        for principal in (EVERYONE,"S-1-5-32-545","S-1-5-11","S-1-5-21-123-456-789-1002"):
            with self.assertRaises(ValueError):
                self.check([((0,16),0x1f01ff,owner_rights),((0,16),0x1f01ff,principal)],
                           protected=False,required=False)

    @unittest.skipUnless(sys.platform=="win32","native Windows mkdir ACL")
    def test_native_0700_directory_inherits_owner_rights_on_scoped_file(self):
        import win32api,win32con,win32file,win32security as sec
        owner=windows_security.current_sid()
        with TemporaryDirectory() as directory:
            parent=Path(directory)/"private"
            parent.mkdir(mode=0o700)
            path=parent/"fixture.db";path.write_bytes(b"synthetic")
            # Hosted elevated token may default to Administrators owner. Set
            # only this disposable file's owner to model the standard user.
            sd=sec.GetNamedSecurityInfo(str(path),sec.SE_FILE_OBJECT,sec.OWNER_SECURITY_INFORMATION)
            if sec.ConvertSidToStringSid(sd.GetSecurityDescriptorOwner())!=owner:
                sec.SetNamedSecurityInfo(str(path),sec.SE_FILE_OBJECT,sec.OWNER_SECURITY_INFORMATION,
                    sec.ConvertStringSidToSid(owner),None,None,None)
            sd=sec.GetNamedSecurityInfo(str(path),sec.SE_FILE_OBJECT,
                sec.OWNER_SECURITY_INFORMATION|sec.DACL_SECURITY_INFORMATION)
            self.assertEqual(sec.ConvertSidToStringSid(sd.GetSecurityDescriptorOwner()),owner)
            acl=sd.GetSecurityDescriptorDacl()
            grants=[(a[0][1],sec.ConvertSidToStringSid(a[2])) for a in
                    (acl.GetAce(i) for i in range(acl.GetAceCount())) if a[0][0]==0]
            self.assertIn((16,"S-1-3-4"),grants)
            volume=win32api.GetVolumeInformation(path.anchor)[1]&0xffffffff
            with windows_security.hold_reset_stage_object(path,owner,directory=False,volume=volume):
                pass
            with self.assertRaises(ValueError):
                with windows_security.hold_reset_stage_object(path,"S-1-1-0",directory=False,volume=volume):
                    pass
            self.assertEqual(path.read_bytes(),b"synthetic")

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
