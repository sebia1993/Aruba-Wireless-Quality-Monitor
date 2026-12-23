"""Read-only local preview/cancel using the common allowlist."""
import unittest
from threading import RLock
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch
from awqm.desktop_operations import DesktopOperations
from awqm.diagnostic_exports import ExportDenied

PATH="/api/operations/data-reset-review"
class DesktopReview(unittest.TestCase):
    def setUp(self):
        self.root=Path(self.enterContext(TemporaryDirectory()))/"AWQM"/"desktop"
        (self.root/"data").mkdir(parents=True)
        (self.root/"data"/"association.db").write_bytes(b"history")
        (self.root/"data"/"interests.db").write_bytes(b"retain")
        devices=Mock()
        devices.lock=RLock()
        devices.profiles.root=self.root
        devices.closed=False
        devices.handoff_pending=False
        devices.service_status=lambda:"missing"
        self.ops=DesktopOperations(devices,Mock())
        # The synthetic profile is not the Windows token's real known folder.
        # Supply the fixture root only at the OS discovery boundary, not in the product.
        self.enterContext(patch("awqm.data_reset_quiescence._native_scope_root", return_value=self.root.resolve()))
    def call(self,fields,owner="fixture",allowed=True):
        def guard():
            if not allowed:raise ExportDenied("expired")
        return self.ops.dispatch({"source":PATH,"fields":fields},restore_owner=owner,authorize_restore=guard)
    def test_history_preview_and_cancel_do_not_mutate_anything(self):
        def files():return {str(p.relative_to(self.root)):p.read_bytes() for p in self.root.rglob("*") if p.is_file()}
        before=files()
        status,value=self.call({"action":"preview","mode":"history","backup":False})
        self.assertEqual(status,200)
        self.assertEqual(value["plan"]["file_count"],1)
        self.assertEqual(value["plan"]["reclaim_bytes"],7)
        self.assertTrue(value["plan"]["retained_file_count"])
        self.assertEqual(files(),before)
        self.assertEqual(self.call({"action":"cancel","receipt":value["receipt"]},owner="other")[0],409)
        self.assertEqual(self.call({"action":"cancel","receipt":value["receipt"]})[0],200)
        self.assertEqual(self.call({"action":"cancel","receipt":value["receipt"]})[0],409)
        self.assertEqual(files(),before)
    def test_windows_known_folder_mismatch_is_denied(self):
        with patch("awqm.data_reset_quiescence._is_windows", return_value=True), \
                patch("awqm.data_reset_quiescence._native_scope_root", return_value=self.root.parent / "other"):
            status, value = self.call({"action":"preview","mode":"history","backup":False})
        self.assertEqual((status,value),(409,{"error":"reset_local_scope_unavailable"}))
        self.assertEqual((self.root/"data"/"association.db").read_bytes(),b"history")

    def test_invalid_owner_scope_or_operation_is_denied(self):
        with self.assertRaises(ExportDenied):
            self.call({"action":"preview","mode":"full","backup":True},allowed=False)
        self.assertEqual(self.call({"action":"execute","receipt":"x"})[0],400)
        self.assertEqual(self.call({"action":"preview","mode":"full","backup":True,"path":"C:\\"})[0],400)
        self.ops.devices.handoff_pending=True
        self.assertEqual(self.call({"action":"preview","mode":"full","backup":True})[0],409)

    def configure_execution_fixture(self):
        from awqm.desktop_reset_handoff import DesktopResetHandoff
        self.enterContext(patch("awqm.data_reset_quiescence._is_windows", return_value=True))
        self.enterContext(patch("awqm.desktop_reset_handoff.current_sid", return_value="S-1-5-21-1"))
        self.ops.reset_handoff=DesktopResetHandoff()
        self.ops.devices.batch=None
        self.ops.devices._exception_probe=None
        self.ops.devices._ownership.return_value="idle"
        self.ops.diagnostics.status.return_value={"writer_active":False}

    @staticmethod
    def execute(data, *, mode="history", phrase="수집 이력 초기화", backup=False):
        return {"action":"execute","mode":mode,"backup":backup,"confirmation":phrase,
                "receipt":data["receipt"]}

    def test_real_loopback_cancel_stale_wrong_type_and_approved_one_use(self):
        import json
        from threading import Thread
        from urllib.error import HTTPError
        from urllib.request import Request,urlopen
        from awqm.desktop_web import desktop_server
        self.configure_execution_fixture()
        backend=self.enterContext(patch("awqm.windows_full_reset.run_windows_desktop_full_reset",
                                       return_value=Mock(status="completed")))
        self.enterContext(patch("awqm.windows_history_reset.run_windows_desktop_history_reset",
                                side_effect=AssertionError("wrong mode")))
        self.ops.devices.operations=self.ops
        with desktop_server(0,settings_token="fixture",devices=self.ops.devices) as server:
            thread=Thread(target=server.serve_forever,kwargs={"poll_interval":0.01})
            thread.start()
            try:
                origin=f"http://127.0.0.1:{server.server_port}"
                def call(fields, *, token="fixture"):
                    req=Request(origin+"/api/desktop/analysis",method="POST",
                        data=json.dumps({"source":PATH,"fields":{"payload":json.dumps(fields)}}).encode(),
                        headers={"Origin":origin,"X-AWQM-Settings":token,"Content-Type":"application/json"})
                    try:
                        with urlopen(req,timeout=5) as resp:
                            return resp.status,json.load(resp)
                    except HTTPError as exc:
                        with exc:
                            return exc.code,json.load(exc)
                request={"action":"preview","mode":"full","backup":False}
                status,pending=call(request)
                self.assertEqual(status,200)
                self.assertTrue(pending["can_queue"])
                good=lambda data:self.execute(data,mode="full",phrase="전체 초기화")
                self.assertEqual(call({**good(pending),"backup":0})[0],400)
                self.assertEqual(call({**good(pending),"confirmation":"수집 이력 초기화"})[0],400)
                self.assertEqual(call(good(pending),token="wrong")[0],403)
                self.assertEqual(call({"action":"cancel","receipt":pending["receipt"]})[0],200)
                self.assertEqual(call(good(pending))[0],409)
                _,stale=call(request)
                (self.root/"data"/"association.db").write_bytes(b"changed fixture")
                code,error=call(good(stale))
                self.assertEqual((code,error),(409,{"error":"reset_preview_changed"}))
                _,pending=call(request)
                self.assertEqual(call(good(pending))[0],202)
                self.assertEqual(call(good(pending))[0],409)
                self.assertEqual(call({"action":"cancel_pending","receipt":pending["receipt"]})[0],200)
                _,pending=call(request)
                self.assertEqual(call(good(pending))[0],202)
                backend.assert_not_called()  # no HTTP request performs a reset
            finally:
                server.shutdown()
                thread.join(timeout=3)
        self.ops.reset_handoff.explicit_exit()
        self.assertEqual(self.ops.reset_handoff.finish(drained=True),"completed")
        backend.assert_called_once()
        self.assertIsNone(self.ops.reset_handoff.finish(drained=True))
        self.assertFalse((self.root/".awqm-reset-pending.json").exists())

    def test_backup_or_unsupported_full_scope_never_queues(self):
        self.configure_execution_fixture()
        code,review=self.call({"action":"preview","mode":"full","backup":True})
        self.assertEqual(code,200)
        self.assertFalse(review["can_queue"])
        self.assertEqual(self.call(self.execute(review,mode="full",phrase="전체 초기화",
            backup=True)),(409,{"error":"reset_backup_not_verified"}))
        (self.root/"config").mkdir()
        (self.root/"config"/"service.json").write_bytes(b"unsupported fixture")
        code,review=self.call({"action":"preview","mode":"full","backup":False})
        self.assertEqual(code,200)
        self.assertFalse(review["can_queue"])
        self.assertEqual(self.call(self.execute(review,mode="full",phrase="전체 초기화")),
                         (409,{"error":"reset_plan_unavailable"}))
        self.assertFalse(self.ops.reset_handoff.needs_drained_exit())

    def test_memory_handoff_abandons_expired_or_undrained_without_backend(self):
        from awqm.desktop_reset_handoff import DesktopResetHandoff
        self.configure_execution_fixture()
        clock=[0.0]
        for case in ("expiry","no_explicit_exit","not_drained","abandoned"):
            self.ops.reset_handoff=DesktopResetHandoff(clock=lambda:clock[0])
            clock[0]=0.0
            _,pending=self.call({"action":"preview","mode":"history","backup":False})
            self.assertEqual(self.call(self.execute(pending))[0],202)
            if case!="no_explicit_exit":
                self.ops.reset_handoff.explicit_exit()
            if case=="expiry":
                clock[0]=180.0
            if case=="abandoned":
                self.ops.reset_handoff.abandon()
            with patch("awqm.windows_history_reset.run_windows_desktop_history_reset") as run:
                self.assertEqual(self.ops.reset_handoff.finish(drained=case!="not_drained"),
                                 None if case=="abandoned" else "not_started")
                run.assert_not_called()

    def test_cancel_and_cancel_pending_remain_available_during_service_transition(self):
        from awqm.desktop_reset_handoff import DesktopResetHandoff
        self.configure_execution_fixture()
        backend=self.enterContext(patch("awqm.windows_history_reset.run_windows_desktop_history_reset"))
        request={"action":"preview","mode":"history","backup":False}
        for service,handoff in (("running",False),("unknown",False),("stopped",True)):
            with self.subTest(service=service,handoff=handoff):
                self.ops.reset_handoff=DesktopResetHandoff()
                self.ops.devices.service_status=lambda:"stopped"
                self.ops.devices.handoff_pending=False
                _,queued=self.call(request)
                self.assertEqual(self.call(self.execute(queued))[0],202)
                _,preview=self.call(request)
                self.ops.devices.service_status=lambda:service
                self.ops.devices.handoff_pending=handoff
                for action,receipt in (("cancel",preview["receipt"]),("cancel_pending",queued["receipt"])):
                    revoke={"action":action,"receipt":receipt}
                    with self.assertRaises(ExportDenied):
                        self.call(revoke,allowed=False)
                    self.assertEqual(self.call(revoke,owner="other"),
                                     (409,{"error":"reset_preview_changed"}))
                    self.assertEqual(self.call({**revoke,"receipt":42}),
                                     (400,{"error":"invalid_reset_review"}))
                    self.assertEqual(self.call(revoke),(200,{"cancelled":True}))
                self.assertEqual(self.call(request),(409,{"error":"reset_local_scope_unavailable"}))
                self.assertEqual(self.call(self.execute(queued)),(409,{"error":"reset_local_scope_unavailable"}))
                self.ops.devices.service_status=lambda:"stopped"
                self.ops.devices.handoff_pending=False
                self.assertEqual(self.call(self.execute(preview)),(409,{"error":"reset_preview_changed"}))
                self.ops.reset_handoff.explicit_exit()
                self.assertIsNone(self.ops.reset_handoff.finish(drained=True))
                backend.assert_not_called()
                self.assertEqual((self.root/"data"/"association.db").read_bytes(),b"history")

    def test_post_gate_rejects_new_work_and_never_claims_a_busy_drain(self):
        from awqm.desktop_web import DesktopPostGate
        gate=DesktopPostGate()
        with gate.enter() as entered:
            self.assertTrue(entered)
            self.assertFalse(gate.drain(0))
            with gate.enter() as subsequent:
                self.assertFalse(subsequent)
        self.assertTrue(gate.drain(0))

    def test_interrupted_execution_does_not_retire_existing_startup_fence(self):
        from awqm.data_reset_fence import RecoveryRequired,require_startup_clear
        self.configure_execution_fixture()
        _,pending=self.call({"action":"preview","mode":"history","backup":False})
        self.assertEqual(self.call(self.execute(pending))[0],202)
        self.ops.reset_handoff.explicit_exit()
        marker=self.root/".awqm-reset-pending.json"
        def native_interrupted(*args,**kwargs):
            marker.write_bytes(b"synthetic interrupted fixture")
            raise RecoveryRequired()
        with patch("awqm.windows_history_reset.run_windows_desktop_history_reset",
                   side_effect=native_interrupted) as run:
            with self.assertRaises(RecoveryRequired):
                self.ops.reset_handoff.finish(drained=True)
            self.assertIsNone(self.ops.reset_handoff.finish(drained=True))
            run.assert_called_once()
        with self.assertRaises(RecoveryRequired):
            require_startup_clear(self.root)
        self.assertEqual(marker.read_bytes(),b"synthetic interrupted fixture")

    def test_retained_record_read_requires_owner_and_closed_idle_scope(self):
        from contextlib import closing
        from threading import RLock,Thread
        import json,sqlite3
        from urllib.error import HTTPError
        from urllib.request import Request,urlopen
        from awqm.desktop_web import desktop_server
        from awqm.collection_owner import local_collection_lease
        from awqm.data_reset_history import clear_core_hang_history
        from awqm.hang_store import HangStore
        from awqm.storage import Store
        from test_hang_store import AP,sample
        self.ops.devices.lock=RLock()
        self.ops.diagnostics._lock=RLock()
        self.ops.devices.batch=None
        self.ops.devices._exception_probe=None
        self.ops.devices._ownership.return_value="idle"
        self.ops.diagnostics.status.return_value={"writer_active":False}
        self.ops.devices.operations=self.ops
        core=self.root/"data"/"core.db"
        with closing(Store(core.parent,recover=False)) as store:
            hang=HangStore(store,clock=lambda:150)
            hang.record_observation(sample())
            hang.operator_action(dict(request_id="fixture-private-review",action_type="REPORT",ap_key=AP,
                                      symptom_type="DATA_STALL",note="private-canary",
                                      last_ok_step="private-command",action_utc=101),actor="private-actor")
        with closing(sqlite3.connect(core)) as db:
            db.execute("PRAGMA foreign_keys=ON")
            db.execute("BEGIN IMMEDIATE")
            clear_core_hang_history(db)
            db.commit()
            db.execute("PRAGMA wal_checkpoint(TRUNCATE)")
            db.execute("PRAGMA journal_mode=DELETE")
        before=core.read_bytes()
        with desktop_server(0,settings_token="fixture",devices=self.ops.devices) as server:
            thread=Thread(target=server.serve_forever,kwargs={"poll_interval":0.01})
            thread.start()
            try:
                origin=f"http://127.0.0.1:{server.server_port}"
                def call(fields, token="fixture"):
                    req=Request(origin+"/api/desktop/analysis",method="POST",
                        data=json.dumps({"source":PATH,"fields":{"payload":json.dumps(fields)}}).encode(),
                        headers={"Origin":origin,"X-AWQM-Settings":token,"Content-Type":"application/json"})
                    try:
                        with urlopen(req,timeout=5) as resp:
                            return resp.status,json.load(resp)
                    except HTTPError as exc:
                        with exc:
                            return exc.code,json.load(exc)
                action={"action":"retained_operator_records","group":"actions"}
                code,answer=call(action)
                self.assertEqual(code,200)
                self.assertEqual(answer,{"records":[{"kind":"hang_action","category":"REPORT","at":150}],"more":False})
                self.assertNotIn("private-",json.dumps(answer))
                self.assertEqual(call(action,"wrong")[0],403)
                self.assertEqual(call({**action,"file":"secrets/control-cred-desktop.json"})[0],400)
                self.ops.diagnostics.status.return_value={"writer_active":True}
                self.assertEqual(call(action)[0],409)
                self.ops.diagnostics.status.return_value={"writer_active":False}
                with local_collection_lease():
                    self.assertEqual(call(action)[0],409)
                self.assertEqual(call(action)[0],200)
                (self.root/".awqm-reset-pending.json").write_text("{}")
                self.assertEqual(call(action)[0],409)
            finally:
                server.shutdown()
                thread.join(timeout=3)
        self.assertEqual(core.read_bytes(),before)

class PostDrainResetReview(unittest.TestCase):
    def setUp(self):
        from awqm.desktop_reset_handoff import DesktopResetHandoff
        from awqm.data_reset import preview,Mode
        self.root=Path(self.enterContext(TemporaryDirectory()))/"AWQM"/"desktop"
        (self.root/"data").mkdir(parents=True)
        self.file=self.root/"data"/"association.db"
        self.file.write_bytes(b"original")
        self.sid="S-1-5-21-1"
        self.clock=[0.0]
        self.enterContext(patch("awqm.desktop_reset_handoff.current_sid",side_effect=lambda:self.sid))
        self.enterContext(patch("awqm.data_reset_quiescence._native_scope_root",return_value=self.root))
        self.enterContext(patch("awqm.data_reset_quiescence._desktop_scm_state",return_value="missing"))
        self.handoff=DesktopResetHandoff(clock=lambda:self.clock[0])
        self.before=preview(self.root,"desktop",Mode.FULL)
        self.assertTrue(self.handoff.queue(self.before,session="fixture",receipt="r"*32))
        self.handoff.explicit_exit()

    def test_post_drain_changed_inventory_requires_fresh_exact_confirmation(self):
        from awqm.data_reset import preview,Mode
        self.file.write_bytes(b"changed when fixture writer closed")
        fresh=preview(self.root,"desktop",Mode.FULL)
        approved=[]
        def reconfirm(old,new):
            approved.append((old,new))
            self.assertEqual(self.file.read_bytes(),b"changed when fixture writer closed")
            return True
        with patch("awqm.windows_full_reset.run_windows_desktop_full_reset",return_value=Mock(status="completed")) as run:
            self.assertEqual(self.handoff.finish(drained=True,reconfirm=reconfirm),"completed")
            run.assert_called_once()
            self.assertEqual(run.call_args.args[0],fresh)
        self.assertEqual(approved,[(self.before,fresh)])
        self.assertIsNone(self.handoff.finish(drained=True,reconfirm=reconfirm))

    def test_post_drain_cancel_preserves_changed_original(self):
        self.file.write_bytes(b"new synthetic state")
        with patch("awqm.windows_full_reset.run_windows_desktop_full_reset") as run:
            self.assertEqual(self.handoff.finish(drained=True,reconfirm=lambda *_:False),"not_started")
            run.assert_not_called()
        self.assertEqual(self.file.read_bytes(),b"new synthetic state")
        self.assertFalse((self.root/".awqm-reset-pending.json").exists())

    def test_change_during_reconfirmation_is_never_retried_or_deleted(self):
        self.file.write_bytes(b"changed before dialog")
        def reconfirm(*_):
            self.file.write_bytes(b"changed while dialog open")
            return True
        with patch("awqm.windows_full_reset.run_windows_desktop_full_reset") as run:
            self.assertEqual(self.handoff.finish(drained=True,reconfirm=reconfirm),"not_started")
            run.assert_not_called()
        self.assertEqual(self.file.read_bytes(),b"changed while dialog open")

    def test_unresolved_control_ledger_returns_safe_retry_notice_without_marker(self):
        from awqm.control_ledger import ControlRestoreBlocked
        with patch("awqm.windows_full_reset.run_windows_desktop_full_reset",
                   side_effect=ControlRestoreBlocked("settings_restore_control_recovery_required")):
            self.assertEqual(self.handoff.finish(drained=True), "control_pending")
        self.assertEqual(self.file.read_bytes(), b"original")
        self.assertFalse((self.root/".awqm-reset-pending.json").exists())

    def test_control_ledger_failure_after_marker_requires_recovery_not_retry(self):
        from awqm.control_ledger import ControlRestoreBlocked
        from awqm.data_reset_fence import RecoveryRequired
        marker=self.root/".awqm-reset-pending.json"
        def fail_after_marker(*args,**kwargs):
            marker.write_bytes(b"synthetic interrupted reset")
            raise ControlRestoreBlocked("settings_restore_control_recovery_required")
        with patch("awqm.windows_full_reset.run_windows_desktop_full_reset",side_effect=fail_after_marker):
            with self.assertRaises(RecoveryRequired):
                self.handoff.finish(drained=True)
        self.assertTrue(marker.exists())
        self.assertEqual(self.file.read_bytes(), b"original")

    def test_existing_interrupted_marker_stops_without_reconfirmation(self):
        from awqm.data_reset_fence import RecoveryRequired
        marker=self.root/".awqm-reset-pending.json"
        marker.write_bytes(b"untrusted marker")
        confirmation=Mock(return_value=True)
        with patch("awqm.windows_full_reset.run_windows_desktop_full_reset") as run:
            with self.assertRaises(RecoveryRequired):
                self.handoff.finish(drained=True,reconfirm=confirmation)
            confirmation.assert_not_called()
            run.assert_not_called()
        self.assertEqual(marker.read_bytes(),b"untrusted marker")

    def test_guard_drift_before_any_marker_can_offer_one_new_review(self):
        from awqm.data_reset import preview,Mode
        from awqm.data_reset_fence import ResetAdmissionFailure
        approvals=[];calls=[]
        def native(plan,*,backup,authorized):
            calls.append(plan)
            if len(calls)==1:
                self.file.write_bytes(b"late fixture drift under owner guard")
                raise ResetAdmissionFailure("guard_acquire","stale_inventory")
            self.assertEqual(plan,preview(self.root,"desktop",Mode.FULL))
            return Mock(status="completed")
        with patch("awqm.windows_full_reset.run_windows_desktop_full_reset",side_effect=native):
            self.assertEqual(self.handoff.finish(drained=True,reconfirm=lambda old,new:
                approvals.append((old,new)) or True),"completed")
        self.assertEqual(len(calls),2)
        self.assertEqual(approvals,[(calls[0],calls[1])])

    def test_repeated_guard_drift_never_offers_multiple_dialogs(self):
        from awqm.data_reset_fence import ResetAdmissionFailure
        confirmations=[];attempts=[]
        def native(plan,*,backup,authorized):
            attempts.append(plan)
            self.file.write_bytes(b"late drift"*len(attempts))
            raise ResetAdmissionFailure("guard_acquire","stale_inventory")
        with patch("awqm.windows_full_reset.run_windows_desktop_full_reset",side_effect=native):
            self.assertEqual(self.handoff.finish(drained=True,reconfirm=lambda *args:
                confirmations.append(args) or True),"not_started")
        self.assertEqual(len(attempts),2)
        self.assertEqual(len(confirmations),1)
        self.assertFalse((self.root/".awqm-reset-pending.json").exists())
