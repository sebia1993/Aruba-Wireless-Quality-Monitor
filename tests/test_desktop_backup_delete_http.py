"""Synthetic backup creation and the real Desktop loopback deletion route."""
from contextlib import contextmanager
import http.client
import json
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Thread
import unittest
from unittest.mock import patch

from awqm.desktop_backup_delete import ROUTE
from awqm.desktop_web import desktop_server
from awqm.device_profiles import Profiles
from awqm.device_web import DeviceWeb
from awqm.maintenance import verified_backup
from awqm.storage import Store
from awqm.storage_locations import desktop_backup_binding


class DesktopBackupDeleteHttp(unittest.TestCase):
    def setUp(self):
        root=Path(self.enterContext(TemporaryDirectory())).resolve()
        self.state=root/"state"
        self.backup=self.state/"backup"
        self.state.mkdir()
        self._make_private(self.backup)
        self.left=self.backup/("manual-"+"0"*32)
        self.right=self.backup/("manual-"+"1"*32)
        with Store(self.state/"data",mode="diagnostic") as store:
            scope=desktop_backup_binding(self.state)
            verified_backup(store,self.left,desktop_binding=scope,authorized=lambda:True)
            verified_backup(store,self.right,desktop_binding=scope,authorized=lambda:True)
        self.original=(self.state/"data"/"core.db").read_bytes()

        @contextmanager
        def synthetic_lease(_state,authorized,quiescent):
            yield lambda: authorized() and quiescent(),()
        self.enterContext(patch("awqm.desktop_backup_location._native_guard", new=synthetic_lease))
        self.web=DeviceWeb(Profiles(self.state),core_only=True)
        self.web.service_status=lambda:"missing"
        self.server=self.enterContext(desktop_server(0,settings_token="fixture-grant",devices=self.web))
        worker=Thread(target=self.server.serve_forever,daemon=True)
        worker.start()
        self.addCleanup(worker.join,5)
        self.addCleanup(self.server.shutdown)

    def _make_private(self,path):
        if sys.platform=="win32":
            import pywintypes
            import win32api
            import win32con
            import win32file
            import win32security
            from awqm.windows_security import current_sid
            if (win32file.GetDriveType(path.anchor)!=win32con.DRIVE_FIXED
                    or win32api.GetVolumeInformation(path.anchor)[4]!="NTFS"):
                self.skipTest("fixed NTFS required")
            sid=current_sid()
            attrs=pywintypes.SECURITY_ATTRIBUTES()
            attrs.SECURITY_DESCRIPTOR=win32security.ConvertStringSecurityDescriptorToSecurityDescriptor(
                f"O:{sid}D:P(A;OICI;FA;;;{sid})(A;OICI;FA;;;SY)(A;OICI;FA;;;BA)",
                win32security.SDDL_REVISION_1)
            win32file.CreateDirectory(str(path),attrs)
        else:
            path.mkdir()

    def request(self,action,*,token="fixture-grant", **fields):
        port=self.server.server_port
        c=http.client.HTTPConnection("127.0.0.1",port,timeout=5)
        try:
            c.request("POST","/api/desktop/analysis",
                body=json.dumps({"source":ROUTE,"fields":{"action":action,**fields}}),
                headers={"Content-Type":"application/json","X-AWQM-Settings":token,
                         "Origin":f"http://127.0.0.1:{port}"})
            response=c.getresponse()
            return response.status,json.loads(response.read())
        finally:
            c.close()

    def receipt(self):
        status,listed=self.request("list")
        self.assertEqual(status,200,listed)
        self.assertEqual(len(listed["points"]),2)
        self.assertNotIn(str(self.backup),json.dumps(listed))
        status,preview=self.request("preview",point=listed["points"][0]["point"])
        self.assertEqual(status,200,preview)
        return preview["receipt"]

    def test_native_gate_is_not_bypassed_by_loopback_and_confirmation_is_one_shot(self):
        self.assertEqual(self.request("list",token="wrong")[0],403)
        receipt=self.receipt()
        self.assertEqual(self.request("confirm",receipt=receipt,approved=False)[0],400)
        self.assertTrue(self.left.exists() and self.right.exists())
        self.assertEqual(self.request("cancel",receipt=receipt)[1],{"state":"cancelled"})
        self.assertEqual(self.request("confirm",receipt=receipt,approved=True)[0],409)
        receipt=self.receipt()
        self.assertEqual(self.request("confirm",receipt=receipt,approved=True),(200,{"state":"deleted"}))
        self.assertEqual(self.request("confirm",receipt=receipt,approved=True)[0],409)
        self.assertEqual(sum(p.exists() for p in [self.left,self.right]),1)
        self.assertEqual((self.state/"data"/"core.db").read_bytes(),self.original)

    def test_mutation_after_preview_rejects_without_deleting_original(self):
        receipt=self.receipt()
        for point in [self.left,self.right]:
            (point/"unexpected").write_text("preserve")
        self.assertEqual(self.request("confirm",receipt=receipt,approved=True)[0],409)
        for point in [self.left,self.right]:
            self.assertEqual((point/"unexpected").read_text(),"preserve")
            self.assertTrue((point/"core.db").exists())

    def test_interruption_is_reported_and_never_retried(self):
        receipt=self.receipt()
        with patch("awqm.desktop_backup_delete._remove",side_effect=PermissionError):
            self.assertEqual(self.request("confirm",receipt=receipt,approved=True),
                             (409,{"state":"deletion_interrupted"}))
        held=list(self.backup.glob(".awqm-backup-delete-*"))
        self.assertEqual(len(held),1)
        self.assertTrue((held[0]/"manifest.json").exists())
        self.assertEqual(self.request("confirm",receipt=receipt,approved=True)[0],409)
        self.assertTrue(self.request("list")[1]["interrupted"])
        self.assertTrue((held[0]/"core.db").exists())


    def test_changed_backup_root_invalidates_receipt_and_preserves_old_points(self):
        from awqm.storage_locations import LocationSelectionStore,_directory
        receipt=self.receipt()
        external=self.state.parent/"separate"/"AWQM-backup"
        external.parent.mkdir()
        self._make_private(external)
        candidate=external/("manual-"+"a"*32)
        with Store(self.state/"data",mode="diagnostic") as source:
            verified_backup(source,candidate,desktop_binding=desktop_backup_binding(self.state),authorized=lambda:True)
        data=self.state/"data"
        registry=LocationSelectionStore(self.state,owner="desktop")
        record=self.state/"config"/"storage-locations.json"
        record.parent.mkdir(exist_ok=True)
        record.write_bytes(registry.bound_selection(data,external,
                           (_directory(data)[1],_directory(external)[1]),1).encode())
        self.assertEqual(self.request("confirm",receipt=receipt,approved=True)[0],409)
        self.assertTrue(self.left.exists() and self.right.exists() and candidate.exists())
        status,listed=self.request("list")
        self.assertEqual(status,200,listed)
        self.assertEqual(len(listed["points"]),1)
        status,point=self.request("preview",point=listed["points"][0]["point"])
        self.assertEqual(status,200,point)
        self.assertEqual(self.request("confirm",receipt=point["receipt"],approved=True),
                         (200,{"state":"deleted"}))
        self.assertTrue(self.left.exists() and self.right.exists())
        self.assertFalse(candidate.exists())


    def test_legacy_and_foreign_valid_points_are_protected_not_selectable(self):
        other=self.state.parent/"different installation"
        other.mkdir()
        with Store(self.state/"data",mode="diagnostic") as source:
            legacy=verified_backup(source,self.backup/("manual-"+"c"*32))
            foreign=verified_backup(source,self.backup/("manual-"+"d"*32),
                                    desktop_binding=desktop_backup_binding(other),authorized=lambda:True)
        status,value=self.request("list")
        self.assertEqual(status,200,value)
        self.assertEqual(value["protected_only"],2)
        self.assertEqual(len(value["points"]),2)
        receipt=self.receipt()
        self.assertEqual(self.request("confirm",receipt=receipt,approved=True)[0],200)
        self.assertTrue(legacy.is_dir() and foreign.is_dir())

    def test_quarantine_substitution_never_unlinks_replacement_or_original(self):
        from awqm.desktop_backup_delete import publish_new_directory,_rename_to_held_parent
        offered=self.receipt()
        if sys.platform=="win32":
            # Native rename is handle-relative; the POSIX path hook is not
            # called. Attempt replacement at the actual post-rename boundary.
            # The open directory handle must refuse the path rename, even
            # before _delete revalidates the quarantine identity.
            exercised=[]
            def attempt_swap(handle,parent,leaf):
                _rename_to_held_parent(handle,parent,leaf)
                target=self.backup/leaf
                self.assertTrue((target/"core.db").is_file())
                with self.assertRaises(OSError):
                    target.rename(self.backup/"protected_original_fixture")
                exercised.append(leaf)
                # Model an interruption before any approved payload disposal.
                raise ValueError("synthetic interrupted native quarantine")
            with patch("awqm.desktop_backup_delete._rename_to_held_parent",
                       side_effect=attempt_swap):
                self.assertEqual(self.request("confirm",receipt=offered,approved=True),
                                 (409,{"state":"deletion_interrupted"}))
            self.assertEqual(len(exercised),1)
            self.assertTrue((self.backup/exercised[0]/"core.db").is_file())
            self.assertFalse((self.backup/"protected_original_fixture").exists())
            return
        def swap(source,target):
            publish_new_directory(source,target)
            target.rename(self.backup/"protected_original_fixture")
            self._make_private(target)
            (target/"core.db").write_bytes(b"unapproved replacement")
        with patch("awqm.desktop_backup_delete.publish_new_directory",side_effect=swap):
            self.assertEqual(self.request("confirm",receipt=offered,approved=True),
                             (409,{"state":"deletion_interrupted"}))
        held=list(self.backup.glob(".awqm-backup-delete-*"))
        self.assertEqual((held[0]/"core.db").read_bytes(),b"unapproved replacement")
        self.assertTrue((self.backup/"protected_original_fixture"/"core.db").is_file())

    @unittest.skipUnless(sys.platform=="win32","requires exact native NTFS handles")
    def test_native_pinned_directory_and_wrong_held_file_cannot_dispose(self):
        from awqm.desktop_backup_delete import _hold_quarantine,_native_object,_match_held_file
        from awqm.storage_locations import _collection_file_proof,_directory
        wanted=_collection_file_proof(self.left/"core.db",quiescent=lambda:True)
        with _hold_quarantine(self.left,_directory(self.left)[1][-1]):
            with self.assertRaises(OSError):
                self.left.rename(self.backup/"wrong quarantine path")
        with _native_object(self.right/"core.db",directory=False) as (_held,fd):
            with self.assertRaisesRegex(ValueError,"held backup file differs"):
                _match_held_file(fd,wanted,lambda:None)
        self.assertTrue((self.left/"core.db").is_file() and (self.right/"core.db").is_file())


    def test_held_stream_interruption_cannot_dispose_the_proved_file(self):
        from awqm.desktop_backup_delete import _bounded_proof,_match_held_file
        from awqm.storage_locations import _collection_file_proof
        clock=[0]
        path=self.left/"core.db"
        exact=_collection_file_proof(path,quiescent=lambda:True)
        volume,allowed=_bounded_proof(self.backup,lambda:True,clock=lambda:clock[0])
        self.assertGreater(volume,exact.size)
        self.assertTrue(allowed())
        clock[0]=121
        def elapsed():
            if allowed() is not True:
                raise PermissionError("proof deadline")
        if sys.platform=="win32":
            from awqm.desktop_backup_delete import _native_object
            with _native_object(path,directory=False) as (_held,fd):
                with self.assertRaisesRegex(PermissionError,"proof deadline"):
                    _match_held_file(fd,exact,elapsed)
        else:
            with path.open("rb") as stream:
                with self.assertRaisesRegex(PermissionError,"proof deadline"):
                    _match_held_file(stream.fileno(),exact,elapsed)
        self.assertTrue(path.is_file())


    def test_substitution_before_quarantine_does_not_move_unapproved_child(self):
        from contextlib import contextmanager
        from awqm.desktop_backup_delete import _move_held_quarantine
        offered=self.receipt()
        moved={}
        @contextmanager
        def substitute(original,quarantine,expected,parent,check):
            held=self.backup/"still-retained-original"
            original.rename(held)
            self._make_private(original)
            (original/"unapproved.txt").write_bytes(b"do not move")
            moved.update(original=original,held=held,quarantine=quarantine)
            with _move_held_quarantine(original,quarantine,expected,parent,check) as finish:
                yield finish
        with patch("awqm.desktop_backup_delete._move_held_quarantine",side_effect=substitute):
            self.assertEqual(self.request("confirm",receipt=offered,approved=True)[0],409)
        self.assertFalse(moved["quarantine"].exists())
        self.assertEqual((moved["original"]/"unapproved.txt").read_bytes(),b"do not move")
        self.assertTrue((moved["held"]/"core.db").is_file())

    def test_quarantine_native_packet_is_relative_and_never_replaces(self):
        import struct
        from awqm.desktop_backup_delete import _quarantine_rename_packet,_PREFIX
        leaf=_PREFIX+"c"*48
        request=_quarantine_rename_packet(123,leaf)
        self.assertEqual(struct.unpack("<I4xQI",request[:20]),(0,123,len(leaf.encode("utf-16-le"))))
        self.assertEqual(request[20:-4],leaf.encode("utf-16-le"))
        self.assertEqual(request[-4:],b"\0"*4)
        for invalid in (leaf+"/child",leaf+":stream",_PREFIX+"x"*48,_PREFIX+"c"*47):
            with self.assertRaises(ValueError):_quarantine_rename_packet(123,invalid)

    @unittest.skipUnless(sys.platform=="win32","requires held NTFS rename/disposition")
    def test_native_relative_rename_never_replaces_destination_and_pins_same_child(self):
        from awqm.desktop_backup_delete import _move_held_quarantine,_pin_root,_PREFIX
        from awqm.storage_locations import _directory
        original=self.left
        identity=_directory(original)[1][-1]
        quarantine=self.backup/(_PREFIX+"c"*48)
        self._make_private(quarantine)
        with _pin_root(self.backup,relative_rename=True) as parent:
            with self.assertRaises(OSError):
                with _move_held_quarantine(original,quarantine,identity,parent,lambda:None):
                    self.fail("must not replace another directory")
            self.assertEqual(_directory(original)[1][-1],identity)
            quarantine.rmdir()
            with _move_held_quarantine(original,quarantine,identity,parent,lambda:None):
                self.assertEqual(_directory(quarantine)[1][-1],identity)
                with self.assertRaises(OSError):
                    quarantine.rename(self.backup/"unexpected")
        self.assertTrue((quarantine/"core.db").is_file())
