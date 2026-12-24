"""Native ACL/owner-lock staged selection; disposable synthetic Service scope.

No installed/real SCM registration is touched. The stopped dedicated SID
attestation is injected; actual NTFS create/copy/publish and owner/control
locks are used. Do not enable production selection from this fixture alone.
"""
from contextlib import contextmanager,closing
from pathlib import Path
import sqlite3,sys
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase,skipUnless
from unittest.mock import patch
from uuid import uuid4


@skipUnless(sys.platform=="win32","requires elevated native NTFS Service ACL helpers")
class NativeServiceStorageSelection(TestCase):
    def test_distinct_sid_stage_and_pointer_keep_original_and_fail_closed(self):
        import win32api,win32con,win32file
        from awqm import collection_owner
        from awqm.service_storage_security import mkdir_service_stage,open_service_stage_file,publish_service_selection
        from awqm.service_storage_topology import StoppedServiceStorage,service_backup_binding
        from awqm.service_storage_binding import _StoppedServiceOwner
        from awqm.storage_locations import LocationSelectionStore,resolve_runtime_storage_locations
        from awqm.windows_security import current_sid,check_acl
        from awqm.storage import Store
        from awqm.maintenance import verified_backup

        base=Path(self.enterContext(TemporaryDirectory())).resolve()
        if (win32file.GetDriveType(base.anchor)!=win32con.DRIVE_FIXED or
                win32api.GetVolumeInformation(base.anchor)[4]!="NTFS"):
            self.skipTest("requires fixed NTFS")
        sid="S-1-5-19" # distinct synthetic ACL principal; no service process or registration
        self.assertNotEqual(sid,current_sid())
        state=base/"AWQM";mkdir_service_stage(state,sid)
        for name in ("config","data","backup"):
            mkdir_service_stage(state/name,sid)
        def write(path,data):
            with open_service_stage_file(path,sid) as out:
                out.write(data);out.flush()
            check_acl(path,sid)
        seed=base/"seed"
        with Store(seed,recover=False):pass
        with closing(sqlite3.connect(seed/"core.db")) as db,db:
            db.execute("INSERT INTO latest VALUES(?,?,?,?)",("synthetic original",100,"{}","fixture"))
        data=state/"data";backup=state/"backup"
        original=(seed/"core.db").read_bytes()
        write(data/"core.db",original)
        write(data/"observed-history.dpapi",b"synthetic private fixed")
        mkdir_service_stage(backup/"updates",sid)
        write(backup/"updates"/"fixed",b"synthetic fixed rollback")
        target=base/"separate collection";mkdir_service_stage(target,sid)
        target2=base/"separate backup";mkdir_service_stage(target2,sid)

        identity=LocationSelectionStore(state).identity
        binding=("service",sid,identity)
        @contextmanager
        def stopped(requested):
            self.assertEqual(requested,state)
            proof=_StoppedServiceOwner(lambda:binding)
            try:yield proof
            finally:proof._compute=None
        operator=current_sid()
        allowed=lambda:True
        usage=lambda _:SimpleNamespace(total=100*10**9,free=80*10**9)
        with (patch("awqm.service_storage_binding.stopped_service_storage_owner",side_effect=stopped),
              patch("awqm.service_storage_binding.runtime_service_storage_binding",return_value=binding),
              patch("awqm.service_storage_topology._protected_user_profiles",return_value=()),
              patch.object(collection_owner,"NAME",r"Global\AWQM.Storage.Native."+uuid4().hex),
              patch("awqm.service_storage_topology.SERVICE_STORAGE_SELECTION_ENABLED",True)):
            backend=StoppedServiceStorage(state,usage=usage)
            offer=backend.preview(target,"collection",operator=operator,authorized=allowed)
            selected=backend.apply(offer,operator=operator,approved=True,authorized=allowed)
            pointer=state/"config/storage-locations.json"
            check_acl(pointer,sid)
            self.assertEqual(selected.collection,target/"AWQM-data")
            self.assertEqual(selected.backup,backup)
            self.assertEqual((selected.collection/"core.db").read_bytes(),original)
            self.assertEqual((data/"core.db").read_bytes(),original)
            self.assertEqual((data/"observed-history.dpapi").read_bytes(),b"synthetic private fixed")
            self.assertFalse((selected.collection/"observed-history.dpapi").exists())
            runtime=resolve_runtime_storage_locations(state,owner="service",check_service_acl=lambda p:check_acl(p,sid))
            self.assertEqual(runtime.collection,selected.collection)

            # Seed an owner-bound snapshot, then copy into a separate real
            # ACL-protected backup target without touching updates/rollback.
            seed_backup=base/"seed-backup";seed_backup.mkdir()
            with Store(seed,recover=False) as source:
                point=verified_backup(source,seed_backup/("manual-"+"a"*32),include_raw=True,authorized=allowed,
                                      usage=usage,service_binding=service_backup_binding(binding))
            snap=backup/point.name;mkdir_service_stage(snap,sid)
            for path in point.iterdir():write(snap/path.name,path.read_bytes())
            offer=backend.preview(target2,"backup",operator=operator,authorized=allowed)
            previous=pointer.read_bytes()
            with self.assertRaises(PermissionError):
                publish_service_selection(pointer,b"unsafe",sid,authorized=allowed,current_expected=lambda:False)
            self.assertEqual(pointer.read_bytes(),previous)
            changed=backend.apply(offer,operator=operator,approved=True,authorized=allowed)
            self.assertEqual(changed.collection,selected.collection)
            self.assertEqual(changed.backup,target2/"AWQM-backup")
            self.assertEqual((backup/"updates"/"fixed").read_bytes(),b"synthetic fixed rollback")
            for path in snap.iterdir():
                self.assertEqual((changed.backup/snap.name/path.name).read_bytes(),path.read_bytes())
                check_acl(changed.backup/snap.name/path.name,sid)
            self.assertEqual(resolve_runtime_storage_locations(state,owner="service",check_service_acl=lambda p:check_acl(p,sid)).backup,changed.backup)
