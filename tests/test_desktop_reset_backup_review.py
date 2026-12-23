"""Exact, non-mutating backup destination and consent review with disposable files."""
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock

from awqm.data_reset import Mode, StalePlan, preview
from awqm.data_reset_fence import RecoveryRequired
from awqm.desktop_reset_backup_review import DesktopResetBackupReview, parse_local_destination
from awqm.windows_reset_backup import WindowsResetBackupReview


class DesktopResetBackupReviewTest(TestCase):
    def setUp(self):
        self.root=Path(self.enterContext(TemporaryDirectory())).resolve()/"AWQM"/"desktop"
        (self.root/"data").mkdir(parents=True)
        (self.root/"data/radio_5m_202612.db").write_bytes(b"fixture-only")
        self.plan=preview(self.root,"desktop",Mode.HISTORY)
        self.destination=Path(self.root.parent.parent/"external")
        self.native=WindowsResetBackupReview(self.plan.signature,"S-1-5-21-1",(1,2),
                                             self.destination,(3,4),"f"*32)
        self.probe=Mock(return_value=self.native)
        self.review=DesktopResetBackupReview(probe=self.probe)

    def test_windows_grammar_rejects_network_drive_relative_and_alias_segments(self):
        for path in ("C:relative",r"\\server\share\target",r"\\?\C:\external",
                     r"C:\out\..\folder",r"C:\out\name. ",r"C:\out\file:stream",
                     r"C:\CON\name","C:\\",r"C:\out\.\folder"," C:\\outside"):
            with self.subTest(path=path),self.assertRaises(RecoveryRequired):
                parse_local_destination(path)
        self.assertEqual(str(parse_local_destination(r"D:\보관 폴더\AWQM")),
                         r"D:\보관 폴더\AWQM")

    def test_exact_one_use_confirmation_never_causes_mutation(self):
        outcome=self.review.review(self.plan,self.destination,owner="session1",
            reset_receipt="r"*32,authorized=lambda:True)
        self.assertTrue(outcome["destination_verified"])
        self.assertFalse(outcome["can_queue"])
        self.assertNotIn(str(self.destination),str(outcome))
        self.probe.assert_called_once()
        kwargs=dict(owner="session1",reset_receipt="r"*32,backup_receipt=outcome["backup_receipt"],
                    acknowledged=True,authorized=lambda:True)
        with self.assertRaises(StalePlan):
            self.review.acknowledge(self.plan,**{**kwargs,"owner":"other"})
        with self.assertRaises(StalePlan):
            self.review.acknowledge(replace(self.plan,signature="b"*64),**kwargs)
        self.assertEqual(self.review.acknowledge(self.plan,**kwargs),
                         {"state":"approved_not_queued","can_queue":False})
        with self.assertRaises(StalePlan):
            self.review.acknowledge(self.plan,**kwargs)
        self.assertFalse(self.destination.exists())
        self.assertEqual((self.root/"data/radio_5m_202612.db").read_bytes(),b"fixture-only")

    def test_unsupported_scope_no_destination_access_and_cancel_revokes(self):
        (self.root/"data/core.db").touch()
        plan=preview(self.root,"desktop",Mode.FULL)
        outcome=self.review.review(plan,self.destination,owner="one",reset_receipt="r"*32,
                                   authorized=lambda:True)
        self.assertFalse(outcome["destination_verified"])
        self.assertEqual(outcome["coverage"]["excluded_unsupported"],1)
        self.probe.assert_not_called()
        outcome=self.review.review(self.plan,self.destination,owner="one",reset_receipt="p"*32,
                                   authorized=lambda:True)
        self.assertFalse(self.review.cancel("other","p"*32))
        self.assertTrue(self.review.cancel("one","p"*32))
        with self.assertRaises(StalePlan):
            self.review.acknowledge(self.plan,owner="one",reset_receipt="p"*32,
                backup_receipt=outcome["backup_receipt"],acknowledged=True,authorized=lambda:True)

    def test_actual_loopback_complete_coverage_destination_and_one_use_no_reset(self):
        import http.client
        import json
        from threading import RLock, Thread
        from types import SimpleNamespace
        from unittest.mock import patch
        from awqm.desktop_operations import DesktopOperations
        from awqm.desktop_web import desktop_server

        devices=SimpleNamespace(lock=RLock(),closed=False,handoff_pending=False,service_status=lambda:"stopped",
                                profiles=SimpleNamespace(root=self.root),batch=None,
                                _exception_probe=None,_ownership=lambda:"idle")
        ops=devices.operations=DesktopOperations(devices,SimpleNamespace(
            status=lambda:{"writer_active":False}))
        def read_only_native(plan, destination, *, authorized):
            self.assertTrue(authorized())
            return replace(self.native,plan_signature=plan.signature,destination=destination)
        from awqm.windows_reset_backup import WindowsResetBackupReceipt
        copies=Mock(side_effect=lambda plan,native,*,authorized:
            WindowsResetBackupReceipt(native,(3,5),(3,6),(("fixture",),)) if authorized() else None)
        ops._reset_backup_review=DesktopResetBackupReview(probe=read_only_native,writer=copies)
        windows=self.enterContext(patch("awqm.data_reset_quiescence._is_windows",return_value=True))
        self.assertTrue(windows())
        self.enterContext(patch("awqm.data_reset_quiescence._native_scope_root",return_value=self.root.resolve()))
        srv=self.enterContext(desktop_server(0,settings_token="fixture",devices=devices))
        thread=Thread(target=srv.serve_forever,daemon=True);thread.start()
        self.addCleanup(thread.join,5);self.addCleanup(srv.shutdown)
        port=srv.server_port

        def call(fields,token="fixture"):
            conn=http.client.HTTPConnection("127.0.0.1",port,timeout=5)
            try:
                conn.request("POST","/api/desktop/analysis",body=json.dumps({
                    "source":"/api/operations/data-reset-review","fields":{"payload":json.dumps(fields)}}),
                    headers={"Content-Type":"application/json","X-AWQM-Settings":token,
                             "Origin":f"http://127.0.0.1:{port}"})
                rep=conn.getresponse()
                return rep.status,json.loads(rep.read())
            finally:
                conn.close()

        code, previewed=call({"action":"preview","mode":"history","backup":True})
        self.assertEqual(code,200)
        self.assertEqual(previewed["backup_coverage"]["included_radio"],1)
        base={"mode":"history","receipt":previewed["receipt"]}
        review={**base,"action":"backup_destination_review","destination":r"D:\backup\outside"}
        self.assertEqual(call(review,token="bad")[0],403)
        self.assertEqual(call({**review,"destination":r"\\server\share\outside"})[0],409)
        status,value=call(review)
        self.assertEqual(status,200,value)
        self.assertTrue(value["destination_verified"])
        self.assertNotIn(review["destination"],str(value))
        acknowledge={**base,"action":"backup_acknowledge","backup_receipt":value["backup_receipt"],
                     "acknowledged":True}
        self.assertEqual(call(acknowledge),(200,{"state":"approved_not_queued","can_queue":False}))
        self.assertEqual(call(acknowledge)[0],409)
        self.assertEqual(call({**base,"action":"execute","backup":True,
                               "confirmation":"수집 이력 초기화"})[0],409)
        self.assertEqual(call({**acknowledge,"action":"backup_create_only"})[0],409)
        _,again=call(review)
        create={**acknowledge,"action":"backup_create_only","backup_receipt":again["backup_receipt"]}
        code,started=call(create)
        self.assertEqual((code,started["reset_queued"]),(202,False))
        job={"action":"backup_only_status","job":started["job"]}
        ops._reset_backup_review._job_thread.join(2)
        self.assertEqual(call(job),(200,{"state":"verified","reset_queued":False,
                                       "snapshot_folder":"AWQM-reset-"+"f"*32}))
        self.assertEqual(call(job,token="bad")[0],403)
        self.assertEqual(call({**base,"action":"execute","backup":True,
                               "confirmation":"수집 이력 초기화"})[0],409)
        self.assertEqual(call(create)[0],409)
        copies.assert_called_once()
        self.assertEqual((self.root/"data/radio_5m_202612.db").read_bytes(),b"fixture-only")
        self.assertFalse((self.root/".awqm-reset-pending.json").exists())

        # Explicit test opt-in only. The release default was exercised above.
        from awqm.desktop_reset_handoff import DesktopResetHandoff
        retained = self.root/"data/radio_5m_202612.db"
        sid = self.enterContext(patch("awqm.desktop_reset_handoff.current_sid",return_value=self.native.owner))
        runner = self.enterContext(patch("awqm.windows_history_reset.run_windows_desktop_backed_history_reset"))
        runner.side_effect = lambda plan,receipt,*,authorized: SimpleNamespace(
            status="completed" if authorized() and receipt.review.owner==sid.return_value
            and receipt.review.plan_signature==plan.signature else "unconfirmed")
        verify = Mock(side_effect=AssertionError("native re-open must not run while listener owns runtime"))
        ops._reset_backup_review._verify=verify

        def queue_candidate():
            handoff = ops.reset_handoff = DesktopResetHandoff(backed_enabled=True)
            status,p = call({"action":"preview","mode":"history","backup":True})
            self.assertEqual(status,200)
            self.assertTrue(p["can_queue_verified_backup"])
            self.assertFalse(p["can_queue"])
            fields = {"mode":"history","receipt":p["receipt"]}
            status,d = call({**fields,"action":"backup_destination_review","destination":r"D:\backup\outside"})
            self.assertEqual(status,200)
            status,job = call({**fields,"action":"backup_create_only","backup_receipt":d["backup_receipt"],
                               "acknowledged":True})
            self.assertEqual(status,202)
            ops._reset_backup_review._job_thread.join(2)
            self.assertEqual(call({"action":"backup_only_status","job":job["job"]})[1]["state"],"verified")
            final = {**fields,"action":"execute","backup":True,"confirmation":"수집 이력 초기화",
                     "backup_job":job["job"]}
            self.assertEqual(call(final,token="unapproved")[0],403)
            self.assertEqual(call(final)[0],202)
            self.assertEqual(call(final)[0],409)
            self.assertEqual(retained.read_bytes(),b"fixture-only")
            self.assertFalse((self.root/".awqm-reset-pending.json").exists())
            return handoff, fields

        canceled, fields = queue_candidate()
        self.assertEqual(call({"action":"cancel_pending","receipt":fields["receipt"]}),(200,{"cancelled":True}))
        canceled.explicit_exit()
        self.assertIsNone(canceled.finish(drained=True))
        undrained, _ = queue_candidate()
        undrained.explicit_exit()
        self.assertEqual(undrained.finish(drained=False),"not_started")
        drained, _ = queue_candidate()
        runner.assert_not_called()
        verify.assert_not_called()
        drained.explicit_exit()
        self.assertEqual(drained.finish(drained=True),"completed")
        self.assertIsNone(drained.finish(drained=True))
        runner.assert_called_once()
        self.assertEqual(retained.read_bytes(),b"fixture-only")

    def test_separate_backup_job_starts_once_and_cannot_mark_a_reset_queued(self):
        from threading import Event
        from awqm.windows_reset_backup import WindowsResetBackupReceipt
        started, release, done=Event(),Event(),Event()
        writes=[]
        def copy(plan,native,*,authorized):
            writes.append((plan,native))
            self.assertTrue(authorized())
            started.set()
            release.wait(2)
            done.set()
            return WindowsResetBackupReceipt(native,(3,5),(3,6),(("fixture",),))
        self.review=DesktopResetBackupReview(probe=self.probe,writer=copy)
        outcome=self.review.review(self.plan,self.destination,owner="one",reset_receipt="p"*32,
                                   authorized=lambda:True)
        keys=dict(owner="one",reset_receipt="p"*32,backup_receipt=outcome["backup_receipt"],
                  acknowledged=True,authorized=lambda:True)
        with self.assertRaises(StalePlan):
            self.review.queue_backup_only(self.plan,**{**keys,"acknowledged":False})
        job=self.review.queue_backup_only(self.plan,**keys)
        self.assertTrue(started.wait(2))
        self.assertEqual(self.review.status("one",job["job"])["state"],"running")
        with self.assertRaises(StalePlan):
            self.review.queue_backup_only(self.plan,**keys)
        with self.assertRaises(StalePlan):
            self.review.status("other",job["job"])
        release.set()
        self.assertTrue(done.wait(2))
        self.review._job_thread.join(2)
        self.assertEqual(self.review.status("one",job["job"]),{
            "state":"verified","reset_queued":False,"snapshot_folder":"AWQM-reset-"+"f"*32})
        self.assertEqual(len(writes),1)
        self.assertFalse((self.root/".awqm-reset-pending.json").exists())

    def test_private_success_is_exact_one_use_and_reverified_without_reset(self):
        from awqm.windows_reset_backup import WindowsResetBackupReceipt
        receipt=WindowsResetBackupReceipt(self.native,(3,5),(3,6),(("fixture",),))
        clock=[100]
        verify=Mock(return_value=receipt)
        review=DesktopResetBackupReview(probe=self.probe,writer=Mock(return_value=receipt),
                                        verify=verify,clock=lambda:clock[0])
        def confirmed():
            offer=review.review(self.plan,self.destination,owner="one",reset_receipt="p"*32,
                                authorized=lambda:True)
            job=review.queue_backup_only(self.plan,owner="one",reset_receipt="p"*32,
                backup_receipt=offer["backup_receipt"],acknowledged=True,authorized=lambda:True)
            review._job_thread.join(2)
            return dict(owner="one",reset_receipt="p"*32,job=job["job"],
                        final_confirmed=True,authorized=lambda:True)
        keys=confirmed()
        for changes in ({"owner":"other"},{"reset_receipt":"q"*32},{"job":"x"*32},
                        {"final_confirmed":False},{"authorized":lambda:False}):
            with self.subTest(changes=tuple(changes)), self.assertRaises(StalePlan):
                review.consume_verified_backup(self.plan,**{**keys,**changes})
        with self.assertRaises(StalePlan):
            review.consume_verified_backup(replace(self.plan,signature="c"*64),**keys)
        verify.assert_not_called()
        verify.side_effect=RecoveryRequired()
        with self.assertRaises(RecoveryRequired):
            review.consume_verified_backup(self.plan,**keys)
        with self.assertRaises(StalePlan):
            review.consume_verified_backup(self.plan,**keys)
        verify.side_effect=None
        keys=confirmed()
        self.assertIs(review.consume_verified_backup(self.plan,**keys),receipt)
        verify.assert_called_with(self.plan,self.native,receipt,authorized=keys["authorized"])
        with self.assertRaises(StalePlan):
            review.consume_verified_backup(self.plan,**keys)
        keys=confirmed()
        self.assertTrue(review.cancel("one","p"*32))
        with self.assertRaises(StalePlan):
            review.consume_verified_backup(self.plan,**keys)
        keys=confirmed()
        clock[0]+=90
        with self.assertRaises(StalePlan):
            review.consume_verified_backup(self.plan,**keys)
        self.assertEqual((self.root/"data/radio_5m_202612.db").read_bytes(),b"fixture-only")
        self.assertFalse((self.root/".awqm-reset-pending.json").exists())

    def test_backup_worker_failure_sanitized_no_retry(self):
        def fail(*args,**kwargs):
            raise OSError("fixture sensitive path")
        self.review=DesktopResetBackupReview(probe=self.probe,writer=fail)
        reviewed=self.review.review(self.plan,self.destination,owner="one",reset_receipt="p"*32,
                                    authorized=lambda:True)
        job=self.review.queue_backup_only(self.plan,owner="one",reset_receipt="p"*32,
            backup_receipt=reviewed["backup_receipt"],acknowledged=True,authorized=lambda:True)
        self.review._job_thread.join(2)
        self.assertEqual(self.review.status("one",job["job"]),{"state":"failed","reset_queued":False})

    def test_mid_run_revocation_cannot_publish_success_to_operator(self):
        from threading import Event
        from awqm.windows_reset_backup import WindowsResetBackupReceipt
        entered, release=Event(),Event()
        permitted=[True]
        def copy(plan,native,*,authorized):
            entered.set()
            release.wait(2)
            self.assertFalse(authorized())
            return WindowsResetBackupReceipt(native,(3,5),(3,6),(("fixture",),))
        self.review=DesktopResetBackupReview(probe=self.probe,writer=copy)
        approval=self.review.review(self.plan,self.destination,owner="one",reset_receipt="p"*32,
                                    authorized=lambda:permitted[0])
        queued=self.review.queue_backup_only(self.plan,owner="one",reset_receipt="p"*32,
            backup_receipt=approval["backup_receipt"],acknowledged=True,authorized=lambda:permitted[0])
        self.assertTrue(entered.wait(2))
        permitted[0]=False;release.set()
        self.review._job_thread.join(2)
        self.assertEqual(self.review.status("one",queued["job"]),{"state":"failed","reset_queued":False})
