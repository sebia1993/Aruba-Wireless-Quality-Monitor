from dataclasses import replace
import unittest

from awqm.ap_detail_evidence import (
    AP, Channel, Neighbor, RFFrame, Sample, traffic_report, rf_candidates, DetailQueue,
)


A=AP("group-four","physical-a")
B=AP("group-four","physical-b")
OTHER=AP("group-two","physical-a")
def obs(device, at, down, up, **kw):
    return replace(Sample(A,"r5","b1",device,"join-1","bytes-v1",at,
                          down,up,bytes_verified=True,account_kind="personal",account_key="realm/user"), **kw)


class TrafficTests(unittest.TestCase):
    def test_ranking_denominator_and_band(self):
        start=[obs(d,0,0,0,**k) for d,k in (
            ("laptop",{}),("tablet",{}),("shared",{"account_kind":"shared","account_key":None}),
            ("phone",{"radio":"r24","account_key":"realm-2/user"}))]
        ends=[replace(x,at=60,down=n) for x,n in zip(start,(48_000_000,22_000_000,30_000_000,90_000_000))]
        r=traffic_report(start+ends+[ends[0]],A,0,60,radio="r5",max_gap=75)
        self.assertEqual(r["total_bytes"],100_000_000)
        user,=r["ranked"]
        self.assertEqual((user["total_bytes"],user["share_pct"],len(user["devices"])),(70_000_000,70,2))
        self.assertEqual(r["other_bytes"]["shared"],30_000_000)
        self.assertEqual(r["devices"][0]["down_mbps"],6.4)

    def test_roam_dedup_reset_changed_identity_and_partial(self):
        a=obs("a",0,0,0); b=obs("b",0,50,0); c=obs("c",0,0,0)
        d=obs("d",0,0,0); e=obs("e",0,0,0)
        items=[a,replace(a,at=30,ap=B,session="join-2"),replace(a,at=60,down=20),
               b,replace(b,at=60,down=10),c,replace(c,at=60,down=10,account_key="realm/new"),
               d,replace(d,at=60,down=5),replace(d,at=60,down=7),
               e,replace(e,at=60,down=123),replace(e,at=100,down=150)]
        r=traffic_report(items,A,0,90,max_gap=75)
        self.assertEqual(r["total_bytes"],133)
        self.assertEqual(r["ranked"][0]["total_bytes"],123)
        self.assertEqual(r["other_bytes"]["unknown"],10)
        self.assertEqual(r["issues"]["context_changed"],2)
        self.assertEqual(r["issues"]["counter_reset"],1)
        self.assertEqual(r["issues"]["conflicting_duplicate"],1)

    def test_zero_first_packet_and_explicit_direction(self):
        a=obs("a",0,None,None,tx_packets=10,rx_packets=20)
        b=obs("b",0,0,0); c=obs("c",60,0,0)
        d=obs("d",0,40,20,bytes_verified=False)
        e=obs("e",0,0,0,tx_retries=5)
        items=[a,replace(a,at=60,tx_packets=12),b,replace(b,at=60),c,d,
               replace(d,at=60,down=45,up=25),e,replace(e,at=60,down=10,tx_retries=8,tx_phy_mbps=24)]
        report=traffic_report(items,A,0,60,max_gap=75)
        states={d["device"]:d for d in report["devices"]}
        self.assertEqual([states[x]["state"] for x in "abcde"],
                         ["packet_activity","zero","first","unmeasured","traffic"])
        self.assertEqual(states["e"]["intervals"][0]["tx_retries"],3)
        self.assertEqual(states["e"]["tx_phy_mbps"],24)
        self.assertIsNone(states["d"]["total_bytes"])
        self.assertEqual(report["status"],"partial")

    def test_simultaneous_band_stays_with_measured_interval_after_roam(self):
        first=obs("roaming-device",100,0,0)
        last_5=replace(first,at=130,down=30_000_000)
        first_24=replace(last_5,at=150,radio="r24",bss="b24",session="join-2")
        rows=[first,last_5,first_24]
        result=traffic_report(rows,A,90,160,max_gap=75)
        self.assertEqual(result["devices"][0]["radio"],"r24")  # Current location.
        pair=result["simultaneous"]
        self.assertEqual((pair["start"],pair["at"],pair["down"]),(100,130,8))
        self.assertEqual(pair["ranks"][0]["radio"],"r5")  # Measured location.
        self.assertEqual(traffic_report(rows,A,90,160,radio="r5",max_gap=75)
                         ["simultaneous"]["ranks"][0]["radio"],"r5")
        self.assertIsNone(traffic_report(rows,A,90,160,radio="r24",max_gap=75)["simultaneous"])

    def test_sparse_windows_not_prorated_or_filled(self):
        a=obs("a",0,0,0)
        rows=[a,replace(a,at=60,down=60),replace(a,at=180,down=500),replace(a,at=230,down=550)]
        result=traffic_report(rows,A,10,310,max_gap=90)
        self.assertEqual(result["total_bytes"],50)
        self.assertEqual(result["covered_seconds"],50)
        self.assertTrue(result["partial"])


class RFTests(unittest.TestCase):
    def test_bonding_and_incomplete_scan(self):
        ch=Channel("5GHz",36,80)
        frame=RFFrame(A,"r5",100,ch,84,True)
        neighbors=[Neighbor(A,"r5","a",101,Channel("5GHz",44,20),23),
                   Neighbor(A,"r5","b",101,Channel("5GHz",149,20),41),
                   Neighbor(A,"r5","c",101,Channel("5GHz",36,20),40),
                   Neighbor(A,"r5","d",1,Channel("5GHz",36,20),20),
                   Neighbor(A,"r5","e",101,Channel("5GHz",36,None),20),
                   Neighbor(OTHER,"r5","f",101,Channel("5GHz",36,20),20)]
        r=rf_candidates(frame,neighbors,scan_at=101,scan_channel=ch,max_skew=10,
                        scan_complete=True,managed={"c"},inventory_coverage=(3,4))
        self.assertEqual([(x["key"],x["status"]) for x in r["rows"]],
                         [("a","ownership_unknown"),("b","nonoverlap"),("c","managed"),("d","stale"),("e","unknown_overlap")])
        self.assertEqual(r["status"],"insufficient")
        self.assertFalse(r["cause_verified"])

    def test_24ghz_direction_and_6ghz_not_cross_band(self):
        ch=Channel("2.4GHz",6,40,"+")
        f=RFFrame(A,"r24",100,ch,90,True)
        rows=[Neighbor(A,"r24","x",100,Channel("2.4GHz",1,20),50),
              Neighbor(A,"r24","y",100,Channel("2.4GHz",11,20),20),
              Neighbor(A,"r24","z",100,Channel("6GHz",1,20),40)]
        args=dict(scan_at=100,scan_channel=ch,max_skew=0,scan_complete=True,managed=set(),inventory_coverage=(4,4))
        r=rf_candidates(f,rows,**args)
        self.assertEqual([x["status"] for x in r["rows"]],["nonoverlap","candidate","nonoverlap"])
        self.assertEqual(r["candidate_count"],1)
        self.assertEqual(rf_candidates(f,[],**args)["candidate_count"],0)
        self.assertIsNone(rf_candidates(f,[],**(args|{"scan_complete":False}))["candidate_count"])
        self.assertIsNone(rf_candidates(f,rows,**(args|{"scan_channel":Channel("2.4GHz",6,40,"-")}))["candidate_count"])

    def test_pressure_or_stale_inventory_never_cause_or_zero(self):
        ch=Channel("5GHz",36,80)
        f=RFFrame(A,"r5",100,ch,84,True)
        args=dict(scan_at=100,scan_channel=ch,max_skew=5,scan_complete=False,managed=set(),inventory_coverage=(4,4))
        self.assertEqual(rf_candidates(f,[],**args)["status"],"insufficient")
        self.assertIsNone(rf_candidates(f,[],**(args|{"scan_complete":True,"inventory_coverage":(3,4)}))["candidate_count"])


class QueueTests(unittest.TestCase):
    def test_scoped_repeat_capacity_expiry_and_backoff(self):
        q=DetailQueue(per_controller=1,max_targets=4)
        x=q.designate(A,"w1","rf",100,expires_at=150)
        self.assertEqual(q.designate(A,"w1","manual",101,expires_at=200),x)
        y=q.designate(B,"w1","manual",102,expires_at=200)
        z=q.designate(OTHER,"w2","manual",102,expires_at=200)
        self.assertEqual(q.active(103),(x,z))
        q.suspend("w2",110)
        self.assertEqual(q.active(105),(x,))
        self.assertEqual(q.active(115),(x,z))
        self.assertEqual(q.active(150),(y,z))
        q.cancel(B)
        self.assertNotEqual(q.designate(B,"w1","manual",150,expires_at=200),y)
