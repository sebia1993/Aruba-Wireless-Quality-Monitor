from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from awqm.maintenance import verified_backup,verify
from awqm.service_storage_topology import service_backup_binding
from awqm.storage import Store
from awqm.storage_locations import LocationSelectionStore,desktop_backup_binding


class ServicePointOwnerScope(unittest.TestCase):
    def test_real_verified_point_has_exact_exclusive_service_owner(self):
        import json
        from unittest.mock import patch
        with TemporaryDirectory() as td:
            root=Path(td)
            state=root/"AWQM"
            with Store(state/"data",recover=False) as store:
                # Backup provenance unit test uses a synthetic service SID;
                # the installed service manager separately attests its token.
                with patch("awqm.service_storage_binding.runtime_service_storage_binding",
                           side_effect=lambda root,identity:("service","S-1-5-21-1234",identity)):
                    binding=LocationSelectionStore(state,owner="service")._binding()
                marker=service_backup_binding(binding)
                desktop=desktop_backup_binding(state)
                with self.assertRaises(ValueError):
                    verified_backup(store,root/"unauthorized",service_binding=marker)
                with self.assertRaises(ValueError):
                    verified_backup(store,root/"mixed",authorized=lambda:True,
                                    desktop_binding=desktop,service_binding=marker)
                out=verified_backup(store,root/"service-backup",include_raw=True,
                                    authorized=lambda:True,service_binding=marker)
                current=verify(out)
                self.assertEqual(current["service_binding"],marker)
                self.assertNotIn("desktop_binding",current)
                current["desktop_binding"]=desktop
                (out/"manifest.json").write_text(json.dumps(current),encoding="utf-8")
                with self.assertRaises(ValueError):
                    verify(out)

    def test_modern_service_point_is_owner_bound_and_concurrent_commit_refused(self):
        from awqm.hourly_rf_store import HourlyRFStore
        from awqm.storage import day_start
        from contextlib import closing
        from datetime import datetime,timezone
        import sqlite3
        from unittest.mock import patch
        from types import SimpleNamespace
        with TemporaryDirectory() as td:
            root=Path(td);data=root/"data";backup=root/"backup";backup.mkdir()
            marker=service_backup_binding(("service","fixture",((1,2),)))
            usage=lambda _:SimpleNamespace(total=10**12,free=10**11)
            moment=day_start("20261113")+60
            modern=HourlyRFStore(data)
            def ingest(at):
                modern.ingest_samples([dict(site="fixture",physical_ap_id="fixture:02:00:00:00:00:01",
                    radio_id="fixture-radio",band="5GHz",observed_at=at,ap_name="fixture",owner_wlc_id="WLC-1",
                    utilization=30,interference=2,noise=-95,clients=3)])
            try:
                ingest(moment)
                with Store(data,mode="diagnostic") as core:
                    out=verified_backup(core,backup/"first",include_raw=True,authorized=lambda:True,
                        service_binding=marker,usage=usage)
                    manifest=verify(out)
                    self.assertEqual(manifest["format"],2)
                    self.assertTrue(manifest["include_modern_rf"])
                    self.assertEqual(manifest["service_binding"],marker)
                    with closing(sqlite3.connect(out/"hourly-rf-v2.db")) as db:
                        self.assertEqual(db.execute("SELECT max(last_valid_at) FROM rf_hourly_v2").fetchone(),(moment,))
                    real=core.backup
                    def mutating_backup(*a,**kw):
                        result=real(*a,**kw);ingest(moment+60);return result
                    with patch.object(core,"backup",side_effect=mutating_backup),self.assertRaises(ValueError):
                        verified_backup(core,backup/"must-not-publish",include_raw=True,authorized=lambda:True,
                            service_binding=marker,usage=usage)
                    self.assertFalse((backup/"must-not-publish").exists())
                    self.assertEqual(verify(out),manifest)
            finally:modern.close()


class ServiceControlPreparation(unittest.TestCase):
    def test_existing_untrusted_control_directory_is_never_repaired(self):
        from unittest.mock import patch
        from types import SimpleNamespace
        from awqm.observation_restore_pointer import _prepare_service_control_ledger
        with TemporaryDirectory() as td:
            root=Path(td);folder=root/"control";folder.mkdir()
            sentinel=folder/"existing";sentinel.write_bytes(b"preserve")
            scope=("service","fixture",((1,2),))
            registry=SimpleNamespace(root=root,_binding=lambda:scope)
            with patch("awqm.observation_restore_pointer.sys.platform","win32"), \
                 patch("awqm.storage_locations.fixed_local",side_effect=lambda path:path.resolve()), \
                 patch("awqm.windows_security.check_acl",side_effect=ValueError("unexpected ACL grant")), \
                 patch("awqm.service_storage_security.mkdir_service_stage") as mkdir, \
                 patch("awqm.service_storage_security.open_service_stage_file") as create:
                with self.assertRaisesRegex(ValueError,"unexpected ACL grant"):
                    _prepare_service_control_ledger(registry,scope,lambda:True)
                mkdir.assert_not_called();create.assert_not_called()
            self.assertEqual(tuple(folder.iterdir()),(sentinel,))
            self.assertEqual(sentinel.read_bytes(),b"preserve")

    def test_missing_control_created_only_through_protected_service_creator(self):
        from unittest.mock import patch
        from types import SimpleNamespace
        from awqm.observation_restore_pointer import _prepare_service_control_ledger
        with TemporaryDirectory() as td:
            root=Path(td).resolve();folder=root/"control";scope=("service","fixture",((1,2),))
            registry=SimpleNamespace(root=root,_binding=lambda:scope)
            def mkdir(path,sid):
                self.assertEqual((path,sid),(folder,scope[1]));path.mkdir()
            def create(path,sid):
                self.assertEqual((path,sid),(folder/"control-ledger.db",scope[1]));return path.open("xb")
            with patch("awqm.observation_restore_pointer.sys.platform","win32"), \
                 patch("awqm.storage_locations.fixed_local",side_effect=lambda path:path.resolve()), \
                 patch("awqm.windows_security.check_acl") as acl, \
                 patch("awqm.service_storage_security.mkdir_service_stage",side_effect=mkdir) as make, \
                 patch("awqm.service_storage_security.open_service_stage_file",side_effect=create) as file:
                _prepare_service_control_ledger(registry,scope,lambda:True)
                make.assert_called_once();file.assert_called_once()
                self.assertEqual(acl.call_count,2)
            self.assertEqual(tuple(folder.iterdir()),(folder/"control-ledger.db",))


class ServiceRuntimeControlLedger(unittest.TestCase):
    def test_v15_service_lazy_control_ledger_attests_owner_before_open(self):
        from unittest.mock import patch
        from awqm.v15_api import V15Services
        with TemporaryDirectory() as td:
            root=Path(td).resolve()
            service=V15Services(root,owner="service")
            binding=("service","fixture",((1,2),))
            with patch("awqm.v15_api.sys.platform","win32"), \
                 patch("awqm.storage_locations._owner_state_directory",return_value=(root,binding[2])), \
                 patch("awqm.service_storage_binding.runtime_service_storage_binding",return_value=binding) as attestation, \
                 patch("awqm.v15_api.ControlLedger") as ledger:
                self.assertIs(service.control_ledger,ledger.return_value)
                attestation.assert_called_once_with(root,binding[2])
                self.assertEqual(ledger.call_args.kwargs["service_owner"],binding)

    def test_native_runtime_service_folder_never_repairs_untrusted_existing_acl(self):
        from unittest.mock import patch
        from awqm.service_storage_security import prepare_runtime_service_control_ledger
        from types import SimpleNamespace
        with TemporaryDirectory() as td:
            root=Path(td).resolve();folder=root/"control";folder.mkdir()
            marker=folder/"marker";marker.write_bytes(b"preserve")
            scope=("service","fixture",((1,2),))
            with patch("awqm.storage_locations._owner_state_directory",return_value=(root,scope[2])), \
                 patch("awqm.service_storage_binding.runtime_service_storage_binding",return_value=scope), \
                 patch("awqm.storage_locations.fixed_local",side_effect=lambda path:path.resolve()), \
                 patch("awqm.windows_security.check_acl",side_effect=[None,ValueError("unexpected ACL grant")]), \
                 patch("awqm.service_storage_security._mkdir_service_object") as create, \
                 patch("awqm.service_storage_security._open_service_object_file") as file:
                with self.assertRaisesRegex(ValueError,"unexpected ACL grant"):
                    prepare_runtime_service_control_ledger(root,scope)
                create.assert_not_called();file.assert_not_called()
            self.assertEqual(marker.read_bytes(),b"preserve")


    def test_runtime_control_provision_uses_service_owner_for_both_missing_objects(self):
        from unittest.mock import patch
        from awqm.service_storage_security import prepare_runtime_service_control_ledger
        with TemporaryDirectory() as td:
            root=Path(td).resolve();folder=root/"control";scope=("service","fixture",((1,2),))
            def mkdir(path,sid,*,owner):
                self.assertEqual((sid,owner),(scope[1],scope[1]));path.mkdir()
            def create(path,sid,*,owner):
                self.assertEqual((sid,owner),(scope[1],scope[1]));return path.open("xb")
            with patch("awqm.storage_locations._owner_state_directory",return_value=(root,scope[2])), \
                 patch("awqm.service_storage_binding.runtime_service_storage_binding",return_value=scope), \
                 patch("awqm.windows_security.check_acl") as acl, \
                 patch("awqm.service_storage_security._mkdir_service_object",side_effect=mkdir) as make, \
                 patch("awqm.service_storage_security._open_service_object_file",side_effect=create) as file:
                prepare_runtime_service_control_ledger(root,scope)
                prepare_runtime_service_control_ledger(root,scope)
                make.assert_called_once_with(folder,scope[1],owner=scope[1])
                file.assert_called_once_with(folder/"control-ledger.db",scope[1],owner=scope[1])
                self.assertEqual(acl.call_count,6)
            self.assertEqual(tuple(folder.iterdir()),(folder/"control-ledger.db",))
            with patch("awqm.storage_locations._owner_state_directory",return_value=(root,scope[2])), \
                 patch("awqm.service_storage_binding.runtime_service_storage_binding",return_value=("service","foreign",scope[2])), \
                 patch("awqm.service_storage_security._mkdir_service_object") as create:
                with self.assertRaises(PermissionError):
                    prepare_runtime_service_control_ledger(root,scope)
                create.assert_not_called()

    def test_service_ledger_strict_mutex_and_owner_gate_on_each_open(self):
        from contextlib import contextmanager
        from unittest.mock import patch
        from awqm.control_ledger import ControlLedger
        with TemporaryDirectory() as td:
            root=Path(td).resolve();scope=("service","fixture",((1,2),));calls=[]
            @contextmanager
            def held(actual,*,strict_global=False):
                self.assertEqual(actual,root);self.assertTrue(strict_global)
                calls.append("locked");yield
            def prepare(actual,binding):
                self.assertEqual((actual,binding),(root,scope))
                self.assertEqual(calls[-1],"locked")
                calls.append("owner_checked")
                (root/"control").mkdir(exist_ok=True)
            with patch("awqm.control_ledger.cross_session_mutex",side_effect=held), \
                 patch("awqm.service_storage_security.prepare_runtime_service_control_ledger",side_effect=prepare):
                ledger=ControlLedger(root,service_owner=scope)
                self.assertTrue(ledger.verify_continuity()["ok"])
                self.assertEqual(ledger.blocking_actions(),[])
            self.assertEqual(calls,["locked","owner_checked"]*3)
