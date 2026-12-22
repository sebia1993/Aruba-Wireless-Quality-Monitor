"""Win32 protocol proof for a closed, numbered reset-stage inventory."""
from contextlib import contextmanager
from hashlib import sha256
from pathlib import Path, PureWindowsPath
from tempfile import TemporaryDirectory
import os
from types import SimpleNamespace
import sys
import unittest
from unittest.mock import Mock, patch

from awqm import windows_security as win


class WindowsStageContent(unittest.TestCase):
    def setUp(self):
        self.root = PureWindowsPath(r"C:\Users\Fixture\Desktop")
        self.stage = ".awqm-reset-stage-" + "a" * 32
        self.owner = "S-1-5-21-123-456-789-1001"
        self.data = b"synthetic staged bytes"
        self.manifest = ((len(self.data), sha256(self.data).hexdigest()),)
        self.handle = object()
        self.leaf = win.ResetStageObject(self.handle, (7, 3), len(self.data), 4)
        self.live = []

        @contextmanager
        def chain(*args):
            self.assertEqual(args, (self.root, self.stage, self.owner))
            self.live.append("chain")
            try:
                yield win.ResetStageChain(win.ResetStageObject(object(), (7, 1), 0, 1),
                                          win.ResetStageObject(object(), (7, 2), 0, 2))
            finally:
                self.assertEqual(self.live.pop(), "chain")

        @contextmanager
        def hold(path, owner, *, directory, volume):
            self.assertEqual((path, owner, directory, volume),
                             (self.root / self.stage / "0001.sqlite", self.owner, False, 7))
            self.live.append("leaf")
            try:
                yield self.leaf
            finally:
                self.assertEqual(self.live.pop(), "leaf")

        self.enterContext(patch.object(win, "hold_reset_stage_chain", side_effect=chain))
        self.open_leaf = self.enterContext(patch.object(win, "hold_reset_stage_object", side_effect=hold))
        self.inventory = self.enterContext(patch.object(win, "_reset_stage_names",
                                                       return_value=("0001.sqlite",), create=True))
        self.metadata = self.enterContext(patch.object(win, "_reset_handle_metadata",
                                                      return_value=self.leaf, create=True))
        self.reader = Mock(return_value=(0, self.data))
        self.enterContext(patch.dict(sys.modules, win32file=SimpleNamespace(ReadFile=self.reader)))

    def verified(self):
        return win.hold_verified_reset_stage(self.root, self.stage, self.owner, self.manifest)

    def test_reads_the_same_held_handle_and_yields_only_verified_objects(self):
        with self.verified() as held:
            self.assertEqual(self.live, ["chain", "leaf"])
            self.assertEqual(held, (self.leaf,))
            self.reader.assert_called_once_with(self.handle, len(self.data))
            self.metadata.assert_called_once_with(self.handle, directory=False, volume=7)
            self.assertEqual(self.inventory.call_count, 2)
        self.assertEqual(self.live, [])

    def test_exact_inventory_before_and_after(self):
        for inventories in (
            [("extra.sqlite",)],
            [("0001.sqlite",), ("0001.sqlite", "unexpected-wal")],
        ):
            self.inventory.side_effect = inventories
            with self.assertRaisesRegex(ValueError, "inventory"), self.verified():
                self.fail("unapproved inventory")
            self.assertEqual(self.live, [])

    def test_mismatch_short_read_and_identity_change_all_fail_closed(self):
        for result, leaf in (((0, b"x" * len(self.data)), self.leaf),
                             ((0, b"short"), self.leaf),
                             ((1, self.data), self.leaf),
                             ((0, self.data), win.ResetStageObject(self.handle, (7, 99), len(self.data), 4))):
            self.reader.return_value = result
            self.metadata.return_value = leaf
            with self.subTest(result=result, leaf=leaf), self.assertRaises(ValueError), self.verified():
                self.fail("changed stage accepted")
            self.assertEqual(self.live, [])

    def test_content_receipt_identifies_file_not_only_matching_bytes(self):
        receipt = win._read_reset_content_receipt(self.leaf,volume=7)
        self.assertEqual(receipt,((7,3),len(self.data),4,self.manifest[0][1]))
        different = win.ResetStageObject(object(),(7,5),len(self.data),4)
        self.metadata.return_value = different
        self.assertNotEqual(win._read_reset_content_receipt(different,volume=7),receipt)
        with self.assertRaises(ValueError):
            win._read_reset_content_receipt(different,volume=6)

    def test_missing_slot_does_not_conflate_access_or_missing_parent(self):
        class WinError(Exception):
            def __init__(self,code):
                self.winerror=code

        with patch.dict(sys.modules,pywintypes=SimpleNamespace(error=WinError),
                        winerror=SimpleNamespace(ERROR_FILE_NOT_FOUND=2)), \
                patch.object(win,"_hold_reset_handle") as opening:
            for name in ("..","other.sqlite","0000.sqlite","0021.original","devices.sqlite3-wal"):
                with self.assertRaises(ValueError), win._hold_reset_file_slot(self.root,name,volume=7):
                    self.fail("unknown slot admitted")
            opening.assert_not_called()
            opening.side_effect=WinError(2)
            with win._hold_reset_file_slot(self.root,"devices.sqlite3",volume=7) as missing:
                self.assertIsNone(missing)
            for code in (3,5,32):
                opening.side_effect=WinError(code)
                with self.assertRaises(WinError), win._hold_reset_file_slot(self.root,"devices.sqlite3",volume=7):
                    self.fail("access denial mistaken for empty slot")

    def test_large_files_are_streamed_in_bounded_chunks(self):
        first = b"a" * (1024 * 1024)
        second = b"last"
        size = len(first) + len(second)
        self.manifest = ((size, sha256(first + second).hexdigest()),)
        self.leaf = win.ResetStageObject(self.handle, (7, 3), size, 4)
        self.metadata.return_value = self.leaf
        self.reader.side_effect = [(0, first), (0, second)]
        with self.verified():
            self.assertEqual([call.args for call in self.reader.call_args_list],
                             [(self.handle, len(first)), (self.handle, len(second))])


@unittest.skipUnless(os.name == "nt", "requires real Win32 file handles")
class NativeStageContent(unittest.TestCase):
    def test_native_numbered_file_and_hash_read(self):
        # Exercise actual directory/handle/ReadFile operations independently
        # from the protected-security-descriptor permission fixture.
        stage_name = ".awqm-reset-stage-" + "b" * 32
        with TemporaryDirectory() as tmp:
            root = Path(tmp).resolve() / "approved"
            stage = root / stage_name
            stage.mkdir(parents=True)
            data = b"native synthetic reset proof"
            leaf = stage / "0001.sqlite"
            leaf.write_bytes(data)
            manifest = ((len(data), sha256(data).hexdigest()),)
            with patch.object(win, "check_reset_stage_handle_acl"):
                with win.hold_verified_reset_stage(root, stage_name, "fixture-owner", manifest):
                    with self.assertRaises(PermissionError):
                        leaf.write_bytes(b"must remain unchanged")
                leaf.write_bytes(b"x" * len(data))
                with self.assertRaises(ValueError):
                    with win.hold_verified_reset_stage(root, stage_name, "fixture-owner", manifest):
                        self.fail("incorrect native file content accepted")
