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

    def test_companions_fail_closed_without_reading_or_mutating(self):
        from awqm.data_reset_fence import RecoveryRequired

        class WinError(Exception):
            def __init__(self, code):
                self.winerror = code

        live = self.root / "data" / "core.db"
        opened = []
        result = [2]
        @contextmanager
        def hold(path, *, directory, volume, acl_owner, move=None, read_content=False):
            opened.append(path)
            self.assertEqual((directory,volume,acl_owner,move,read_content),(False,7,None,None,False))
            if result[0] is not None:
                raise WinError(result[0])
            yield object()

        with patch.dict(sys.modules, pywintypes=SimpleNamespace(error=WinError),
                        winerror=SimpleNamespace(ERROR_FILE_NOT_FOUND=2)), \
                patch.object(win, "_hold_reset_handle", side_effect=hold):
            win._require_no_windows_reset_companions(live, volume=7)
            self.assertEqual(opened, [live.with_name(live.name+s)
                                     for s in ("-wal", "-shm", "-journal")])
            for code in (None, 3, 5, 32):
                result[0] = code
                opened.clear()
                with self.assertRaises(RecoveryRequired):
                    win._require_no_windows_reset_companions(live, volume=7)
                self.assertEqual(opened, [live.with_name("core.db-wal")])

    def test_three_slot_receipts_are_held_and_must_match(self):
        from awqm.data_reset_fence import RecoveryRequired

        iid = "a"*32
        original = ((7,8),20,90,"a"*64)
        replacement = ((7,9),21,91,"b"*64)
        expected = [(self.root/"data","core.db",None),
                    (self.root/(".awqm-reset-originals-"+iid),"0001.original",self.owner),
                    (self.root/(".awqm-reset-stage-"+iid),"0001.sqlite",self.owner)]
        active = []
        def inspect(*,rel="data/core.db",idx=1,old=original,new=replacement):
            return win.inspect_locked_windows_reset_file(self.root,iid,rel,idx,
                original=old,replacement=new,volume=7,owner_sid=self.owner)
        for observed,phase in (((original,None,replacement),"untouched"),
                               ((None,original,replacement),"original_held"),
                               ((replacement,original,None),"replacement_present"),
                               ((replacement,original,replacement),None)):
            @contextmanager
            def slot(directory, leaf, *, volume, owner_sid=None):
                i=len(active)
                self.assertEqual((directory,leaf,owner_sid),expected[i])
                self.assertEqual(volume,7)
                active.append(i)
                try:
                    yield observed[i]
                finally:
                    self.assertEqual(active.pop(),i)
            with self.subTest(phase=phase), \
                    patch.object(win,"_hold_reset_file_slot",side_effect=slot) as opening, \
                    patch.object(win,"_require_no_windows_reset_companions") as companions:
                if phase is None:
                    with self.assertRaises(RecoveryRequired):
                        inspect()
                else:
                    self.assertEqual(inspect(),phase)
                    self.assertEqual(companions.call_count,2)
                self.assertEqual(opening.call_count,3)
                self.assertFalse(active)
                opening.reset_mock()
                for kwargs in ({"idx":0},{"idx":5},{"rel":"../devices.sqlite3"},
                               {"new":((7,8),21,91,"b"*64)},{"new":((6,9),21,91,"b"*64)}):
                    with self.assertRaises(ValueError):
                        inspect(**kwargs)
                opening.assert_not_called()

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

    def test_native_three_slots_classify_interruption_and_restored_original(self):
        from contextlib import ExitStack

        iid = "c"*32
        with TemporaryDirectory() as tmp:
            root = Path(tmp).resolve() / "AWQM" / "desktop"
            stage = root / (".awqm-reset-stage-" + iid)
            holding = root / (".awqm-reset-originals-" + iid)
            stage.mkdir(parents=True)
            holding.mkdir()
            live = root / "devices.sqlite3"
            sealed = stage / "0001.sqlite"
            kept = holding / "0001.original"
            live.write_bytes(b"synthetic live original")
            sealed.write_bytes(b"synthetic staged replacement")
            # This fixture proves real file handles and state transitions only;
            # the separate native gate fixture proves ACL and startup fence.
            with patch.object(win, "check_reset_stage_handle_acl"), ExitStack() as stack:
                _, bound = stack.enter_context(win._hold_approved_reset_root(root,inserting_child=True))
                volume = bound.identity[0]
                dst_stage = stack.enter_context(win._hold_reset_handle(
                    stage,directory=True,volume=volume,acl_owner=None,move="destination"))
                dst_hold = stack.enter_context(win._hold_reset_handle(
                    holding,directory=True,volume=volume,acl_owner=None,move="destination"))
                owner = "fixture-owner"
                with win._hold_reset_file_slot(root,live.name,volume=volume) as original:
                    self.assertIsNotNone(original)
                with win._hold_reset_file_slot(stage,sealed.name,volume=volume,owner_sid=owner) as replacement:
                    self.assertIsNotNone(replacement)

                def inspect():
                    return win.inspect_locked_windows_reset_file(root,iid,live.name,1,
                       original=original,replacement=replacement,volume=volume,owner_sid=owner)

                def move(path, identity, dest, leaf):
                    with win._hold_reset_move_endpoint(path,expected_identity=identity,
                                                       directory=False,owner_sid=None) as obj:
                        win.rename_held_reset_object(obj,dest,leaf)

                self.assertEqual(inspect(),"untouched")
                from awqm.data_reset_fence import RecoveryRequired
                sidecar = live.with_name(live.name + "-wal")
                sidecar.write_bytes(b"synthetic busy sidecar")
                with self.assertRaises(RecoveryRequired):
                    inspect()
                self.assertEqual(sidecar.read_bytes(), b"synthetic busy sidecar")
                sidecar.unlink()
                move(live,original[0],dst_hold,kept.name)
                self.assertEqual(inspect(),"original_held")
                move(sealed,replacement[0],bound,live.name)
                self.assertEqual(inspect(),"replacement_present")
                move(live,replacement[0],dst_stage,sealed.name)
                self.assertEqual(inspect(),"original_held")
                move(kept,original[0],bound,live.name)
                self.assertEqual(inspect(),"untouched")
            self.assertEqual(live.read_bytes(),b"synthetic live original")
            self.assertEqual(sealed.read_bytes(),b"synthetic staged replacement")
            self.assertFalse(kept.exists())
