"""Storage routing admission must be read-only and never silently fall back."""
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch
import unittest

from awqm import storage_locations as locations


class RuntimeStorageLocations(unittest.TestCase):
    def setUp(self):
        self.root=Path(self.enterContext(TemporaryDirectory())).resolve()
        self.state=self.root/"owner"
        self.data=self.state/"data"
        self.backup=self.state/"backup"
        self.record=self.state/"config"/"storage-locations.json"

    def test_missing_record_preserves_default_without_creating_paths(self):
        result=locations.resolve_runtime_storage_locations(self.state,owner="desktop")
        self.assertEqual((result.collection,result.backup),(self.data,self.backup))
        self.assertFalse(self.state.exists())

    def test_corrupt_record_blocks_before_desktop_diagnostics_and_service_store(self):
        self.record.parent.mkdir(parents=True)
        self.record.write_bytes(b"broken")
        from awqm.device_web import DeviceWeb
        from awqm.service_runtime import build_diagnostic_runtime
        with patch("awqm.local_diagnostics.LocalDiagnostics") as diagnostics:
            with self.assertRaises(ValueError):
                DeviceWeb(SimpleNamespace(root=self.state))
            diagnostics.assert_not_called()
        with self.assertRaises(ValueError):
            build_diagnostic_runtime(SimpleNamespace(root=self.state),None,None,None,
                                     store_factory=lambda *a,**k:self.fail("store opened"))
        self.assertFalse(self.data.exists())
        self.assertFalse(self.backup.exists())

    def _write_selected(self,external=None):
        external=self.root/"external"/"AWQM-backup" if external is None else external
        for path in (self.record.parent,self.data,self.backup,external):
            path.mkdir(parents=True,exist_ok=True)
        proof=locations.LocationSelection(self.data,external,(
            locations._directory(self.data)[1],locations._directory(external)[1]),1)
        self.record.write_bytes(proof.encode())
        return external

    def test_relocated_candidate_validated_but_not_activated(self):
        external=self._write_selected()
        candidate=locations.inspect_runtime_storage_locations(self.state,owner="desktop")
        self.assertEqual(candidate.backup,external)
        with self.assertRaisesRegex(ValueError,"not enabled"):
            locations.resolve_runtime_storage_locations(self.state,owner="desktop")
        external.rmdir()
        with self.assertRaises(ValueError):
            locations.resolve_runtime_storage_locations(self.state,owner="desktop")
        self.assertTrue(self.backup.is_dir())

    def test_other_scope_and_service_acl_denied(self):
        other=self.root/"other scope"
        self._write_selected(other/"bucket"/"AWQM-backup")
        with self.assertRaisesRegex(ValueError,"protected"):
            locations.inspect_runtime_storage_locations(self.state,owner="desktop",protected_roots=(other,))
        with self.assertRaises(PermissionError):
            locations.inspect_runtime_storage_locations(self.state,owner="service")
        seen=[]
        def acl(path):
            seen.append(path)
            if path.name=="AWQM-backup":
                raise PermissionError("unapproved ACL")
        with self.assertRaises(PermissionError):
            locations.inspect_runtime_storage_locations(self.state,owner="service",check_service_acl=acl)
        self.assertIn(self.record,seen)

    def test_self_diagnostics_measures_collection_separately_from_state_audit(self):
        from awqm.self_diagnostics import deduplicated_database_bytes
        collection=self.root/"selected"
        logs=self.state/"logs"
        for folder in (self.data,collection,logs):
            folder.mkdir(parents=True)
        (self.data/"core.db").write_bytes(b"stale default")
        (collection/"core.db").write_bytes(b"new db")
        (logs/"web-audit.db").write_bytes(b"audit")
        result=deduplicated_database_bytes(self.state,collection_root=collection)
        self.assertEqual(result["breakdown"]["core"],6)
        self.assertEqual(result["breakdown"]["audit"],5)
        self.assertEqual(result["total_bytes"],11)

    def test_bound_record_cannot_be_copied_to_another_profile_or_role(self):
        import shutil
        external=self._write_selected()
        owner_store=locations.LocationSelectionStore(self.state,owner="desktop")
        current=locations.LocationSelectionStore(self.state).read()
        self.record.write_bytes(owner_store.bound_selection(current.collection,current.backup,
                               current.identities,current.revision).encode())
        self.assertEqual(owner_store.read().backup,external)
        with self.assertRaises(ValueError):
            locations.LocationSelectionStore(self.state,owner="service").read()
        other=self.root/"other-owner"
        (other/"config").mkdir(parents=True)
        shutil.copyfile(self.record,other/"config"/self.record.name)
        with self.assertRaises(ValueError):
            locations.LocationSelectionStore(other,owner="desktop").read()
