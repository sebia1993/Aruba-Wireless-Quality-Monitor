from dataclasses import replace
import unittest

from awqm.ap_detail_cycle import DetailCycle, PollPolicy, Packet
from awqm.ap_detail_evidence import AP, Channel, Neighbor, RFFrame, Sample


A=AP("cluster-four","physical-a")
B=AP("cluster-two","physical-a")
CH=Channel("5GHz",36,80)


class CycleTests(unittest.TestCase):
    def setUp(self):
        self.now=100
        # Synthetic policy only: no product defaults or actual transport.
        self.policy=PollPolicy(1,4,60,75,300,10,3,75)
        self.responses=[]
        self.calls=[]
        def reader(ap,controller):
            self.calls.append((ap,controller))
            result=self.responses.pop(0)
            if isinstance(result,Exception):
                raise result
            return result
        self.c=DetailCycle(self.policy,reader,lambda:self.now, permitted=lambda ap,wlc:ap==A and wlc=="w1")

    def packet(self,n=0,subjects=("dev",),*,external=True,rf_ready=True):
        rows=tuple(Sample(A,"r5","bssid-token",s,"join-token","fixture-counter-v1",self.now,
                    n,0,bytes_verified=True,account_kind="personal",account_key="opaque-user") for s in subjects)
        rf=RFFrame(A,"r5",self.now,CH,84,True)
        neighbors=(Neighbor(A,"r5","external-token",self.now,Channel("5GHz",44,20),20),) if external else ()
        return Packet(self.now,rows,rf,neighbors,rf_ready,frozenset(),(4,4),self.now,CH)

    def test_no_details_before_designation_and_two_samples_after(self):
        self.c.tick()
        self.assertEqual(self.calls,[])
        self.assertEqual(self.c.view(A,60)["phase"],"before_detail")
        with self.assertRaises(PermissionError):
            self.c.designate(B,"w2","manual")
        g=self.c.designate(A,"w1","manual")
        self.assertEqual(self.c.designate(A,"w1","rf"),g)
        self.responses.append(self.packet())
        self.c.tick()
        first=self.c.view(A,60,"r5")
        self.assertEqual(first["phase"],"first_sample")
        self.assertEqual(first["traffic"]["devices"][0]["state"],"first")
        self.assertEqual(first["rf"]["candidate_count"],1)
        self.now+=59
        self.c.tick()
        self.assertEqual(len(self.calls),1)
        self.now+=1; self.responses.append(self.packet(20)); self.c.tick()
        self.assertEqual(self.c.view(A,60,"r5")["traffic"]["total_bytes"],20)
        self.c.cancel(A)
        self.assertEqual(self.c.view(A,60)["phase"],"before_detail")
        self.assertNotEqual(self.c.designate(A,"w1","manual"),g)
        self.assertEqual(self.c.view(A,60)["phase"],"waiting")

    def test_missing_station_and_error_prevent_crossing_old_baseline(self):
        self.c.designate(A,"w1","manual")
        self.responses.append(self.packet()); self.c.tick()
        self.now+=60; self.responses.append(self.packet(subjects=(),rf_ready=False)); self.c.tick()
        self.assertIsNone(self.c.view(A,60)["rf"]["candidate_count"])
        self.now+=60; self.responses.append(self.packet(30)); self.c.tick()
        self.assertIsNone(self.c.view(A,300)["traffic"]["total_bytes"])
        self.now+=60; self.responses.append(TimeoutError("fixture")); self.c.tick()
        self.assertEqual(self.c.view(A,60)["phase"],"error")
        self.assertIsNone(self.c.view(A,60)["rf"])
        self.assertEqual(len(self.calls),4)
        self.now+=60; self.c.tick()
        self.assertEqual(len(self.calls),4)

    def test_approval_loss_or_expiry_discards_evidence(self):
        self.c.designate(A,"w1","manual")
        self.responses.append(self.packet()); self.c.tick()
        self.assertEqual(self.c.view(A,60)["phase"],"first_sample")
        self.c._permitted=lambda *args:False
        self.assertEqual(self.c.view(A,60)["phase"],"not_permitted")
        self.now+=301
        self.c.tick()
        self.assertEqual(self.c.view(A,60)["phase"],"before_detail")

    def test_busy_and_normal_counts_use_independent_sample_totals(self):
        self.c.designate(A,"w1","manual")
        normal=self.packet()
        self.responses.append(replace(normal,rf=replace(normal.rf,regime="normal")))
        self.c.tick()
        self.now+=60
        busy=self.packet()
        self.responses.append(replace(busy,rf=replace(busy.rf,regime="busy")))
        self.c.tick()
        r=self.c.view(A,300)["rf"]
        self.assertEqual(r["regime_samples"],{"busy":1,"normal":1})
        self.assertEqual(r["rows"][0]["regime_detections"],{"busy":1,"normal":1})
        self.assertFalse(r["cause_verified"])


    def test_new_controller_cannot_read_or_cancel_previous_generation(self):
        token=self.c.designate(A,"w1","manual")
        self.responses.append(self.packet())
        self.c.tick()
        self.c._permitted=lambda ap,controller:ap==A
        self.assertEqual(self.c.view(A,60,controller="new")["phase"],"not_permitted")
        self.assertFalse(self.c.cancel(A,generation=token,controller="new"))
        self.assertEqual(self.c.view(A,60,controller="w1")["phase"],"first_sample")
