"""Partial external copies never become deletion authority."""
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock
from awqm.data_reset import Mode, StalePlan, preview
from awqm.data_reset_fence import RecoveryRequired
from awqm.desktop_reset_backup_review import DesktopResetBackupReview
from awqm.reset_backup_logical import review_reset_backup_coverage
from awqm.windows_reset_backup import (_approved_sources, _admit, _payload,
    WindowsResetBackupReceipt, WindowsResetBackupReview)

class ExplicitPartialBackup(TestCase):
    def setUp(self):
        self.root=Path(self.enterContext(TemporaryDirectory())).resolve()/'AWQM'/'desktop'
        for folder in ('data','secrets'):(self.root/folder).mkdir(parents=True,exist_ok=True)
        (self.root/'data/radio_5m_202612.db').write_bytes(b'fixture')
        (self.root/'data/core.db').write_bytes(b'not-exported')
        (self.root/'secrets/control-cred-desktop.json').write_bytes(b'never-exported')
        self.plan=preview(self.root,'desktop',Mode.FULL)
        self.coverage=review_reset_backup_coverage(self.plan)
        self.dest=self.root.parent.parent/'external'
        self.kw=dict(owner='session',reset_receipt='r'*32,authorized=lambda:True)

    def test_native_subset_is_explicit_and_bound_to_exact_coverage(self):
        with self.assertRaises(RecoveryRequired):_approved_sources(self.plan)
        expected=(('data/radio_5m_202612.db',7),)
        self.assertEqual(_approved_sources(self.plan,partial_coverage=self.coverage),expected)
        with self.assertRaises(RecoveryRequired):
            _approved_sources(self.plan,partial_coverage=replace(self.coverage,credentials=()))
        with self.assertRaises(RecoveryRequired):
            _approved_sources(self.plan,partial_coverage=replace(self.coverage,selected=self.coverage.selected+self.coverage.credentials))
        native=WindowsResetBackupReview(self.plan.signature,'S-1-5-21-1',(1,2),self.dest,(3,4),'f'*32,self.coverage)
        self.assertEqual(_admit(self.plan,native,lambda:True),expected)
        self.assertIn(b'partial-backup-only',_payload(native,(3,5),()))
        self.assertNotIn(b'control-cred',_payload(native,(3,5),()))

    def test_explicit_extra_ack_partial_copy_never_grants_reset(self):
        native=WindowsResetBackupReview(self.plan.signature,'S-1-5-21-1',(1,2),self.dest,(3,4),'f'*32,self.coverage)
        probe=Mock(return_value=native)
        writer=Mock(return_value=WindowsResetBackupReceipt(native,(3,5),(3,6),(('fixture',),)))
        controller=DesktopResetBackupReview(probe=probe,writer=writer)
        blocked=controller.review(self.plan,self.dest,**self.kw)
        self.assertFalse(blocked['destination_verified']);probe.assert_not_called()
        reviewed=controller.review(self.plan,self.dest,partial=True,**self.kw)
        self.assertTrue(reviewed['destination_verified']);self.assertFalse(reviewed['can_queue'])
        approval=dict(self.kw,backup_receipt=reviewed['backup_receipt'],acknowledged=True)
        with self.assertRaises(StalePlan):controller.queue_backup_only(self.plan,**approval)
        started=controller.queue_backup_only(self.plan,partial_acknowledged=True,**approval)
        controller._job_thread.join(2)
        status=controller.status('session',started['job'])
        self.assertEqual(status['state'],'verified_partial'); self.assertFalse(status['reset_queued'])
        with self.assertRaises(StalePlan):controller.take_verified_for_drained_handoff(self.plan,**self.kw,job=started['job'],final_confirmed=True)
        self.assertEqual((self.root/'secrets/control-cred-desktop.json').read_bytes(),b'never-exported')
        self.assertFalse((self.root/'.awqm-reset-pending.json').exists())

    def test_partial_receipt_cannot_be_serialized_as_complete_seal(self):
        from awqm.data_reset_journal import PendingReset
        from awqm.windows_reset_backup_seal import encode_windows_reset_backup_seal
        intent=PendingReset('a'*32,'desktop',Mode.FULL,(1,2),self.plan.signature,len(self.plan.purge_files),True,native=True)
        native=WindowsResetBackupReview(self.plan.signature,'S-1-5-21-1',(1,2),self.dest,(3,4),'f'*32,self.coverage)
        receipt=WindowsResetBackupReceipt(native,(3,5),(3,6),(('fixture',),))
        with self.assertRaises(RecoveryRequired):encode_windows_reset_backup_seal(self.plan,intent,receipt)

    def test_authenticated_loopback_extra_ack_and_final_execute_denial(self):
        self._http_extra_ack_and_final_execute_denial(Mode.FULL)

    def test_authenticated_history_projection_needs_both_omission_consents(self):
        self._http_extra_ack_and_final_execute_denial(Mode.HISTORY)

    def _http_extra_ack_and_final_execute_denial(self,mode):
        self.plan=preview(self.root,'desktop',mode)
        self.coverage=review_reset_backup_coverage(self.plan)
        label='전체 초기화' if mode is Mode.FULL else '수집 이력 초기화'
        import http.client
        import json
        from threading import RLock, Thread
        from types import SimpleNamespace
        from unittest.mock import patch
        from awqm.desktop_operations import DesktopOperations
        from awqm.desktop_web import desktop_server

        devices=SimpleNamespace(lock=RLock(),closed=False,handoff_pending=False,service_status=lambda:"stopped",
            profiles=SimpleNamespace(root=self.root),batch=None,_exception_probe=None,_ownership=lambda:"idle")
        ops=devices.operations=DesktopOperations(devices,SimpleNamespace(status=lambda:{"writer_active":False}))
        def probe(plan,destination,*,authorized,partial_coverage=None):
            self.assertTrue(authorized())
            return WindowsResetBackupReview(plan.signature,'S-1-5-21-1',(1,2),destination,(3,4),'f'*32,partial_coverage)
        writer=Mock(side_effect=lambda plan,review,*,authorized:
            WindowsResetBackupReceipt(review,(3,5),(3,6),tuple(('fixture',) for _ in self.coverage.selected)) if authorized() else None)
        ops._reset_backup_review=DesktopResetBackupReview(probe=probe,writer=writer)
        self.enterContext(patch("awqm.data_reset_quiescence._is_windows",return_value=True))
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
            finally:conn.close()
        code,previewed=call({"action":"preview","mode":mode.value,"backup":True})
        self.assertEqual(code,200)
        self.assertFalse(previewed.get("can_queue_verified_backup",False))
        base={"mode":mode.value,"receipt":previewed["receipt"]}
        review={**base,"action":"backup_destination_review","destination":r"D:\backup\outside"}
        self.assertFalse(call(review)[1]["destination_verified"])
        self.assertEqual(call({**review,"partial":True},token="bad")[0],403)
        code,value=call({**review,"partial":True})
        self.assertEqual(code,200,value)
        self.assertTrue(value["destination_verified"])
        create={**base,"action":"backup_create_only","backup_receipt":value["backup_receipt"],"acknowledged":True}
        self.assertEqual(call(create)[0],409);writer.assert_not_called()
        code,started=call({**create,"partial_acknowledged":True})
        self.assertEqual((code,started["reset_queued"]),(202,False))
        ops._reset_backup_review._job_thread.join(2)
        _,status=call({"action":"backup_only_status","job":started["job"]})
        self.assertEqual(status["state"],"verified_partial")
        self.assertEqual(call({**base,"action":"execute","backup":True,"backup_job":started["job"],
                               "confirmation":label})[0],409)
        self.assertEqual(call({**create,"partial_acknowledged":True})[0],409)
        writer.assert_called_once()
        self.assertFalse((self.root/".awqm-reset-pending.json").exists())
        from awqm.desktop_reset_handoff import DesktopResetHandoff
        final={**base,"action":"execute_partial","backup_job":started["job"],"confirmation":label,
               "final_omissions_confirmed":True,"omitted_count":self.coverage.omissions}
        self.assertEqual(call(final)[0],409) # native gate stays false by default
        ops.reset_handoff=DesktopResetHandoff(partial_enabled=True) # qualification fixture only
        self.enterContext(patch("awqm.desktop_reset_handoff.current_sid",return_value="S-1-5-21-1"))
        run=self.enterContext(patch("awqm.windows_partial_reset_coordinator.run_partial_reset_candidate",return_value=SimpleNamespace(status="completed")))
        ops._reset_backup_review._verify=Mock(side_effect=lambda plan,review,receipt,**kw:receipt)
        self.assertEqual(call({**final,"final_omissions_confirmed":False})[0],400)
        self.assertEqual(call({**final,"omitted_count":999})[0],409)
        self.assertEqual(call(final,token="bad")[0],403)
        self.assertEqual(call(final)[0],202)
        self.assertEqual(call(final)[0],409)
        run.assert_not_called()
        self.assertEqual(call({"action":"cancel_pending","receipt":base["receipt"]})[0],200)
        ops.reset_handoff.explicit_exit()
        self.assertIsNone(ops.reset_handoff.finish(drained=True))
        run.assert_not_called()
        self.assertFalse((self.root/".awqm-reset-pending.json").exists())

        # A new exact copy and a separate final acknowledgement are mandatory.
        ops.reset_handoff=DesktopResetHandoff(partial_enabled=True)
        _,new=call({"action":"preview","mode":mode.value,"backup":True})
        self.assertTrue(new["can_queue_verified_partial_backup"])
        self.assertFalse(new.get("can_queue_verified_backup",False))
        next_base={"mode":mode.value,"receipt":new["receipt"]}
        _,dest=call({**next_base,"action":"backup_destination_review","destination":r"D:\backup\outside","partial":True})
        code,job=call({**next_base,"action":"backup_create_only","backup_receipt":dest["backup_receipt"],"acknowledged":True,"partial_acknowledged":True})
        self.assertEqual(code,202)
        ops._reset_backup_review._job_thread.join(2)
        self.assertEqual(call({"action":"backup_only_status","job":job["job"]})[1]["state"],"verified_partial")
        run.assert_not_called()
        new_final={**final,**next_base,"backup_job":job["job"]}
        self.assertEqual(call(new_final)[0],202)
        run.assert_not_called()
        ops.reset_handoff.explicit_exit()
        self.assertEqual(ops.reset_handoff.finish(drained=True),"completed")
        self.assertIsNone(ops.reset_handoff.finish(drained=True))
        run.assert_called_once(); self.assertIs(type(run.call_args.args[1]),__import__("awqm.windows_partial_reset_seal",fromlist=["PartialResetPreparation"]).PartialResetPreparation)
        self.assertTrue(all((self.root/p).exists() for p in self.plan.purge_files))

    def test_one_use_private_partial_prearm_approval_cannot_be_replayed_or_used_for_v1(self):
        from awqm.windows_partial_reset_seal import PartialResetPreparation
        from awqm.windows_reset_backup import WindowsResetBackupReceipt
        native=WindowsResetBackupReview(self.plan.signature,'S-1-5-21-1',(1,2),self.dest,(3,4),'f'*32,self.coverage)
        receipt=WindowsResetBackupReceipt(native,(3,5),(3,6),(('fixture',),))
        controller=DesktopResetBackupReview(probe=Mock(return_value=native),
            writer=Mock(return_value=receipt),verify=Mock(return_value=receipt))
        reviewed=controller.review(self.plan,self.dest,partial=True,**self.kw)
        job=controller.queue_backup_only(self.plan,**self.kw,backup_receipt=reviewed['backup_receipt'],
                                         acknowledged=True,partial_acknowledged=True)['job']
        controller._job_thread.join(2)
        final=dict(self.kw,job=job,final_confirmed=True,final_omissions_confirmed=True)
        with self.assertRaises(StalePlan):
            controller.take_verified_for_drained_handoff(self.plan,**self.kw,job=job,final_confirmed=True)
        with self.assertRaises(StalePlan):
            controller.take_verified_partial_for_prearm(self.plan,**{**final,'owner':'foreign'})
        with self.assertRaises(StalePlan):
            controller.take_verified_partial_for_prearm(self.plan,**{**final,'final_omissions_confirmed':False})
        proof=controller.take_verified_partial_for_prearm(self.plan,**final)
        self.assertIs(type(proof),PartialResetPreparation)
        self.assertEqual(proof.receipt,receipt)
        with self.assertRaises(StalePlan):controller.take_verified_partial_for_prearm(self.plan,**final)
        self.assertFalse((self.root/'.awqm-reset-pending.json').exists())

    def test_history_review_only_projection_requires_partial_consent_even_without_omitted_files(self):
        plan=preview(self.root,'desktop',Mode.HISTORY)
        coverage=review_reset_backup_coverage(plan)
        self.assertIn('data/core.db',plan.mixed_databases)
        self.assertEqual((coverage.credentials,coverage.unsupported),((),()))
        native=WindowsResetBackupReview(plan.signature,'S-1-5-21-1',(1,2),self.dest,(3,4),'f'*32,coverage)
        probe=Mock(return_value=native)
        controller=DesktopResetBackupReview(probe=probe)
        before=(self.root/'data/core.db').read_bytes()
        self.assertFalse(controller.review(plan,self.dest,**self.kw)['destination_verified'])
        probe.assert_not_called()
        self.assertTrue(controller.review(plan,self.dest,partial=True,**self.kw)['destination_verified'])
        self.assertIn('data/core.db',dict(_approved_sources(plan,partial_coverage=coverage)))
        self.assertEqual((self.root/'data/core.db').read_bytes(),before)
        self.assertFalse((self.root/'.awqm-reset-pending.json').exists())
