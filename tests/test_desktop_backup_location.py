"""Exact one-use Desktop backup location change; synthetic full copy fixture."""
from contextlib import contextmanager,nullcontext
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import sys
from unittest import TestCase,skipUnless

from awqm.desktop_backup_location import DesktopBackupLocation, LocationRejected
from awqm.maintenance import verified_backup
from awqm.storage import Store
from awqm.storage_locations import LocationSelectionStore, resolve_runtime_storage_locations


class DesktopBackupLocationTest(TestCase):
    def setUp(self):
        self.parent=Path(self.enterContext(TemporaryDirectory())).resolve()
        self.state=self.parent/"desktop"
        self.target=self.parent/"other backup location"
        self.target.mkdir()
        self.allow=True
        self.usage=lambda _:SimpleNamespace(total=10**12,free=10**11)
        self.old=self.state/"backup"/("manual-"+"a"*32)
        with Store(self.state/"data",mode="diagnostic") as store:
            verified_backup(store,self.old,usage=self.usage)
        self.original={p.name:p.read_bytes() for p in self.old.iterdir()}
        @contextmanager
        def owner_gate(state,authorized,quiescent):
            self.assertEqual(state,self.state)
            if not authorized() or not quiescent():raise LocationRejected()
            yield lambda:authorized() and quiescent()
        self.location=DesktopBackupLocation(self.state,guard=owner_gate,target_guard=lambda root,allowed:nullcontext(allowed),usage=self.usage)
        self.gate=lambda:self.allow

    def test_view_review_cancel_and_explicit_apply_copy_without_changing_collection(self):
        before=self.location.current()
        self.assertEqual(before["backup"],str(self.old.parent))
        offer=self.location.preview(self.target,owner="fixture",authorized=self.gate,quiescent=self.gate)
        self.assertEqual(offer["snapshots"],1)
        self.assertEqual(list(self.target.iterdir()),[])
        self.assertTrue(self.location.cancel("fixture",offer["receipt"]))
        with self.assertRaises(LocationRejected):
            self.location.apply("fixture",offer["receipt"],approved=True,authorized=self.gate,quiescent=self.gate)
        offer=self.location.preview(self.target,owner="fixture",authorized=self.gate,quiescent=self.gate)
        job=self.location.apply("fixture",offer["receipt"],approved=True,authorized=self.gate,quiescent=self.gate)
        self.location._job_thread.join(5)
        self.assertEqual(self.location.status("fixture",job["job"])["state"],"verified")
        final=resolve_runtime_storage_locations(self.state,owner="desktop")
        self.assertEqual(final.backup,self.target/"AWQM-backup")
        self.assertEqual(final.collection,self.state/"data")
        self.assertEqual({p.name:p.read_bytes() for p in (final.backup/self.old.name).iterdir()},self.original)
        self.assertEqual({p.name:p.read_bytes() for p in self.old.iterdir()},self.original)
        with self.assertRaises(LocationRejected):
            self.location.apply("fixture",offer["receipt"],approved=True,authorized=self.gate,quiescent=self.gate)

    def test_collection_confirmation_starts_new_writer_only_after_restart(self):
        import http.client
        import json
        from threading import Event,Thread
        from unittest.mock import patch
        from awqm.desktop_web import desktop_server
        from awqm.device_web import DeviceWeb
        from awqm.device_profiles import Profiles
        from tests.test_device_monitor import profile

        before=DeviceWeb(Profiles(self.state),core_only=True)
        before.service_status=lambda:"stopped"
        coordinator=before.operations._collection_location
        if sys.platform=="win32":
            import pywintypes
            import win32api
            import win32con
            import win32file
            import win32security
            from awqm.windows_security import current_sid
            if (win32file.GetDriveType(self.target.anchor)!=win32con.DRIVE_FIXED
                    or win32api.GetVolumeInformation(self.target.anchor)[4]!="NTFS"):
                self.skipTest("fixed NTFS required")
            self.target.rmdir()
            sid=current_sid()
            attrs=pywintypes.SECURITY_ATTRIBUTES()
            attrs.SECURITY_DESCRIPTOR=win32security.ConvertStringSecurityDescriptorToSecurityDescriptor(
                f"O:{sid}D:P(A;OICI;FA;;;{sid})(A;OICI;FA;;;SY)(A;OICI;FA;;;BA)",
                win32security.SDDL_REVISION_1)
            win32file.CreateDirectory(str(self.target),attrs)
        else:
            coordinator._target_guard=self.location._target_guard
        coordinator._usage=self.usage
        self.enterContext(patch("awqm.desktop_backup_location._native_guard",self.location._guard))
        self.enterContext(patch("awqm.desktop_operations.parse_windows_backup_target",return_value=self.target))
        server=self.enterContext(desktop_server(0,settings_token="fixture",devices=before))
        worker=Thread(target=server.serve_forever,daemon=True)
        worker.start()
        self.addCleanup(worker.join,5)
        self.addCleanup(server.shutdown)
        port=server.server_port
        route="/api/operations/collection-location"
        def request(action=None,*,source=route,token="fixture",**fields):
            conn=http.client.HTTPConnection("127.0.0.1",port,timeout=5)
            envelope={"source":source}
            if action is not None:
                envelope["fields"]={"payload":json.dumps({"action":action,**fields})}
            try:
                conn.request("POST","/api/desktop/analysis",body=json.dumps(envelope),
                    headers={"Content-Type":"application/json", "X-AWQM-Settings":token,
                             "Origin":f"http://127.0.0.1:{port}"})
                response=conn.getresponse()
                return response.status,json.loads(response.read())
            finally:
                conn.close()

        for store in (before.operations.interests,before.operations.interventions,
                      before.operations.focus,before.operations.v15.hang_investigations):
            self.assertIsNotNone(store)
        source=self.state/"data"
        names=("interests.db","user-interventions.db","ap-focus.db","hang-investigations.sqlite3")
        original={n:(source/n).read_bytes() for n in (*names,"core.db")}
        sidecars={p.name:p.read_bytes() for p in source.iterdir() if p.name.endswith(("-wal","-shm"))}
        self.assertIn("core.db-wal",sidecars)
        backup_before={p.name:p.read_bytes() for p in self.old.iterdir()}
        def ask():
            status,plan=request("preview",target=r"E:\fixture\private")
            self.assertEqual(status,200,plan)
            return plan
        def approve(receipt):
            return request("apply",receipt=receipt,approved=True)
        self.assertEqual(request(token="wrong")[0],403)
        cancelled=ask()
        self.assertEqual(sidecars,{p.name:p.read_bytes() for p in source.iterdir()
                                   if p.name.endswith(("-wal","-shm"))})
        self.assertEqual(request("cancel",receipt=cancelled["receipt"])[0],200)
        self.assertEqual(approve(cancelled["receipt"])[0],409)
        self.assertEqual(list(self.target.iterdir()),[])

        # A concurrent in-flight observation/metadata request cannot be
        # interrupted to move SQLite files. Hold the admitted HTTP slot;
        # verify the exclusive attempt refuses after bounded drain.
        plan=ask()
        entered=Event()
        release=Event()
        original_dispatch=before.operations.dispatch
        def block_metadata(envelope,**kw):
            if envelope.get("source")=="/api/storage-fixture-admitted":
                entered.set()
                release.wait(4)
                return 200,{"state":"done"}
            return original_dispatch(envelope,**kw)
        with patch.object(before.operations,"dispatch",side_effect=block_metadata):
            busy_thread=Thread(target=lambda:request(source="/api/storage-fixture-admitted"),daemon=True)
            busy_thread.start()
            try:
                self.assertTrue(entered.wait(2))
                status,job=approve(plan["receipt"])
                self.assertEqual(status,202,job)
                coordinator._job_thread.join(3)
                self.assertFalse(coordinator._job_thread.is_alive())
            finally:
                release.set()
                busy_thread.join(5)
        self.assertEqual(request("status",job=job["job"])[1]["state"],"failed")
        self.assertFalse(before.operations.storage_fence.restart_required)
        self.assertEqual(resolve_runtime_storage_locations(self.state,owner="desktop").collection,source)
        self.assertEqual(list(self.target.iterdir()),[])
        self.assertEqual(before.operations._metadata_path("data/ap-focus.db"),source/"ap-focus.db")

        offered=ask()
        self.assertEqual(offered["files"],len(original))
        status,job=approve(offered["receipt"])
        self.assertEqual(status,202,job)
        coordinator._job_thread.join(5)
        _,result=request("status",job=job["job"])
        from awqm.internal_diagnostics import suppressed_exception_snapshot
        self.assertEqual(result["state"],"verified",
                         (result,[row for row in suppressed_exception_snapshot()["entries"]
                                  if row["location"].startswith("desktop_storage_switch.")]))
        self.assertEqual(request(source="/api/storage-fixture-admitted")[1]["state"],"restart_required")
        self.assertEqual(resolve_runtime_storage_locations(self.state,owner="desktop").backup,self.old.parent)
        with self.assertRaisesRegex(ValueError,"restart required"):
            before.operations.diagnostics.open_writer(profile())
        with self.assertRaisesRegex(ValueError,"restart required"):
            _=before.operations.interests
        with self.assertRaisesRegex(ValueError,"restart required"):
            _=before.operations.v15
        alternate=self.target/"AWQM-data"
        self.assertEqual(original,{n:(alternate/n).read_bytes() for n in original})
        after=DeviceWeb(Profiles(self.state),core_only=True)
        self.addCleanup(after.close)
        # The fixture opens the writer directly, without a DeviceMonitor
        # owner lease. Close that exact writer before temporary-root cleanup.
        self.addCleanup(after.operations.diagnostics.close_writer)
        after.operations.diagnostics.open_writer(profile())
        self.assertEqual(after.operations.diagnostics._runtime.engine.store.root,alternate)
        self.assertEqual(after.operations._metadata_path("data/ap-focus.db"),alternate/"ap-focus.db")
        self.assertEqual(after.operations.v15.hang_investigations.db_path,alternate/"hang-investigations.sqlite3")
        self.assertEqual(original,{n:(source/n).read_bytes() for n in original})
        self.assertEqual(backup_before,{p.name:p.read_bytes() for p in self.old.iterdir()})

    def test_changed_target_and_owner_disallow_any_copy_or_pointer(self):
        offer=self.location.preview(self.target,owner="fixture",authorized=self.gate,quiescent=self.gate)
        with self.assertRaises(LocationRejected):
            self.location.apply("other",offer["receipt"],approved=True,authorized=self.gate,quiescent=self.gate)
        (self.target/"unrelated").touch()
        job=self.location.apply("fixture",offer["receipt"],approved=True,authorized=self.gate,quiescent=self.gate)
        self.location._job_thread.join(5)
        self.assertEqual(self.location.status("fixture",job["job"])["state"],"failed")
        self.assertEqual([p.name for p in self.target.iterdir()],["unrelated"])
        self.assertEqual(LocationSelectionStore(self.state,owner="desktop").read().revision,0)
        self.assertEqual({p.name:p.read_bytes() for p in self.old.iterdir()},self.original)

    def test_actual_loopback_window_and_explicit_payload_only(self):
        import http.client
        import json
        from threading import Thread
        from unittest.mock import patch
        from awqm.desktop_operations import DesktopOperations
        from awqm.desktop_web import desktop_server

        devices=SimpleNamespace(closed=False,handoff_pending=False,service_status=lambda:"stopped",
            profiles=SimpleNamespace(root=self.state),batch=None,_exception_probe=None,_ownership=lambda:"idle")
        ops=devices.operations=DesktopOperations(devices,SimpleNamespace(status=lambda:{"writer_active":False}))
        ops._backup_location=self.location
        self.enterContext(patch("awqm.desktop_operations.parse_windows_backup_target",return_value=self.target))
        srv=self.enterContext(desktop_server(0,settings_token="fixture",devices=devices))
        worker=Thread(target=srv.serve_forever,daemon=True);worker.start()
        self.addCleanup(worker.join,5);self.addCleanup(srv.shutdown)
        port=srv.server_port

        def call(fields,token="fixture",source="/api/operations/backup-location"):
            conn=http.client.HTTPConnection("127.0.0.1",port,timeout=5)
            try:
                conn.request("POST","/api/desktop/analysis",body=json.dumps({
                    "source":source,"fields":{"payload":json.dumps(fields)}}),
                    headers={"Content-Type":"application/json","X-AWQM-Settings":token,
                             "Origin":f"http://127.0.0.1:{port}"})
                reply=conn.getresponse()
                return reply.status,json.loads(reply.read())
            finally:
                conn.close()
        ask={"action":"preview","target":r"E:\fixture\private"}
        self.assertEqual(call(ask,token="bad")[0],403)
        self.assertGreaterEqual(call(ask,source="/api/operations/backup-location?override=1")[0],400)
        status,plan=call(ask)
        self.assertEqual(status,200)
        self.assertEqual(list(self.target.iterdir()),[])
        go={"action":"apply","receipt":plan["receipt"],"approved":True}
        self.assertEqual(call({**go,"approved":1})[0],409)
        status,job=call(go)
        self.assertEqual(status,202)
        self.location._job_thread.join(4)
        self.assertEqual(call({"action":"status","job":job["job"]})[1]["state"],"verified")
        self.assertEqual(call(go)[0],409)
        self.assertEqual({p.name:p.read_bytes() for p in self.old.iterdir()},self.original)

    @skipUnless(sys.platform=="win32","requires fixed Windows NTFS")
    def test_native_private_target_pins_folder_and_supports_verified_copy(self):
        import win32api
        import win32con
        import win32file
        import win32security
        import pywintypes
        from awqm.desktop_backup_location import _hold_native_target
        from awqm.windows_security import current_sid
        if (win32file.GetDriveType(self.target.anchor)!=win32con.DRIVE_FIXED
                or win32api.GetVolumeInformation(self.target.anchor)[4]!="NTFS"):
            self.skipTest("fixed NTFS required")
        sid=current_sid()
        attrs=pywintypes.SECURITY_ATTRIBUTES()
        attrs.SECURITY_DESCRIPTOR=win32security.ConvertStringSecurityDescriptorToSecurityDescriptor(
            f"O:{sid}D:P(A;OICI;FA;;;{sid})(A;OICI;FA;;;SY)(A;OICI;FA;;;BA)",
            win32security.SDDL_REVISION_1)
        chosen=self.parent/"native private folder"
        win32file.CreateDirectory(str(chosen),attrs)
        # Actual controlled target guard, including native ACL/share checks.
        # The authorized owner gate is still this isolated fixture.
        with _hold_native_target(chosen,self.gate) as held:
            self.assertTrue(held())
            with self.assertRaises(OSError):
                chosen.rename(self.parent/"forbidden")
        self.location._target_guard=_hold_native_target
        offer=self.location.preview(chosen,owner="fixture",authorized=self.gate,quiescent=self.gate)
        job=self.location.apply("fixture",offer["receipt"],approved=True,authorized=self.gate,quiescent=self.gate)
        self.location._job_thread.join(12)
        self.assertEqual(self.location.status("fixture",job["job"])["state"],"verified")
        root=resolve_runtime_storage_locations(self.state,owner="desktop")
        self.assertEqual(root.backup,chosen/"AWQM-backup")
        self.assertEqual({p.name:p.read_bytes() for p in self.old.iterdir()},self.original)
