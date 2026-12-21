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

        class IoStatusBlock(ctypes.Structure):
            # Native union { NTSTATUS Status; PVOID Pointer; }, followed by ULONG_PTR.
            _fields_ = [("status_or_pointer", ctypes.c_void_p), ("information", ctypes.c_size_t)]

        rename = ctypes.WinDLL("ntdll").NtSetInformationFile
        rename.argtypes = (ctypes.c_void_p, ctypes.POINTER(IoStatusBlock),
                           ctypes.c_void_p, ctypes.c_uint32, ctypes.c_int)
        rename.restype = ctypes.c_int32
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
            before = win32file.GetFileInformationByHandle(original)[8:]
            def request(leaf):
                raw = windows_security._reset_rename_request(int(destination), leaf)
                payload = ctypes.create_string_buffer(raw, len(raw))
                status = IoStatusBlock()
                # FileRenameInformation (10), not Win32 FileRenameInfo (3).
                # A normal synchronous handle must complete before returning.
                return rename(int(original),ctypes.byref(status),ctypes.byref(payload),len(raw),10) & 0xffffffff
            collision=request("0001.original")
            self.assertEqual(collision,0xC0000035,f"NTSTATUS {collision:#010x}")
            moved=request("0002.original")
            self.assertEqual(moved,0,f"NTSTATUS {moved:#010x}")
            self.assertEqual(win32file.GetFileInformationByHandle(original)[8:],before)
        self.assertFalse(source.exists())
        self.assertEqual(reserved.read_bytes(),b"keep synthetic collision")
        self.assertEqual((holding/"0002.original").read_bytes(),b"original synthetic payload")
