import json,sqlite3,tempfile,unittest
from pathlib import Path
from dataclasses import replace
from unittest.mock import patch
from awqm.storage import Store,day_for,day_start,disk_level
from awqm.model import Radio

T=day_start("20261101")+3600
def row(t=T,u=90,epoch="1",**kw):
    return replace(Radio("r:0","r","DEMO","w1","5GHz",44,t,u,5,-94,2,source="aos8-cli-unvalidated",epoch=epoch),**kw)

class StorageLifecycle(unittest.TestCase):
    def test_snapshot_retains_exact_fields_hashes_and_fresh_rows_without_recursive_copy(self):
        from dataclasses import asdict
        from hashlib import sha256
        with tempfile.TemporaryDirectory() as root:
            with Store(root) as store:
                sample=row(client_count_basis="active_fallback")
                store.save(sample)
                with store._db(store.root/"core.db") as db:
                    payload,state=db.execute("SELECT payload,state FROM latest").fetchone()
                expected={**asdict(Radio(**json.loads(payload))),"score":None,
                          **json.loads(state),"client_count_basis":"active_fallback"}
                # The JSON decoder has already allocated a fresh row and its
                # data. A recursive dataclass copy adds no isolation here.
                with patch("awqm.storage.asdict",side_effect=AssertionError("redundant recursive copy")):
                    first=store.snapshot(radio_hashes_for={sample.radio_id})
                    self.assertEqual(first["radios"],[expected])
                    self.assertEqual(first["radio_hashes"],{sample.radio_id:sha256(payload.encode("utf-8")).digest()})
                    first["radios"][0]["ap_name"]="changed in caller"
                    second=store.snapshot(radio_hashes_for={sample.radio_id})
                    self.assertEqual(second["radios"],[expected])
                    self.assertEqual(second["pending_writes"],0)
                    self.assertEqual(second["events"],[])

    def test_batch_and_recovery(self):
        with tempfile.TemporaryDirectory() as root:
            s=Store(root)
            self.assertEqual(s.save_batch([row(T),row(T+60),row(T+120)]),3)
            self.assertFalse(s.snapshot()["radios"][0]["open_incident"])
            self.assertEqual(s.save_batch([row(T),row(T+120)]),0)
            # Simulate a stop after core staging, before any raw commit.
            payload=s._encode(row(T+180,u=25))
            with s._db(s.root/"core.db") as c:
                c.execute("INSERT INTO pending VALUES(?,?,?,?)",payload)
            s2=Store(root)
            self.assertEqual(s2.pending_count(),0)
            self.assertEqual(s2.snapshot()["radios"][0]["observed_at"],T+180)
            self.assertEqual(s2.snapshot()["radios"][0]["status"],"UNKNOWN")
            self.assertFalse(s2.save(row(T+180,u=25)))
    def test_replay_after_raw_commit(self):
        with tempfile.TemporaryDirectory() as root:
            s=Store(root)
            payload=s._encode(row())
            with s._db(s.root/"core.db") as c:
                c.execute("INSERT INTO pending VALUES(?,?,?,?)",payload)
            from awqm.storage import RAW_SCHEMA
            with s._db(s._raw_path(payload[3])) as c:
                c.execute(RAW_SCHEMA)
                c.execute("INSERT INTO radio_raw VALUES(?,?,?)",payload[:3])
            recovered=Store(root)
            self.assertEqual(recovered.pending_count(),0)
            self.assertEqual(len(recovered.history("r:0",T,T+1)),1)
            self.assertEqual(recovered.snapshot()["radios"][0]["observed_at"],T)
    def test_conflict_and_modes(self):
        with tempfile.TemporaryDirectory() as root:
            s=Store(root)
            s.save(row())
            with self.assertRaises(ValueError):s.save(row(u=22))
            for source in ("synthetic","unknown"):
                with self.assertRaises(ValueError):s.save(row(T+60,source=source))
            with self.assertRaises(ValueError):Store(root,mode="demo")
            self.assertEqual(s.pending_count(),0)

    def test_existing_demo_database_and_untrusted_pending_receipt_are_isolated(self):
        with tempfile.TemporaryDirectory() as root:
            s=Store(root)
            with s._db(s.root/"core.db") as c:
                c.execute("UPDATE metadata SET value='demo' WHERE key='mode'")
            with self.assertRaisesRegex(ValueError,"diagnostic database required"):
                Store(root)
            with s._db(s.root/"core.db") as c:
                self.assertEqual(c.execute("SELECT value FROM metadata WHERE key='mode'").fetchone(),("demo",))
        with tempfile.TemporaryDirectory() as root:
            s=Store(root)
            ident,at,payload,day=s._encode(row())
            data=json.loads(payload)
            data["source"]="synthetic"
            with s._db(s.root/"core.db") as c:
                c.execute("INSERT INTO pending VALUES(?,?,?,?)",(ident,at,json.dumps(data),day))
            with self.assertRaisesRegex(ValueError,"staged Radio provenance"):
                Store(root)
            self.assertEqual(s.pending_count(),1)
            self.assertFalse(s._raw_path(day).exists())

    def test_diagnostic_snapshot_and_history_withhold_legacy_fixture_rows(self):
        with tempfile.TemporaryDirectory() as root:
            s=Store(root)
            s.save(row())
            ident,at,payload,day=s._encode(row(T+60))
            mixed=json.loads(payload)
            mixed.update(source="synthetic",radio_id="legacy")
            with s._db(s.root/"core.db") as c:
                c.execute("CREATE TABLE transitions(radio_id TEXT,observed_at INTEGER,status TEXT)")
                c.execute("INSERT INTO transitions VALUES('legacy',?,'PERSISTENT')",(at,))
                c.execute("INSERT INTO latest VALUES('legacy',?,?,'{}')",(at,json.dumps(mixed)))
            with s._db(s._raw_path(day)) as raw:
                raw.execute("INSERT INTO radio_raw VALUES('legacy',?,?)",(at,json.dumps(mixed)))
            view=s.snapshot()
            self.assertEqual([r["radio_id"] for r in view["radios"]],[ident])
            self.assertEqual(view["events"],[])
            with self.assertRaisesRegex(ValueError,"invalid diagnostic history provenance"):
                s.history("legacy",T,T+120)
            self.assertEqual(len(s.history(ident,T,T+120)),1)
            with s._db(s.root/"core.db") as c:
                self.assertEqual(c.execute("SELECT COUNT(*) FROM transitions").fetchone(),(1,))
    def test_aggregate_and_late_arrival(self):
        with tempfile.TemporaryDirectory() as root:
            s=Store(root)
            s.save_batch([row(T,u=20),row(T+60,u=30),row(T+120,u=95),row(T+180,u=None)])
            end=day_start("20261102")
            self.assertEqual(s.aggregate_day("20261101",end),{"5m":4,"1h":4})
            data=s.history("r:0",T,T+300,"5m")
            self.assertEqual(len(data),1)
            a=data[0]
            self.assertEqual((a["observed"],a["valid"],a["risky"]),(4,3,1))
            self.assertEqual(a["utilization_max"],95)
            self.assertAlmostEqual(a["utilization_avg"],145/3)
            s.save(row(T+240,u=40,epoch="2"))
            self.assertEqual(s.history("r:0",T,T+300,"5m"),[])
            now=day_start("20261112")
            self.assertEqual(s.prune_raw(now,["20261101"]),[])
            s.aggregate_day("20261101",end)
            self.assertEqual(len(s.history("r:0",T,T+300,"1h")),2)
            self.assertEqual(s.prune_raw(now),[]) # no evidence approval
            self.assertEqual(s.prune_raw(now,["20261101"]),["20261101"])
            self.assertFalse((s.root/"radio_20261101.db").exists())
            with self.assertRaises(ValueError):s.save(row(T+250))
    def test_duplicate_replay_preserves_completed_aggregate(self):
        with tempfile.TemporaryDirectory() as root:
            s=Store(root,pending_limit=1)
            s.save(row(T,u=25))
            s.aggregate_day("20261101",day_start("20261102"))
            before=s.history("r:0",T,T+300,"5m")
            with s._db(s.root/"core.db") as c:
                manifest=c.execute("SELECT * FROM aggregate_manifest").fetchall()
            # Identical replay, including repeated keys, is a true no-op.
            self.assertEqual(s.save_batch([row(T,u=25),row(T,u=25)]),0)
            self.assertEqual(s.history("r:0",T,T+300,"5m"),before)
            with s._db(s.root/"core.db") as c:
                self.assertEqual(c.execute("SELECT * FROM aggregate_manifest").fetchall(),manifest)
            # One new sample plus one duplicate fits a one-row queue.
            self.assertEqual(s.save_batch([row(T,u=25),row(T+86400,u=30)]),1)
            self.assertEqual(s.history("r:0",T,T+300,"5m"),before)
            self.assertEqual(s.pending_count(),0)

    def test_mixed_duplicate_and_late_sample_invalidates_only_new_day(self):
        with tempfile.TemporaryDirectory() as root:
            s=Store(root)
            s.save_batch([row(T,u=20),row(T+86400,u=30)])
            s.aggregate_day("20261101",day_start("20261103"))
            s.aggregate_day("20261102",day_start("20261103"))
            before=s.history("r:0",T,T+300,"5m")
            self.assertEqual(s.save_batch([row(T,u=20),row(T+86460,u=40)]),1)
            self.assertEqual(s.history("r:0",T,T+300,"5m"),before)
            self.assertEqual(s.history("r:0",T+86400,T+86700,"5m"),[])
            s.aggregate_day("20261102",day_start("20261103"))
            data=s.history("r:0",T+86400,T+86700,"5m")
            self.assertEqual(data[0]["observed"],2)
            self.assertEqual(data[0]["utilization_avg"],35)

    def test_retry_pending_after_raw_commit_preserves_revision(self):
        from awqm.storage import RAW_SCHEMA
        with tempfile.TemporaryDirectory() as root:
            s=Store(root,pending_limit=1)
            payload=s._encode(row(T,u=20))
            # Simulate a crash after durable staging and raw commit, before
            # updating latest and clearing the pending receipt.
            with s._db(s.root/"core.db") as c:
                c.execute("INSERT INTO pending VALUES(?,?,?,?)",payload)
                c.execute("INSERT INTO aggregate_manifest(day,revision) VALUES(?,1)",(payload[3],))
            with s._db(s._raw_path(payload[3])) as c:
                c.execute(RAW_SCHEMA)
                c.execute("INSERT INTO radio_raw VALUES(?,?,?)",payload[:3])
            with self.assertRaises(ValueError):s.save(row(T,u=99))
            self.assertEqual(s.pending_count(),1)
            self.assertEqual(s.save_batch([row(T,u=20)]),1)
            self.assertEqual(s.pending_count(),0)
            self.assertEqual(s.snapshot()["radios"][0]["observed_at"],T)
            with s._db(s.root/"core.db") as c:
                self.assertEqual(c.execute("SELECT revision FROM aggregate_manifest").fetchone()[0],1)
            self.assertEqual(len(s.history("r:0",T,T+1)),1)

    def test_pending_conflict_and_limit_do_not_stage_partial_batch(self):
        with tempfile.TemporaryDirectory() as root:
            s=Store(root,pending_limit=1)
            payload=s._encode(row(T,u=20))
            with s._db(s.root/"core.db") as c:
                c.execute("INSERT INTO pending VALUES(?,?,?,?)",payload)
                c.execute("INSERT INTO aggregate_manifest(day,revision) VALUES(?,1)",(payload[3],))
            with self.assertRaises(ValueError):
                s.save_batch([row(T,u=90),row(T+86400)])
            with self.assertRaises(RuntimeError):
                s.save_batch([row(T,u=20),row(T+86400)])
            self.assertEqual(s.pending_count(),1)
            with s._db(s.root/"core.db") as c:
                self.assertEqual(c.execute("SELECT day,revision FROM aggregate_manifest").fetchall(),[(payload[3],1)])
            self.assertEqual(s.save_batch([row(T,u=20)]),1)
            self.assertEqual(s.pending_count(),0)

    def test_cycle_stages_all_radios_before_raw_commit_and_restarts(self):
        with tempfile.TemporaryDirectory() as root:
            s=Store(root)
            # Cross the old 1000-row staging boundary and midnight.
            rows=[row(T if i<1000 else T+86400,u=20,
                      radio_id=f"r{i}:0",ap_id=f"r{i}") for i in range(1001)]
            with patch.object(s,"recover",side_effect=OSError("fixture interrupted before raw")):
                with self.assertRaises(OSError):
                    s.save_cycle(rows)
            self.assertEqual(s.pending_count(),1001)
            self.assertEqual(s.snapshot()["radios"],[])
            self.assertFalse(list(s.root.glob("radio_*.db")))
            with s._db(s.root/"core.db") as c:
                self.assertEqual(c.execute("SELECT day,revision FROM aggregate_manifest ORDER BY day").fetchall(),
                                 [(day_for(T),1),(day_for(T+86400),1)])
            reopened=Store(root)
            self.assertEqual(reopened.pending_count(),0)
            self.assertEqual(len(reopened.snapshot()["radios"]),1001)
            self.assertEqual(len(reopened.history("r1000:0",T+86400,T+86401)),1)
            self.assertEqual(reopened.save_cycle(rows),0)
            with reopened._db(reopened.root/"core.db") as c:
                self.assertEqual(c.execute("SELECT day,revision FROM aggregate_manifest ORDER BY day").fetchall(),
                                 [(day_for(T),1),(day_for(T+86400),1)])

    def test_cycle_conflict_capacity_and_bounds_reject_before_staging(self):
        with tempfile.TemporaryDirectory() as root:
            s=Store(root,pending_limit=1000)
            rows=[row(T,u=20,radio_id=f"r{i}:0",ap_id=f"r{i}") for i in range(1001)]
            with self.assertRaisesRegex(ValueError,"maximum batch size 1000"):
                s.save_batch(rows)
            with self.assertRaisesRegex(RuntimeError,"durable queue limit"):
                s.save_cycle(rows)
            with self.assertRaisesRegex(ValueError,"conflicting batch sample"):
                s.save_cycle(rows+[replace(rows[0],utilization=90)])
            with self.assertRaisesRegex(ValueError,"maximum batch size 6000"):
                s.save_cycle(row(T,radio_id=f"r{i}:0",ap_id=f"r{i}") for i in range(6001))
            self.assertEqual(s.pending_count(),0)
            self.assertEqual(s.snapshot()["radios"],[])
            self.assertFalse(list(s.root.glob("radio_*.db")))
            with s._db(s.root/"core.db") as c:
                self.assertEqual(c.execute("SELECT COUNT(*) FROM aggregate_manifest").fetchone()[0],0)

    def test_backup(self):
        with tempfile.TemporaryDirectory() as root:
            p=Path(root);s=Store(p/"data");s.save(row())
            s.aggregate_day("20261101",day_start("20261102"))
            dest=s.backup(p/"backup")
            self.assertTrue((dest/"core.db").exists())
            self.assertTrue((dest/"radio_5m_202611.db").exists())
            self.assertFalse((dest/"radio_20261101.db").exists())
            self.assertFalse(json.loads((dest/"manifest.json").read_text())["include_raw"])
            c=sqlite3.connect(dest/"core.db")
            try:
                self.assertEqual(c.execute("PRAGMA quick_check").fetchone()[0],"ok")
            finally:c.close()
    def test_disk_levels(self):
        self.assertEqual(disk_level(4*10**9,100*10**9),"critical")
        self.assertEqual(disk_level(9*10**9,100*10**9),"limited")
        self.assertEqual(disk_level(15*10**9,100*10**9),"warning")
        self.assertEqual(disk_level(30*10**9,100*10**9),"normal")
