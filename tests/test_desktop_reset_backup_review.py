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
        self.root=Path(self.enterContext(TemporaryDirectory()))/"AWQM"/"desktop"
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
        plan=preview(self.root,"desktop",Mode.HISTORY)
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
        from threading import Thread
        from types import SimpleNamespace
        from unittest.mock import patch
        from awqm.desktop_operations import DesktopOperations
        from awqm.desktop_web import desktop_server

        devices=SimpleNamespace(closed=False,handoff_pending=False,service_status=lambda:"stopped",
                                profiles=SimpleNamespace(root=self.root),batch=None,
                                _exception_probe=None,_ownership=lambda:"idle")
        ops=devices.operations=DesktopOperations(devices,SimpleNamespace(
            status=lambda:{"writer_active":False}))
        def read_only_native(plan, destination, *, authorized):
            self.assertTrue(authorized())
            return replace(self.native,plan_signature=plan.signature,destination=destination)
        ops._reset_backup_review=DesktopResetBackupReview(probe=read_only_native)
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
        self.assertEqual((self.root/"data/radio_5m_202612.db").read_bytes(),b"fixture-only")
        self.assertFalse((self.root/".awqm-reset-pending.json").exists())
