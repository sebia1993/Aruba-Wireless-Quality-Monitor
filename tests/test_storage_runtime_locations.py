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

    def test_runtime_state_spelling_alias_has_same_immutable_identity(self):
        # Simulate a Windows short path spelling without a symlink. Both
        # spellings refer to the same directly checked directory ancestry.
        alias=self.root/"OWNER~1"
        self.state.mkdir()
        original_resolve=Path.resolve
        original_identity=locations._identity
        def translated(path):
            return self.state / path.relative_to(alias) if path.is_relative_to(alias) else path
        def resolve(path,*args,**kwargs):
            return original_resolve(translated(path),*args,**kwargs)
        def identity(path):
            return original_identity(translated(path))
        with patch.object(Path,"resolve",resolve), patch.object(locations,"_identity",identity):
            self.assertEqual(locations._directory(alias),
                             locations._directory(self.state))
            actual=locations.resolve_runtime_storage_locations(alias,owner="desktop")
            expected=locations.resolve_runtime_storage_locations(self.state,owner="desktop")
            self.assertEqual(actual,expected)
            self.assertEqual(locations.require_desktop_startup_storage(alias,actual),expected)
        self.assertFalse(self.data.exists())

    def test_legacy_startup_revalidates_canonical_child_not_lexical_alias(self):
        from dataclasses import replace
        from awqm.service_config import safe_path

        # Model a platform returning the canonical data child, whose spelling
        # differs from the startup root's lexical spelling (e.g. NTFS 8.3).
        resolved_data=self.state/"data-canonical"
        def resolve(root, relative):
            if Path(root)==self.state and relative=="data":
                return resolved_data
            return safe_path(root,relative)

        with patch("awqm.service_config.safe_path",side_effect=resolve):
            startup=locations.resolve_runtime_storage_locations(self.state,owner="desktop")
            self.assertEqual(startup.collection,resolved_data)
            self.assertEqual(locations.require_desktop_startup_storage(self.state,startup),startup)
            with self.assertRaisesRegex(ValueError,"invalid Desktop startup"):
                locations.require_desktop_startup_storage(self.state,
                    replace(startup,collection=self.state/"other-data"))
        self.assertFalse(self.state.exists())

    @unittest.skipUnless(__import__("sys").platform=="win32","requires Windows short paths")
    def test_actual_windows_short_owner_name_is_admitted_without_reparse(self):
        import win32api
        self.state.mkdir()
        # pywin32 returns a long path unchanged when short names were disabled
        # and no ancestor still has an existing DOS alias.
        short=Path(win32api.GetShortPathName(str(self.state)))
        if short==self.state:
            self.skipTest("volume did not provide an 8.3 owner or ancestor alias")
        self.assertEqual(short.resolve(),self.state.resolve())
        self.assertNotEqual(short/"data",self.data)
        startup=locations.resolve_runtime_storage_locations(short,owner="desktop")
        self.assertEqual(startup.collection,self.data)
        self.assertEqual(locations.require_desktop_startup_storage(short,startup),startup)
        self.assertFalse(self.data.exists())

    def test_desktop_shares_immutable_root_and_opens_only_verified_default(self):
        from awqm.device_web import DeviceWeb
        from awqm.device_profiles import Profiles
        from tests.test_device_monitor import profile
        devices=DeviceWeb(Profiles(self.state),core_only=True)
        try:
            diag=devices.operations.diagnostics
            self.assertIs(diag.storage_paths,devices.storage_paths)
            self.assertIs(devices.operations.storage_paths,devices.storage_paths)
            self.assertIs(diag.state_root,devices.storage_paths.state)
            self.assertFalse((self.data/"core.db").exists())
            diag.open_writer(profile())
            self.assertEqual(diag._runtime.engine.store.root,self.data)
            self.assertEqual(diag._runtime.v15_services.data_dir,self.data)
            self.assertTrue((self.data/"core.db").is_file())
        finally:
            # This test opened the writer directly, without monitor-owned
            # activation; close that direct writer explicitly before teardown.
            diag.close_writer()
            devices.close()

    def test_desktop_rejects_pointer_change_at_last_pre_store_boundary(self):
        from contextlib import ExitStack
        from threading import Event
        from awqm.service_config import Config,Target
        from awqm.service_runtime import build_diagnostic_runtime
        startup=locations.resolve_runtime_storage_locations(self.state,owner="desktop")
        candidate=self.root/"new volume"/"AWQM-backup"
        def flip():
            for path in (self.data,candidate,self.record.parent):
                path.mkdir(parents=True,exist_ok=True)
            store=locations.LocationSelectionStore(self.state,owner="desktop")
            selected=store.bound_selection(self.data,candidate,(locations._directory(self.data)[1],
                             locations._directory(candidate)[1]),1)
            self.record.write_bytes(selected.encode())
        cfg=Config(self.state,"fixture","desktop",self.state/"not-used",
                   (Target("lab","192.0.2.1","fixture",self.state/"unused"),))
        with ExitStack() as stack:
            with self.assertRaisesRegex(ValueError,"storage selection changed"):
                build_diagnostic_runtime(cfg,stack,lambda _:self.fail("SSH started"),Event(),
                    desktop=True, core_only=True, startup_storage=startup, before_store=flip,
                    store_factory=lambda *a,**k:self.fail("no writer may open stale or newly selected topology"))
        self.assertFalse((self.data/"core.db").exists())
        self.assertFalse(self.backup.exists())
        self.assertEqual([],list(candidate.iterdir()))

    def test_corrupt_record_blocks_before_desktop_diagnostics_and_service_store(self):
        self.record.parent.mkdir(parents=True)
        self.record.write_bytes(b"broken")
        from awqm.device_web import DeviceWeb
        from awqm.service_runtime import build_diagnostic_runtime
        with patch("awqm.local_diagnostics.LocalDiagnostics") as diagnostics:
            with self.assertRaises(ValueError):
                DeviceWeb(SimpleNamespace(root=self.state))
            diagnostics.assert_not_called()
        # Unit fixture has no SCM account; native SCM identity is tested in
        # hosted_scm_validation. Exercise the same resolver with a checked SID.
        with patch("awqm.service_runtime.check_identity",return_value="fixture-sid"):
            with self.assertRaises(ValueError):
                build_diagnostic_runtime(SimpleNamespace(root=self.state,account="fixture"),None,None,None,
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
        # On Windows the real protected-profile check may reject this
        # synthetic temp location even earlier. Exercise ACL denial separately.
        with self.assertRaises((PermissionError,ValueError)):
            locations.inspect_runtime_storage_locations(self.state,owner="service")
        seen=[]
        def acl(path):
            seen.append(path)
            if path.name=="AWQM-backup":
                raise PermissionError("unapproved ACL")
        with patch("awqm.service_storage_topology._protected_user_profiles",return_value=()):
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

    def test_owner_bound_backup_only_is_admitted_without_collection_switch(self):
        external=self._write_selected()
        store=locations.LocationSelectionStore(self.state,owner="desktop")
        current=locations.LocationSelectionStore(self.state).read()
        self.record.write_bytes(store.bound_selection(current.collection,current.backup,
                                current.identities,current.revision).encode())
        result=locations.resolve_runtime_storage_locations(self.state,owner="desktop")
        self.assertEqual((result.collection,result.backup),(self.data,external))
        external.rmdir()
        missing=locations.resolve_runtime_storage_locations(self.state,owner="desktop")
        self.assertFalse(missing.backup_available)
        self.assertEqual(missing.backup,external)
        self.assertFalse(external.exists())

    def test_desktop_manual_backup_uses_bound_root_and_blocks_stale_root(self):
        from contextlib import ExitStack
        from threading import Event
        from awqm.service_config import Config,Target
        from awqm.service_runtime import build_diagnostic_runtime
        external=self._write_selected()
        self.record.write_bytes(locations.LocationSelectionStore(self.state,owner="desktop").bound_selection(
            self.data,external,(locations._directory(self.data)[1],locations._directory(external)[1]),1).encode())
        cfg=Config(self.state,"fixture","desktop",self.state/"not-used",(Target("lab","192.0.2.1","fixture",self.state/"unused"),))
        with ExitStack() as stack:
            runtime=build_diagnostic_runtime(cfg,stack,lambda _:self.fail("no SSH"),Event(),
                                              desktop=True,backup_owner_authorized=lambda:True)
            maint=runtime.maintenance.maintenance
            result,_=maint.manual_backup(authorized=lambda:True)
            self.assertEqual(result.state,"verified")
            self.assertTrue((external/result.name/"manifest.json").is_file())
            self.assertEqual(list(self.backup.iterdir()),[])
            external.rename(external.with_name("unavailable"))
            stale,_=maint.manual_backup(authorized=lambda:True)
            self.assertEqual(stale.state,"owner_unavailable")
            self.assertFalse(external.exists())
            self.assertTrue((self.data/"core.db").is_file())
        record=self.record.read_bytes()
        for replaced in (False,True):
            if replaced:external.mkdir()
            with ExitStack() as stack:
                runtime=build_diagnostic_runtime(cfg,stack,lambda _:self.fail("no SSH"),Event(),
                                                  desktop=True,backup_owner_authorized=lambda:True)
                self.assertEqual(runtime.engine.store.root,self.data)
                stale,_=runtime.maintenance.maintenance.manual_backup(authorized=lambda:True)
                self.assertEqual(stale.state,"owner_unavailable")
            self.assertEqual(self.record.read_bytes(),record)
            self.assertEqual(external.exists(),replaced)
            if replaced:self.assertEqual(list(external.iterdir()),[])

class RawRetirementStartupFence(unittest.TestCase):
    def test_unresolved_raw_phase_blocks_startup_without_opening_or_rewriting_marker(self):
        from awqm.manual_history_raw_candidate import _FENCE
        from awqm.device_web import DeviceWeb
        from awqm.device_profiles import Profiles
        with TemporaryDirectory() as tmp:
            state=Path(tmp).resolve()/"AWQM"/"desktop"
            state.mkdir(parents=True)
            startup=locations.resolve_runtime_storage_locations(state,owner="desktop")
            marker=state/_FENCE
            marker.write_bytes(b"untrusted unresolved phase")
            before=marker.read_bytes()
            with patch("awqm.local_diagnostics.LocalDiagnostics") as diagnostics:
                with self.assertRaisesRegex(ValueError,"raw retirement phase"):
                    DeviceWeb(Profiles(state))
                diagnostics.assert_not_called()
            with self.assertRaisesRegex(ValueError,"raw retirement phase"):
                locations.require_desktop_startup_storage(state,startup)
            self.assertEqual(marker.read_bytes(),before)
            self.assertFalse((state/"data").exists())
            self.assertFalse((state/"devices.sqlite3").exists())
            # Read-only topology inspection is allowed by the native recovery
            # holder; it must never create or remove/validate marker content.
            self.assertEqual(locations.resolve_runtime_storage_locations(state,owner="desktop"),startup)
            marker.unlink()
            marker.mkdir()
            with self.assertRaisesRegex(ValueError,"raw retirement phase"):
                locations.require_desktop_startup_storage(state,startup)
            self.assertTrue(marker.is_dir())
            marker.rmdir()
            self.assertEqual(locations.require_desktop_startup_storage(state,startup),startup)

    def test_unresolved_raw_phase_blocks_direct_diagnostics_before_data_access(self):
        from awqm.manual_history_raw_candidate import _FENCE
        from awqm.local_diagnostics import LocalDiagnostics
        with TemporaryDirectory() as tmp:
            state=Path(tmp).resolve()/"AWQM"/"desktop"
            data=state/"data"
            state.mkdir(parents=True)
            marker=state/_FENCE
            marker.mkdir()
            with self.assertRaisesRegex(ValueError,"raw retirement phase"):
                LocalDiagnostics(data,profiles=lambda:())
            self.assertTrue(marker.is_dir())
            self.assertFalse((data/"core.db").exists())
