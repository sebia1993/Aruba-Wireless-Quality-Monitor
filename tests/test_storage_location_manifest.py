"""Synthetic closed-store evidence before storage relocation."""
from collections import namedtuple
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
import sqlite3
import unittest
from unittest.mock import patch

from awqm.storage import Store
from awqm.storage_locations import preview_location

Usage=namedtuple("Usage","total used free")

class PrivateDesktopStageContract(__import__("unittest").TestCase):
    def test_windows_stage_uses_explicit_inheritable_private_dacl(self):
        from pathlib import Path
        from types import SimpleNamespace
        from contextlib import nullcontext
        from unittest.mock import Mock,patch
        import sys
        from awqm import storage_locations as locations
        path=Path("/synthetic/staged")
        sid="S-1-5-21-1234"
        attributes=SimpleNamespace()
        descriptor=object()
        sec=SimpleNamespace(SECURITY_DESCRIPTOR=descriptor,SDDL_REVISION_1=1,
            ConvertStringSecurityDescriptorToSecurityDescriptor=Mock(return_value=descriptor))
        files=SimpleNamespace(CreateDirectory=Mock())
        winapi=SimpleNamespace(GetVolumeInformation=Mock(return_value=(None,77,None,None,"NTFS")))
        with patch.object(locations,"sys",SimpleNamespace(platform="win32")), \
             patch.dict(sys.modules,{"pywintypes":SimpleNamespace(SECURITY_ATTRIBUTES=lambda:attributes),
                        "win32file":files,"win32security":sec,"win32api":winapi}), \
             patch("awqm.windows_security.current_sid",return_value=sid), \
             patch("awqm.windows_manual_history_lease._pin",return_value=nullcontext()) as pin:
            locations._mkdir_storage_stage(path,desktop_private=True)
        sddl=f"O:{sid}D:P(A;OICI;FA;;;{sid})(A;OICI;FA;;;SY)(A;OICI;FA;;;BA)"
        sec.ConvertStringSecurityDescriptorToSecurityDescriptor.assert_called_once_with(sddl,1)
        self.assertIs(attributes.SECURITY_DESCRIPTOR,descriptor)
        files.CreateDirectory.assert_called_once_with(str(path),attributes)
        pin.assert_called_once_with(path,directory=True,volume=77,owner=sid)


class ClosedLocationManifest(unittest.TestCase):
    def setUp(self):
        self.root=Path(self.enterContext(TemporaryDirectory())).resolve()
        self.state=self.root/"state";self.data=self.state/"data";self.backup=self.state/"backup";self.target=self.root/"new storage"
        for p in (self.data,self.backup,self.target):p.mkdir(parents=True)
        with Store(self.data,recover=False):pass
        self.usage=lambda _:Usage(10**12,0,120*10**9)
        self.enterContext(patch("awqm.storage_locations._system_protected_roots",return_value=()))
    def capture(self,**extra):
        from awqm.storage_locations import capture_closed_collection
        preview=preview_location("collection",self.data,self.backup,self.target,state_root=self.state,
                                     copy_bytes=10**9,usage=self.usage)
        return capture_closed_collection(preview,quiescent=lambda:True,**extra)

    def test_exact_bytes_and_sqlite_invariant_read_only(self):
        from hashlib import sha256
        (self.data/"maintenance.json").write_text('{"legacy":true}')
        expected={p.name:sha256(p.read_bytes()).hexdigest() for p in self.data.iterdir()}
        result=self.capture()
        self.assertEqual({r.name:r.sha256 for r in result.files},expected)
        self.assertEqual(result.total_bytes,sum(p.stat().st_size for p in self.data.iterdir()))
        self.assertEqual(list(self.target.iterdir()),[])
        self.assertEqual({p.name:sha256(p.read_bytes()).hexdigest() for p in self.data.iterdir()},expected)

    def test_sidecar_unknown_file_and_pending_fail_without_mutation(self):
        for name in ("core.db-wal","credential.json","mystery.db"):
            p=self.data/name;p.write_bytes(b"keep")
            with self.subTest(name=name),self.assertRaises(ValueError):self.capture()
            self.assertEqual(p.read_bytes(),b"keep");p.unlink()
        with closing(sqlite3.connect(self.data/"core.db")) as db, db:
            db.execute("INSERT INTO pending VALUES(?,?,?,?)",("r",100,"{}", "20261201"))
        with self.assertRaises(ValueError):self.capture()
        self.assertEqual(list(self.target.iterdir()),[])

    def test_read_only_scope_and_symlink_are_refused(self):
        from awqm.storage_locations import capture_closed_collection
        preview=preview_location("collection",self.data,self.backup,self.target,state_root=self.state,
                                  copy_bytes=10**9,usage=self.usage)
        with self.assertRaises(PermissionError):
            capture_closed_collection(preview,quiescent=lambda:False)
        link=self.data/"maintenance.json";outside=self.root/"not-data";outside.write_text("keep")
        try:link.symlink_to(outside)
        except OSError:self.skipTest("symlink unavailable")
        with self.assertRaises(ValueError):self.capture()
        self.assertEqual(outside.read_text(),"keep")

    def test_staged_copy_compare_and_original_retained(self):
        from awqm.storage_locations import stage_closed_collection
        manifest=self.capture()
        result=stage_closed_collection(manifest,state_root=self.state,authorized=lambda:True,
                    quiescent=lambda:True,usage=self.usage)
        self.assertEqual(result.manifest,manifest)
        self.assertEqual(result.path.parent,self.target)
        self.assertTrue(result.path.name.endswith(".partial"))
        self.assertEqual(sorted(p.name for p in result.path.iterdir()),[f.name for f in manifest.files])
        for proof in manifest.files:
            self.assertEqual((self.data/proof.name).read_bytes(),(result.path/proof.name).read_bytes())
        self.assertFalse((self.target/"core.db").exists()) # no path switch

    def test_stage_rejects_source_drift_and_cancellation(self):
        from awqm.storage_locations import stage_closed_collection
        manifest=self.capture()
        (self.data/"maintenance.json").write_text('{"added":true}')
        with self.assertRaises(ValueError):
            stage_closed_collection(manifest,state_root=self.state,authorized=lambda:True,
                          quiescent=lambda:True,usage=self.usage)
        self.assertEqual(list(self.target.iterdir()),[])
        manifest=self.capture()
        with self.assertRaises(PermissionError):
            stage_closed_collection(manifest,state_root=self.state,authorized=lambda:False,
                    quiescent=lambda:True,usage=self.usage)
        self.assertEqual(list(self.target.iterdir()),[])


    def test_mid_copy_revocation_keeps_original_and_never_switches(self):
        from awqm.storage_locations import stage_closed_collection
        manifest=self.capture()
        before={p.name:p.read_bytes() for p in self.data.iterdir()}
        def gate():
            return not any(p.name.endswith(".partial") for p in self.target.iterdir())
        with self.assertRaises(PermissionError):
            stage_closed_collection(manifest,state_root=self.state,authorized=gate,
                    quiescent=lambda:True,usage=self.usage)
        self.assertEqual({p.name:p.read_bytes() for p in self.data.iterdir()},before)
        self.assertFalse((self.target/"core.db").exists())
        self.assertTrue(all(p.name.endswith(".partial") for p in self.target.iterdir()))

    def test_verified_copy_publishes_only_approved_location(self):
        from awqm.storage_locations import LocationSelectionStore,stage_closed_collection
        selection=LocationSelectionStore(self.state)
        before=selection.read()
        manifest=self.capture()
        original={f.name:(self.data/f.name).read_bytes() for f in manifest.files}
        stage=stage_closed_collection(manifest,state_root=self.state,authorized=lambda:True,
                                      quiescent=lambda:True,usage=self.usage)
        updated=selection.select_collection(before,stage,authorized=lambda:True,
                                            quiescent=lambda:True,usage=self.usage)
        self.assertEqual(selection.read(),updated)
        self.assertEqual(updated.collection,self.target/"AWQM-data")
        self.assertEqual(updated.backup,self.backup)
        self.assertEqual({f.name:(updated.collection/f.name).read_bytes() for f in manifest.files},original)
        self.assertEqual({f.name:(self.data/f.name).read_bytes() for f in manifest.files},original)

    def test_selection_refuses_modified_copy_and_revoked_approval(self):
        from awqm.storage_locations import LocationSelectionStore,stage_closed_collection
        selection=LocationSelectionStore(self.state)
        before=selection.read()
        stage=stage_closed_collection(self.capture(),state_root=self.state,authorized=lambda:True,
                                      quiescent=lambda:True,usage=self.usage)
        with self.assertRaises(PermissionError):
            selection.select_collection(before,stage,authorized=lambda:False,quiescent=lambda:True,usage=self.usage)
        self.assertEqual(selection.read(),before)
        (stage.path/"core.db").write_bytes(b"tampered")
        with self.assertRaises(ValueError):
            selection.select_collection(before,stage,authorized=lambda:True,quiescent=lambda:True,usage=self.usage)
        self.assertEqual(selection.read(),before)
        self.assertFalse((self.target/"AWQM-data").exists())

    def test_revocation_after_folder_publish_leaves_original_selected(self):
        from awqm.storage_locations import LocationSelectionStore,stage_closed_collection
        selection=LocationSelectionStore(self.state)
        before=selection.read()
        stage=stage_closed_collection(self.capture(),state_root=self.state,authorized=lambda:True,
                                      quiescent=lambda:True,usage=self.usage)
        def gate():return not (self.target/"AWQM-data").exists()
        with self.assertRaises(PermissionError):
            selection.select_collection(before,stage,authorized=gate,quiescent=lambda:True,usage=self.usage)
        self.assertEqual(selection.read(),before)
        self.assertTrue((self.data/"core.db").exists())
        self.assertTrue((self.target/"AWQM-data"/"core.db").exists())

    def test_persisted_selection_rejects_replaced_directory_and_corruption(self):
        from awqm.storage_locations import LocationSelectionStore,stage_closed_collection
        selection=LocationSelectionStore(self.state)
        before=selection.read()
        stage=stage_closed_collection(self.capture(),state_root=self.state,authorized=lambda:True,
                                      quiescent=lambda:True,usage=self.usage)
        updated=selection.select_collection(before,stage,authorized=lambda:True,
                                            quiescent=lambda:True,usage=self.usage)
        with self.assertRaises(ValueError):
            selection.select_collection(before,stage,authorized=lambda:True,quiescent=lambda:True,usage=self.usage)
        self.assertEqual(selection.read(),updated)
        updated.collection.rename(self.target/"original-copy")
        updated.collection.mkdir()
        with self.assertRaises(ValueError):selection.read()
        self.assertTrue((self.data/"core.db").exists())
        (self.state/"config"/"storage-locations.json").write_text("{}")
        with self.assertRaises(ValueError):selection.read()

    def test_existing_destination_never_overwritten(self):
        from awqm.storage_locations import LocationSelectionStore,stage_closed_collection
        selection=LocationSelectionStore(self.state)
        before=selection.read()
        stage=stage_closed_collection(self.capture(),state_root=self.state,authorized=lambda:True,
                                      quiescent=lambda:True,usage=self.usage)
        destination=self.target/"AWQM-data";destination.mkdir()
        (destination/"keep").write_text("existing")
        with self.assertRaises(ValueError):
            selection.select_collection(before,stage,authorized=lambda:True,quiescent=lambda:True,usage=self.usage)
        self.assertEqual((destination/"keep").read_text(),"existing")
        self.assertEqual(selection.read(),before)
