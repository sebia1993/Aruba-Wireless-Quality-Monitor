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

    def test_only_observed_owner_rights_alias_forms_for_exact_existing_file(self):
        owner_rights="S-1-3-4"
        self.check([((0,16),0x1f01ff,owner_rights),((0,16),0x1f01ff,SYSTEM)],
                   protected=False,required=False)
        for kwargs in ({"owner":EVERYONE,"protected":False,"required":False},
                       {"required":True}, {"protected":False,"required":True}):
            with self.assertRaises(ValueError):
                self.check([((0,16),0x1f01ff,owner_rights)],**kwargs)
        # Native standard-user full custody #732 retained this owner-only
        # ACE with flags 0 after moving the original into protected staging.
        self.check([((0,0),0x1f01ff,owner_rights)],protected=False,required=False)
        for flags in (1,2,3,4,8,17,255):
            with self.assertRaises(ValueError):
                self.check([((0,flags),0x1f01ff,owner_rights)],protected=False,required=False)
        for kwargs in ({"owner":EVERYONE,"protected":False,"required":False},
                       {"required":True}):
            with self.assertRaises(ValueError):
                self.check([((0,0),0x1f01ff,owner_rights)],**kwargs)
        for principal in (EVERYONE,"S-1-5-32-545","S-1-5-11","S-1-5-21-123-456-789-1002"):
            with self.assertRaises(ValueError):
                self.check([((0,16),0x1f01ff,owner_rights),((0,16),0x1f01ff,principal)],
                           protected=False,required=False)

    @unittest.skipUnless(sys.platform=="win32","native Windows mkdir ACL")
    def test_native_0700_directory_actual_file_owner_and_acl(self):
        import win32api,win32security as sec
        current=windows_security.current_sid()
        with TemporaryDirectory() as directory:
            parent=Path(directory)/"private"
            parent.mkdir(mode=0o700)
            path=parent/"fixture.db";path.write_bytes(b"synthetic")
            # Read the original ACL before any mutation. Hosted elevated
            # tokens can default to Administrators ownership; changing it
            # changes the ACL's inheritance representation and is not the
            # standard-user fixture. Bind only this test's actual owner.
            sd=sec.GetNamedSecurityInfo(str(path),sec.SE_FILE_OBJECT,
                sec.OWNER_SECURITY_INFORMATION|sec.DACL_SECURITY_INFORMATION)
            owner=sec.ConvertSidToStringSid(sd.GetSecurityDescriptorOwner())
            self.assertIn(owner,{current,"S-1-5-32-544"})
            acl=sd.GetSecurityDescriptorDacl()
            self.assertIsNotNone(acl)
            grants=[(a[0][1],sec.ConvertSidToStringSid(a[2])) for a in
                    (acl.GetAce(i) for i in range(acl.GetAceCount())) if a[0][0]==0]
            categories={owner:"actual_owner","S-1-5-18":"system","S-1-5-32-544":"admins",
                        "S-1-3-4":"owner_rights"}
            self.assertTrue(all(sid in categories for _,sid in grants))
            print("Disposable native mkdir ACL:", {"owner": "current" if owner==current else "admins",
                "grants":[(flags,categories[sid]) for flags,sid in grants]},flush=True)
            volume=win32api.GetVolumeInformation(path.anchor)[1]&0xffffffff
            # The actual descriptor decides whether the *unchanged* gate
            # admits this file. No owner mutation, no grant relaxation.
            permitted=all(sid!="S-1-3-4" or flags in (0,0x10) for flags,sid in grants)
            if permitted:
                with windows_security.hold_reset_stage_object(path,owner,directory=False,volume=volume):
                    pass
            else:
                with self.assertRaisesRegex(ValueError,"unexpected reset stage ACL grant"):
                    with windows_security.hold_reset_stage_object(path,owner,directory=False,volume=volume):
                        pass
            with self.assertRaises(ValueError):
                with windows_security.hold_reset_stage_object(path,"S-1-1-0",directory=False,volume=volume):
                    pass
            self.assertEqual(path.read_bytes(),b"synthetic")

    @unittest.skipUnless(sys.platform=="win32","native Windows custody ACL")
    def test_native_existing_file_owner_rights_after_same_volume_move(self):
        import win32api, win32security as sec
        with TemporaryDirectory() as directory:
            root=Path(directory); parent=root/"private"; parent.mkdir(mode=0o700)
            held=root/"custody"; held.mkdir(mode=0o700)
            path=parent/"fixture.db"; path.write_bytes(b"synthetic")
            info=sec.OWNER_SECURITY_INFORMATION|sec.DACL_SECURITY_INFORMATION
            sd=sec.GetNamedSecurityInfo(str(path),sec.SE_FILE_OBJECT,info)
            owner=sec.ConvertSidToStringSid(sd.GetSecurityDescriptorOwner())
            volume=win32api.GetVolumeInformation(path.anchor)[1]&0xffffffff
            # Pin the exact original identity before and after the test move.
            with windows_security.hold_reset_stage_object(path,owner,directory=False,volume=volume) as original:
                identity=original.identity
            target=held/path.name; path.rename(target)
            with windows_security.hold_reset_stage_object(target,owner,directory=False,volume=volume) as moved:
                self.assertEqual(moved.identity,identity)
            self.assertEqual(target.read_bytes(),b"synthetic")
            with self.assertRaises(ValueError):
                with windows_security.hold_reset_stage_object(target,EVERYONE,directory=False,volume=volume):
                    pass

    def test_rejected_grant_names_only_bounded_alias_and_flags(self):
        with self.assertRaisesRegex(ValueError,"unexpected reset stage ACL grant") as caught:
            self.check([((0,8),0x1f01ff,"S-1-3-4")],protected=False,required=False)
        failure=caught.exception
        self.assertEqual(failure.reset_acl_kind,"owner_rights")
        self.assertEqual(failure.reset_acl_flags,8)
        self.assertEqual(failure.reset_acl_scope,"existing")
        with self.assertRaises(ValueError) as foreign:
            self.check([((0,0),0x1f01ff,"S-1-5-21-123-456-789-1002")],protected=False,required=False)
        self.assertEqual(foreign.exception.reset_acl_kind,"other")
        self.assertNotIn("1002",str(foreign.exception))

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
