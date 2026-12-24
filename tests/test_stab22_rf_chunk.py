"""Store.save_cycle to actual V15 recovery hook; independent AP count."""
import tempfile
from pathlib import Path
import unittest
from awqm.model import Radio
from awqm.storage import Store
from awqm.v15_api import V15Services
DAY = 1798038000  # 2026-12-24 00:00 KST

class ChunkRFTests(unittest.TestCase):
    def run_case(self,n,spread):
        at=DAY+9*3600+60
        count=n//3
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            store=Store(root/"data",mode="diagnostic")
            svc=V15Services(root,store.root,clock=lambda:DAY+10*3600)
            self.addCleanup(store.close)
            self.addCleanup(svc.close)
            rows=[]
            for i in range(n):
                ap=f"fixture:02:00:00:{i//65536:02x}:{i//256%256:02x}:{i%256:02x}"
                risky=(i%3==0 and i//3<count) if spread else i>=n-count
                rows.append(Radio(ap+":0",ap,"AP-%04d"%i,"WLC-1","5GHz",44,at,
                                  80 if risky else 20,5,-94,10,source="aos8-cli-unvalidated"))
            store.on_radio_recovered=svc.ingest_radios
            self.assertEqual(store.save_cycle(rows),n)
            self.assertEqual(store.save_cycle(rows),0)
            h=svc.query_hourly_rf({"day_start":DAY,"band":"5GHz","controller":"WLC-1"})["hours"][9]
            peak=h["simultaneous_peak"]
            print("RF-CHUNK",n,spread,"expect",count,n,100*count/n,"actual",peak,flush=True)
            self.assertEqual(h["zone"]["N"],n)
            self.assertEqual(h["zone"]["V"],n)
            self.assertEqual(peak["status"],"ok")
            self.assertEqual((peak["risky_aps"],peak["evaluable_aps"]),(count,n))
            self.assertAlmostEqual(peak["ratio_pct"],100*count/n)
            svc.close();store.close()

    def test_boundary(self):
        for n in (999,1000,1001,1500,4000,6000):
            for spread in (False,True):
                with self.subTest(n=n,spread=spread): self.run_case(n,spread)

    def test_mixed_radio_bands_maintenance_and_timestamps(self):
        from dataclasses import replace
        from contextlib import closing
        import sqlite3
        from awqm.controller_maintenance import PersistentMaintenanceStore
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp); store=Store(root/"data",mode="diagnostic")
            svc=V15Services(root,store.root,clock=lambda:DAY+10*3600)
            self.addCleanup(store.close); self.addCleanup(svc.close)
            stamp=DAY+9*3600+60
            maintenance=PersistentMaintenanceStore(root)
            maintenance.save_entry("Maintenance",{"start_utc":stamp-10,"end_utc":stamp+600})
            rows=[]
            for i in range(1001):
                ap=f"fixture:02:00:00:{i//65536:02x}:{i//256%256:02x}:{i%256:02x}"
                rows.append(Radio(ap+":0",ap,"AP-%04d"%i,"WLC-1","5GHz",44,stamp,
                                  80 if i==0 else 20,5,-94,10,source="aos8-cli-unvalidated"))
            rows.extend([replace(rows[0],radio_id=rows[0].ap_id+":1",utilization=80),
                         replace(rows[0],radio_id=rows[0].ap_id+":2",band="2.4GHz",utilization=20),
                         replace(rows[-1],radio_id="zz-maint:0",ap_id="fixture:02:00:00:ff:ff:ff",controller="Maintenance",utilization=80),
                         replace(rows[0],observed_at=stamp+60,utilization=20)])
            store.on_radio_recovered=lambda samples:svc.ingest_radios(samples,maintenance_store=maintenance)
            self.assertEqual(store.save_cycle(rows),len(rows))
            self.assertEqual(store.save_cycle(rows),0)
            h=svc.query_hourly_rf({"day_start":DAY,"band":"5GHz","controller":"WLC-1"})["hours"][9]
            self.assertEqual((h["zone"]["N"],h["zone"]["V"]),(1001,1001))
            h2=svc.query_hourly_rf({"day_start":DAY,"band":"2.4GHz","controller":"WLC-1"})["hours"][9]
            self.assertEqual((h2["zone"]["N"],h2["zone"]["V"]),(1,1))
            # Compare raw and both RF aggregate counts, including maintenance.
            with closing(sqlite3.connect(store.root/"hourly-rf-v2.db")) as db:
                frame=db.execute("SELECT scope_key,band,frame_ts,expected_aps,evaluable_aps,risky_aps,maintenance_excluded_aps FROM rf_frame_stats_v2 WHERE scope_key IN ('all','wlc:WLC-1') ORDER BY scope_key,band,frame_ts").fetchall()
                self.assertEqual(db.execute("SELECT SUM(scheduled_opportunities),SUM(maintenance_excluded_opportunities) FROM rf_hourly_v2").fetchone(),(len(rows)-1,1))
                self.assertEqual(db.execute("SELECT SUM(scheduled_opportunities),SUM(maintenance_excluded_opportunities) FROM rf_5m_v2").fetchone(),(len(rows)-1,1))
            print("RF-MIXED",frame,flush=True)
            self.assertIn(("all","5GHz",stamp,1001,1001,1,1),frame)
            self.assertIn(("wlc:WLC-1","5GHz",stamp,1001,1001,1,0),frame)
            self.assertIn(("wlc:WLC-1","5GHz",stamp+60,1,1,0,0),frame)
            self.assertIn(("wlc:WLC-1","2.4GHz",stamp,1,1,0,0),frame)
            svc.close();store.close()

    def test_old_pending_retry_after_rf_commit_does_not_double_count(self):
        """A pending receipt beyond the 48h dedup window is still a receipt."""
        from contextlib import closing
        import sqlite3
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp); store=Store(root/"data",mode="diagnostic")
            svc=V15Services(root,store.root,clock=lambda:DAY+4*86400)
            self.addCleanup(store.close); self.addCleanup(svc.close)
            ap="fixture:02:00:00:00:00:01"
            row=Radio(ap+":0",ap,"AP-1","WLC-1","5GHz",44,DAY+60,80,5,-94,10,
                      source="aos8-cli-unvalidated")
            def committed_then_interrupted(samples):
                svc.ingest_radios(samples)
                raise RuntimeError("synthetic interruption after RF commit")
            store.on_radio_recovered=committed_then_interrupted
            with self.assertRaisesRegex(RuntimeError,"synthetic interruption"):
                store.save_cycle([row])
            store.on_radio_recovered=svc.ingest_radios
            self.assertEqual(store.recover(),1)
            self.assertEqual(store.recover(),0)
            with closing(sqlite3.connect(store.root/"hourly-rf-v2.db")) as db:
                for table in ("rf_hourly_v2","rf_5m_v2"):
                    self.assertEqual(db.execute(f"SELECT SUM(util_count),SUM(util_sum) FROM {table}").fetchone(),(1,80.0))
            svc.close();store.close()
