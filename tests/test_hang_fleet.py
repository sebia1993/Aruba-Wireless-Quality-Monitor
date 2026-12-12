"""Reproducible synthetic 4+2 MD, 2,000 AP passive rule-to-SQLite qualification."""
from contextlib import closing
from dataclasses import replace
import json
from math import ceil
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import time
import unittest

from awqm.hang_detection import CLIENT_DROP, MISSING, PassiveRules
from awqm.hang_observations import ACTIVE, ASSOC, AP, Frame
from awqm.hang_optional import Approval, FailureEvidence, FailureRow, FailureTable, OptionalSlots
from awqm.scheduler import Protection
from awqm.service_config import HangPolicy
from awqm.storage import Store


def percentile(samples, fraction):
    """Nearest rank of observed samples, including all completed batches or jobs."""
    return sorted(samples)[ceil(len(samples)*fraction)-1]


def sqlite_page_bytes(db):
    return db.execute("PRAGMA page_count").fetchone()[0] * db.execute("PRAGMA page_size").fetchone()[0]


class HangFleetTests(unittest.TestCase):
    def test_cluster_grace_and_common_power_scope_in_full_fleet(self):
        owners = [f"192.0.2.{i}" for i in range(1,7)]
        sizes = (500,350,250,100,500,300)
        fleet, cursor = {}, 0
        for owner,n in zip(owners,sizes):
            fleet[owner] = {f"lab:02:00:00:00:{i//256:02x}:{i%256:02x}":
                            AP((("0","5GHz",44),),clients=10,name=f"demo-{i}") for i in range(cursor,cursor+n)}
            cursor += n
        with TemporaryDirectory() as tmp:
            store = Store(Path(tmp),recover=False)
            try:
                rules, policy = PassiveRules(), HangPolicy(enabled=True)
                transactions, payload_count = 0, 0
                batch_ms = []
                with closing(sqlite3.connect(store.root/"core.db")) as db:
                    before_bytes = sqlite_page_bytes(db)
                def dispatch(index, source, t, aps):
                    nonlocal transactions,payload_count
                    owner = owners[index]
                    group = owners[:4] if index < 4 else owners[4:]
                    frame = Frame(owner,owner+"-gen",source,f"{index}-{source}-{t}",10000+t,t,120,aps,True,
                                  tuple(o for o in group if o != owner))
                    t0 = time.perf_counter()
                    rows = rules.evaluate(frame,policy)
                    if rows:
                        store.hang.record_observations(rows)
                        transactions += 1
                        payload_count += len(rows)
                    batch_ms.append((time.perf_counter()-t0)*1000)
                    return rows
                started = time.perf_counter()
                for n in range(5):
                    for i,owner in enumerate(owners):
                        dispatch(i,ACTIVE,120*n+i,fleet[owner])
                        dispatch(i,ASSOC,120*n+i,fleet[owner])
                self.assertEqual(store.hang.list_incidents(),[])
                self.assertEqual(len(rules.baselines),2000)
                self.assertLessEqual(max(len(v.values) for v in rules.baselines.values()),5)
                missing = set(list(fleet[owners[0]])[:24])
                present = {k:v for k,v in fleet[owners[0]].items() if k not in missing}
                waiting = dispatch(0,ACTIVE,600,present)
                self.assertEqual(sum(r["evidence"].get("reason") == "PEER_POLL_PENDING" for r in waiting),24)
                dispatch(4,ACTIVE,605,fleet[owners[4]])
                dispatch(5,ACTIVE,606,fleet[owners[5]])
                self.assertEqual(store.hang.list_incidents(),[])
                # In a different 2-MD group, a valid H03 remains independent.
                other = dict(fleet[owners[5]])
                abnormal = next(iter(other))
                other[abnormal] = replace(other[abnormal],clients=2)
                dispatch(5,ASSOC,606,other)
                for i in (1,2,3):
                    rows=dispatch(i,ACTIVE,610+i,fleet[owners[i]])
                common=[r for r in rows if r["evidence"].get("reason")=="COMMON_WLC_IMPACT"]
                self.assertEqual({r["ap_key"] for r in common},missing)
                self.assertEqual({r["evidence"]["prior_service_aps"] for r in common},{500})
                self.assertEqual(sum(r.get("entry_reason")==MISSING for r in common),1)
                incidents=store.hang.list_incidents()
                self.assertEqual({r["entry_reason"] for r in incidents},{MISSING,CLIENT_DROP})
                self.assertEqual(len(incidents),2)
                self.assertEqual(len(rules.pending),0)
                self.assertEqual(len(rules.sources),12)
                self.assertEqual(len(rules.names),2000)
                self.assertEqual(len(rules.signals),1)
                with closing(sqlite3.connect(store.root/"core.db")) as db:
                    self.assertEqual(db.execute("SELECT COUNT(*) FROM hang_ap_state").fetchone()[0],2000)
                    self.assertEqual(db.execute("SELECT COUNT(*) FROM hang_events").fetchone()[0],2)
                    after_bytes=sqlite_page_bytes(db)
                self.assertEqual(len(batch_ms),67)
                self.assertGreater(after_bytes,before_bytes)
                print(json.dumps(dict(synthetic=True,aps=2000,mds=6,groups=[4,2],normal_incidents=0,
                      missing=24,common_incidents=1,independent_client_drops=1,
                      db_events=2,transactions=transactions,ap_updates=payload_count,extra_ssh=0,
                      elapsed_seconds=round(time.perf_counter()-started,3),max_batch_ms=round(max(batch_ms),1),
                      measured_batches=len(batch_ms),batch_p50_ms=round(percentile(batch_ms,.5),2),
                      batch_p95_ms=round(percentile(batch_ms,.95),2),sqlite_pages_before_bytes=before_bytes,
                      sqlite_pages_after_bytes=after_bytes,sqlite_pages_growth_bytes=after_bytes-before_bytes),
                      sort_keys=True))
            finally:
                store.close()

    def test_optional_bulk_dedupe_and_targeted_queue_wait_under_cpu_holds(self):
        owner, session = "192.0.2.1","synthetic-session"
        policy = HangPolicy(enabled=True,allow_bulk_assoc_failure=True,allow_targeted_detail=True)
        grant = Approval(owner,"synthetic-key","synthetic-build","synthetic-scope","revision",86400,
                         bulk=True,targeted=True,bulk_opt_in=True,target_opt_in=True,
                         bulk_syntax="show ap debug association-failure",
                         targeted_syntax="show ap debug association-failure")
        rows = [FailureRow(f"lab-ap-{i}","0",f"lab-bss-{i}",f"token-{i}","fixture","AP_TIMEOUT")
                for i in range(6)]
        live = {(r.ap,r.radio,r.bssid):True for r in rows}
        open_aps = set()
        slots, protection = OptionalSlots(), Protection()
        decoder = FailureEvidence(lambda *_:False,lambda *_:self.fail("unexpected demotion"))
        def ingest(now, records, target=None):
            sample = FailureTable(owner,session,grant.scope,str(now),10000+now,1,128,len(records),
                                  tuple(records),target=target)
            return decoder.ingest(grant,policy,(owner,grant.key),grant.build,sample,live,open_aps)

        new_cases, repeat_rows, deduped_rows = [], 0, 0
        for now in (0,60,120,180):
            protection.cpu(15,now)
            self.assertIsNotNone(slots.reserve_bulk(owner,now,protection,policy))
            events = ingest(now,rows if now else [])
            protection.account(now,now+1,True)
            if now in (120,180):
                repeat_rows += len(rows)
                deduped_rows += len(rows)-len(events)
            new_cases.extend(events)
        self.assertEqual(len(new_cases),6)
        self.assertEqual((repeat_rows,deduped_rows),(12,12))
        queued, duplicate_jobs = {}, 0
        for i,event in enumerate(new_cases):
            ap = event["ap_key"]
            open_aps.add(ap)
            queued[ap] = 241+i
            job = (f"incident-{i}",owner,ap,session,grant.binding(),queued[ap],"JOIN")
            self.assertTrue(slots.enqueue(*job,supported={"targeted_failure"}))
            if not slots.enqueue(*job,supported={"targeted_failure"}):
                duplicate_jobs += 1
        self.assertEqual(len(slots.queue[owner]),6)
        def reserve(now):
            return slots.reserve(owner,session,grant.binding(),now,protection,
                                 lambda job,step:job.ap in open_aps and step == "targeted_failure")
        holds = {}
        for now, label, cpu in ((250,"unknown",None),(260,"high",75)):
            if label == "high":
                protection.cpu(15,now-1)
            protection.cpu(cpu,now)
            self.assertIsNone(reserve(now))
            self.assertEqual(len(slots.queue[owner]),6)
            holds[label] = holds.get(label,0)+1
        waits = []
        for i in range(6):
            now = 271+60*i
            protection.cpu(15,now)
            admitted = reserve(now)
            self.assertIsNotNone(admitted)
            target, step, _ = admitted
            waits.append(now-queued.pop(target))
            self.assertEqual(step,"targeted_failure")
            self.assertEqual(ingest(now,[r for r in rows if r.ap==target],target),[])
            protection.account(now,now+1,True)
        self.assertFalse(queued)
        self.assertEqual(duplicate_jobs,6)
        self.assertEqual(waits,[30,89,148,207,266,325])
        print(json.dumps(dict(synthetic=True,segment="optional_A_B",clock="simulated_monotonic",
              bulk_slots=4,targeted_admissions=len(waits),queue_wait_p50_seconds=percentile(waits,.5),
              queue_wait_p95_seconds=percentile(waits,.95),cpu_held_slots=holds,
              repeat_failure_rows=repeat_rows,deduped_failure_rows=deduped_rows,
              deduped_investigation_jobs=duplicate_jobs),sort_keys=True))
