import json,tempfile,unittest
from pathlib import Path
from types import SimpleNamespace
from dataclasses import replace
from awqm.live_clients import LiveClients,ClientApproval,load_client_approvals,CHECKS,unambiguous_radios
from awqm.station_validation import StationApproval,AssociationStamp
from awqm.field_validation import Approval
from awqm.model import Radio
from awqm.aos8 import ControllerSnapshot
from awqm.worker import Reading
from awqm.storage import Store
from awqm.diagnostic_view import DiagnosticView

MAC="02:00:00:00:01:01";BSS="02:00:00:00:01:02";SSID="fictional-ssid"
def fixture():
    r=Radio("r1","ap1","DEMO-AP","w1","5GHz",44,1000,90,5,-94,5,source="aos8-cli-unvalidated")
    s=ControllerSnapshot("w1",1000,[],[],[],field_tag="tag",field_until=2000,field_connection="generation1")
    q={"r1":{"observed_at":1000,"status":"PERSISTENT","score":50}}
    claim={"client_mac":MAC,"ap_name":"DEMO-AP","bssid":BSS,"ssid":SSID,"active":True}
    assoc=Reading("show ap association","success",995,[claim],generation=1)
    bss=Reading("show ap bss-table","success",980,[dict(ap_name="DEMO-AP",bssid=BSS,ssid=SSID,band="5GHz",channel=44,service=True)],generation=1)
    d=dict(client_mac=MAC,bssid=BSS,ssid=SSID,health=20,ack_snr=12,tx_rate=24)
    detail=Reading("show ap debug client-table","success",1010,[d],generation=1,target="DEMO-AP")
    return r,s,q,claim,assoc,bss,detail

class LiveClientTests(unittest.TestCase):
    def test_ephemeral_pseudonyms_and_mapping(self):
        r,s,q,a,assoc,bss,d=fixture()
        l=LiveClients({"w1":ClientApproval("tag",900,1900,True)},key=b"fixture")
        self.assertEqual(l.ingest(d,"w1",s,assoc,bss,[r],q,{MAC:a},1010),1)
        views=l.publish([r],[s],q,{MAC:a},1010)
        self.assertEqual(len(views),1)
        self.assertEqual(views[0]["quality_status"],"partial")
        self.assertIsNone(views[0]["airtime"]);self.assertIsNone(views[0]["candidate"]);self.assertIsNone(views[0]["retry"])
        for forbidden in (MAC,BSS,SSID):
            self.assertNotIn(forbidden,json.dumps(l.rows))
            self.assertNotIn(forbidden,json.dumps(views))
        self.assertEqual(l.publish([r],[replace(s,field_connection="new")],q,{MAC:a},1010),[])
        self.assertEqual(l.publish([r],[s],q,{MAC:{**a,"ssid":"different"}},1010),[])
        self.assertEqual(l.publish([r],[s],q,{MAC:a},2000),[])
    def test_duplicate_and_stale_metadata(self):
        r,s,q,a,assoc,bss,d=fixture()
        l=LiveClients({"w1":ClientApproval("tag",900,1900,True)},key=b"fixture")
        duplicate=replace(d,data=d.data+d.data)
        self.assertEqual(l.ingest(duplicate,"w1",s,assoc,bss,[r],q,{MAC:a},1010),0)
        self.assertEqual(l.ingest(d,"w1",s,replace(assoc,observed_at=700),bss,[r],q,{MAC:a},1010),0)
        self.assertEqual(l.ingest(d,"w1",s,assoc,bss,[r],q,{},1010),0)
        self.assertEqual(l.ingest(d,"w1",replace(s,field_tag="wrong"),assoc,bss,[r],q,{MAC:a},1010),0)
    def test_global_radio_claim_conflicts_withhold_live_client_evidence(self):
        r,s,q,a,assoc,bss,d=fixture()
        peer=replace(r,controller="w2")
        other=replace(r,radio_id="r2",ap_id="ap2",ap_name="OTHER")
        approvals={k:ClientApproval("tag",900,1900,True,"ct") for k in ("w1","w2")}
        def fresh():
            return LiveClients(approvals,key=b"fixture",
                station_approvals={"w1":StationApproval("ct",900,1800,"station")})
        stamp=AssociationStamp(a["ap_name"],BSS,SSID,2,1,471,1010)
        read=Reading("show ap debug client-stats","success",1010,
            {"before":stamp,"after":stamp,"counters":{"sent":1000,"retried":100}},
            generation=1,target=MAC)
        for conflict in (peer,replace(r,ap_id="ap3",ap_name="CONFLICT")):
            for radios in ([r,conflict,other],[conflict,r,other]):
                with self.subTest(radios=radios):
                    self.assertEqual(unambiguous_radios(radios),{"r2":other})
                    l=fresh()
                    self.assertEqual(l.ingest(d,"w1",s,assoc,bss,radios,q,{MAC:a},1010),0)
                    self.assertEqual(l.ingest(d,"w1",s,assoc,bss,[r,other],q,{MAC:a},1010),1)
                    self.assertEqual(l.ingest(read,"w1",s,assoc,bss,[r,other],q,{MAC:a},1010),1)
                    self.assertTrue(l.station)
                    # Publication must drop both the stale client view and its
                    # private Station context, irrespective of input order.
                    self.assertEqual(l.publish(radios,[s,replace(s,controller="w2")],q,{MAC:a},1010),[])
                    self.assertFalse(l.station)
                    self.assertFalse(l.rows)
                    with tempfile.TemporaryDirectory() as root:
                        st=Store(root,mode="diagnostic");st.save(r)
                        v=DiagnosticView(st,lambda:1010)
                        v.publish({},[(r.radio_id,1000)],client_views=l.views,client_enabled=True)
                        self.assertEqual(v.clients_page()["total"],0)
                    l=fresh()
                    self.assertEqual(l.ingest(d,"w1",s,assoc,bss,[r],q,{MAC:a},1010),1)
                    self.assertEqual(l.ingest(read,"w1",s,assoc,bss,radios,q,{MAC:a},1010),0)
                    self.assertFalse(l.station)
        # Even matching approval text cannot authorize a different WLC's
        # snapshot or attach an old client row to an independently moved Radio.
        l=fresh()
        self.assertEqual(l.ingest(d,"w1",replace(s,controller="w2"),assoc,bss,[r],q,{MAC:a},1010),0)
        self.assertEqual(l.ingest(d,"w1",s,assoc,bss,[r],q,{MAC:a},1010),1)
        self.assertEqual(l.publish([peer],[s,replace(s,controller="w2")],q,{MAC:a},1010),[])
        self.assertFalse(l.rows)

    def test_client_approval_change_withholds_existing_link_and_station(self):
        r,s,q,a,assoc,bss,d=fixture()
        initial=ClientApproval("tag",900,1900,True,"ct")
        for changed in (replace(initial,tag="renewed"),
                        replace(initial,valid_until=1700),
                        replace(initial,automatic=False),None):
            with self.subTest(changed=changed):
                l=LiveClients({"w1":initial},key=b"fixture",
                    station_approvals={"w1":StationApproval("ct",900,1800,"station")})
                self.assertEqual(l.ingest(d,"w1",s,assoc,bss,[r],q,{MAC:a},1010),1)
                stamp=AssociationStamp(a["ap_name"],BSS,SSID,2,1,471,1010)
                read=Reading("show ap debug client-stats","success",1010,
                    {"before":stamp,"after":stamp,"counters":{"sent":1000,"retried":100}},
                    generation=1,target=MAC)
                self.assertEqual(l.ingest(read,"w1",s,assoc,bss,[r],q,{MAC:a},1010),1)
                views=l.publish([r],[s],q,{MAC:a},1010)
                self.assertEqual(len(views),1)
                self.assertNotIn("client_approval",views[0])
                if changed is None:l.approvals.clear()
                else:l.approvals["w1"]=changed
                # Even a still-valid old Station approval cannot authorize
                # a Client Table observation made under another approval.
                from awqm.jobs import Jobs
                class Worker:
                    def __init__(self):self.jobs=Jobs()
                    def submit_detail(self,*args,**kwargs):
                        raise AssertionError("stale client observation scheduled")
                self.assertEqual(l.plan_station({MAC:a},1010,{"w1":Worker()}),[])
                self.assertEqual(l.ingest(read,"w1",s,assoc,bss,[r],q,{MAC:a},1010),0)
                self.assertEqual(l.publish([r],[s],q,{MAC:a},1010),[])
                self.assertFalse(l.rows);self.assertFalse(l.station)
                self.assertFalse(l.correlation.history)
                with tempfile.TemporaryDirectory() as root:
                    st=Store(root,mode="diagnostic");st.save(r)
                    v=DiagnosticView(st,lambda:1010)
                    v.publish({},[(r.radio_id,1000)],client_views=l.views,client_enabled=True)
                    self.assertEqual(v.clients_page()["total"],0)
                l.approvals["w1"]=initial
                self.assertEqual(l.publish([r],[s],q,{MAC:a},1010),[])
                self.assertEqual(l.ingest(d,"w1",s,assoc,bss,[r],q,{MAC:a},1010),1)
                self.assertEqual(len(l.publish([r],[s],q,{MAC:a},1010)),1)

    def test_station_reservation_rechecks_current_association_and_automatic_scope(self):
        from awqm.jobs import Jobs
        from awqm.station_validation import station_target_binding
        r,s,q,a,assoc,bss,d=fixture()
        class Worker:
            def __init__(self):self.jobs=Jobs()
            def submit_detail(self,req,name,target,ttl=60,binding=None):
                return self.jobs.submit(req,name,target,1010,ttl,binding=binding)
        for automatic in (False,True):
            approval=ClientApproval("tag",900,1900,automatic,"ct")
            station=StationApproval("ct",900,1800,"station")
            l=LiveClients({"w1":approval},key=b"fixture",station_approvals={"w1":station})
            self.assertEqual(l.ingest(d,"w1",s,assoc,bss,[r],q,{MAC:a},1010),1)
            self.assertEqual(len(l.publish([r],[s],q,{MAC:a},1010)),1)
            for moved in ({**a,"ap_name":"OTHER"},{**a,"ssid":"OTHER"},{**a,"bssid":"02:00:00:00:01:ff"}):
                w=Worker()
                self.assertEqual(l.plan_station({MAC:moved},1010,{"w1":w}),[])
                self.assertFalse(w.jobs.list(1010))
            w=Worker()
            self.assertEqual(len(l.plan_station({MAC:a},1010,{"w1":w})),int(automatic))
            if automatic:
                self.assertEqual(w.jobs.list(1010)[0].binding,station_target_binding("w1",approval,station,a,s.field_connection))
            self.assertNotIn("binding",l.views[0])
            self.assertIsNone(l.views[0]["airtime"])

    def test_station_reservation_requires_original_connection(self):
        from awqm.jobs import Jobs
        from awqm.station_validation import station_target_binding
        r,s,q,a,assoc,bss,d=fixture()
        approval=ClientApproval("tag",900,1900,True,"ct")
        station=StationApproval("ct",900,1800,"station")
        class Worker:
            def __init__(self):self.jobs=Jobs()
            def submit_detail(self,req,name,target,ttl=60,binding=None):
                return self.jobs.submit(req,name,target,1010,ttl,binding=binding)
        for context in ("","generation1","generation2"):
            with self.subTest(context=context):
                l=LiveClients({"w1":approval},key=b"fixture",station_approvals={"w1":station})
                snap=replace(s,field_connection=context)
                self.assertEqual(l.ingest(d,"w1",snap,assoc,bss,[r],q,{MAC:a},1010),1)
                self.assertEqual(len(l.publish([r],[snap],q,{MAC:a},1010)),1)
                w=Worker()
                self.assertEqual(len(l.plan_station({MAC:a},1010,{"w1":w})),int(bool(context)))
                if context:
                    self.assertEqual(w.jobs.list(1010)[0].binding,station_target_binding("w1",approval,station,a,context))
                else:
                    self.assertFalse(w.jobs.list(1010))
        self.assertNotEqual(station_target_binding("w1",approval,station,a,"generation1"),
                            station_target_binding("w1",approval,station,a,"generation2"))
        with self.assertRaises(ValueError):station_target_binding("w1",approval,station,a,"")

    def test_separate_approval(self):
        with tempfile.TemporaryDirectory() as root:
            p=Path(root);(p/"config").mkdir()
            cfg=SimpleNamespace(root=p,site="fixture")
            a=Approval("w1","192.0.2.1","model","8.10.0.24","key",900,2000,"tag")
            self.assertEqual(load_client_approvals(cfg,{"w1":a},1000),{})
            d={"controller":"w1","radio_tag":"tag","approved_at":950,"valid_until":1800,"automatic":True,
                "reviewed_by":"fixture","checks":{k:True for k in CHECKS}}
            doc={"version":1,"enabled":True,"site":"fixture","contract":"aos8-client-table-v1","controllers":[d]}
            path=p/"config/client-validation.json";path.write_text(json.dumps(doc))
            self.assertTrue(load_client_approvals(cfg,{"w1":a},1000)["w1"].automatic)
            d["checks"]["privacy_approval"]=False;path.write_text(json.dumps(doc))
            with self.assertRaises(ValueError):load_client_approvals(cfg,{"w1":a},1000)
    def test_published_client_data_expires(self):
        r,s,q,a,assoc,bss,d=fixture()
        l=LiveClients({"w1":ClientApproval("tag",900,1900,True)},key=b"fixture")
        l.ingest(d,"w1",s,assoc,bss,[r],q,{MAC:a},1010)
        rows=l.publish([r],[s],q,{MAC:a},1010)
        with tempfile.TemporaryDirectory() as root:
            st=Store(root,mode="diagnostic");st.save(r)
            now=[1010];v=DiagnosticView(st,lambda:now[0])
            v.publish({},[(r.radio_id,1000)],client_views=rows,client_enabled=True)
            self.assertEqual(v.clients_page()["total"],1)
            now[0]=1031
            self.assertEqual(v.clients_page()["total"],0)
            v.publish({},available=False,client_views=rows,client_enabled=True)
            self.assertEqual(v.clients_page()["total"],0)

    def test_worker_rechecks_before_live_cli(self):
        from awqm.worker import ControllerWorker
        from tools.fixtures.fixture_session import FixtureSession
        from unittest.mock import patch
        s=FixtureSession(1)
        now=[1000]
        s.responses["show version"]="ArubaOS (MODEL: Aruba7240XM), Version 8.10.0.24"
        a=Approval("w1","192.0.2.1","Aruba7240XM","8.10.0.24","fixture-key",900,2000,"tag")
        w=ControllerWorker("w1",lambda:s,lambda:now[0],lambda:now[0],mode="standard",
            enable_bss=True,field_approval=a,live_detail=True,client_approval=ClientApproval("tag",900,1900,True))
        with patch("awqm.worker.fingerprint",return_value="fixture-key"):
            for _ in range(7):
                self.assertEqual(w.tick().status,"success")
            from awqm.manual_jobs import bind_ap
            binding=bind_ap("02:00:00:00:00:01")
            job=w.submit_detail("test-live","show ap debug client-table","DEMO-AP-001",binding=binding)
            self.assertTrue(w._live_detail_allowed(job))
            result=w.tick()
            self.assertEqual(result.command,"show ap debug client-table")
            self.assertEqual(result.status,"success")
            self.assertEqual(w.jobs.get(job.job_id).status,"completed")
            self.assertFalse(w.detail_latest) # do not retain raw live detail
            w.client_approval=None
            j=w.submit_detail("test-deny","show ap debug client-table","DEMO-AP-001",binding=binding)
            self.assertIsNone(w.tick())
            self.assertEqual(w.jobs.get(j.job_id).reason,"client_validation_or_freshness_required")
            w.client_approval=ClientApproval("tag",900,1900,True)
            now[0]=1900
            self.assertFalse(w._live_detail_allowed(j))
        w.close()

    def test_selection_rate_limit(self):
        from awqm.jobs import Jobs
        class W:
            def __init__(self):self.jobs=Jobs()
            def submit_detail(self,req,name,target,ttl,binding=None):return self.jobs.submit(req,name,target,1000,ttl,binding=binding)
        r,s,q,a,assoc,bss,d=fixture()
        radios=[replace(r,radio_id=str(i),ap_id=f"site:02:00:00:00:00:{i:02x}",ap_name="AP-"+str(i)) for i in range(8)]
        quality={x.radio_id:{"observed_at":1000,"status":"PERSISTENT","score":50} for x in radios}
        l=LiveClients({"w1":ClientApproval("tag",900,1900,True)})
        workers={"w1":W()}
        self.assertEqual(len(l.plan(radios,[s],quality,1000,workers)),2)
        from awqm.ap_detail_target import binding_from_physical_id
        by_name={r.ap_name:r for r in radios}
        for job in workers["w1"].jobs.pending(1000):
            self.assertEqual(job.binding,binding_from_physical_id(by_name[job.target].ap_id))
        self.assertEqual(l.plan(radios,[s],quality,1001,workers),[])

    def test_four_wlc_live_groups_independent_stale_revoked_and_failed_representative(self):
        from awqm.jobs import Jobs

        now = 1000
        class QueueWorker:
            def __init__(self):
                self.jobs = Jobs()
                self.detail_grants = ({}, {})

            def submit_detail(self, request, name, target, ttl, **identity):
                return self.jobs.submit(request, name, target, now, ttl, **identity)

        base, snapshot, *_ = fixture()
        controllers = ("w1", "w2", "w3", "w4")
        workers = {name: QueueWorker() for name in controllers}
        approval = ClientApproval("tag", 900, 1900, True, "clients")
        live = LiveClients(dict.fromkeys(controllers, approval))
        radios, snapshots, quality, nodes = [], [], {}, []
        for n, name in enumerate(controllers, 1):
            snapshots.append(replace(snapshot, controller=name))
            members = []
            for i in (1, 2, 3):
                physical = f"site:02:00:00:00:{n:02x}:{i:02x}"
                radio = replace(base, radio_id=physical + ":0", ap_id=physical, controller=name, ap_name=f"AP{i}")
                radios.append(radio)
                incident = f"{n * 10 + i:032x}"
                quality[radio.radio_id] = dict(observed_at=now, status="PERSISTENT", score=30+i,
                                               incident_id=incident, incident_first_at=940)
                if i != 3:
                    members.append(incident)
            # These are controller-load review projections. Each has its own
            # two incident IDs even though the AP names and RF geometry match.
            common = dict(status="review_pairs", valid_until=now if name == "w3" else 1091,
                          group_review=dict(groups=[dict(incident_ids=members)]))
            nodes.append(dict(controller=name, load_review=dict(status="review_candidate",
                              radio_at=940 if name == "w4" else now, common_incident_review=common)))
        planned = live.plan(radios, snapshots, quality, now, workers, {"nodes": nodes})
        for name in controllers:
            jobs = [workers[name].jobs.get(job) for owner, job in planned if owner == name]
            expected = ["AP1", "AP3"] if name in ("w1", "w2") else ["AP1", "AP2"]
            self.assertEqual([job.target for job in jobs], expected)
            for job in jobs:
                failed = name == "w1" and job.target == "AP1"
                workers[name].jobs.finish(job.job_id, "failed" if failed else "completed",
                                          "command_failed" if failed else "ok", now)

        now = 1060
        del live.approvals["w2"]
        live.approvals["w3"] = replace(approval, valid_until=now)
        radios = [replace(r, observed_at=now) for r in radios]
        snapshots = [replace(s, observed_at=now, field_until=now if s.controller == "w4" else 1900)
                     for s in snapshots]
        for q in quality.values():
            q["observed_at"] = now
        for node in nodes:
            node["load_review"]["radio_at"] = now
        planned = live.plan(radios, snapshots, quality, now, workers, {"nodes": nodes})
        self.assertEqual([(w, workers[w].jobs.get(job).target) for w, job in planned], [("w1", "AP2")])
        for name in ("w2", "w3", "w4"):
            self.assertEqual(workers[name].detail_grants, ({}, {}))

    def test_failed_table_invalidates_previous_ap_view(self):
        r,s,q,a,assoc,bss,d=fixture()
        l=LiveClients({"w1":ClientApproval("tag",900,1900,True)},key=b"fixture")
        self.assertEqual(l.ingest(d,"w1",s,assoc,bss,[r],q,{MAC:a},1010),1)
        self.assertEqual(len(l.publish([r],[s],q,{MAC:a},1010)),1)
        failed=replace(d,status="parse_error",data=None)
        self.assertEqual(l.ingest(failed,"w1",s,assoc,bss,[r],q,{MAC:a},1011),0)
        self.assertEqual(l.publish([r],[s],q,{MAC:a},1011),[])
