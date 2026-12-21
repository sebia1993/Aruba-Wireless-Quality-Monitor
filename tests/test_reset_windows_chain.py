"""Tests for closed-by-default traversal of an approved Windows reset root."""
from contextlib import contextmanager
from pathlib import PureWindowsPath
from types import SimpleNamespace
import sys
import unittest
from unittest.mock import Mock, patch

from awqm import windows_security as win

SID = "S-1-5-21-123-456-789-1001"
ROOT = r"C:\Users\Fixture\AppData\Local\AWQM\desktop"
STAGE = ".awqm-reset-stage-" + "a"*32


class WindowsChain(unittest.TestCase):
    def setUp(self):
        self.api = SimpleNamespace(GetVolumeInformation=Mock(return_value=("fixture",7,255,0,"NTFS")))
        self.files = SimpleNamespace(GetDriveType=Mock(return_value=3))
        self.enterContext(patch.dict(sys.modules,win32api=self.api,win32file=self.files,
                                     win32con=SimpleNamespace(DRIVE_FIXED=3)))
        self.actions = []
        self.forbidden = None

        @contextmanager
        def handle(path,*_,**__):
            self.actions.append(("open",str(path)))
            if self.forbidden == str(path):
                raise ValueError("reparse")
            try:
                size = 8 if str(path).endswith(".awqm-reset-pending.json") else 0
                yield win.ResetStageObject(object(),(7,len(self.actions)),size,None)
            finally:
                self.actions.append(("close",str(path)))
        self.hold = self.enterContext(patch.object(win,"_hold_reset_handle",side_effect=handle))

    def test_each_ancestor_is_held_until_protected_stage_closes(self):
        wanted = PureWindowsPath(ROOT) / STAGE
        with win.hold_reset_stage_chain(ROOT,STAGE,SID) as held:
            self.assertEqual(held.root.identity[0],7)
            self.assertEqual(held.stage.identity[0],7)
            opens = [str(path) for path in reversed(wanted.parents)] + [str(wanted)]
            self.assertEqual(self.actions,[("open",p) for p in opens])
            self.assertEqual(self.hold.call_args_list[-1].kwargs["acl_owner"],SID)
            self.assertTrue(all(c.kwargs["acl_owner"] is None for c in self.hold.call_args_list[:-1]))
        self.assertEqual(self.actions[-len(opens):],[("close",p) for p in reversed(opens)])

    def test_unapproved_namespace_and_stage_name_do_not_touch_filesystem(self):
        for root,stage in ((r"\\host\share\AWQM\desktop",STAGE),(r"C:AWQM\desktop",STAGE),
                           (r"C:\x\..\AWQM\desktop",STAGE),(ROOT,STAGE + "\\child"),
                           (ROOT,"0001.sqlite"),(ROOT+":stream",STAGE),(ROOT+".",STAGE)):
            with self.subTest(root=root,stage=stage),self.assertRaises(ValueError):
                with win.hold_reset_stage_chain(root,stage,SID):
                    self.fail("unverified path admitted")
        self.hold.assert_not_called()
        self.files.GetDriveType.assert_not_called()

    def test_not_fixed_ntfs_and_ancestor_failure_stop_before_leaf(self):
        self.files.GetDriveType.return_value = 4
        with self.assertRaises(ValueError), win.hold_reset_stage_chain(ROOT,STAGE,SID):
            self.fail("remote volume admitted")
        self.files.GetDriveType.return_value = 3
        self.api.GetVolumeInformation.return_value=("fixture",7,255,0,"FAT32")
        with self.assertRaises(ValueError), win.hold_reset_stage_chain(ROOT,STAGE,SID):
            self.fail("non-NTFS volume admitted")
        self.hold.assert_not_called()
        self.api.GetVolumeInformation.return_value=("fixture",7,255,0,"NTFS")
        self.forbidden = r"C:\Users\Fixture"
        with self.assertRaisesRegex(ValueError,"reparse"), win.hold_reset_stage_chain(ROOT,STAGE,SID):
            self.fail("linked ancestor admitted")
        self.assertEqual(self.actions[-2:],[("close",r"C:\Users"),("close","C:\\")])

    def test_pending_marker_read_uses_private_held_leaf_after_exact_root(self):
        from awqm.uninstall_scope import RESET_MARKER

        self.files.ReadFile = Mock(return_value=(0,b"fixture\n"))
        with patch.object(win,"check_reset_stage_handle_acl") as acl:
            result = win.read_held_windows_reset_marker(ROOT,(7,7),SID)
        self.assertEqual(result,b"fixture\n")
        self.assertEqual(self.actions[7],("open",str(PureWindowsPath(ROOT)/RESET_MARKER)))
        self.assertEqual(self.hold.call_args_list[-1].kwargs["acl_owner"],SID)
        acl.assert_called_once()
        self.assertTrue(acl.call_args.kwargs["require_protected"])

    def test_pending_marker_rejects_other_root_before_opening_leaf_or_reading(self):
        self.files.ReadFile = Mock()
        with self.assertRaises(ValueError):
            win.read_held_windows_reset_marker(ROOT,(7,99),SID)
        self.assertEqual(self.hold.call_count,7)
        self.files.ReadFile.assert_not_called()

    def test_pending_marker_rejects_short_read_and_acl_denial(self):
        self.files.ReadFile = Mock(return_value=(0,b"short"))
        with patch.object(win,"check_reset_stage_handle_acl"), self.assertRaises(ValueError):
            win.read_held_windows_reset_marker(ROOT,(7,7),SID)
        self.assertEqual(self.actions[-1],("close","C:\\"))
        self.actions.clear()
        self.files.ReadFile.reset_mock()
        with patch.object(win,"check_reset_stage_handle_acl",side_effect=ValueError("ownership")), \
                self.assertRaisesRegex(ValueError,"ownership"):
            win.read_held_windows_reset_marker(ROOT,(7,7),SID)
        self.files.ReadFile.assert_not_called()
        self.assertEqual(self.actions[-1],("close","C:\\"))
