import tempfile,unittest,threading,json
from pathlib import Path
from types import SimpleNamespace
from awqm.manual_jobs import ManualReservations,ReservationRejected,load_manual_policy,COMMAND
from awqm.jobs import Jobs
from awqm.model import Radio
from awqm.storage import Store
from awqm.diagnostic_view import DiagnosticView
from awqm.live_clients import ClientApproval
from awqm.field_validation import Approval
from awqm.audit import AuditLog

class Worker:
    def __init__(self,clock):
        self.manual_detail=True;self.live_detail=True;self.jobs=Jobs();self.clock=clock
        self.client_approval=ClientApproval("tag",900,2000,False)
        self.field_approval=Approval("w1","192.0.2.1","model","8.10.0.24","key",900,2000,"tag")
        self.detail_disabled=set()
    def submit_detail(self,request,name,target,ttl=180,binding=None):
        return self.jobs.submit(request,name,target,self.clock(),ttl,binding=binding)

class ManualTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.addCleanup(self.temp.cleanup)
        p=Path(self.temp.name);self.t=[1000];self.clock=lambda:self.t[0]
        self.store=Store(p/"data",mode="diagnostic")
        self.radio=Radio("site:02:00:00:00:00:01:0","ap","DEMO-AP","w1","5GHz",44,1000,90,5,-94,source="aos8-cli-unvalidated")
        self.store.save(self.radio)
        self.view=DiagnosticView(self.store,self.clock)
        self.view.publish({},[(self.radio.radio_id,1000)],quality={self.radio.radio_id:{"observed_at":1000,"status":"PERSISTENT","score":50,"valid_until":2000}})
        self.token=self.view.token(self.radio.radio_id);self.worker=Worker(self.clock)
        self.audit=AuditLog(p/"audit.db",self.clock);self.stop=threading.Event()
        self.broker=ManualReservations(self.view,{"w1":self.worker},self.audit,self.stop,self.clock)
    def reserve(self,user="op",req="request-0000000001",token=None):
        return self.broker.reserve(user,self.broker.epoch,req,token or self.token)
    def test_receipt_idempotency_and_owned_cancel(self):
        a=self.reserve();self.assertEqual(a["status"],"queued")
        self.assertEqual(self.reserve()["receipt_id"],a["receipt_id"])
        self.assertEqual(len(self.worker.jobs.list(1000)),1)
        self.assertEqual(self.audit.summary()["events"],1)
        self.assertNotIn(self.radio.radio_id,json.dumps(a))
        self.assertFalse(self.broker.list("other")["rows"])
        with self.assertRaises(ReservationRejected):self.broker.cancel("other",self.broker.epoch,a["receipt_id"])
        result=self.broker.cancel("op",self.broker.epoch,a["receipt_id"])
        self.assertEqual(result["status"],"cancelled")
        self.assertEqual(self.reserve()["status"],"cancelled")
        with self.assertRaises(ReservationRejected):self.reserve(req="request-0000000002")
    def test_shared_and_running_not_cancelled(self):
        auto=self.worker.submit_detail("auto-fixture",COMMAND,"DEMO-AP")
        a=self.reserve();self.assertTrue(a["joined"])
        self.assertFalse(a["can_cancel"])
        self.assertEqual(a["job_id"],auto.job_id)
        self.assertIsNotNone(self.worker.jobs.get(auto.job_id).binding)
        self.assertEqual(self.broker.cancel("op",self.broker.epoch,a["receipt_id"])["status"],"queued")
        self.worker.jobs.start(auto.job_id,1001)
        self.assertEqual(self.reserve()["status"],"running")
        self.worker.jobs.finish(auto.job_id,"completed","field_validation_pending",1002)
        self.assertEqual(self.reserve()["status"],"completed")
    def test_stale_or_restart_no_job(self):
        with self.assertRaises(ReservationRejected):self.broker.reserve("op","bad","request-0000000001",self.token)
        self.t[0]=1030
        with self.assertRaises(ReservationRejected):self.reserve()
        self.assertFalse(self.worker.jobs.list(self.t[0]))
    def test_manual_priority_and_aging(self):
        q=Jobs()
        old=q.submit("auto-old",COMMAND,"AP1",100,ttl=300)
        young=q.submit("auto-young",COMMAND,"AP2",220)
        manual=q.submit("manual-new",COMMAND,"AP3",221)
        self.assertEqual([x.job_id for x in q.pending(222)],[old.job_id,manual.job_id,young.job_id])
    def test_policy_defaults_on_and_preserves_explicit_restrictions(self):
        with tempfile.TemporaryDirectory() as d:
            p=Path(d);(p/"config").mkdir();cfg=SimpleNamespace(root=p)
            self.assertTrue(load_manual_policy(cfg))
            f=p/"config/manual-detail.json"
            f.write_text('{"version":1,"enabled":false}')
            self.assertFalse(load_manual_policy(cfg))
            for malformed in ('{"version":1,"enabled":1,"authorized":true}',
                              '{"version":1,"enabled":false,"enabled":true,"authorized":true}'):
                f.write_text(malformed)
                with self.assertRaises(ValueError):load_manual_policy(cfg)
            f.write_text('{"version":1,"enabled":true}')
            self.assertTrue(load_manual_policy(cfg))
            f.write_text('{"version":1,"enabled":true,"authorized":false}')
            with self.assertRaises(ValueError):load_manual_policy(cfg)
            f.write_text('{"version":1,"enabled":true,"authorized":true}')
            self.assertTrue(load_manual_policy(cfg))

    def test_manual_binding_and_worker_permission(self):
        from awqm.worker import ControllerWorker
        from tools.fixtures.fixture_session import FixtureSession
        from awqm.aos8 import inventory
        from awqm.manual_jobs import bind_ap
        from unittest.mock import patch
        session=FixtureSession(1)
        session.responses["show version"]="ArubaOS (MODEL: Aruba7240XM), Version 8.10.0.24"
        a=Approval("w1","192.0.2.1","Aruba7240XM","8.10.0.24","fixture-key",900,2000,"tag")
        w=ControllerWorker("w1",lambda:session,self.clock,self.clock,mode="standard",enable_bss=True,
            field_approval=a,live_detail=True,client_approval=ClientApproval("tag",900,1900,False),manual_detail=True)
        with patch("awqm.worker.fingerprint",return_value="fixture-key"):
            for _ in range(7):self.assertEqual(w.tick().status,"success")
            mac=inventory(session.responses["show ap database long"])[0]["mac"]
            job=w.submit_detail("manual-fixture",COMMAND,"DEMO-AP-001",binding=bind_ap(mac))
            self.assertTrue(w._live_detail_allowed(job));self.assertTrue(w._detail_target(job))
            from dataclasses import replace
            self.assertFalse(w._detail_target(replace(job,binding="0"*64)))
            w.manual_detail=False
            self.assertFalse(w._live_detail_allowed(job))
            w.manual_detail=True
            self.assertEqual(w.tick().status,"success")
            self.assertEqual(w.jobs.get(job.job_id).status,"completed")
        w.close()
    def test_shared_manual_owner_cannot_cancel(self):
        a=self.reserve();b=self.reserve(user="op2")
        self.assertTrue(b["joined"])
        self.assertFalse(self.reserve()["can_cancel"])
        self.assertEqual(self.broker.cancel("op",self.broker.epoch,a["receipt_id"])["status"],"queued")

    def test_protected_restart_reissues_own_receipts_and_deduplicates_after_token_rotation(self):
        from awqm.durable_jobs import ProtectedJobs
        self.worker.jobs=ProtectedJobs(self.store,"w1",self.clock())
        self.broker=ManualReservations(self.view,{"w1":self.worker},self.audit,self.stop,self.clock)
        prior_epoch=self.broker.epoch
        receipt=self.reserve()
        shared=self.reserve(user="other")
        self.assertFalse(self.reserve()["can_cancel"])
        self.worker.jobs.start(receipt["job_id"],1001)
        self.worker.jobs=ProtectedJobs(self.store,"w1",1002)
        self.view=DiagnosticView(self.store,self.clock)
        self.view.publish({},[(self.radio.radio_id,1000)],quality={self.radio.radio_id:
            {"observed_at":1000,"status":"PERSISTENT","score":50,"valid_until":2000}})
        self.token=self.view.token(self.radio.radio_id)
        self.broker=ManualReservations(self.view,{"w1":self.worker},self.audit,self.stop,self.clock)
        with self.assertRaises(ReservationRejected):self.broker.reserve("op",prior_epoch,"request-0000000001",self.token)
        latest=self.reserve()
        self.assertEqual(latest["receipt_id"],receipt["receipt_id"])
        self.assertEqual(latest["reason"],"interrupted_outcome_unknown")
        self.assertIsNone(latest["ap_name"])
        self.assertEqual(self.broker.list("other")["rows"][0]["receipt_id"],shared["receipt_id"])
        self.assertFalse(self.broker.list("unrelated")["rows"])
        self.assertFalse(self.worker.jobs.pending(1002))
        with self.store._db(self.store.root/"core.db") as db:
            records=db.execute("SELECT request,receipt FROM protected_job_requests").fetchall()
            for raw in ["other","request-0000000001",self.radio.radio_id,self.token]:
                self.assertNotIn(raw,repr(records))
            data=json.loads(records[0][1])
            data["user"]=self.worker.jobs.ref("account","unrelated")
            db.execute("UPDATE protected_job_requests SET receipt=? WHERE request=?",(json.dumps(data),records[0][0]))
        with self.assertRaisesRegex(ValueError,"invalid protected receipt"):
            ProtectedJobs(self.store,"w1",1003)

    def test_core_backup_restores_only_retained_aliases_and_never_resends(self):
        from awqm.durable_jobs import ProtectedJobs
        from awqm.maintenance import verified_backup,restore_new
        root=Path(self.temp.name)
        q=ProtectedJobs(self.store,"w1",1000,history_limit=2)
        self.worker.jobs=q
        self.broker=ManualReservations(self.view,{"w1":self.worker},self.audit,self.stop,self.clock)
        old=self.reserve()
        q.cancel(old["job_id"],1001)
        queued=q.submit("auto-2",COMMAND,"AP2",1002)
        running=q.submit("auto-3",COMMAND,"AP3",1002)
        q.start(running.job_id,1003)
        self.assertEqual(self.broker.list("op")["total"],0)
        verified_backup(self.store,root/"backup")
        restore_new(root/"backup",root/"restored")
        restored=ProtectedJobs(Store(root/"restored",mode="diagnostic"),"w1",1004)
        self.assertFalse(restored.receipts)
        self.assertIsNone(restored.get(old["job_id"]))
        self.assertEqual(restored.get(queued.job_id).reason,"restart_context_lost")
        self.assertEqual(restored.get(running.job_id).reason,"interrupted_outcome_unknown")
        self.assertFalse(restored.pending(1004))

    def test_pause_requested_rejects_new_reservation(self):
        from tools.fixtures.https.operations import Operations
        ops=Operations(Path(self.temp.name)/"ops.db",("w1",),"fixture",clock=self.clock)
        self.broker.operations=ops
        ops.set("local:admin","all",True,0)
        with self.assertRaises(ReservationRejected):self.reserve()
        self.assertEqual(self.worker.jobs.list(self.t[0]),[])
