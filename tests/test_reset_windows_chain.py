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

    def test_insert_root_can_require_acl_without_giving_ancestors_read_control(self):
        with win._hold_approved_reset_root(ROOT,inserting_child=True,acl_owner=SID) as (_, root):
            self.assertEqual(root.identity[0],7)
            self.assertTrue(all(call.kwargs["acl_owner"] is None for call in self.hold.call_args_list[:-1]))
            self.assertEqual(self.hold.call_args_list[-1].kwargs["acl_owner"],SID)
            self.assertEqual(self.hold.call_args_list[-1].kwargs["move"],"destination")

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

    def test_mixed_recovery_holds_only_verified_directories_for_entire_observation(self):
        from awqm.data_reset_fence import RecoveryRequired

        root = PureWindowsPath(ROOT)
        count = len(root.parents)
        expected = [(7,count+1),(7,count+2),(7,count+3),(7,count+4)]
        iid = "b"*32
        paths = [root,root/(".awqm-reset-stage-"+iid),root/(".awqm-reset-originals-"+iid),root/"data"]
        with win.hold_windows_mixed_recovery_dirs(root,iid,SID,
                         root_identity=expected[0],stage_identity=expected[1],
                         holding_identity=expected[2],data_identity=expected[3]) as held:
            self.assertEqual([obj.identity for obj in held],expected)
            self.assertEqual(self.actions[-4:],[("open",str(path)) for path in paths])
            recorded = {str(call.args[0]):call.kwargs["acl_owner"] for call in self.hold.call_args_list}
            self.assertEqual(recorded[str(paths[1])],SID)
            self.assertEqual(recorded[str(paths[2])],SID)
            self.assertIsNone(recorded[str(paths[3])])
        self.assertEqual(self.actions[count+4:count+8],[("close",str(path)) for path in reversed(paths)])
        self.actions.clear()
        for ids in ((expected[0],expected[0],expected[2],expected[3]),
                    (expected[0],expected[1],(6,50),expected[3])):
            with self.assertRaises(RecoveryRequired), win.hold_windows_mixed_recovery_dirs(
                    root,iid,SID,root_identity=ids[0],stage_identity=ids[1],
                    holding_identity=ids[2],data_identity=ids[3]):
                self.fail("foreign or aliased directories admitted")
        self.assertFalse(self.actions)
        with self.assertRaises(RecoveryRequired), win.hold_windows_mixed_recovery_dirs(
                root,iid,SID,root_identity=expected[0],stage_identity=expected[1],
                holding_identity=(7,5000),data_identity=expected[3]):
            self.fail("changed holding directory admitted")
        self.assertNotIn(("open",str(root/"data")),self.actions)

    def test_mixed_group_binds_each_parent_and_rejects_impossible_inventory(self):
        from awqm.data_reset_fence import RecoveryRequired

        root = PureWindowsPath(ROOT)
        plan_id = "c"*32
        ids = ((7,11), (7,12), (7,13), (7,14))
        def receipt(identity):
            return ((7,identity),5,42,"a"*64)
        records = (("data/core.db", ids[3], receipt(201), receipt(202)),
                   ("devices.sqlite3", ids[0], receipt(203), receipt(204)))
        def inspect(rows=records):
            return win.observe_windows_mixed_reset_group(root,plan_id,SID,rows,
                       root_identity=ids[0],stage_identity=ids[1],holding_identity=ids[2])

        active = [False]
        @contextmanager
        def hold(*args, **kwargs):
            active[0] = True
            try:
                self.assertEqual(args,(root,plan_id,SID))
                self.assertEqual(kwargs,dict(root_identity=ids[0],stage_identity=ids[1],
                                            holding_identity=ids[2],data_identity=ids[3]))
                yield ()
            finally:
                active[0] = False

        def slot(root_arg, intent, relative, index, **kwargs):
            self.assertTrue(active[0])
            self.assertEqual((root_arg,intent,relative,index),(root,plan_id,"data/core.db",1)
                             if index == 1 else (root,plan_id,"devices.sqlite3",2))
            self.assertEqual(kwargs,dict(original=records[index-1][2],
                replacement=records[index-1][3],volume=7,owner_sid=SID))
            return ["replacement_present","original_held"][index-1]

        def names(path, limit):
            self.assertTrue(active[0])
            self.assertEqual(limit,3)
            return (("0002.sqlite",) if path.name.startswith(".awqm-reset-stage-")
                    else ("0001.original","0002.original"))

        with patch.object(win,"hold_windows_mixed_recovery_dirs",side_effect=hold) as holding, \
             patch.object(win,"inspect_locked_windows_reset_file",side_effect=slot) as slots, \
             patch.object(win,"_reset_stage_names",side_effect=names) as entries:
            self.assertEqual(inspect(),("replacement_present","original_held"))
            self.assertFalse(active[0])
            self.assertEqual(entries.call_count,2)
            for invalid in (tuple(reversed(records)),(records[0],records[0]),
                            (records[0],("devices.sqlite3",ids[3],receipt(203),receipt(204))),
                            (records[0],("devices.sqlite3",ids[0],receipt(201),receipt(204)))):
                holding.reset_mock()
                with self.assertRaises(RecoveryRequired):
                    inspect(invalid)
                holding.assert_not_called()
            entries.side_effect = None
            entries.return_value = ("0002.sqlite","foreign")
            with self.assertRaises(RecoveryRequired):
                inspect()
            slots.side_effect = ["untouched","original_held"]
            entries.reset_mock()
            with self.assertRaises(RecoveryRequired):
                inspect()
            entries.assert_not_called()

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

    def marker_writer(self,*,write_size=8):
        handle=SimpleNamespace(Close=Mock())
        self.files.CreateFile=Mock(return_value=handle)
        self.files.FILE_FLAG_OPEN_REPARSE_POINT=4
        self.files.WriteFile=Mock(return_value=(0,write_size))
        self.files.FlushFileBuffers=Mock()
        self.files.SetFilePointer=Mock()
        self.files.ReadFile=Mock(return_value=(0,b"fixture\n"))
        const=sys.modules["win32con"]
        const.GENERIC_READ,const.GENERIC_WRITE,const.READ_CONTROL=8,16,32
        const.CREATE_NEW,const.FILE_ATTRIBUTE_NORMAL,const.FILE_FLAG_WRITE_THROUGH,const.FILE_BEGIN=1,64,128,0
        security=SimpleNamespace(SDDL_REVISION_1=1,ConvertStringSecurityDescriptorToSecurityDescriptor=Mock())
        self.enterContext(patch.dict(sys.modules,win32security=security,
                                     pywintypes=SimpleNamespace(SECURITY_ATTRIBUTES=SimpleNamespace)))
        self.enterContext(patch.object(win,"current_sid",return_value=SID))
        self.enterContext(patch.object(win,"_reset_handle_metadata",
            side_effect=[win.ResetStageObject(handle,(7,8),0,None),
                         win.ResetStageObject(handle,(7,8),8,None)]))
        self.enterContext(patch.object(win,"check_reset_stage_handle_acl"))
        return handle

    def test_pending_marker_create_is_exclusive_and_flushed_before_readback(self):
        handle=self.marker_writer()
        self.assertEqual(win._write_held_desktop_reset_marker(ROOT,(7,7),SID,b"fixture\n",authorized=lambda:True),(7,8))
        args=self.files.CreateFile.call_args.args
        self.assertTrue(args[0].endswith(r"desktop\.awqm-reset-pending.json"))
        self.assertEqual((args[1],args[2],args[4],args[5]),(56,0,1,196))
        self.assertFalse(args[3].bInheritHandle)
        self.files.FlushFileBuffers.assert_called_once_with(handle)
        self.files.ReadFile.assert_called_once_with(handle,8)
        handle.Close.assert_called_once()

    def test_pending_marker_write_refuses_revocation_and_short_write(self):
        handle=self.marker_writer(write_size=3)
        permission=Mock(side_effect=[True,False])
        with self.assertRaises(ValueError):
            win._write_held_desktop_reset_marker(ROOT,(7,7),SID,b"fixture\n",authorized=permission)
        self.files.CreateFile.assert_not_called()
        self.actions.clear()
        with self.assertRaisesRegex(ValueError,"incomplete"):
            win._write_held_desktop_reset_marker(ROOT,(7,7),SID,b"fixture\n",authorized=lambda:True)
        self.files.FlushFileBuffers.assert_not_called()
        self.files.ReadFile.assert_not_called()
        handle.Close.assert_called_once()

    def test_transfer_manifest_create_is_exclusive_private_and_flushed(self):
        handle=self.marker_writer()
        intent="b"*32
        with self.assertRaises(ValueError):
            win.write_held_windows_reset_transfer_manifest(ROOT,"../other",(7,7),SID,b"fixture\n",authorized=lambda:True)
        self.files.CreateFile.assert_not_called()
        self.assertEqual(win.write_held_windows_reset_transfer_manifest(ROOT,intent,(7,7),SID,b"fixture\n",authorized=lambda:True),(7,8))
        args=self.files.CreateFile.call_args.args
        self.assertEqual(args[0],str(PureWindowsPath(ROOT)/(".awqm-reset-transfer-"+intent)))
        self.assertEqual((args[1],args[2],args[4],args[5]),(56,0,1,196))
        self.assertFalse(args[3].bInheritHandle)
        self.files.FlushFileBuffers.assert_called_once_with(handle)
        self.files.ReadFile.assert_called_once_with(handle,8)
        handle.Close.assert_called_once()

    def test_holding_needs_exact_root_and_live_permission_before_creating(self):
        self.marker_writer()
        self.files.CreateDirectory = Mock()
        for root, permission in (((7, 9), lambda: True), ((7, 7), Mock(side_effect=[True, False]))):
            self.actions.clear()
            with self.assertRaises(ValueError):
                win.create_private_windows_reset_holding(ROOT,root,SID,"b"*32,authorized=permission)
        self.files.CreateDirectory.assert_not_called()

    def test_holding_checks_acl_and_inventory_after_protected_creation(self):
        self.marker_writer()
        self.files.CreateDirectory = Mock()
        target = PureWindowsPath(ROOT) / (".awqm-reset-originals-" + "b"*32)
        with patch.object(win,"_reset_stage_names",return_value=()) as names:
            self.assertEqual(win.create_private_windows_reset_holding(ROOT,(7,7),SID,"b"*32,
                                                                      authorized=lambda:True),(7,8))
        args = self.files.CreateDirectory.call_args.args
        self.assertEqual(args[0],str(target))
        self.assertFalse(args[1].bInheritHandle)
        security = sys.modules["win32security"].ConvertStringSecurityDescriptorToSecurityDescriptor
        self.assertTrue(security.call_args.args[0].startswith(f"O:{SID}D:P"))
        self.assertEqual(self.hold.call_args.kwargs["acl_owner"],SID)
        names.assert_called_once_with(target,1)


@unittest.skipUnless(sys.platform == "win32","native NTFS required")
class WindowsMarkerCreateNative(unittest.TestCase):
    def test_private_new_marker_readback_and_no_replace_on_native_ntfs(self):
        from pathlib import Path
        from tempfile import TemporaryDirectory
        import pywintypes

        sandbox=self.enterContext(TemporaryDirectory())
        root=Path(sandbox)/"AWQM"/"desktop"
        root.mkdir(parents=True)
        owner=win.current_sid()
        with win._hold_approved_reset_root(root) as (_,held):
            identity=held.identity
        data=b'{"fixture":"not a production reset"}\n'
        win._write_held_desktop_reset_marker(root,identity,owner,data,authorized=lambda:True)
        self.assertEqual(win.read_held_windows_reset_marker(root,identity,owner),data)
        with self.assertRaises(pywintypes.error) as seen:
            win._write_held_desktop_reset_marker(root,identity,owner,b"cannot overwrite\n",authorized=lambda:True)
        self.assertEqual(seen.exception.winerror,80) # ERROR_FILE_EXISTS
        self.assertEqual(win.read_held_windows_reset_marker(root,identity,owner),data)

    def test_native_transfer_manifest_holds_only_exact_protected_leaf(self):
        from pathlib import Path
        from tempfile import TemporaryDirectory
        import pywintypes
        import win32con
        import win32file
        import win32security
        from ntsecuritycon import DELETE

        root = Path(self.enterContext(TemporaryDirectory())).resolve() / "AWQM" / "desktop"
        root.mkdir(parents=True)
        owner = win.current_sid()
        with win._hold_approved_reset_root(root) as (_, held):
            identity = held.identity
        marker = b"synthetic startup sentinel"
        win._write_held_desktop_reset_marker(root, identity, owner, marker, authorized=lambda:True)

        intent = "c"*32
        leaf = root / (".awqm-reset-transfer-" + intent)
        inherited = root / (".awqm-reset-transfer-" + "d"*32)
        inherited.write_bytes(b"synthetic but not explicitly protected")
        with self.assertRaises((ValueError, pywintypes.error)):
            with win.hold_windows_reset_transfer_manifest(root, "d"*32, identity, owner):
                self.fail("unprotected evidence accepted")

        fixture = b"synthetic native transfer receipt"
        win.write_held_windows_reset_transfer_manifest(root,intent,identity,owner,fixture,authorized=lambda:True)
        with self.assertRaises(pywintypes.error) as duplicate:
            win.write_held_windows_reset_transfer_manifest(root,intent,identity,owner,b"not a replacement",authorized=lambda:True)
        self.assertEqual(duplicate.exception.winerror,80)

        def open_writer():
            return win32file.CreateFile(str(leaf), win32con.GENERIC_WRITE, win32con.FILE_SHARE_READ,
                                        None, win32con.OPEN_EXISTING, win32con.FILE_ATTRIBUTE_NORMAL, None)

        with win.hold_windows_reset_transfer_manifest(root, intent, identity, owner) as held:
            self.assertEqual(held, fixture)
            with self.assertRaises(pywintypes.error) as seen:
                open_writer().Close()
            self.assertEqual(seen.exception.winerror, 32)  # ERROR_SHARING_VIOLATION
            with self.assertRaises(pywintypes.error) as seen:
                win32file.CreateFile(str(leaf), DELETE, win32con.FILE_SHARE_READ, None,
                                     win32con.OPEN_EXISTING, win32con.FILE_ATTRIBUTE_NORMAL, None).Close()
            self.assertEqual(seen.exception.winerror, 32)
            self.assertEqual(win.read_held_windows_reset_marker(root, identity, owner), marker)

        open_writer().Close()
        with self.assertRaises(ValueError):
            with win.hold_windows_reset_transfer_manifest(root, intent, (identity[0], identity[1] ^ 1 or 2), owner):
                self.fail("different root identity accepted")
        self.assertEqual(leaf.read_bytes(), fixture)
        self.assertEqual(win.read_held_windows_reset_marker(root, identity, owner), marker)

    def test_native_desktop_recovery_roundtrips_under_real_windows_owner_locks(self):
        from dataclasses import replace
        from pathlib import Path
        from tempfile import TemporaryDirectory

        from awqm import data_reset_quiescence as gate
        from awqm.data_reset import Mode, preview
        from awqm.data_reset_fence import RecoveryRequired, require_startup_clear

        root = Path(self.enterContext(TemporaryDirectory())).resolve() / "AWQM" / "desktop"
        root.mkdir(parents=True)
        observations = root / "data"
        observations.mkdir()
        untouched = observations / "association.db"
        untouched.write_bytes(b"isolated synthetic payload")
        original = preview(root, "desktop", Mode.HISTORY)
        permitted = [True]
        service = ["stopped"]
        # Replace only discovery/SCM observation to ensure the test never
        # reads or targets the runner's real installation or service. The
        # NTFS handles, ACL, current SID and both mutexes remain native.
        with patch.object(gate,"_native_scope_root",return_value=root), \
             patch.object(gate,"_desktop_scm_state",side_effect=lambda:service[0]):
            intent = gate.prepare_windows_desktop_reset_intent(
                original, backup=False, authorized=lambda:permitted[0])
            bound = win.read_held_windows_reset_marker(root,intent.root_identity,win.current_sid())
            self.assertEqual(bound,intent.bytes())
            with gate.read_windows_desktop_recovery_intent(
                    original,intent,authorized=lambda:permitted[0]) as check:
                self.assertIs(check(),True)
                permitted[0] = False
                self.assertIs(check(),False)
                permitted[0] = True
                service[0] = "running"
                self.assertIs(check(),False)
                service[0] = "stopped"
                self.assertIs(check(),True)
            self.assertIs(check(),False)
            with self.assertRaises(RecoveryRequired):
                with gate.read_windows_desktop_recovery_intent(
                        original,replace(intent,id="f"*32),authorized=lambda:True):
                    self.fail("stale approval accepted")
        self.assertEqual(win.read_held_windows_reset_marker(root,intent.root_identity,win.current_sid()), bound)
        self.assertEqual(untouched.read_bytes(),b"isolated synthetic payload")
        with self.assertRaises(RecoveryRequired):
            require_startup_clear(root)

    def test_native_locked_fixture_round_trip_preserves_original_and_startup_fence(self):
        from pathlib import Path
        from tempfile import TemporaryDirectory

        import pywintypes
        from awqm import data_reset_quiescence as gate
        from awqm.data_reset import Mode, preview
        from awqm.data_reset_fence import RecoveryRequired, require_startup_clear

        # The only move objects are files newly created inside this test's
        # temporary root. Never resolve a live installation or SCM endpoint.
        root = Path(self.enterContext(TemporaryDirectory())).resolve() / "AWQM" / "desktop"
        root.mkdir(parents=True)
        source = root / "devices.sqlite3"
        source.write_bytes(b"synthetic reviewed original")
        protected = root.parent / "protected-other-scope.txt"
        protected.write_bytes(b"untouched sibling")
        plan = preview(root,"desktop",Mode.FULL)
        self.assertEqual(plan.purge_files,("devices.sqlite3",))
        owner = win.current_sid()
        with patch.object(gate,"_native_scope_root",return_value=root), \
             patch.object(gate,"_desktop_scm_state",return_value="stopped"):
            intent = gate.prepare_windows_desktop_reset_intent(plan,backup=False,authorized=lambda:True)
            hold = root / (".awqm-reset-originals-" + intent.id)
            target = hold / "0001.original"
            with gate.read_windows_desktop_recovery_intent(plan,intent,authorized=lambda:True) as admitted:
                volume = intent.root_identity[0]
                self.assertIs(admitted(),True)
                with self.assertRaises(ValueError):
                    win.create_private_windows_reset_holding(root,intent.root_identity,owner,intent.id,
                                                           authorized=lambda:False)
                self.assertFalse(hold.exists())
                holding_identity = win.create_private_windows_reset_holding(
                    root,intent.root_identity,owner,intent.id,authorized=admitted)
                with self.assertRaises(pywintypes.error):
                    win.create_private_windows_reset_holding(
                        root,intent.root_identity,owner,intent.id,authorized=admitted)
                with win._hold_approved_reset_root(root,inserting_child=True) as (_, held):
                    self.assertEqual(held.identity,intent.root_identity)
                    with win._hold_reset_handle(source,directory=False,volume=volume,acl_owner=None) as obj:
                        source_identity = obj.identity
                    with win._hold_reset_move_endpoint(hold,expected_identity=holding_identity,
                                                        directory=True,owner_sid=owner) as destination, \
                         win._hold_reset_move_endpoint(source,expected_identity=source_identity,
                                                        directory=False,owner_sid=None) as moved:
                        self.assertIs(admitted(),True)
                        original_receipt = win._read_reset_content_receipt(moved,volume=volume)
                        win.rename_held_reset_object(moved,destination,"0001.original")
                    with win._hold_reset_file_slot(root,"devices.sqlite3",volume=volume) as missing:
                        self.assertIsNone(missing)
                    with win._hold_reset_move_endpoint(hold,expected_identity=holding_identity,
                                                        directory=True,owner_sid=owner):
                        with win._hold_reset_file_slot(hold,"0001.original",volume=volume) as saved:
                            self.assertEqual(saved,original_receipt)
                    with self.assertRaises(RecoveryRequired):
                        require_startup_clear(root)
                    with win._hold_reset_move_endpoint(target,expected_identity=source_identity,
                                                        directory=False,owner_sid=None) as moved:
                        self.assertIs(admitted(),True)
                        self.assertEqual(win._read_reset_content_receipt(moved,volume=volume),original_receipt)
                        win.rename_held_reset_object(moved,held,"devices.sqlite3")
                self.assertIs(admitted(),True)
            self.assertIs(admitted(),False)
        self.assertFalse(target.exists())
        self.assertEqual(source.read_bytes(),b"synthetic reviewed original")
        self.assertEqual(protected.read_bytes(),b"untouched sibling")
        self.assertEqual(win.read_held_windows_reset_marker(root,intent.root_identity,owner),intent.bytes())
        with self.assertRaises(RecoveryRequired):
            require_startup_clear(root)
