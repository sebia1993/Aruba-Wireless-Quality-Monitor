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
                                     ntsecuritycon=SimpleNamespace(FILE_READ_ATTRIBUTES=0x80,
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
                str(self.root), 0xA0, 3, None, 3, 0x2200000, None)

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
