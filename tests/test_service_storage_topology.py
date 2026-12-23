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
                from awqm.association_history import AssociationHistory
                with Store(runtime.collection,recover=False) as fixture:
                    AssociationHistory(fixture,"fixture",b"x"*32,{})
                association=runtime.collection/"association.db"
                with closing(sqlite3.connect(association)) as db,db:
                    db.execute("INSERT INTO association_segments VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                        ("fixture",100,120,"ap","fixture","radio","5GHz","bss","network","aac","context",
                         None,None,"unknown","fixture"))
                point_restore=StoppedServicePointRestore(state,authority=authority,target_hold=target_hold,usage=usage)
                with self.assertRaises(PermissionError):
                    point_restore.preview(restore,int(time())+1,operator="admin-session",authorized=auth)
                with closing(sqlite3.connect(association)) as db,db:
                    db.execute("DELETE FROM association_segments")
                association_bytes=association.read_bytes()
                from awqm.observation_restore_pointer import _verify_empty_association
                orphan=association.with_name(association.name+"-wal")
                orphan.write_bytes(b"unresolved synthetic sidecar")
                with self.assertRaises(PermissionError):_verify_empty_association(association,auth)
                orphan.unlink()
                # A hard-linked source is not an exact private file even
                # though its schema is logically empty.
                alias=association.with_name("association-alias")
                os.link(association,alias)
                with self.assertRaises(ValueError):_verify_empty_association(association,auth)
                alias.unlink()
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
                self.assertEqual(association.read_bytes(),association_bytes)
                self.assertFalse((restored.collection/"association.db").exists())
                self.assertTrue(review.manifest.empty_association_omitted)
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
                (restore/"replacement-simulation").rename(restored.collection)
                from awqm.service_storage_topology import StoppedServiceOriginalRestore
                from awqm.observation_restore_pointer import reactivate_retained_observation,RestoreOperatorRecordsChanged
                from awqm.control_ledger import ControlLedger
                rollback=StoppedServiceOriginalRestore(state,authority=authority,usage=usage)
                with patch("awqm.windows_security.check_acl"), \
                        patch("awqm.observation_restore_pointer._pin_current_rollback",side_effect=lambda *a,**k:nullcontext()):
                    offer=rollback.preview(operator="admin-session",authorized=auth)
                    # A direct backend call cannot bypass the independent
                    # native rollback qualification gate.
                    with authority(state,auth) as (_,proof,_,_,allowed,_):
                        registry=LocationSelectionStore(state,owner="service",stopped_service_owner=proof)
                        with patch("awqm.service_storage_topology.SERVICE_STORAGE_ROLLBACK_ENABLED",False), \
                                self.assertRaises(PermissionError):
                            reactivate_retained_observation(registry,offer.retained,
                                authorized=lambda token:True,quiescent=allowed,usage=usage)
                        self.assertEqual(registry.read(),restored)
                    with patch("awqm.service_storage_topology.SERVICE_STORAGE_ROLLBACK_ENABLED",True):
                        with self.assertRaises(PermissionError):
                            rollback.apply(offer,operator="admin-session",approved=False,authorized=auth)
                        # Current retained policy/evidence cannot be rolled
                        # back while it differs, even with old approval.
                        maintenance=restored.collection/"maintenance.json"
                        saved=maintenance.read_bytes()
                        maintenance.write_text('{"fixture":true,"newer":true}',encoding="utf-8")
                        with self.assertRaises(RestoreOperatorRecordsChanged):
                            rollback.preview(operator="admin-session",authorized=auth)
                        self.assertEqual(resolve_runtime_storage_locations(state,owner="service",
                            check_service_acl=lambda _:None).collection,restored.collection)
                        maintenance.write_bytes(saved)  # synthetic fixture only
                        offer=rollback.preview(operator="admin-session",authorized=auth)
                        original_bytes=(runtime.collection/"core.db").read_bytes()
                        current_bytes=(restored.collection/"core.db").read_bytes()
                        reverted=rollback.apply(offer,operator="admin-session",approved=True,authorized=auth)
                        self.assertEqual(reverted.collection,runtime.collection)
                        self.assertEqual(reverted.backup,backup_selection.backup)
                        self.assertEqual(reverted.revision,restored.revision+1)
                        self.assertEqual((runtime.collection/"core.db").read_bytes(),original_bytes)
                        self.assertEqual((restored.collection/"core.db").read_bytes(),current_bytes)
                        self.assertFalse(ControlLedger(state).verify_continuity()["restore_pending"])
                        self.assertEqual(resolve_runtime_storage_locations(state,owner="service",
                            check_service_acl=lambda _:None).collection,reverted.collection)
                        with patch("awqm.service_storage_topology.SERVICE_STORAGE_ROLLBACK_ENABLED",False), \
                                self.assertRaises(StorageRestoreRecoveryRequired):
                            resolve_runtime_storage_locations(state,owner="service",check_service_acl=lambda _:None)

                        with self.assertRaises(PermissionError):
                            rollback.apply(offer,operator="admin-session",approved=True,authorized=auth)

    def test_fixed_collection_with_selected_backup_excludes_private_leaves_from_restore(self):
        from contextlib import contextmanager,closing,nullcontext
        from collections import namedtuple
        import sqlite3
        from unittest.mock import patch
        from time import time
        from awqm.service_storage_binding import _StoppedServiceOwner
        from awqm.service_storage_topology import (StoppedServiceStorage,StoppedServicePointRestore,
            StoppedServiceOriginalRestore,service_backup_binding)
        from awqm.storage_locations import (LocationSelectionStore,resolve_runtime_storage_locations,
            read_restore_pointer_receipt,StorageRestoreRecoveryRequired)
        from awqm.storage import Store
        from awqm.maintenance import verified_backup
        from awqm.fs_safe import atomic_write_bytes
        from awqm.observation_restore_pointer import preview_observation_restore
        import awqm.storage_locations as locations
        import awqm.observation_restore_pointer as pointer
        with TemporaryDirectory() as td:
            base=Path(td).resolve();state=base/"AWQM";data=state/"data";backup=state/"backup"
            backup.mkdir(parents=True);(backup/"updates").mkdir()
            with Store(data,recover=False) as store:pass
            with closing(sqlite3.connect(data/"core.db")) as db,db:
                db.execute("INSERT INTO latest VALUES(?,?,?,?)",("earlier",100,"{}","initial"))
            # These synthetic contents stand for fixed private authority,
            # never observation data. The restore must not digest/copy them.
            role=data/"controller-roles.sqlite3";key=data/"observed-history.dpapi"
            role.write_bytes(b"private role authority");key.write_bytes(b"private synthetic key")
            backup_target=base/"backup-target";backup_target.mkdir()
            restore_target=base/"restore-target";restore_target.mkdir()
            binding=("service","S-1-5-21-1234",LocationSelectionStore(state,owner="service").identity)
            @contextmanager
            def authority(requested,authorized):
                self.assertEqual(requested,state)
                proof=_StoppedServiceOwner(lambda:binding)
                try:yield state,proof,binding,(),authorized,lambda path:None
                finally:proof._compute=None
            @contextmanager
            def hold(target,sid,authorized):
                self.assertEqual(sid,binding[1])
                yield authorized
            def synthetic_publish(path,payload,sid,*,authorized,current_expected):
                if authorized() is not True or current_expected() is not True:raise PermissionError
                atomic_write_bytes(path,payload)
            allow=lambda:True
            usage=lambda _:namedtuple("Usage","total free")(10**12,10**11)
            original_binding=LocationSelectionStore._binding
            def runtime_sid(st):
                return original_binding(st) if st._stopped_service_owner is not None else binding
            original_file_proof=locations._collection_file_proof
            def no_private_content(path,*a,**kw):
                self.assertNotIn(path.name,{role.name,key.name})
                return original_file_proof(path,*a,**kw)
            with patch("awqm.service_storage_topology.SERVICE_STORAGE_SELECTION_ENABLED",True), \
                    patch("awqm.service_storage_topology.SERVICE_STORAGE_RESTORE_ENABLED",True), \
                    patch("awqm.service_storage_security.open_service_stage_file",side_effect=lambda path,sid:path.open("xb")), \
                    patch("awqm.service_storage_security.mkdir_service_stage",side_effect=lambda path,sid:path.mkdir()), \
                    patch("awqm.service_storage_security.publish_service_selection",side_effect=synthetic_publish), \
                    patch("awqm.observation_restore_pointer._prepare_service_control_ledger"), \
                    patch("awqm.observation_restore_pointer._hold_service_restore_inputs",side_effect=lambda *a:nullcontext()), \
                    patch.object(LocationSelectionStore,"_binding",runtime_sid), \
                    patch("awqm.windows_security.check_acl"), \
                    patch("awqm.service_storage_topology._protected_user_profiles",return_value=()), \
                    patch.object(locations,"_collection_file_proof",side_effect=no_private_content), \
                    patch.object(pointer,"_collection_file_proof",side_effect=no_private_content):
                choose=StoppedServiceStorage(state,authority=authority,target_hold=hold,usage=usage)
                offer=choose.preview(backup_target,"backup",operator="admin",authorized=allow)
                active=choose.apply(offer,operator="admin",approved=True,authorized=allow)
                self.assertEqual(active.collection,data)
                from awqm.maintenance import verified_backup
                with Store(data,recover=False) as store:
                    point=verified_backup(store,active.backup/("manual-"+"a"*32),include_raw=True,
                        service_binding=service_backup_binding(binding),authorized=allow,usage=usage)
                with closing(sqlite3.connect(data/"core.db")) as db,db:
                    db.execute("INSERT INTO latest VALUES(?,?,?,?)",("later",200,"{}","current"))
                for name in (role.name,key.name): self.assertFalse((point/name).exists())
                restore=StoppedServicePointRestore(state,authority=authority,target_hold=hold,usage=usage)
                # Unknown or WAL sidecar in fixed private scope must block,
                # rather than being silently excluded or deleted.
                sidecar=data/(role.name+"-wal");sidecar.write_bytes(b"unresolved")
                with self.assertRaises(ValueError):
                    restore.preview(restore_target,int(time())+1,operator="admin",authorized=allow)
                sidecar.unlink()
                preview=restore.preview(restore_target,int(time())+1,operator="admin",authorized=allow)
                self.assertTrue(preview.manifest.fixed_source)
                self.assertEqual({p[0] for p in preview.manifest.fixed_private},{role.name,key.name})
                self.assertNotIn(role.name,{f.name for f in preview.manifest.files})
                self.assertNotIn(key.name,{f.name for f in preview.manifest.files})
                with patch("awqm.service_storage_topology.SERVICE_STORAGE_FIXED_RESTORE_ENABLED",False), \
                        self.assertRaises(PermissionError):
                    restore.apply(preview,operator="admin",approved=True,authorized=allow)
                with patch("awqm.service_storage_topology.SERVICE_STORAGE_FIXED_RESTORE_ENABLED",True):
                    key.write_bytes(b"synthetic changed key")
                    with self.assertRaises(PermissionError):
                        restore.apply(preview,operator="admin",approved=True,authorized=allow)
                    self.assertFalse(list(restore_target.iterdir()))
                    self.assertEqual(resolve_runtime_storage_locations(state,owner="service",
                        check_service_acl=lambda path:None).collection,data)
                    preview=restore.preview(restore_target,int(time())+1,operator="admin",authorized=allow)
                    expected={p:p.read_bytes() for p in (role,key)}
                    original=(data/"core.db").read_bytes();saved=(point/"core.db").read_bytes()
                    restored=restore.apply(preview,operator="admin",approved=True,authorized=allow)
                    self.assertEqual((restored.collection/"core.db").read_bytes(),saved)
                    self.assertEqual((data/"core.db").read_bytes(),original)
                    for p,value in expected.items():
                        self.assertEqual(p.read_bytes(),value)
                        self.assertFalse((restored.collection/p.name).exists())
                    receipt=read_restore_pointer_receipt(state)
                    self.assertEqual(receipt["version"],4)
                    self.assertEqual(receipt["phase"],"closed")
                    self.assertEqual({row[0] for row in receipt["fixed_private"]},{role.name,key.name})
                    self.assertEqual(resolve_runtime_storage_locations(state,owner="service",
                        check_service_acl=lambda path:None).collection,restored.collection)
                    with patch("awqm.service_storage_topology.SERVICE_STORAGE_FIXED_RESTORE_ENABLED",False), \
                            self.assertRaises(StorageRestoreRecoveryRequired):
                        resolve_runtime_storage_locations(state,owner="service",check_service_acl=lambda path:None)
                    # Fixed original reactivation is explicitly a different
                    # unqualified scope; do not reuse the external rollback.
                    rollback=StoppedServiceOriginalRestore(state,authority=authority,usage=usage)
                    with self.assertRaises(ValueError):
                        rollback.preview(operator="admin",authorized=allow)


class ServiceResetStorageInterlockTests(TestCase):
    """Actual stopped authority and callback, with only native handles mocked."""
    def test_pending_reset_fences_every_stopped_storage_authority(self):
        from contextlib import nullcontext
        from types import SimpleNamespace
        from unittest.mock import patch
        from awqm.service_storage_topology import _stopped_storage_authority, _stopped_restore_authority
        with TemporaryDirectory() as td:
            state=Path(td).resolve()/'AWQM'
            state.mkdir()
            marker=state/".awqm-reset-pending.json"
            binding=('service','fixture',(1,2))
            with (patch('awqm.service_runtime.exclusive',side_effect=lambda *a:nullcontext()),
                  patch('awqm.collection_owner.collection_lease',side_effect=lambda:nullcontext()),
                  patch('awqm.control_ledger.settings_restore_guard',side_effect=lambda *a,**kw:nullcontext()),
                  patch('awqm.control_ledger.cross_session_mutex',side_effect=lambda *a,**kw:nullcontext()),
                  patch('awqm.service_storage_binding.stopped_service_storage_owner',
                        side_effect=lambda *a:nullcontext(SimpleNamespace(binding=lambda:binding))),
                  patch('awqm.service_storage_topology._protected_user_profiles',return_value=())):
                for authority in (_stopped_storage_authority,_stopped_restore_authority):
                    with self.subTest(authority=authority.__name__):
                        with authority(state,lambda:True) as proof:
                            self.assertTrue(proof[4]())
                            marker.write_bytes(b'pending synthetic')
                            self.assertFalse(proof[4]())
                        before=marker.read_bytes()
                        with self.assertRaises(PermissionError):
                            with authority(state,lambda:True):
                                self.fail('pending reset must not admit storage')
                        self.assertEqual(marker.read_bytes(),before)
                        marker.unlink()
                        marker.mkdir()
                        with self.assertRaises(PermissionError):
                            with authority(state,lambda:True):
                                self.fail('malformed marker must not admit storage')
                        marker.rmdir()
                        with authority(state,lambda:True) as proof:
                            self.assertTrue(proof[4]())

    def test_integrated_desktop_reset_storage_marker_interlock(self):
        from awqm.data_reset import require_default_desktop_storage,StalePlan
        from awqm.desktop_backup_location import _raw_recovery_clear
        from awqm.windows_manual_history_lease import _reset_recovery_clear
        with TemporaryDirectory() as td:
            root=Path(td).resolve()
            config=root/"config";config.mkdir()
            require_default_desktop_storage(root)
            for name in ("storage-locations.json","observation-restore-pointer.json"):
                p=config/name;p.write_bytes(b"synthetic")
                with self.assertRaises(StalePlan):require_default_desktop_storage(root)
                self.assertEqual(p.read_bytes(),b"synthetic");p.unlink()
            raw=root/".awqm-raw-retirement-closeout";raw.mkdir()
            with self.assertRaises(StalePlan):require_default_desktop_storage(root)
            raw.rmdir()
            reset=root/".awqm-reset-pending.json";reset.write_bytes(b"synthetic")
            self.assertFalse(_raw_recovery_clear(root))
            self.assertFalse(_reset_recovery_clear(root))
            self.assertEqual(reset.read_bytes(),b"synthetic")
