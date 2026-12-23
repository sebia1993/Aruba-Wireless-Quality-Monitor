from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

from awqm.service_storage_topology import service_collection_members, service_backup_members


class ServiceClosedScopeTests(TestCase):
    def test_fixed_private_leaves_never_copy_and_unknown_always_blocks(self):
        with TemporaryDirectory() as td:
            state=Path(td).resolve()/"AWQM"
            selected=Path(td).resolve()/"AWQM-data"
            selected.mkdir()
            (state/"data").mkdir(parents=True)
            old=state/"data"
            (old/"core.db").write_bytes(b"closed-observations")
            (old/"observed-history.dpapi").write_bytes(b"do-not-copy")
            (old/"controller-roles.sqlite3").write_bytes(b"fixed-role-state")
            checks=[]
            def check(path):checks.append(path)
            self.assertEqual(service_collection_members(state,old,check_acl=check),("core.db",))
            self.assertEqual({p.name for p in checks},{"core.db","observed-history.dpapi","controller-roles.sqlite3"})
            (old/"unknown-secret.bin").touch()
            with self.assertRaises(ValueError):
                service_collection_members(state,old,check_acl=check)
            (old/"unknown-secret.bin").unlink()
            (old/"controller-roles.sqlite3-wal").touch()
            with self.assertRaises(ValueError):
                service_collection_members(state,old,check_acl=check)
            (selected/"core.db").touch()
            (selected/"observed-history.dpapi").touch()
            with self.assertRaises(ValueError):
                service_collection_members(state,selected,check_acl=check)

    def test_backup_updates_stay_fixed_and_are_not_snapshots(self):
        with TemporaryDirectory() as td:
            state=Path(td).resolve()/"AWQM"
            backup=state/"backup"
            backup.mkdir(parents=True)
            (backup/"updates").mkdir()
            (backup/"updates"/"config-marker").write_text("not an observation backup")
            (backup/("manual-"+"f"*32)).mkdir()
            self.assertEqual(service_backup_members(state,backup,check_acl=lambda _:None),
                             ("manual-"+"f"*32,))
            (backup/"unmanaged").mkdir()
            with self.assertRaises(ValueError):
                service_backup_members(state,backup,check_acl=lambda _:None)

    def test_exact_inactive_coordinator_copy_and_synthetic_restart_never_selects_old_root(self):
        from collections import namedtuple
        from contextlib import closing,contextmanager,nullcontext
        import sqlite3
        from unittest.mock import patch
        from awqm.service_storage_binding import _StoppedServiceOwner
        from awqm.service_storage_topology import StoppedServicePointRestore, StoppedServiceStorage,service_backup_binding
        from awqm.storage_locations import LocationSelectionStore,resolve_runtime_storage_locations
        from awqm.storage import Store
        with TemporaryDirectory() as td:
            base=Path(td).resolve()
            state=base/"AWQM"
            data=state/"data"
            backup=state/"backup"
            backup.mkdir(parents=True)
            (backup/"updates").mkdir()
            (backup/"updates"/"fixed").touch()
            store=Store(data,recover=False)
            store.close()
            with closing(sqlite3.connect(data/"core.db")) as db,db:
                db.execute("INSERT INTO latest VALUES(?,?,?,?)",("old id",100,"{}","initial"))
            (data/"observed-history.dpapi").write_bytes(b"do not copy")
            (data/"controller-roles.sqlite3").write_bytes(b"fixed state")
            target=base/"new-collection"
            target.mkdir()
            target2=base/"new-backup"
            target2.mkdir()
            restore=base/"restored-collection"
            restore.mkdir()
            old_hash=(data/"core.db").read_bytes()
            binding=("service","S-1-5-21-1234",LocationSelectionStore(state,owner="service").identity)
            @contextmanager
            def authority(requested,authorized):
                self.assertEqual(requested,state)
                proof=_StoppedServiceOwner(lambda:binding)
                try:yield state,proof,binding,(),authorized,lambda path:None
                finally:proof._compute=None
            @contextmanager
            def target_hold(folder,sid,authorize):
                self.assertEqual(sid,binding[1])
                self.assertIn(folder,(target,target2,restore))
                yield authorize
            usage=lambda _:namedtuple("Usage","total free")(10**12,10**11)
            choose=StoppedServiceStorage(state,authority=authority,target_hold=target_hold,usage=usage)
            auth=lambda:True
            offer=choose.preview(target,"collection",operator="admin-session",authorized=auth)
            with patch("awqm.service_storage_topology.SERVICE_STORAGE_SELECTION_ENABLED",False), \
                    self.assertRaises(PermissionError):
                choose.apply(offer,operator="admin-session",approved=True,authorized=auth)
            self.assertFalse((state/"config/storage-locations.json").exists())
            original_binding=LocationSelectionStore._binding
            def runtime_sid(st):
                return original_binding(st) if st._stopped_service_owner is not None else binding
            import os
            from awqm.fs_safe import atomic_write_bytes
            def synthetic_open(path,sid):
                return path.open("xb")
            def synthetic_mkdir(path,sid):
                path.mkdir(mode=0o700)
            def synthetic_publish(path,payload,sid,*,authorized,current_expected):
                if authorized() is not True or current_expected() is not True:raise PermissionError
                atomic_write_bytes(path,payload)
            with patch("awqm.service_storage_topology.SERVICE_STORAGE_SELECTION_ENABLED",True), \
                    patch("awqm.service_storage_topology.SERVICE_STORAGE_RESTORE_ENABLED",True), \
                    patch("awqm.service_storage_security.open_service_stage_file",side_effect=synthetic_open), \
                    patch("awqm.service_storage_security.mkdir_service_stage",side_effect=synthetic_mkdir), \
                    patch("awqm.service_storage_security.publish_service_selection",side_effect=synthetic_publish), \
                    patch("awqm.observation_restore_pointer._prepare_service_control_ledger"), \
                    patch("awqm.observation_restore_pointer._hold_service_restore_inputs",side_effect=lambda *a:nullcontext()), \
                    patch.object(LocationSelectionStore,"_binding",runtime_sid), \
                    patch("awqm.service_storage_topology._protected_user_profiles",return_value=()):
                with self.assertRaises(PermissionError):
                    choose.apply(offer,operator="wrong",approved=True,authorized=auth)
                data_selection=choose.apply(offer,operator="admin-session",approved=True,authorized=auth)
                runtime=resolve_runtime_storage_locations(state,owner="service",check_service_acl=lambda _:None)
                self.assertEqual(runtime.collection,data_selection.collection)
                self.assertEqual(runtime.backup,backup)
                self.assertEqual({p.name for p in runtime.collection.iterdir()},{"core.db"})
                self.assertEqual((data/"core.db").read_bytes(),old_hash)
                with closing(sqlite3.connect(runtime.collection/"core.db")) as db,db:
                    db.execute("INSERT INTO latest VALUES(?,?,?,?)",("new id",200,"{}","restarted"))
                backup_offer=choose.preview(target2,"backup",operator="admin-session",authorized=auth)
                backup_selection=choose.apply(backup_offer,operator="admin-session",approved=True,authorized=auth)
                self.assertEqual(backup_selection.collection,runtime.collection)
                self.assertEqual(backup_selection.backup,target2/"AWQM-backup")
                self.assertTrue((backup/"updates"/"fixed").is_file())
                self.assertEqual((data/"core.db").read_bytes(),old_hash)
                from time import time
                from awqm.maintenance import verified_backup
                # Seed a complete same-owner point, then advance the live
                # selected core. Restore only the older observations.
                with Store(runtime.collection,recover=False) as selected_store:
                    verified_backup(selected_store,backup_selection.backup/("manual-"+"a"*32),
                        include_raw=True,authorized=auth,usage=usage,service_binding=service_backup_binding(binding))
                with closing(sqlite3.connect(runtime.collection/"core.db")) as db,db:
                    db.execute("INSERT INTO latest VALUES(?,?,?,?)",("after point",300,"{}","restarted"))
                (runtime.collection/"maintenance.json").write_text('{"fixture":true}',encoding="utf-8")
                point_restore=StoppedServicePointRestore(state,authority=authority,target_hold=target_hold,usage=usage)
                review=point_restore.preview(restore,int(time())+1,operator="admin-session",authorized=auth)
                # A direct shared backend cannot bypass the independently
                # gated Service restore operation, even with an exact owner.
                from awqm.observation_restore_pointer import apply_observation_restore
                with authority(state,auth) as (_,proof,_,_,allowed,_):
                    service_registry=LocationSelectionStore(state,owner="service",stopped_service_owner=proof)
                    with patch("awqm.service_storage_topology.SERVICE_STORAGE_RESTORE_ENABLED",False), \
                            self.assertRaises(PermissionError):
                        apply_observation_restore(service_registry,review.manifest,
                            authorized=lambda exact:True,quiescent=allowed,usage=usage)
                    self.assertEqual(service_registry.read(),backup_selection)

                with self.assertRaises(PermissionError):
                    point_restore.apply(review,operator="admin-session",approved=False,authorized=auth)
                restored=point_restore.apply(review,operator="admin-session",approved=True,authorized=auth)
                with self.assertRaises(PermissionError):
                    point_restore.apply(review,operator="admin-session",approved=True,authorized=auth)
                self.assertEqual(restored.collection,restore/"AWQM-data")
                self.assertTrue((restored.collection/"maintenance.json").is_file())
                self.assertEqual(restored.backup,backup_selection.backup)
                with closing(sqlite3.connect(restored.collection/"core.db")) as db:
                    self.assertEqual(db.execute("SELECT radio_id FROM latest ORDER BY radio_id").fetchall(),
                                     [("new id",),("old id",)])
                with closing(sqlite3.connect(runtime.collection/"core.db")) as db:
                    self.assertEqual(db.execute("SELECT COUNT(*) FROM latest").fetchone(),(3,))
                self.assertEqual(resolve_runtime_storage_locations(state,owner="service",
                    check_service_acl=lambda _:None).collection,restored.collection)
                from awqm.storage_locations import StorageRestoreRecoveryRequired
                with patch("awqm.service_storage_topology.SERVICE_STORAGE_RESTORE_ENABLED",False), \
                        self.assertRaises(StorageRestoreRecoveryRequired):
                    resolve_runtime_storage_locations(state,owner="service",check_service_acl=lambda _:None)

                # Missing/replaced selected folder must never return defaults.
                restored.collection.rename(restore/"replacement-simulation")
                with self.assertRaises(ValueError):
                    resolve_runtime_storage_locations(state,owner="service",check_service_acl=lambda _:None)
