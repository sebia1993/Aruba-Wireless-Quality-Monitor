"""Windows-native reset object checks, exercised against a fake Win32 API."""
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import sys
import unittest
from unittest.mock import Mock, patch

from awqm import windows_security


class HandleFixture(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory())).resolve()
        self.handle = Mock()
        self.file_info = (0, 10, 20, 30, 43, 0, 123, 1, 0, 42)
        self.win32file = SimpleNamespace(
            FILE_FLAG_OPEN_REPARSE_POINT=0x200000,
            CreateFile=Mock(return_value=self.handle),
            GetFileInformationByHandle=Mock(return_value=self.file_info),
        )
        self.win32con = SimpleNamespace(
            GENERIC_READ=0x80000000, READ_CONTROL=0x20000, FILE_SHARE_READ=1, FILE_SHARE_WRITE=2,
            OPEN_EXISTING=3, FILE_FLAG_BACKUP_SEMANTICS=0x02000000,
            FILE_ATTRIBUTE_DIRECTORY=0x10, FILE_ATTRIBUTE_REPARSE_POINT=0x400,
            FILE_ATTRIBUTE_DEVICE=0x40, FILE_ATTRIBUTE_OFFLINE=0x1000,
        )
        self.enterContext(patch.dict(sys.modules, win32con=self.win32con, win32file=self.win32file,
                                     ntsecuritycon=SimpleNamespace(FILE_READ_ATTRIBUTES=0x80,FILE_READ_DATA=1,FILE_LIST_DIRECTORY=1,
                                                                    FILE_TRAVERSE=0x20, DELETE=0x10000)))
        self.verify_acl = self.enterContext(patch.object(windows_security, "check_reset_stage_handle_acl"))
        self.sid = "S-1-5-21-123-456-789-1001"

    def test_file_uses_nonfollowing_read_only_handle_and_keeps_it_alive(self):
        leaf = self.root / "0001.sqlite"
        with windows_security.hold_reset_stage_object(leaf, self.sid, directory=False, volume=43) as obj:
            self.assertIs(obj.handle, self.handle)
            self.assertEqual(obj.identity, (43, 42))
            self.assertEqual(obj.size, 123)
            self.verify_acl.assert_called_once_with(self.handle, self.sid, require_protected=False)
            self.handle.Close.assert_not_called()
        self.handle.Close.assert_called_once()
        self.win32file.CreateFile.assert_called_once_with(str(leaf), 0x80020000, 1, None, 3, 0x200000, None)

    def test_move_access_remains_narrow_and_no_follow(self):
        leaf = self.root / "0001.sqlite"
        with windows_security._hold_reset_move_endpoint(
                leaf, expected_identity=(43, 42), directory=False, owner_sid=self.sid):
            self.win32file.CreateFile.assert_called_once_with(
                str(leaf), 0x80030000, 1, None, 3, 0x200000, None)
        self.win32file.CreateFile.reset_mock()
        self.win32file.GetFileInformationByHandle.return_value = (0x10,10,20,30,43,0,0,1,0,33)
        with windows_security._hold_reset_move_endpoint(
                self.root, expected_identity=(43, 33), directory=True, owner_sid=None):
            self.win32file.CreateFile.assert_called_once_with(
                str(self.root), 0xA1, 3, None, 3, 0x2200000, None)

    def test_metadata_pin_participates_in_share_without_acl_or_delete_rights(self):
        # Access 0x80 alone is not a share-participating native read.
        for directory in (False, True):
            self.win32file.CreateFile.reset_mock()
            self.win32file.GetFileInformationByHandle.return_value = (
                0x10 if directory else 0,10,20,30,43,0,0,1,0,33)
            with windows_security._hold_reset_handle(self.root,directory=directory,volume=43,acl_owner=None):
                self.win32file.CreateFile.assert_called_once_with(str(self.root),0x81,1,None,3,
                    0x2200000 if directory else 0x200000,None)
        self.verify_acl.assert_not_called()

    def test_bad_attribute_wrong_volume_wrong_type_or_file_link_count_rejected(self):
        for edit in ({0:0x400}, {0:0x40}, {0:0x1000}, {0:0x10}, {4:99}, {7:2}, {8:-1}, {9:0}):
            record = list(self.file_info)
            for key,val in edit.items():
                record[key] = val
            self.win32file.GetFileInformationByHandle.return_value = tuple(record)
            self.handle.reset_mock()
            with self.subTest(edit=edit), self.assertRaises(ValueError):
                with windows_security.hold_reset_stage_object(self.root / "0001.sqlite", self.sid,
                                                             directory=False, volume=43):
                    self.fail("untrusted file admitted")
            self.handle.Close.assert_called_once()
        self.verify_acl.assert_not_called()

    def test_directory_requires_protected_acl_and_closes_on_error(self):
        self.win32file.GetFileInformationByHandle.return_value = (0x10,10,20,30,43,0,0,1,0,33)
        self.verify_acl.side_effect = ValueError("fixture unsafe DACL")
        with self.assertRaisesRegex(ValueError, "unsafe DACL"):
            with windows_security.hold_reset_stage_object(self.root, self.sid, directory=True, volume=43):
                self.fail("unsafe directory admitted")
        self.verify_acl.assert_called_once_with(self.handle, self.sid, require_protected=True)
        self.handle.Close.assert_called_once()



@unittest.skipUnless(os.name == "nt", "requires real Win32 file handles")
class NativeHandle(unittest.TestCase):
    def test_real_ntfs_handle_denies_write_until_closed(self):
        # This exercises native handle behavior, separate from the DACL proof.
        import win32api
        root = Path(self.enterContext(TemporaryDirectory())).resolve()
        serial = win32api.GetVolumeInformation(root.anchor)[1] & 0xFFFFFFFF
        leaf = root / "0001.sqlite"
        leaf.write_bytes(b"fixture")
        with patch.object(windows_security, "check_reset_stage_handle_acl"):
            with windows_security.hold_reset_stage_object(leaf, "fixture-owner", directory=False,
                                                         volume=serial) as held:
                self.assertEqual(held.size, 7)
                with self.assertRaises(PermissionError):
                    leaf.write_bytes(b"wrong")
            leaf.write_bytes(b"after close")
        self.assertEqual(leaf.read_bytes(), b"after close")

    def test_real_ntfs_ancestor_and_metadata_file_deny_native_delete_access(self):
        from ntsecuritycon import DELETE
        from pywintypes import error as NativeError
        import win32api
        import win32con as c
        import win32file as f

        temp=Path(self.enterContext(TemporaryDirectory())).resolve()
        ancestor=temp/"fixture parent"
        root=ancestor/"root"
        root.mkdir(parents=True)
        leaf=root/"fixture.txt"
        leaf.write_text("synthetic")
        if f.GetDriveType(root.anchor)!=c.DRIVE_FIXED or win32api.GetVolumeInformation(root.anchor)[4]!="NTFS":
            self.skipTest("requires fixed native NTFS")
        vol=win32api.GetVolumeInformation(root.anchor)[1]&0xffffffff

        def request_delete(path,directory):
            return f.CreateFile(str(path),DELETE,c.FILE_SHARE_READ|c.FILE_SHARE_WRITE|c.FILE_SHARE_DELETE,
                None,c.OPEN_EXISTING,f.FILE_FLAG_OPEN_REPARSE_POINT|(c.FILE_FLAG_BACKUP_SEMANTICS if directory else 0),None)

        entries=((ancestor,True),(root,True),(leaf,False))
        for path,directory in entries:
            request_delete(path,directory).Close()
        with (windows_security._hold_approved_reset_root(root),
              windows_security._hold_reset_handle(leaf,directory=False,volume=vol,acl_owner=None)):
            for path,directory in entries:
                with self.subTest(path=path),self.assertRaises(NativeError) as denied:
                    request_delete(path,directory).Close()
                self.assertEqual(denied.exception.winerror,32)
            with self.assertRaises(OSError):
                ancestor.rename(temp/"unwanted")
        for path,directory in entries:
            request_delete(path,directory).Close()
        ancestor.rename(temp/"allowed").rename(ancestor)
        self.assertEqual(leaf.read_text(),"synthetic")
