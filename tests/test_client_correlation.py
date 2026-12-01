import tempfile,json,unittest
from pathlib import Path
from types import SimpleNamespace
from dataclasses import replace
from t04_evidence import labels
from awqm.client_correlation import ClientCorrelation,CorrelationApproval,load_correlation_approvals,CHECKS
from awqm.station_validation import StationApproval,AssociationStamp
from awqm.live_clients import LiveClients,ClientApproval
from awqm.worker import Reading
from awqm.storage import Store
from awqm.diagnostic_view import DiagnosticView
from test_live_clients import fixture,MAC,BSS,SSID

def observation(t,health=90,retry=5,score=100,sequence="seq",radio="r1",network="network",activity="successful_tx_observed"):
    return dict(controller="w1",station_tag="station",radio_id=radio,radio_epoch="channel44",
        network=network,sequence=sequence,start=t-60,end=t,activity=activity,retry=retry,
        health=health,score=score,link_at=t,radio_at=t,persistent=True,utilization=90,until=3000)

class CorrelationTests(unittest.TestCase):
    def test_required_baseline_overlap_and_two_peers(self):
        c=ClientCorrelation({"w1":CorrelationApproval("station",900,3000)})
        for t in (1000,1060,1120,1180,1240,1300):
            self.assertFalse(c.evaluate({k:observation(t) for k in ("a","b","c")},t))
        t=1360
        rows={"a":observation(t,20,35,0),"b":observation(t,60,25,60),"c":observation(t,65,22,70)}
        got=c.evaluate(rows,t)
        labels(self, "M10", got["a"]["candidate"], "RF03")
        self.assertEqual(got["a"]["confidence"],"low")
        self.assertEqual(got["a"]["peer_degraded"],2)
        self.assertEqual(got["a"]["peer_comparable"],2)
        self.assertNotIn("b",got)
        self.assertEqual(len(c.history["a"][1]),7)
        self.assertEqual(c.evaluate(rows,t),got)
        self.assertEqual(len(c.history["a"][1]),7)
        # Same group but a short/disjoint interval is not comparable.
        bad={**rows,"c":{**rows["c"],"start":1330}}
        self.assertFalse(c.evaluate(bad,t))
        self.assertFalse(c.evaluate({**rows,"c":{**rows["c"],"network":"other"}},t))
        self.assertFalse(c.evaluate({**rows,"c":{**rows["c"],"activity":"no_successful_tx_increase"}},t))
        self.assertFalse(c.evaluate({**rows,"c":{**rows["c"],"sequence":"new-session"}},t))
        self.assertFalse(c.evaluate(rows,t+91))
        self.assertFalse(c.history)
    def test_peer_baselines_require_common_time_window(self):
        # Current intervals coincide; earlier peer intervals may not.
        # Twelve seconds of skew is exactly 80% overlap for 60s intervals.
        for case,shift,expected in (("B21",0,True),("B22",12,True),("B23",13,False),("B24",60,False)):
            with self.subTest(shift=shift):
                c=ClientCorrelation({"w1":CorrelationApproval("station",900,3000)})
                c.evaluate({"a":observation(1000),"b":observation(1000),
                            "c":observation(1000+shift)},1000+shift)
                rows={"a":observation(1360,20,35,0),"b":observation(1360,60,25,60),
                      "c":observation(1360,65,22,70)}
                result = c.evaluate(rows,1360)
                labels(self, case, result.get("a", {}).get("candidate", "UNKNOWN"),
                       "RF03" if expected else "UNKNOWN", () if expected else ("RF03",))
                self.assertEqual("a" in result,expected)
        # 80% overlap is insufficient when the baseline ends differ >30s.
        c=ClientCorrelation({"w1":CorrelationApproval("station",900,3000)})
        c.evaluate({"a":observation(1100),"b":{**observation(1100),"start":920},
                    "c":{**observation(1131),"start":951}},1131)
        rows={"a":observation(1450,20,35,0),"b":observation(1450,60,25,60),
              "c":observation(1450,65,22,70)}
        self.assertFalse(c.evaluate(rows,1450))
        # Do not select an older baseline or discard a comparable peer.
        c=ClientCorrelation({"w1":CorrelationApproval("station",900,3000)})
        c.evaluate({k:observation(1000) for k in ("a","b","c","d")},1000)
        c.evaluate({**{k:observation(1000) for k in ("a","b","c")},"d":observation(1060)},1060)
        rows={"a":observation(1360,20,35,0),"b":observation(1360,60,25,60),
              "c":observation(1360,65,22,70),"d":observation(1360,70,5,80)}
        self.assertFalse(c.evaluate(rows,1360))

    def test_current_cohort_requires_common_window(self):
        for case,shift,expected in (("B25",0,True),("B26",6,True),("B27",7,False),("B28",12,False)):
            with self.subTest(shift=shift):
                c=ClientCorrelation({"w1":CorrelationApproval("station",900,3000)})
                c.evaluate({k:observation(1000) for k in ("a","b","c")},1000)
                rows={"a":observation(1360,20,35,0),
                      "b":observation(1360-shift,60,25,60),
                      "c":observation(1360+shift,65,22,70)}
                result=c.evaluate(rows,1360+shift)
                labels(self, case, result.get("a", {}).get("candidate", "UNKNOWN"),
                       "RF03" if expected else "UNKNOWN", () if expected else ("RF03",))
                self.assertEqual("a" in result,expected)
                if expected:
                    self.assertEqual(result["a"]["peer_comparable"],2)
                    self.assertEqual(result["a"]["peer_degraded"],2)
        # A third individually aligned but nondegraded peer cannot be
        # discarded just to rescue the current common time window.
        c=ClientCorrelation({"w1":CorrelationApproval("station",900,3000)})
        c.evaluate({k:observation(1000) for k in ("a","b","c","d")},1000)
        rows={"a":observation(1360,20,35,0),"b":observation(1348,60,25,60),
              "c":observation(1348,65,22,70),"d":observation(1372)}
        self.assertFalse(c.evaluate(rows,1372))

    def test_candidate_expires_at_earliest_current_radio_or_approval(self):
        for target,expiry in (("a",1421),("b",1421),("c",1421)):
            with self.subTest(target=target):
                c=ClientCorrelation({"w1":CorrelationApproval("station",900,3000)})
                c.evaluate({k:observation(1000) for k in ("a","b","c")},1000)
                rows={"a":observation(1360,20,35,0),"b":observation(1360,60,25,60),
                      "c":observation(1360,65,22,70)}
                rows[target]["radio_at"]=1330
                self.assertEqual(c.evaluate(rows,1360)["a"]["candidate_until"],expiry)
                self.assertIn("a",c.evaluate(rows,expiry-1))
                self.assertNotIn("a",c.evaluate(rows,expiry))
        # Approval may be shorter than the input observation lifetime.
        c=ClientCorrelation({"w1":CorrelationApproval("station",900,1380)})
        c.evaluate({k:observation(1000) for k in ("a","b","c")},1000)
        rows={"a":observation(1360,20,35,0),"b":observation(1360,60,25,60),
              "c":observation(1360,65,22,70)}
        self.assertEqual(c.evaluate(rows,1360)["a"]["candidate_until"],1380)
        self.assertFalse(c.evaluate(rows,1380))

    def test_exact_correlation_approval_restarts_baseline(self):
        original=CorrelationApproval("station",900,3000,False,"first")
        renewed=replace(original,tag="renewed")
        c=ClientCorrelation({"w1":original})
        for at in range(1000,1301,60):
            c.evaluate({k:observation(at) for k in ("a","b","c")},at)
        rows={"a":observation(1360,20,35,0),"b":observation(1360,60,25,60),
              "c":observation(1360,65,22,70)}
        self.assertIn("a",c.evaluate(rows,1360))
        c.approvals["w1"]=renewed
        self.assertEqual(c.evaluate(rows,1360),{})
        self.assertTrue(all(len(x[1])==1 for x in c.history.values()))
        # Fresh comparable observations under the new consent can establish
        # a new indirect candidate; the old baseline does not contribute.
        for at in range(1420,1721,60):
            self.assertFalse(c.evaluate({k:observation(at) for k in ("a","b","c")},at))
        rows={"a":observation(1780,20,35,0),"b":observation(1780,60,25,60),
              "c":observation(1780,65,22,70)}
        self.assertIn("a",c.evaluate(rows,1780))
        # Even same-Station evidence measured before correlation approval
        # or in the future is not an approved link/Radio observation.
        for key,at in (("link_at",1345),("radio_at",1421)):
            restricted=ClientCorrelation({"w1":CorrelationApproval("station",1350,3000)})
            row=observation(1420)
            row[key]=at
            self.assertFalse(restricted.evaluate({"a":row},1420))
            self.assertFalse(restricted.history)

    def test_disabled_and_expired_approval(self):
        self.assertFalse(ClientCorrelation({}).evaluate({"a":observation(1000)},1000))
        c=ClientCorrelation({"w1":CorrelationApproval("wrong",900,3000)})
        self.assertFalse(c.evaluate({"a":observation(1000)},1000));self.assertFalse(c.history)
        c=ClientCorrelation({"w1":CorrelationApproval("station",900,1001)})
        c.evaluate({"a":observation(1000)},1000)
        self.assertTrue(c.history)
        self.assertFalse(c.evaluate({"a":observation(1000)},1001));self.assertFalse(c.history)
    def test_manifest_requires_privacy_and_exact_station_tag(self):
        with tempfile.TemporaryDirectory() as root:
            p=Path(root);(p/"config").mkdir();cfg=SimpleNamespace(root=p,site="lab")
            stations={"w1":StationApproval("client",900,3000,"station")}
            self.assertEqual(load_correlation_approvals(cfg,stations,1000),{})
            rec={"controller":"w1","station_tag":"station","approved_at":950,"valid_until":2000,
                 "reviewed_by":"fixture","checks":{k:True for k in CHECKS}}
            d={"version":1,"enabled":True,"site":"lab","contract":"aos8-indirect-retry-correlation-v1","controllers":[rec]}
            f=p/"config/client-correlation.json";f.write_text(json.dumps(d))
            first=load_correlation_approvals(cfg,stations,1000)["w1"]
            self.assertTrue(first.permits("station",1000,1000))
            self.assertEqual(first,load_correlation_approvals(cfg,stations,1000)["w1"])
            rec["reviewed_by"]="another-fixture";f.write_text(json.dumps(d))
            renewed=load_correlation_approvals(cfg,stations,1000)["w1"]
            self.assertNotEqual(first.tag,renewed.tag)
            self.assertEqual(first.station_tag,renewed.station_tag)
            rec["checks"]["baseline_privacy_15_minutes"]=False;f.write_text(json.dumps(d))
            with self.assertRaises(ValueError):load_correlation_approvals(cfg,stations,1000)
    def test_live_pipeline_and_expiry(self):
        r,s,q,a,assoc,bss,d=fixture()
        devices=[MAC,"02:00:00:00:01:03","02:00:00:00:01:04"]
        l=LiveClients({"w1":ClientApproval("tag",900,1900,True,"ct")},key=b"fixture",
             station_approvals={"w1":StationApproval("ct",900,1800,"station")},
             correlation_approvals={"w1":CorrelationApproval("station",900,1800)})
        claims={m:{**a,"client_mac":m} for m in devices}
        counters={m:[1000,100] for m in devices}
        for i,t in enumerate(range(1000,1421,60)):
            r=replace(r,observed_at=t);s=replace(s,observed_at=t)
            q={r.radio_id:{"observed_at":t,"status":"PERSISTENT","score":50}}
            assoc=replace(assoc,observed_at=t-1,data=list(claims.values()))
            bss=replace(bss,observed_at=t-2)
            health=[90,90,90] if t<1420 else [20,60,60]
            snr=[30,30,30] if t<1420 else [12,22,22]
            detail=replace(d,observed_at=t,data=[{**d.data[0],"client_mac":m,"health":h,"ack_snr":n}
                 for m,h,n in zip(devices,health,snr)])
            self.assertEqual(l.ingest(detail,"w1",s,assoc,bss,[r],q,claims,t),3)
            for m in devices:
                counters[m][0]+=200;counters[m][1]+=70 if t==1420 else 10
                stamp=AssociationStamp(a["ap_name"],BSS,SSID,2,1,471+i*60,t)
                read=Reading("show ap debug client-stats","success",t,{"before":stamp,"after":stamp,
                      "counters":{"sent":counters[m][0],"retried":counters[m][1]}},generation=1,target=m)
                self.assertEqual(l.ingest(read,"w1",s,assoc,bss,[r],q,claims,t),1)
            views=l.publish([r],[s],q,claims,t)
        self.assertEqual(len(views),3)
        candidate=next(x for x in views if x["candidate"]=="RF03")
        self.assertEqual(candidate["peer_degraded"],2)
        self.assertEqual(candidate["peer_comparable"],2)
        self.assertIsNone(candidate["airtime"]);self.assertIsNone(candidate["retry"])
        for forbidden in (*devices,BSS,SSID):
            self.assertNotIn(forbidden,json.dumps(views))
            self.assertNotIn(forbidden,repr(l.correlation.history))
        with tempfile.TemporaryDirectory() as root:
            st=Store(root,mode="diagnostic");st.save(r)
            now=[1420];v=DiagnosticView(st,lambda:now[0])
            v.publish({},[(r.radio_id,1420)],client_views=views,client_enabled=True)
            self.assertTrue(any(x["candidate"]=="RF03" for x in v.clients_page()["rows"]))
            # The candidate is independently expired at read time.
            expired=[{**x,"candidate_until":1420} for x in views]
            v.publish({},[(r.radio_id,1420)],client_views=expired,client_enabled=True)
            self.assertFalse(any(x["candidate"] for x in v.clients_page()["rows"]))
        # Radio evidence can be 30s older than the Station interval end.
        # Publish near its freshness boundary; the authenticated view must
        # withdraw just the candidate before the Station or page expires.
        older=replace(r,observed_at=1390)
        oldq={r.radio_id:{**q[r.radio_id],"observed_at":1390}}
        views=l.publish([older],[s],oldq,claims,1479)
        candidate=next(x for x in views if x["candidate"]=="RF03")
        self.assertEqual(candidate["candidate_until"],1481)
        with tempfile.TemporaryDirectory() as root:
            st=Store(root,mode="diagnostic");st.save(older)
            now=[1479];v=DiagnosticView(st,lambda:now[0])
            v.publish({},[(older.radio_id,1390)],client_views=views,client_enabled=True)
            self.assertEqual(v.clients_page()["refresh_after"],2)
            now[0]=1480
            self.assertTrue(any(x["candidate"]=="RF03" for x in v.clients_page()["rows"]))
            now[0]=1481
            published=v.clients_page()["rows"]
            self.assertEqual(len(published),3)
            self.assertTrue(all(x["candidate"] is None and x["airtime"] is None for x in published))
            self.assertTrue(all(x["station_tx_activity"]=="successful_tx_observed" for x in published))
        l.correlation.approvals["w1"]=replace(l.correlation.approvals["w1"],tag="renewed")
        self.assertFalse(any(x["candidate"] for x in l.publish([r],[s],q,claims,1479)))
        self.assertTrue(all(len(x[1])==1 for x in l.correlation.history.values()))
        failed=Reading("show ap debug client-stats","parse_error",1480,generation=1,target=devices[2])
        self.assertEqual(l.ingest(failed,"w1",s,assoc,bss,[r],q,claims,1480),0)
        self.assertFalse(any(x["candidate"] for x in l.publish([r],[s],q,claims,1480)))
        # Same physical Radio ID, changed channel epoch, must not retain views.
        self.assertEqual(l.publish([replace(r,epoch="changed")],[s],q,claims,1480),[])
        self.assertFalse(l.correlation.history)

    def test_live_pipeline_withholds_staggered_peer_baselines(self):
        r,s,q,a,assoc,bss,d=fixture()
        devices=[MAC,"02:00:00:00:01:03","02:00:00:00:01:04"]
        l=LiveClients({"w1":ClientApproval("tag",900,1900,True,"ct")},key=b"fixture",
             station_approvals={"w1":StationApproval("ct",900,1800,"station")},
             correlation_approvals={"w1":CorrelationApproval("station",900,1800)})
        claims={m:{**a,"client_mac":m} for m in devices}
        counters={m:[1000,100] for m in devices}
        for i,t in enumerate(range(1000,1421,60)):
            r=replace(r,observed_at=t);s=replace(s,observed_at=t)
            q={r.radio_id:{"observed_at":t,"status":"PERSISTENT","score":50}}
            assoc=replace(assoc,observed_at=t-1,data=list(claims.values()))
            bss=replace(bss,observed_at=t-2)
            health=[90,90,90] if t<1420 else [20,60,60]
            snr=[30,30,30] if t<1420 else [12,22,22]
            detail=replace(d,observed_at=t,data=[{**d.data[0],"client_mac":m,"health":h,"ack_snr":n}
                 for m,h,n in zip(devices,health,snr)])
            self.assertEqual(l.ingest(detail,"w1",s,assoc,bss,[r],q,claims,t),3)
            for m in devices:
                # Third station has no successful-Tx increase at the
                # latest eligible earlier interval.
                if not (m==devices[2] and t==1120):
                    counters[m][0]+=200;counters[m][1]+=70 if t==1420 else 10
                stamp=AssociationStamp(a["ap_name"],BSS,SSID,2,1,471+i*60,t)
                read=Reading("show ap debug client-stats","success",t,{"before":stamp,"after":stamp,
                      "counters":{"sent":counters[m][0],"retried":counters[m][1]}},generation=1,target=m)
                self.assertEqual(l.ingest(read,"w1",s,assoc,bss,[r],q,claims,t),1)
            views=l.publish([r],[s],q,claims,t)
        self.assertEqual(len(views),3)
        self.assertTrue(all(x["station_tx_activity"]=="successful_tx_observed" for x in views))
        self.assertTrue(all(x["candidate"] is None and x["airtime"] is None for x in views))
        latest=[]
        for m in devices[1:]:
            history=l.correlation.history[l.token("client",m)][1]
            latest.append(max(b["end"] for b in history if 300<=1420-b["end"]<=900))
        self.assertEqual(latest,[1120,1060])

    def test_live_pipeline_withholds_split_current_cohort(self):
        r,s,q,a,assoc,bss,d=fixture()
        devices=[MAC,"02:00:00:00:01:03","02:00:00:00:01:04"]
        l=LiveClients({"w1":ClientApproval("tag",900,1900,True,"ct")},key=b"fixture",
             station_approvals={"w1":StationApproval("ct",900,1800,"station")},
             correlation_approvals={"w1":CorrelationApproval("station",900,1800)})
        claims={m:{**a,"client_mac":m} for m in devices}
        counters={m:[1000,100] for m in devices}
        for i,t in enumerate(range(1000,1421,60)):
            r=replace(r,observed_at=t);s=replace(s,observed_at=t)
            q={r.radio_id:{"observed_at":t,"status":"PERSISTENT","score":50}}
            assoc=replace(assoc,observed_at=t-25,data=list(claims.values()))
            bss=replace(bss,observed_at=t-26)
            health=[90,90,90] if t<1420 else [20,60,60]
            snr=[30,30,30] if t<1420 else [12,22,22]
            detail=replace(d,observed_at=t,data=[{**d.data[0],"client_mac":m,"health":h,"ack_snr":n}
                 for m,h,n in zip(devices,health,snr)])
            self.assertEqual(l.ingest(detail,"w1",s,assoc,bss,[r],q,claims,t),3)
            for m,offset in zip(devices,(0,-12,12) if t==1420 else (0,0,0)):
                counters[m][0]+=200;counters[m][1]+=70 if t==1420 else 10
                at=t+offset
                stamp=AssociationStamp(a["ap_name"],BSS,SSID,2,1,471+i*60+offset,at)
                read=Reading("show ap debug client-stats","success",at,{"before":stamp,"after":stamp,
                      "counters":{"sent":counters[m][0],"retried":counters[m][1]}},generation=1,target=m)
                self.assertEqual(l.ingest(read,"w1",s,assoc,bss,[r],q,claims,max(t,at)),1)
            views=l.publish([r],[s],q,claims,t+(12 if t==1420 else 0))
        self.assertEqual(len(views),3)
        self.assertTrue(all(x["station_tx_activity"]=="successful_tx_observed" for x in views))
        self.assertEqual(sorted(x["station_end"] for x in views),[1408,1420,1432])
        self.assertTrue(all(x["station_start"]==1360 for x in views))
        self.assertTrue(all(x["candidate"] is None and x["airtime"] is None for x in views))
        with tempfile.TemporaryDirectory() as root:
            st=Store(root,mode="diagnostic");st.save(r)
            v=DiagnosticView(st,lambda:1432)
            v.publish({},[(r.radio_id,1420)],client_views=views,client_enabled=True)
            published=v.clients_page()["rows"]
            self.assertEqual(len(published),3)
            self.assertTrue(all(x["candidate"] is None for x in published))

    def test_cohort_selection_preserves_controller_cap(self):
        from awqm.jobs import Jobs
        r,s,q,a,assoc,bss,d=fixture()
        devices=[MAC,"02:00:00:00:01:03","02:00:00:00:01:04","02:00:00:00:01:05"]
        l=LiveClients({"w1":ClientApproval("tag",900,1900,True,"ct")},key=b"fixture",
             station_approvals={"w1":StationApproval("ct",900,1800,"station")},
             correlation_approvals={"w1":CorrelationApproval("station",900,1800)})
        claims={m:{**a,"client_mac":m} for m in devices}
        assoc=replace(assoc,data=list(claims.values()))
        detail=replace(d,data=[{**d.data[0],"client_mac":m,"health":20 if m==MAC else 95,"ack_snr":12 if m==MAC else 30} for m in devices])
        self.assertEqual(l.ingest(detail,"w1",s,assoc,bss,[r],q,claims,1010),4)
        l.publish([r],[s],q,claims,1010)
        class Worker:
            def __init__(self):self.jobs=Jobs()
            def submit_detail(self,req,name,target,ttl=60,binding=None):return self.jobs.submit(req,name,target,1010,ttl,binding=binding)
        w=Worker()
        self.assertEqual(len(l.plan_station(claims,1010,{"w1":w})),3)
        self.assertTrue(all(j.binding and len(j.binding)==64 for j in w.jobs.list(1010)))
        targets={j.target for j in w.jobs.list(1010)}
        self.assertIn(MAC,targets);self.assertEqual(len(targets),3)
        self.assertFalse(l.plan_station(claims,1011,{"w1":w}))
        # Without the additional approval, only the poor-link client is
        # selected, not the two comparison peers.
        l.correlation.approvals.clear();l.station_plan.clear()
        w=Worker()
        self.assertEqual(len(l.plan_station(claims,1010,{"w1":w})),1)
        self.assertEqual({j.target for j in w.jobs.list(1010)},{MAC})
