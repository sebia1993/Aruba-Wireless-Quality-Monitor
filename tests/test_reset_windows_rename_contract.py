"""Validate the Win64 no-replacement reset move descriptor without calling Win32."""
import struct
import unittest

from awqm import windows_security


class ResetRenameContract(unittest.TestCase):
    def test_win64_uses_exact_held_directory_handle_and_single_allowed_leaf(self):
        handle = 0x0000020000132456
        for leaf in ("0001.sqlite", "0020.original", "devices.sqlite3"):
            with self.subTest(leaf=leaf):
                request = windows_security._reset_rename_request(handle, leaf)
                self.assertEqual(struct.unpack_from("<I4xQI", request),
                                 (0, handle, len(leaf.encode("utf-16-le"))))
                self.assertEqual(request[20:], leaf.encode("utf-16-le")+b"\0"*4)

    def test_no_absolute_nested_device_stream_or_other_targets(self):
        for leaf in ("../0001.sqlite", "C:\\temp\\0001.sqlite", "x/0001.sqlite",
                     r".\0001.sqlite", "devices.sqlite3:shadow", "Devices.sqlite3",
                     "0000.sqlite", "0021.sqlite", "0001.original.", "0001.original ",
                     "", None, "test.txt", "0001.sqlite\0.extra"):
            with self.subTest(leaf=leaf), self.assertRaises(ValueError):
                windows_security._reset_rename_request(128,leaf)
        for handle in (True, 0, -1, 2**64-1, 2**64, "128"):
            with self.subTest(handle=handle), self.assertRaises(ValueError):
                windows_security._reset_rename_request(handle,"0001.sqlite")


class HeldRenameAdapter(unittest.TestCase):
    def setUp(self):
        self.src=windows_security.ResetStageObject(256,(10,100),42,50)
        self.dst=windows_security.ResetStageObject(512,(10,200),0,60)

    def test_native_call_uses_current_objects_not_alternate_paths(self):
        from unittest.mock import patch

        refreshed=windows_security.ResetStageObject(512,(10,200),0,70)
        with patch.object(windows_security,"_reset_handle_metadata",
                          side_effect=[self.src,self.dst,self.src,refreshed]) as stat, \
             patch.object(windows_security,"_nt_reset_rename",return_value=0) as invoke:
            windows_security.rename_held_reset_object(self.src,self.dst,"0001.original")
        invoke.assert_called_once_with(256,windows_security._reset_rename_request(512,"0001.original"))
        self.assertEqual([x.kwargs["directory"] for x in stat.call_args_list],[False,True,False,True])

    def test_changed_or_cross_volume_identity_never_invokes_native_move(self):
        from unittest.mock import patch

        replaced=windows_security.ResetStageObject(256,(10,300),42,50)
        with patch.object(windows_security,"_reset_handle_metadata",return_value=replaced), \
             patch.object(windows_security,"_nt_reset_rename") as invoke:
            with self.assertRaises(ValueError):
                windows_security.rename_held_reset_object(self.src,self.dst,"0001.original")
            other=windows_security.ResetStageObject(512,(11,200),0,60)
            with self.assertRaises(ValueError):
                windows_security.rename_held_reset_object(self.src,other,"0001.original")
            invoke.assert_not_called()

    def test_collision_does_not_try_a_path_fallback_or_treat_pending_as_success(self):
        from unittest.mock import patch

        for status,error in ((0xC0000035,FileExistsError),(0x103,OSError),(0xC000000D,OSError)):
            with self.subTest(status=status), patch.object(windows_security,"_reset_handle_metadata",
                 side_effect=[self.src,self.dst]), patch.object(windows_security,"_nt_reset_rename",
                 return_value=status) as invoke:
                with self.assertRaises(error):
                    windows_security.rename_held_reset_object(self.src,self.dst,"0001.original")
                invoke.assert_called_once()


@unittest.skipUnless(__import__("os").name == "nt", "native Win64 verification")
class NativeResetRenameContract(unittest.TestCase):
    def test_native_temporary_folders_keep_collision_and_allow_same_handle_move(self):
        import ctypes
        from contextlib import ExitStack
        from pathlib import Path
        from tempfile import TemporaryDirectory

        from ntsecuritycon import DELETE, FILE_READ_ATTRIBUTES, FILE_TRAVERSE
        import win32api
        import win32con
        import win32file

        if ctypes.sizeof(ctypes.c_void_p) != 8:
            self.skipTest("requires the 64-bit Windows ABI")
        root = Path(self.enterContext(TemporaryDirectory())).resolve()
        if win32api.GetVolumeInformation(root.anchor)[4] != "NTFS":
            self.skipTest("requires NTFS")
        staging, holding = root/"stage", root/"hold"
        staging.mkdir()
        holding.mkdir()
        source = staging/"0001.sqlite"
        source.write_bytes(b"original synthetic payload")
        reserved = holding/"0001.original"
        reserved.write_bytes(b"keep synthetic collision")

        with ExitStack() as handles:
            destination = win32file.CreateFile(
                str(holding),FILE_READ_ATTRIBUTES | FILE_TRAVERSE,
                win32con.FILE_SHARE_READ | win32con.FILE_SHARE_WRITE,None,
                win32con.OPEN_EXISTING,win32con.FILE_FLAG_BACKUP_SEMANTICS
                | win32file.FILE_FLAG_OPEN_REPARSE_POINT,None)
            handles.callback(destination.Close)
            original = win32file.CreateFile(
                str(source),win32con.GENERIC_READ | DELETE,
                win32con.FILE_SHARE_READ,None,win32con.OPEN_EXISTING,
                win32file.FILE_FLAG_OPEN_REPARSE_POINT,None)
            handles.callback(original.Close)
            volume=win32file.GetFileInformationByHandle(original)[4] & 0xffffffff
            before=windows_security._reset_handle_metadata(original,directory=False,volume=volume)
            parent=windows_security._reset_handle_metadata(destination,directory=True,volume=volume)
            with self.assertRaises(FileExistsError):
                windows_security.rename_held_reset_object(before,parent,"0001.original")
            windows_security.rename_held_reset_object(before,parent,"0002.original")
            self.assertEqual(windows_security._reset_handle_metadata(original,directory=False,volume=volume),before)
        self.assertFalse(source.exists())
        self.assertEqual(reserved.read_bytes(),b"keep synthetic collision")
        self.assertEqual((holding/"0002.original").read_bytes(),b"original synthetic payload")
