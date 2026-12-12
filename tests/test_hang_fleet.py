"""Reproducible synthetic 4+2 MD, 2,000 AP passive rule-to-SQLite qualification."""
from contextlib import closing
from dataclasses import replace
import json
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import time
import unittest

from awqm.hang_detection import CLIENT_DROP, MISSING, PassiveRules
from awqm.hang_observations import ACTIVE, ASSOC, AP, Frame
from awqm.service_config import HangPolicy
from awqm.storage import Store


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
                transactions, payload_count, max_ms = 0, 0, 0
                def dispatch(index, source, t, aps):
                    nonlocal transactions,payload_count,max_ms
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
                    max_ms = max(max_ms,(time.perf_counter()-t0)*1000)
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
                    pages=db.execute("PRAGMA page_count").fetchone()[0]
                    page_size=db.execute("PRAGMA page_size").fetchone()[0]
                print(json.dumps(dict(synthetic=True,aps=2000,mds=6,groups=[4,2],normal_incidents=0,
                      missing=24,common_incidents=1,independent_client_drops=1,
                      db_events=2,transactions=transactions,ap_updates=payload_count,extra_ssh=0,
                      elapsed_seconds=round(time.perf_counter()-started,3),max_batch_ms=round(max_ms,1),
                      sqlite_pages_bytes=pages*page_size),sort_keys=True))
            finally:
                store.close()
