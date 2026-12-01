import json
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import patch

from awqm import field_validation, live_clients
from awqm.aos8 import merge_radios
from awqm.durable_jobs import ProtectedJobs
from awqm.fixture_session import FixtureSession
from awqm.quality_ledger import QualityLedger
from awqm.service_runtime import configure_detail_jobs
from awqm.storage import Store
from awqm.worker import ControllerWorker


class ProtectedJobFlowTests(unittest.TestCase):
    def test_idle_base_poll_cleanup_does_not_wait_for_online_backup(self):
        with tempfile.TemporaryDirectory() as root:
            store=Store(root,mode="diagnostic")
            q=ProtectedJobs(store,"w1",1000)
            def idle_worker():
                q.purge_station(1001)
                return q.pending(1001)
            with ThreadPoolExecutor(max_workers=1) as pool:
                with store.lock:self.assertEqual(pool.submit(idle_worker).result(timeout=2),[])

    def test_fixture_poll_to_attested_selection_and_reloaded_receipt(self):
        with tempfile.TemporaryDirectory() as root:
            path=Path(root)
            (path/"config").mkdir()
            target=SimpleNamespace(id="w1",ip="192.0.2.1")
            cfg=SimpleNamespace(root=path,site="site",targets=[target])
            fingerprint="SHA256:"+"A"*43
            radio_record=dict(controller="w1",ip=target.ip,model="Aruba7240XM",firmware="8.10.0.24",
                host_key=fingerprint,approved_at=900,valid_until=1900,reviewed_by="fixture",
                checks=dict.fromkeys(field_validation.CHECKS,True))
            def write(name,contract,record):
                (path/"config"/name).write_text(json.dumps(dict(version=1,enabled=True,site="site",
                    contract=contract,controllers=[record])),encoding="utf-8")
            write("radio-validation.json",field_validation.CONTRACT,radio_record)
            approved=field_validation.load_approvals(cfg,1000)
            client_record=dict(controller="w1",radio_tag=approved["w1"].tag,approved_at=900,
                valid_until=1900,automatic=True,reviewed_by="fixture",checks=dict.fromkeys(live_clients.CHECKS,True))
            write("client-validation.json","aos8-client-table-v1",client_record)
            client=live_clients.load_client_approvals(cfg,approved,1000)
            planner=live_clients.LiveClients(client)
            store=Store(path/"data",mode="diagnostic")
            ledger=QualityLedger(store)
            session=FixtureSession(1)
            session.responses["show version"]="ArubaOS (MODEL: Aruba7240XM), Version 8.10.0.24"
            now=[1000]
            w=ControllerWorker("w1",lambda:session,lambda:now[0],lambda:now[0],mode="standard",
                enable_bss=True,field_approval=approved["w1"],live_detail=True,client_approval=client["w1"])
            self.addCleanup(w.close)
            configure_detail_jobs(cfg,[w],store,1000)
            with patch("awqm.worker.fingerprint",return_value=fingerprint):
                for at in (1000,1060,1120):
                    now[0]=at
                    while w.tick() is not None:pass
                    snapshot=w.snapshot()
                    radios,_=merge_radios([snapshot],"site")
                    store.save_batch(radios)
                    quality=ledger.evaluate(radios,[snapshot],at,{r.radio_id:at for r in radios})
                    planned=planner.plan(radios,[snapshot],quality,at,{"w1":w})
                    self.assertEqual(len(planned),int(at==1120))
                job=w.jobs.get(planned[0][1])
                self.assertTrue(w._live_detail_allowed(job))
                # A different RF epoch invalidates the exact Radio selected.
                planner.plan([replace(r,epoch="changed") for r in radios],[snapshot],quality,1120,{"w1":w})
                self.assertFalse(w._live_detail_allowed(job))
                planner.plan(radios,[snapshot],quality,1120,{"w1":w})
                self.assertEqual(w.tick().command,"show ap debug client-table")
                self.assertEqual(session.round,1)
            self.assertEqual(ProtectedJobs(store,"w1",1121).get(job.job_id).status,"completed")

    def test_concurrent_global_cap_and_failed_commit_roll_back_memory(self):
        with tempfile.TemporaryDirectory() as root:
            store=Store(root,mode="diagnostic")
            queues=[ProtectedJobs(store,str(i),1000) for i in range(6)]
            for q in queues:q.peers=queues
            barrier=threading.Barrier(len(queues))
            def submit(q):
                barrier.wait()
                for i in range(6):
                    try:q.submit(f"auto-{i}","show ap debug client-table",f"AP-{i}",1000)
                    except RuntimeError:pass
            with ThreadPoolExecutor(max_workers=len(queues)) as pool:list(pool.map(submit,queues))
            counts=[len(q.pending(1000)) for q in queues]
            self.assertEqual(sum(counts),20)
            self.assertLessEqual(max(counts),5)
            chosen=next(q for q in queues if q.pending(1000))
            job=chosen.pending(1000)[0]
            with patch.object(store,"_db",side_effect=sqlite3.OperationalError("write failed")):
                with self.assertRaises(sqlite3.OperationalError):chosen.start(job.job_id,1001)
            self.assertEqual(chosen.get(job.job_id).status,"queued")
            chosen.start(job.job_id,1001)
            from awqm.durable_jobs import JobJournalError
            with patch.object(store,"_db",side_effect=sqlite3.OperationalError("disk full")):
                with self.assertRaises(JobJournalError):chosen.finish(job.job_id,"completed","ok",1001)
            self.assertEqual(chosen.get(job.job_id).status,"running")
            chosen.acknowledge_outcomes()
            self.assertEqual(ProtectedJobs(store,chosen.scope,1002).get(job.job_id).status,"completed")

    def test_dispatch_rechecks_deadline_after_slow_running_commit(self):
        with tempfile.TemporaryDirectory() as root:
            store=Store(root,mode="diagnostic")
            now=[1000]
            w=ControllerWorker("w1",lambda:None,clock=lambda:now[0],wall=lambda:now[0],live_detail=True)
            configure_detail_jobs(None,[w],store,1000)
            w.detail_policy_current=lambda w,j: True
            w.schedule.protection.cpu(20,1000)
            job=w.submit_detail("auto-slow","show ap debug client-table","AP1",ttl=2)
            start=w.jobs.start
            def delayed_start(*args):
                result=start(*args)
                now[0]=1003
                return result
            with patch.object(w.jobs,"start",side_effect=delayed_start), \
                 patch.object(w,"_live_detail_allowed",return_value=True),patch.object(w,"_detail_target",return_value=True):
                self.assertIsNone(w._detail_tick())
            self.assertEqual(w.jobs.get(job.job_id).status,"expired")

    def test_individual_manual_group_member_and_fair_selection_after_restart(self):
        from awqm.ap_detail_target import binding_from_physical_id
        from awqm.selection import COMMAND, Selector

        with tempfile.TemporaryDirectory() as root:
            store = Store(root, mode="diagnostic")
            now = 1000
            w = ControllerWorker("w1", lambda: None, clock=lambda: now, wall=lambda: now, live_detail=True)
            self.addCleanup(w.close)
            configure_detail_jobs(None, [w], store, now)
            rows = [dict(controller="w1", source="attested-radio", status="PERSISTENT", open_incident=True,
                         complete=True, observed_at=now, ap_name=f"AP{i}", ap_id=f"site:02:00:00:00:00:{i:02x}",
                         score=30+i, context=f"{i:064x}", common_group=("incident1","incident2","incident3"))
                    for i in (1, 2, 3)]
            # Substitute only the local CPU/target gate. Use the production
            # worker admission, physical IDs, shared SQLite journal and restart.
            with patch.object(w, "admits_automatic_detail", return_value=True):
                planned = Selector(allow_attested=True, cooldown=180).plan(rows, now, {"w1": w})
                self.assertEqual([w.jobs.get(j).target for _, j in planned], ["AP1"])
                auto = planned[0][1]
                manual = w.jobs.submit("manual-individual", COMMAND, "AP2", now, 180,
                                       binding=binding_from_physical_id(rows[1]["ap_id"]), context=rows[1]["context"])
                self.assertEqual(w.jobs.pending(now)[0].job_id, manual.job_id)
                w.jobs.start(manual.job_id, now)
                now += 60
                configure_detail_jobs(None, [w], store, now)
                self.assertEqual(w.jobs.get(manual.job_id).reason, "interrupted_outcome_unknown")
                self.assertEqual(w.jobs.get(auto).reason, "restart_context_lost")
                updated = [dict(r, observed_at=now) for r in rows]
                planned = Selector(allow_attested=True, cooldown=180).plan(updated, now, {"w1": w})
                self.assertEqual([w.jobs.get(j).target for _, j in planned], ["AP3"])

    def test_abrupt_process_exit_never_replays_inflight_request(self):
        script="""import os,sys
from awqm.storage import Store
from awqm.durable_jobs import ProtectedJobs
q=ProtectedJobs(Store(sys.argv[1],mode='diagnostic'),'w1',1000)
j=q.submit('auto-1','show ap debug client-table','FixtureAP',1000)
q.start(j.job_id,1001)
os._exit(17)
"""
        with tempfile.TemporaryDirectory() as root:
            result=subprocess.run([sys.executable,"-c",script,root],cwd=Path(__file__).resolve().parents[1],timeout=20)
            self.assertEqual(result.returncode,17)
            queue=ProtectedJobs(Store(root,mode="diagnostic"),"w1",1002)
            self.assertEqual(queue.by_request("auto-1").reason,"interrupted_outcome_unknown")
            self.assertEqual(queue.pending(1002),[])
