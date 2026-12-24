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
