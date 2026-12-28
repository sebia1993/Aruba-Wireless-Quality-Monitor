"""Actual Desktop restore transport and SQLite point-in-time activation on synthetic data."""
from contextlib import closing, contextmanager, nullcontext
import http.client
import json
import os
import shutil
from pathlib import Path
import sqlite3
import sys
import tempfile
import threading
import time
from types import SimpleNamespace
from unittest import TestCase,skipUnless
from unittest.mock import patch

from awqm.backup_schedule import run_manual_backup
from awqm.desktop_observation_restore import ROUTE
from awqm.desktop_web import desktop_server
from awqm.device_profiles import Profiles
from awqm.device_web import DeviceWeb
from awqm.maintenance import verified_backup,verify
from awqm.storage import Store
from awqm.storage_locations import resolve_runtime_storage_locations,desktop_backup_binding
from tests.test_retention import T,sample


class DesktopObservationRestoreHTTP(TestCase):
    def setUp(self):
        temp_root=os.environ.get("AWQM_LARGE_STORAGE_DIR") if os.environ.get("AWQM_LARGE_STORAGE_TEST")=="1" else None
        root=Path(self.enterContext(tempfile.TemporaryDirectory(dir=temp_root))).resolve()
        self.state=root/"state"
        self.data=self.state/"data"
        self.backup=self.state/"backup"
        self.target=root/"restore point location"
        if sys.platform=="win32":
            import pywintypes
            import win32api
            import win32con
            import win32file
            import win32security
            from awqm.windows_security import current_sid
            if (win32file.GetDriveType(root.anchor)!=win32con.DRIVE_FIXED
                    or win32api.GetVolumeInformation(root.anchor)[4]!="NTFS"):
                self.skipTest("fixed NTFS required")
            sid=current_sid()
            attrs=pywintypes.SECURITY_ATTRIBUTES()
            attrs.SECURITY_DESCRIPTOR=win32security.ConvertStringSecurityDescriptorToSecurityDescriptor(
                f"O:{sid}D:P(A;OICI;FA;;;{sid})(A;OICI;FA;;;SY)(A;OICI;FA;;;BA)",
                win32security.SDDL_REVISION_1)
            # The retained original must have the same private owner ACL as
            # a real admitted Desktop data root. The hosted Temp parent may
            # grant other principals; do not weaken production _pin_root.
            win32file.CreateDirectory(str(self.state),attrs)
            win32file.CreateDirectory(str(self.target),attrs)
        else:
            self.state.mkdir()
            self.target.mkdir()
        self.backup.mkdir()
        self.available=120*10**9
        self.usage=lambda _:SimpleNamespace(total=10**12,free=self.available)
        self.legacy=self.backup/("manual-"+"0"*32)
        with Store(self.data,mode="diagnostic") as store:
            store.save(sample(T))
            verified_backup(store,self.legacy,include_raw=True,include_aggregates=True,usage=self.usage)
        self.bound=None
        self.web=DeviceWeb(Profiles(self.state),core_only=True)
        self.web.service_status=lambda:"stopped"
        self.handler=self.web.operations._observation_restore
        self.handler._usage=self.usage
        if sys.platform!="win32":
            self.handler._target_guard=lambda root,allowed:nullcontext(allowed)
        @contextmanager
        def guard(_state,authorized,quiescent,*,owns_control_fence=False):
            if not authorized() or not quiescent():raise PermissionError
            yield (lambda:authorized() and quiescent()),()
        self.enterContext(patch("awqm.desktop_backup_location._native_guard",guard))
        self.enterContext(patch("awqm.desktop_operations.parse_windows_backup_target",return_value=self.target))
        self._start_server()

    def _start_server(self):
        self.server=self.enterContext(desktop_server(0,settings_token="fixture",devices=self.web))
        worker=threading.Thread(target=self.server.serve_forever,daemon=True)
        worker.start()
        self.addCleanup(worker.join,5)
        self.addCleanup(self.server.shutdown)

    def restart(self):
        self.server.shutdown()
        self.web.close()
        self.web=DeviceWeb(Profiles(self.state),core_only=True)
        self.web.service_status=lambda:"stopped"
        self.handler=self.web.operations._observation_restore
        self.handler._usage=self.usage
        if sys.platform!="win32":
            self.handler._target_guard=lambda root,allowed:nullcontext(allowed)
        self._start_server()

    def call(self, action, *, token="fixture", source=ROUTE, **fields):
        port=self.server.server_port
        c=http.client.HTTPConnection("127.0.0.1",port,timeout=8)
        try:
            c.request("POST","/api/desktop/analysis",body=json.dumps(
                {"source":source,"fields":{"payload":json.dumps({"action":action,**fields})}}),
                headers={"Content-Type":"application/json","X-AWQM-Settings":token,
                         "Origin":f"http://127.0.0.1:{port}"})
            reply=c.getresponse()
            return reply.status,json.loads(reply.read())
        finally:
            c.close()

    def preview(self):
        return self.call("preview",target=r"E:\restore",requested_at=int(time.time())+120)

    def wait(self,plan,expected,*,timeout=30):
        status,pending=self.call("apply",receipt=plan["receipt"],approved=True)
        self.assertEqual(status,202,pending)
        # NTFS verification and the final pointer write can exceed seven seconds
        # on a busy runner. On timeout, still fail before a bounded cleanup join
        # lets the worker release its files ahead of TemporaryDirectory teardown.
        worker=self.handler._worker
        self.addCleanup(worker.join,timeout)
        worker.join(timeout)
        self.assertFalse(worker.is_alive(),f"restore worker did not exit within {timeout}s")
        from awqm.internal_diagnostics import suppressed_exception_snapshot
        self.assertEqual(self.call("status",job=pending["job"])[1]["state"],expected,
                         [row for row in suppressed_exception_snapshot()["entries"]
                          if row["location"].startswith("desktop_observation_restore.")])

    def make_owned_point(self):
        with Store(self.data,mode="diagnostic") as store:
            result=run_manual_backup(store,self.backup,confirmed=True,authorized=lambda:True,
                                    usage=self.usage,desktop_state=self.state)
            self.assertEqual(result.state,"verified")
            self.bound=self.backup/result.name
            self.assertEqual(verify(self.bound)["desktop_binding"],desktop_backup_binding(self.state))
            store.save(sample(T+60))
        self.web.operations.focus.set_location("a"*64,"synthetic current location")
        (self.data/"maintenance.json").write_text('{"preserved":true}')

    def test_legacy_is_review_only_and_bound_copy_is_activated_after_reapproval(self):
        self.assertEqual(self.call("preview",token="bad")[0],403)
        status,review=self.preview()
        self.assertEqual(status,200,review)
        self.assertEqual(review["activation_reason"],"legacy_owner_unverified")
        self.assertNotIn("receipt",review)
        self.assertEqual(list(self.target.iterdir()),[])
        from awqm.hang_investigation import HangInvestigationManager
        manager=HangInvestigationManager(self.state,data_root=self.data)
        historical=manager.register_manual_report(physical_ap_id="historical-ap",ap_name="historical-ap",
            owner_wlc_id="fixture-wlc",symptom_type="ap_drop",channel="operator",note="historical private note")
        job=manager.approve_and_queue(historical["incident_id"],physical_ap_id="historical-ap",
            ap_name="historical-ap",owner_wlc_id="fixture-wlc",actor="private-actor")
        manager.complete_investigation(job["job_id"],state="PARTIAL",result={"raw":"private-result"})
        self.make_owned_point()
        manager.register_manual_report(physical_ap_id="fixture-ap",ap_name="fixture-ap",
            owner_wlc_id="fixture-wlc",symptom_type="ap_drop",channel="operator",note="newer operator evidence")
        self.assertFalse((self.bound/manager.db_path.name).exists())
        status,plan=self.preview()
        self.assertEqual(status,200,plan)
        self.assertEqual(plan["state"],"confirm_required")
        self.assertEqual(plan["investigation_history"],"projection_v1")
        self.assertEqual(plan["historical_projection"]["incidents"],1)
        self.assertEqual(plan["historical_projection"]["terminal_jobs"],1)
        self.assertEqual(self.call("apply",receipt=plan["receipt"],approved=1)[0],409)
        self.assertEqual(self.call("cancel",receipt=plan["receipt"])[1]["state"],"cancelled")
        self.assertEqual(self.call("apply",receipt=plan["receipt"],approved=True)[0],409)

        _,plan=self.preview()
        self.available=1024
        self.wait(plan,"failed")
        from awqm.backup_operation_events import BackupOperationEvents
        failed,=BackupOperationEvents(self.state).read()
        self.assertEqual((failed["kind"],failed["state"]),("restore","failed"))
        self.assertEqual(resolve_runtime_storage_locations(self.state,owner="desktop").collection,self.data)
        self.assertFalse(self.web.operations.storage_fence.restart_required)
        self.assertEqual(list(self.target.iterdir()),[])
        self.available=120*10**9

        _,plan=self.preview()
        core=self.bound/"core.db"
        saved=core.read_bytes()
        core.write_bytes(saved+b"invalid")
        self.wait(plan,"failed")
        self.assertEqual(list(self.target.iterdir()),[])
        core.write_bytes(saved)

        _,plan=self.preview()
        self.wait(plan,"verified")
        event,=BackupOperationEvents(self.state).read()
        self.assertEqual((event["kind"],event["state"],event["retry"]),("restore","verified","restart_required"))
        snapshot=self.web.tray_snapshot()
        self.assertEqual(len(snapshot.manual_backup_events),1)
        self.assertIn("검증 완료",snapshot.manual_backup_events[0][1])
        target=self.target/"AWQM-data"
        self.assertEqual((target/"core.db").read_bytes(),saved)
        self.assertEqual((self.bound/"core.db").read_bytes(),saved)
        self.assertEqual((target/manager.db_path.name).read_bytes(),manager.db_path.read_bytes())
        with closing(sqlite3.connect(target/manager.db_path.name)) as check:
            self.assertEqual(check.execute("SELECT note FROM hang_incidents_v15 ORDER BY note").fetchall(),
                             [("historical private note",),("newer operator evidence",)])
        archive=target/"investigation-history-v1.db"
        self.assertEqual(archive.read_bytes(),(self.bound/archive.name).read_bytes())
        from awqm.investigation_history_archive import verify_investigation_projection
        summary=verify_investigation_projection(archive,allowed=lambda:True,binding=desktop_backup_binding(self.state))
        self.assertEqual((summary["incidents"],summary["terminal_jobs"]),(1,1))
        self.assertNotIn(b"historical-ap",archive.read_bytes())
        self.assertEqual((target/"ap-focus.db").read_bytes(),(self.data/"ap-focus.db").read_bytes())
        self.assertEqual((target/"maintenance.json").read_bytes(),(self.data/"maintenance.json").read_bytes())
        self.assertEqual(self.call("preview",source="/api/stale-request")[1]["state"],"restart_required")
        from tests.test_device_monitor import profile
        from awqm.control_ledger import ControlLedger
        self.assertFalse(ControlLedger(self.state).continuity_info()["restore_pending"])
        with self.assertRaisesRegex(ValueError,"restart required"):
            self.web.operations.diagnostics.open_writer(profile())
        fresh=DeviceWeb(Profiles(self.state),core_only=True)
        self.addCleanup(fresh.close)
        # No monitor owner was acquired for this directly opened writer.
        self.addCleanup(fresh.operations.diagnostics.close_writer)
        fresh.operations.diagnostics.open_writer(profile())
        self.assertEqual(fresh.operations.diagnostics._runtime.engine.store.root,target)
        self.assertEqual(fresh.operations.focus.locations()["a"*64],"synthetic current location")
        with closing(sqlite3.connect(self.data/"core.db")) as db:
            self.assertEqual(db.execute("SELECT max(observed_at) FROM latest").fetchone(),(T+60,))
        with closing(sqlite3.connect(target/"core.db")) as db:
            self.assertEqual(db.execute("SELECT max(observed_at) FROM latest").fetchone(),(T,))


    def test_verified_restore_and_reopen_offer_exact_prior_targets_without_starting(self):
        from tests.test_device_monitor import profile
        registered=[profile(i) for i in range(1,4)]
        profiles=self.web.profiles
        profiles.configure_shared("readonly","fixture-password",False,[p.host for p in registered])
        with profiles._database() as db:
            db.executemany("INSERT INTO ssh_host_keys(host,port,fingerprint) VALUES(?,22,?)",
                           [(p.host,"SHA256:"+"A"*43) for p in registered])
        self.make_owned_point()
        # Actual live-cohort capture is independently exercised by
        # test_storage_resume_dispatch using four synthetic active workers.
        manager=self.web.operations._restore_resume
        with patch.object(self.web.operations,"_capture_restore_resume",side_effect=
                          lambda owner,authorized: manager.capture(owner,("WLC-1","WLC-3")) if authorized() else 0):
            self.assertEqual(self.call("capture_resume"),(200,{"state":"captured","count":2}))
        self.assertEqual(self.call("resume_offer"),(200,{"offer":None}))
        _,plan=self.preview()
        self.wait(plan,"verified")
        self.assertEqual(self.call("resume_offer"),(200,{"offer":None}))
        self.restart()
        status,record=self.call("resume_offer")
        self.assertEqual(status,200)
        self.assertEqual(record["offer"]["targets"],["WLC-1","WLC-3"])
        self.assertFalse(record["offer"]["start_automatically"])
        receipt=record["offer"]["receipt"]
        self.assertEqual(self.call("review_resume",receipt=receipt,approved=True,token="bad")[0],403)
        self.assertEqual(self.call("review_resume",receipt=receipt,approved=False)[0],409)
        self.assertEqual(self.call("review_resume",receipt=receipt,approved=True),
                         (200,{"state":"reviewed","targets":["WLC-1","WLC-3"],"started":0}))
        self.assertEqual(self.call("review_resume",receipt=receipt,approved=True)[0],409)
        self.assertEqual(self.call("resume_offer"),(200,{"offer":None}))
        self.assertEqual(self.web.monitor.ownership_state(),"idle")

    def test_different_installation_marker_cannot_authorize_restore(self):
        other=self.state.parent/"different-owner-state"
        other.mkdir()
        with Store(self.data,mode="diagnostic") as source:
            result=run_manual_backup(source,self.backup,confirmed=True,authorized=lambda:True,
                                     usage=self.usage,desktop_state=other)
        self.assertEqual(result.state,"verified")
        status,review=self.preview()
        self.assertEqual(status,200,review)
        self.assertEqual(review["activation_reason"],"backup_owner_mismatch")
        self.assertNotIn("receipt",review)
        self.assertEqual(list(self.target.iterdir()),[])
        self.assertEqual(resolve_runtime_storage_locations(self.state,owner="desktop").collection,self.data)


    def test_newer_core_operator_review_blocks_instead_of_overwriting_it(self):
        self.make_owned_point()
        with closing(sqlite3.connect(self.data/"core.db")) as db,db:
            db.execute("""CREATE TABLE rf_incident_reviews(
                request_id TEXT PRIMARY KEY, incident_id TEXT NOT NULL, evidence_rev INTEGER NOT NULL,
                username TEXT NOT NULL, at INTEGER NOT NULL, verdict TEXT NOT NULL,
                reason TEXT NOT NULL, candidate TEXT NOT NULL)""")
            db.execute("INSERT INTO rf_incident_reviews VALUES('synthetic','incident',1,'operator',2,'confirmed','note','{}')")
        status,plan=self.preview()
        self.assertEqual((status,plan["state"]),(200,"confirm_required"))
        self.wait(plan,"operator_records_changed")
        self.assertEqual(list(self.target.iterdir()),[])
        with closing(sqlite3.connect(self.data/"core.db")) as db:
            self.assertEqual(db.execute("SELECT reason FROM rf_incident_reviews").fetchone(),("note",))
        self.assertFalse(self.web.operations.storage_fence.restart_required)


    @skipUnless(os.environ.get("AWQM_LARGE_STORAGE_TEST")=="1","opt-in real large SQLite proof")
    def test_large_noncompressible_point_streams_delete_proof_and_exact_restore(self):
        from awqm.desktop_backup_delete import ROUTE as delete
        from awqm.maintenance import digest
        if shutil.disk_usage(self.state).free<2*1024**3:
            self.skipTest("at least 2 GiB free needed for disposable test databases")
        with closing(sqlite3.connect(self.data/"core.db")) as db,db:
            db.execute("CREATE TABLE fixture_payload (chunk BLOB)")
            for _ in range(132):
                db.execute("INSERT INTO fixture_payload VALUES(randomblob(1048576))")
        self.make_owned_point()
        approved_file=self.bound/"core.db"
        self.assertGreater(approved_file.stat().st_size,128*1024**2)
        baseline=digest(approved_file)
        status,listed=self.call("list",source=delete)
        self.assertEqual(status,200,listed)
        self.assertEqual((len(listed["points"]),listed["protected_only"]),(1,1))
        status,review=self.call("preview",source=delete,point=listed["points"][0]["point"])
        self.assertEqual((status,review["state"]),(200,"confirm_required"))
        self.assertGreater(review["bytes"],128*1024**2)
        self.assertEqual(self.call("cancel",source=delete,receipt=review["receipt"])[1]["state"],"cancelled")
        self.assertEqual(digest(approved_file),baseline)
        status,plan=self.preview()
        self.assertEqual((status,plan["state"]),(200,"confirm_required"))
        self.wait(plan,"verified",timeout=45)
        restored=self.target/"AWQM-data"/"core.db"
        self.assertEqual(restored.stat().st_size,approved_file.stat().st_size)
        self.assertEqual(digest(restored),baseline)
        self.assertEqual(digest(approved_file),baseline)
        self.assertTrue((self.data/"core.db").is_file())


    def test_only_explicit_reapproval_reactivates_untampered_retained_original(self):
        self.make_owned_point()
        _,plan=self.preview()
        self.wait(plan,"verified")
        restored=self.target/"AWQM-data"
        self.restart()
        self.assertEqual(self.web.storage_paths.collection,restored)
        self.available=1024
        self.assertEqual(self.call("rollback_preview")[0],409)
        self.available=120*10**9
        status,plan=self.call("rollback_preview")
        self.assertEqual((status,plan["state"]),(200,"rollback_confirmation_required"))
        self.assertEqual(plan["destination"],str(self.data))
        self.assertEqual(self.call("cancel",receipt=plan["receipt"])[1]["state"],"cancelled")
        self.assertEqual(self.call("apply",receipt=plan["receipt"],approved=True)[0],409)

        _,plan=self.call("rollback_preview")
        file=self.data/"core.db"
        original=file.read_bytes()
        file.write_bytes(original+b"stale retained source")
        self.wait(plan,"failed")
        self.assertEqual(resolve_runtime_storage_locations(self.state,owner="desktop").collection,restored)
        self.assertFalse(self.web.operations.storage_fence.restart_required)
        file.write_bytes(original)
        _,plan=self.call("rollback_preview")
        self.wait(plan,"rollback_verified")
        self.assertTrue(self.web.operations.storage_fence.restart_required)
        self.assertEqual(file.read_bytes(),original)
        self.assertEqual((restored/"core.db").read_bytes(),(self.bound/"core.db").read_bytes())
        self.assertEqual(self.call("preview",source="/api/stale-request")[1]["state"],"restart_required")
        self.restart()
        self.assertEqual(self.web.storage_paths.collection,self.data)
        self.assertEqual(self.web.storage_paths.backup,self.backup)
        with closing(sqlite3.connect(self.data/"core.db")) as db:
            self.assertEqual(db.execute("SELECT max(observed_at) FROM latest").fetchone(),(T+60,))
        self.assertEqual(self.call("rollback_preview")[0],409)

    def test_rollback_refuses_instead_of_replacing_newer_operator_note(self):
        self.make_owned_point()
        _,plan=self.preview()
        self.wait(plan,"verified")
        restored=self.target/"AWQM-data"
        self.restart()
        self.web.operations.focus.set_location("a"*64,"new synthetic operator location")
        status,plan=self.call("rollback_preview")
        self.assertEqual((status,plan["state"]),(200,"rollback_confirmation_required"))
        self.wait(plan,"operator_records_changed")
        self.assertEqual(resolve_runtime_storage_locations(self.state,owner="desktop").collection,restored)
        self.assertEqual(self.web.operations.focus.locations()["a"*64],"new synthetic operator location")
        self.assertFalse(self.web.operations.storage_fence.restart_required)


    def test_current_operator_write_after_ready_journal_cannot_change_pointer(self):
        from awqm.observation_restore_pointer import _persist_pointer_receipt
        self.make_owned_point()
        _,plan=self.preview()
        self.wait(plan,"verified")
        restored=self.target/"AWQM-data"
        self.restart()
        before=resolve_runtime_storage_locations(self.state,owner="desktop")
        status,plan=self.call("rollback_preview")
        self.assertEqual((status,plan["state"]),(200,"rollback_confirmation_required"))
        changed=False
        def after_ready(store,journal):
            nonlocal changed
            _persist_pointer_receipt(store,journal)
            if journal["phase"]=="ready" and not changed:
                changed=True
                with closing(sqlite3.connect(restored/"ap-focus.db")) as db,db:
                    db.execute("UPDATE ap_location SET location='written after ready on current root'")
        with patch("awqm.observation_restore_pointer._persist_pointer_receipt",side_effect=after_ready):
            self.wait(plan,"operator_records_changed")
        self.assertTrue(changed)
        self.assertEqual(resolve_runtime_storage_locations(self.state,owner="desktop"),before)
        self.assertEqual(self.web.operations.focus.locations()["a"*64],"written after ready on current root")
