"""Shared AP review evidence: only committed, comparable Radio observations."""
from dataclasses import replace
from unittest import TestCase

from awqm.rf_quality_policy import DEFAULT_RF_POLICY


class ReviewRFTests(TestCase):
    def test_watch_requires_distinct_consecutive_same_metric_and_identity(self):
        from awqm.ap_incident_review import RadioReviewFrames
        frames=RadioReviewFrames()
        identity=("site:fixture","5GHz",44,"epoch")
        def sample(at,util=60,interf=2,noise=-95):
            return dict(observed_at=at,utilization=util,interference=interf,noise=noise)
        def step(at,prior,*,token="r",ident=identity,**values):
            row=sample(at,**values)
            frames.advance("w",at,{token:(ident,row)},prior)
            return row
        def reasons(row,token="r",ident=identity,policy=DEFAULT_RF_POLICY):
            return frames.reasons("w",token,ident,row,policy=policy)
        first=step(60,None)
        self.assertEqual(reasons(first),[])
        self.assertEqual(reasons(step(60,None)),[])  # not a second frame
        second=step(120,60)
        self.assertEqual([(r["kind"],r["metric"],r["first_at"],r["last_at"]) for r in reasons(second)],
                         [("rf_watch","utilization",60,120)])
        self.assertEqual(reasons(second),reasons(second))
        self.assertEqual(frames.reasons("w","r",identity,second,policy=DEFAULT_RF_POLICY,
                                       prior_allowed=lambda stamp: False),[])
        self.assertEqual(reasons(step(180,120,util=5,interf=18)),[]) # other metric
        self.assertEqual(reasons(step(240,180,util=5,interf=18),token="foreign"),[])
        self.assertEqual(reasons(step(300,240,util=5,interf=2)),[]) # valid recovery
        self.assertEqual(reasons(step(360,300,util=5,interf=18)),[])
        self.assertEqual(reasons(step(420,None,util=5,interf=18)),[]) # missed
        self.assertEqual(reasons(step(480,420,util=5,interf=18,ident=("site:fixture","5GHz",48,"epoch")),
                                 ident=("site:fixture","5GHz",48,"epoch")),[])
        self.assertEqual(reasons(second),[]) # old observation invalid
        frames.retain(())
        self.assertEqual(reasons(second),[])

    def test_contiguous_watch_duration_retains_observed_onset_until_real_break(self):
        from awqm.ap_incident_review import RadioReviewFrames
        frames=RadioReviewFrames()
        ident=("site:fixture","5GHz",44,"epoch")
        def step(at,prior,util=60):
            row=dict(observed_at=at,utilization=util,interference=2,noise=-95)
            frames.advance("w",at,{"r":(ident,row)},prior)
            return frames.reasons("w","r",ident,row,policy=DEFAULT_RF_POLICY)
        self.assertEqual(step(100,None),[])
        self.assertEqual(step(160,100)[0]["first_at"],100)
        self.assertEqual(step(220,160)[0]["observed_seconds"],120)
        self.assertEqual(step(280,220)[0]["observed_seconds"],180)
        self.assertEqual(step(340,280,util=5),[])
        self.assertEqual(step(400,340),[])
        self.assertEqual(step(460,400)[0]["first_at"],400)
        self.assertEqual(step(520,None),[])
        self.assertEqual(step(580,520)[0]["first_at"],520)

    def test_bounded_history_reports_unknown_onset_and_scope_does_not_leak(self):
        from awqm.ap_incident_review import RadioReviewFrames
        frames=RadioReviewFrames();ident=("site:fixture","5GHz",44,"epoch")
        for n in range(20):
            at=100+n*60
            row=dict(observed_at=at,utilization=60,interference=2,noise=-95)
            frames.advance("w",at,{"r":(ident,row)},None if n==0 else at-60)
        result=frames.reasons("w","r",ident,row,policy=DEFAULT_RF_POLICY)[0]
        self.assertIsNone(result["first_at"])
        self.assertTrue(result["onset_unconfirmed"])
        self.assertGreaterEqual(result["observed_seconds"],180)
        scoped=frames.reasons("w","r",ident,row,policy=DEFAULT_RF_POLICY,prior_allowed=lambda t:t>=at-120)[0]
        self.assertEqual(scoped["first_at"],at-120)
        self.assertEqual(scoped["observed_seconds"],120)
        self.assertNotIn("onset_unconfirmed",scoped)

    def test_danger_immediate_and_active_custom_policy_is_used_for_both_samples(self):
        from awqm.ap_incident_review import RadioReviewFrames
        frames=RadioReviewFrames()
        ident=("a","5GHz",44,"generation")
        first=dict(observed_at=100,utilization=45,interference=3,noise=-95)
        second=dict(first,observed_at=160)
        frames.advance("w",100,{"r":(ident,first)},None)
        frames.advance("w",160,{"r":(ident,second)},100)
        self.assertEqual(frames.reasons("w","r",ident,second,policy=DEFAULT_RF_POLICY),[])
        policy=replace(DEFAULT_RF_POLICY,util_watch=40)
        self.assertEqual(frames.reasons("w","r",ident,second,policy=policy)[0]["first_at"],100)
        danger=dict(second,observed_at=220,utilization=89)
        frames.advance("w",220,{"r":(ident,danger)},160)
        self.assertEqual(frames.reasons("w","r",ident,danger,policy=policy)[0]["kind"],"rf_danger")
        self.assertEqual(frames.reasons("w","r",ident,danger,policy=policy)[0]["first_at"],220)
        self.assertEqual(frames.reasons("w","r",ident,danger,policy=None),[])
        # A missing metric on the intermediate frame is not continuous.
        bad=dict(first,observed_at=280,utilization=None)
        frames.advance("w",280,{"r":(ident,bad)},220)
        new=dict(first,observed_at=340)
        frames.advance("w",340,{"r":(ident,new)},280)
        self.assertEqual(frames.reasons("w","r",ident,new,policy=policy),[])

    def test_real_publication_and_ap_projection_do_not_count_repaint_or_failed_round(self):
        from test_operator_rf_delta import OperatorRFDeltaTests
        fixture=OperatorRFDeltaTests()
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        self.addCleanup(fixture.store.close)
        from awqm.observations_view import summarize_aps,ap_detail
        def publish(at,prior,util,**kw):
            fixture.publish(at,prior,{0:(util,2,44)},**kw)
        def read():
            row=summarize_aps(fixture.view,source="service")["rows"][0]
            detail=ap_detail(fixture.view,row["id"],source="service",role="operator")
            self.assertEqual(row["operator_reading"]["review_rf_reasons"],
                             detail["operator_reading"]["review_rf_reasons"])
            return row["operator_reading"]["review_rf_reasons"]
        publish(2000,None,60)
        self.assertEqual(read(),[])
        publish(2000,None,60,duplicate=True)
        self.assertEqual(read(),[])
        publish(2060,2000,62)
        self.assertEqual(read()[0]["kind"],"rf_watch")
        self.assertEqual(read()[0]["first_at"],2000)
        publish(2120,2060,62,status="parse_error")
        self.assertEqual(read(),[])
        publish(2180,2120,62)
        self.assertEqual(read(),[])
        publish(2240,2180,89)
        self.assertEqual(read()[0]["kind"],"rf_danger")
        fixture.now+=21
        self.assertEqual(read(),[])


class CaseReviewTests(TestCase):
    def test_priority_and_processing_stage_are_independent_of_latest_note_or_assignment(self):
        from awqm.ap_incident_review import case_workflow,case_priority
        base=dict(source="hang_v15",kind="hang",id="fixture",updated=100,started=20)
        samples=[
            dict(base,id="confirmed",impact=True,actual_work=True,assignee="tech"),
            dict(base,id="down",source="availability",kind="availability",reason="STATE_DOWN",
                 updated=999,assignee="tech",assignee_known=True,action="ack"),
            dict(base,id="hang",suspected=True,action="QUEUED",working=True),
            dict(base,id="rf",source="rf",kind="rf",state="PERSISTENT"),
            dict(base,id="recovered",observed_recovery=80,actual_work=True),
            dict(base,id="closed",source="availability",kind="availability",ended=90,action="ack",
                 assignee_known=True,assignee=None),
        ]
        stages=[case_workflow(row) for row in samples]
        self.assertEqual([row["stage"] for row in stages],
                         ["working","action_needed","action_needed","action_needed","recovery_pending","closed"])
        self.assertEqual([row["assignee_state"] for row in stages],
                         ["assigned","assigned","unconfirmed","unconfirmed","unconfirmed","unassigned"])
        self.assertTrue(stages[-1]["follow_up"])
        self.assertEqual([row["id"] for row in sorted(samples[:5],key=case_priority)],
                         ["confirmed","down","hang","rf","recovered"])

class UnifiedReviewTests(TestCase):
    def test_dedup_priority_recovery_unknown_and_owner_scope(self):
        from awqm.ap_incident_review import project_ap_review
        def ap(token,owner="w",rf=(),fresh=1,maintenance=False):
            return dict(id=token,ap_name="same name",controller=owner,
                        maintenance_active=maintenance,
                        operator_reading=dict(review_rf_reasons=list(rf),
                                              fresh_rows=fresh,scope_rows=1))
        rows=[ap("a"),ap("b",rf=[dict(kind="rf_watch",metric="interference")]),
              ap("c",fresh=0),ap("d"),ap("e",maintenance=True),ap("f")]
        connections=[
            dict(ap_token="a",controller="w",state="disconnected",down_since=10,
                 last_valid=20,occurrences=4),
            dict(ap_token="b",controller="other",state="disconnected"),
            dict(ap_token="c",controller="w",state="unavailable",last_valid=5),
            dict(ap_token="e",controller="w",state="disconnected"),
            dict(ap_token="f",controller="w",state="connected")]
        incidents=[dict(target="a",controller="w",impact=True,id="case1"),
                   dict(target="a",controller="w",impact=True,id="case2"),
                   dict(target="d",controller="w",impact=False,id="old"),
                   dict(target="b",controller="other",impact=True,id="foreign")]
        counts,selected=project_ap_review(rows,connections=connections,hangs=[],
                                         incidents=incidents,mode="review")
        self.assertEqual([r["id"] for r in selected],["a","e","b"])
        self.assertEqual([r["kind"] for r in selected[0]["review"]["reasons"]],
                         ["impact","down","repeat"])
        self.assertEqual(counts["confirmed"],1)
        self.assertEqual(counts["review"],3)
        self.assertEqual(counts["unknown"],2)
        self.assertEqual(counts["normal"],1)
        self.assertEqual(counts["all"],6)
        _,selected=project_ap_review(rows,connections=[dict(ap_token="a",controller="w",state="connected")],
                                     hangs=[],incidents=[],mode="review")
        self.assertEqual([r["id"] for r in selected],["b"])

    def test_missing_exact_connection_is_unknown_in_list_and_detail(self):
        from awqm.ap_incident_review import project_ap_review,project_ap_detail
        rows=[dict(id=token,controller="w",ap_name=token,published_at=100,
            operator_reading=dict(fresh_rows=1,scope_rows=1,review_rf_reasons=[]))
            for token in ("missing","positive")]
        coverage=dict(connection="partial",hang="ready",incidents="ready")
        connections=[dict(ap_token="positive",controller="w",state="connected",last_valid=100)]
        counts,all_rows=project_ap_review(rows,connections=connections,hangs=[],incidents=[],
            mode="all",coverage=coverage)
        self.assertEqual(counts["unknown"],1)
        self.assertEqual(counts["review"],0)
        actual=[project_ap_detail(r,dict(publication=100,coverage=coverage,connections=connections),
                                  maintained=False)["review"]["unknown"] for r in rows]
        self.assertEqual(actual,[True,False])
        self.assertEqual(actual,[r["review"]["unknown"] for r in all_rows])

    def test_work_order_2000_ap_cohort_and_case_counts_are_distinct(self):
        # Explicit synthetic evidence inputs exercise the production shared
        # projection, not a claim of 2000 live devices or browser timings.
        from awqm.ap_incident_review import project_ap_review, compact_noc_review, case_workflow
        now=1735788840
        rows=[dict(id=f"ap{i}",controller="w1" if i%2 else "w2",ap_name=f"TEST-{i}",
                   operator_reading=dict(fresh_rows=1,scope_rows=1,review_rf_reasons=[]))
              for i in range(2000)]
        connections=[dict(ap_token=r["id"],controller=r["controller"],state="connected",last_valid=now)
                     for r in rows]
        for i,seconds in ((0,1260),(1,420)):
            connections[i].update(state="disconnected",down_since=now-seconds)
        connections[1]["occurrences"]=4
        for i in (7,8):
            connections[i].update(state="unavailable")
        rows[3]["operator_reading"]["review_rf_reasons"]=[dict(kind="rf_danger",metric="utilization",value=89)]
        rows[4]["operator_reading"]["review_rf_reasons"]=[dict(kind="rf_watch",metric="interference",value=18)]
        hangs=[dict(ap_token="ap2",controller="w2",observed_at=now)]
        def event(i,ident,kind,**data):
            row=dict(id=ident,source=kind,kind=kind,target=rows[i]["id"],controller=rows[i]["controller"],
                     started=now-1800,impact=False,**data)
            row["workflow"]=case_workflow(row)
            return row
        cases=[event(0,"H-201","hang",actual_work=True,assignee="fixture"),
               event(1,"D-107","availability",reason="STATE_DOWN"),
               event(2,"H-204","hang",suspected=True),
               event(3,"R-311","rf"),
               event(5,"V-123","availability",observed_recovery=now-240)]
        cases[0].update(impact=True,impact_at=now-1080)
        coverage=dict(connection="observed",hang="ready",incidents="ready")
        counts,cohort=project_ap_review(rows,connections=connections,hangs=hangs,incidents=cases,
                                        mode="all",coverage=coverage)
        self.assertEqual(counts,dict(all=2000,review=5,confirmed=1,unknown=2,normal=1993,
                                     by_reason=dict(impact=1,down=1,hang=1,rf_danger=1,rf_watch=1)))
        counts["coverage"]=coverage
        noc=compact_noc_review(cohort,counts,cases,narrow=False,at=now)
        self.assertEqual({r["id"] for r in noc["rows"]},{f"ap{i}" for i in range(5)})
        self.assertEqual(noc["cases"],dict(total=5,impact_confirmed=1,action_needed=3,
                         working=1,recovery_pending=1,held=0,complete=True))
        self.assertEqual([r["id"] for r in noc["confirmed_cases"]],["H-201"])
        self.assertEqual([r["kind"] for r in noc["rows"][0]["review"]["reasons"]],["impact","down"])
        self.assertEqual({r["kind"] for r in cohort[1]["review"]["reasons"]},{"down","repeat"})
        self.assertNotIn("ap5",{r["id"] for r in noc["rows"]})
        self.assertEqual(noc["rows"][0]["review"]["reasons"][1]["observed_seconds"],1260)

    def test_paused_publication_keeps_authorized_open_case_but_scope_change_withholds_it(self):
        from tempfile import TemporaryDirectory
        from pathlib import Path
        from types import SimpleNamespace
        from unittest.mock import patch
        from test_incident_workspace import synthetic_inventory
        from awqm.ap_incident_review import load_review_context
        with TemporaryDirectory() as tmp:
            root=Path(tmp);view=synthetic_inventory(root,1735788840,3)
            try:
                case=dict(id="confirmed",source="hang",controller="WLC-1",target="a",impact=True,can_open=True)
                context=dict(root=root,owner=True,admin=True)
                view.meta["paused"]=True
                with patch("awqm.incident_workspace.cases",return_value=dict(rows=[case],complete=True)):
                    result=load_review_context(view,context)
                self.assertEqual(result["case_rows"],[dict(case,target=None,can_open=False)])
                self.assertFalse(result["incidents"])
                self.assertFalse(result["complete"])
                self.assertEqual(result["coverage"]["connection"],"changed")
                # A concurrent authorization/membership change may not
                # retain a case from the old scope even when it was confirmed.
                def change(*args,**kwargs):
                    view.observation_scope=SimpleNamespace(slots={"WLC-2"})
                    return dict(rows=[case],complete=True)
                with patch("awqm.incident_workspace.cases",side_effect=change):
                    result=load_review_context(view,context)
                self.assertEqual(result["case_rows"],[])
                self.assertEqual(result["coverage"]["incidents"],"changed")
            finally:
                view.store.close()

    def test_projection_before_paging_and_actual_radio_scope(self):
        from tempfile import TemporaryDirectory
        from pathlib import Path
        from test_incident_workspace import synthetic_inventory
        from awqm.observations_view import summarize_aps
        with TemporaryDirectory() as tmp:
            view=synthetic_inventory(Path(tmp),1735788840,2000)
            try:
                all_rows=summarize_aps(view,source="service",size=200,page=10)["rows"]
                last=all_rows[-1]["id"]
                context=dict(connections=[],hangs=[],incidents=[
                    dict(target=last,controller="WLC-1",impact=True,id="fixture")],complete=True)
                result=summarize_aps(view,source="service",size=1,review_mode="review",
                                     review_context=context)
                self.assertEqual(result["total"],1)
                self.assertEqual(result["rows"][0]["id"],last)
                self.assertEqual(result["review_summary"]["all"],2000)
                outside=summarize_aps(view,source="service",controller="WLC-2",
                                       review_mode="review",review_context=context)
                self.assertEqual(outside["total"],0)
            finally:
                view.store.close()

    def test_exact_ledger_only_inventory_and_conflicting_same_mac_never_merge_by_name(self):
        from tempfile import TemporaryDirectory
        from pathlib import Path
        from test_incident_workspace import synthetic_inventory
        from awqm.ap_incident_review import link_review_inventory
        with TemporaryDirectory() as tmp:
            view=synthetic_inventory(Path(tmp),1735788840,3)
            try:
                pid=view.ap_index[view.rows[0]["id"]]
                ledger=[dict(_review_uid=pid,ref="a",controller="WLC-1",state="disconnected",name="same"),
                        dict(_review_uid="site:02:00:00:00:ff:01",ref="b",controller="WLC-1",state="disconnected",name="same"),
                        dict(_review_uid="other:"+pid.partition(":")[2],ref="c",controller="WLC-2",state="unavailable",name="same"),
                        dict(ref="d",controller="WLC-1",state="unavailable",name="same")]
                rows,only,unlinked=link_review_inventory(view,ledger)
                self.assertEqual(rows[0]["ap_token"],view.token("obs-ap\0"+pid))
                self.assertEqual([r["ref"] for r in only],["b"])
                self.assertEqual(unlinked,2)
                self.assertNotIn("_review_uid",str((rows,only)))
                self.assertNotIn(pid,str((rows,only)))
            finally:
                view.store.close()

    def test_ap_total_sort_after_current_down_withholds_prior_radio_total(self):
        from tempfile import TemporaryDirectory
        from pathlib import Path
        from awqm.diagnostic_view import DiagnosticView
        from awqm.model import Radio
        from awqm.storage import Store
        from awqm.observations_view import summarize_aps
        now=1735788840
        with TemporaryDirectory() as tmp, Store(Path(tmp),mode="diagnostic") as store:
            samples=[]
            for ident,name,count in ((1,"A-Down",100),(2,"Z-Measured",10)):
                ap=f"site:02:00:00:00:00:{ident:02x}"
                samples.append(Radio(ap+":0",ap,name,"WLC-1","5GHz",44,now-5,82,
                                     2,-95,count,source="aos8-cli-unvalidated"))
            store.save_batch(samples)
            view=DiagnosticView(store,lambda:now)
            view.publish({},[(row.radio_id,row.observed_at) for row in samples])
            def read(**kw):
                return summarize_aps(view,source="service",**kw)["rows"]
            before=read(sort="total_clients")
            self.assertEqual([(r["ap_name"],r["operator_reading"]["total_clients"]) for r in before],
                             [("A-Down",100),("Z-Measured",10)])
            down=before[0]["id"]
            context=dict(connections=[dict(ap_token=down,controller="WLC-1",state="disconnected",
                down_since=now-2,last_valid=now,ref="down")],hangs=[],incidents=[],complete=True)
            # Both are Radio-backed APs, but only one currently measured.
            for mode in ("all","review"):
                for ordering in ("total_clients","total_clients_asc"):
                    first=read(size=1,page=1,sort=ordering,review_mode=mode,review_context=context)
                    second=read(size=1,page=2,sort=ordering,review_mode=mode,review_context=context)
                    self.assertEqual([(r["ap_name"],r["operator_reading"]["total_clients"]) for r in first],
                                     [("Z-Measured",10)])
                    self.assertEqual([(r["ap_name"],r["operator_reading"]["total_clients"]) for r in second],
                                     [("A-Down",None)])
                    self.assertTrue(all(not r.get("ledger_only") for r in first+second))
            names=read(sort="name",review_mode="all",review_context=context)
            self.assertEqual([r["ap_name"] for r in names],["A-Down","Z-Measured"])
            # An old display-only maintenance hint cannot demote an explicit pin.
            from types import SimpleNamespace
            interests=SimpleNamespace(ap_fingerprint=lambda physical:physical)
            pin=view.token("physical-ap\0"+samples[0].ap_id)
            pinned=read(sort="total_clients",review_mode="all",review_context=context,
                        interests=interests,pins=[pin])
            self.assertEqual([r["ap_name"] for r in pinned],["A-Down","Z-Measured"])
            suppressed=read(sort="total_clients",review_mode="all",review_context=context,
                            interests=interests,pins=[pin],maintenance=before[0]["maintenance_id"])
            self.assertEqual(suppressed,pinned)
            rf=read(sort="utilization",review_mode="all",review_context=context)
            self.assertEqual([r["ap_name"] for r in rf],["A-Down","Z-Measured"])

    def test_legacy_maintenance_cannot_hide_a_ledger_only_down_ap(self):
        from tempfile import TemporaryDirectory
        from pathlib import Path
        from test_incident_workspace import synthetic_inventory
        from awqm.ap_incident_review import load_review_context
        from awqm.observations_view import summarize_aps
        with TemporaryDirectory() as tmp:
            root=Path(tmp);now=1735788840
            view=synthetic_inventory(root,now,2)
            try:
                stability=view.store.stability
                stability.configure({"enabled":True,"scopes":[dict(site="site",scope="east",
                    controllers=["WLC-1"],skew=30,uptime_verified=False)]},
                    actor="fixture",version=0,now=now-30,reason="synthetic")
                uid="site:02:00:00:00:ff:01"
                with stability.write() as tx:
                    tx.put("watermarks",uid,dict(uid=uid,site="site",scope="east",controller="WLC-1",
                        service="service",name="A-Maintained",at=now,deadline=now+600,
                        state="DOWN",severity="warning",risk="R0",last_valid=now,metrics={}))
                    tx.put("peers","east",dict(at=now,state="success",scope="east"))
                context=load_review_context(view,dict(root=root,owner=True,admin=True,registered=("WLC-1",)))
                [ledger]=context["ledger_only"]
                maintenance=ledger["maintenance_id"]
                self.assertEqual(maintenance,view.token("maintenance-ap\0"+uid))
                def read(mode,sort,page,size=1):
                    return summarize_aps(view,source="service",review_mode=mode,sort=sort,maintenance=maintenance,
                        review_context=context,page=page,size=size)["rows"]
                for order in ("name","utilization","total_clients","recent_change","severity",""):
                    baseline = summarize_aps(view,source="service",review_mode="all",sort=order,
                                             review_context=context,page=1,size=3)["rows"]
                    self.assertEqual(read("all",order,1,3), baseline)
                self.assertEqual(read("review","name",1)[0]["ap_name"], "A-Maintained")
                current=read("all","name",2)[0]
                context["incidents"]=[dict(id="radio-case",target=current["id"],controller="WLC-1",impact=True),
                    dict(id="ledger-case",target=ledger["ap_token"],controller="WLC-1",impact=True)]
                self.assertEqual(read("review","name",2)[0]["ap_name"],current["ap_name"])
                self.assertEqual(read("review","name",1)[0]["ap_name"],"A-Maintained")
            finally:
                view.store.close()

    def test_explicit_sort_spans_radio_and_ledger_only_ap_before_pagination(self):
        from tempfile import TemporaryDirectory
        from pathlib import Path
        from test_incident_workspace import synthetic_inventory
        from awqm.observations_view import summarize_aps
        with TemporaryDirectory() as tmp:
            view=synthetic_inventory(Path(tmp),1735788840,3)
            try:
                # Real physical AP names TEST-AP-... sort after this ledger-only AP.
                connection=dict(ap_token="a"*32,controller="WLC-1",name="A-Ledger",
                    ref="b"*32,state="disconnected",last_valid=1735788840)
                context=dict(connections=[connection],ledger_only=[connection],hangs=[],incidents=[],complete=True)
                def fetch(mode,sort):
                    result=summarize_aps(view,source="service",size=1,page=1,sort=sort,
                        review_mode=mode,review_context=context)
                    return result["rows"][0]["ap_name"]
                self.assertEqual(fetch("all","name"),"A-Ledger")
                self.assertEqual(fetch("all","utilization"),"TEST-AP-0001")
                self.assertEqual(fetch("all","utilization_asc"),"TEST-AP-0001")
                # Both AP types have review evidence; explicitly choose name order.
                radio=view.token("obs-ap\0"+view.ap_index[view.rows[0]["id"]])
                context["incidents"]=[dict(id="fixture",target=radio,controller="WLC-1",impact=True)]
                self.assertEqual(fetch("review","name"),"A-Ledger")
                self.assertNotEqual(fetch("review","utilization"),"A-Ledger")
            finally:
                view.store.close()

    def test_real_scoped_committed_service_inventory_joins_before_page_with_no_radio(self):
        from tempfile import TemporaryDirectory
        from pathlib import Path
        from test_incident_workspace import synthetic_inventory
        from awqm.ap_incident_review import load_review_context
        from awqm.observations_view import summarize_aps
        from awqm.operations_queries import read_query
        from urllib.parse import urlsplit
        with TemporaryDirectory() as tmp:
            root=Path(tmp); now=1735788840
            view=synthetic_inventory(root,now,3)
            try:
                stability=view.store.stability
                stability.configure({"enabled":True,"scopes":[dict(site="site",scope="east",
                    controllers=["WLC-1"],skew=30,uptime_verified=False)]},
                    actor="fixture",version=0,now=now-30,reason="synthetic")
                with stability.write() as tx:
                    for i in range(40):
                        uid=f"site:02:00:00:00:ff:{i:02x}"
                        tx.put("watermarks",uid,dict(uid=uid,site="site",scope="east",controller="WLC-1",
                            service="service",name=f"Ledger-{i:02x}",at=now,deadline=now+600,
                            state="UNKNOWN" if i==39 else "DOWN",severity="warning",risk="R0",
                            last_valid=now,metrics={}))
                    tx.put("peers","east",dict(at=now,state="success",scope="east"))
                ctx={"root":root,"owner":True,"admin":True,"registered":("WLC-1",)}
                context=load_review_context(view,ctx)
                self.assertEqual(len(context["ledger_only"]),40)
                self.assertEqual(context["unlinked_connection"],0)
                result=summarize_aps(view,source="service",size=10,page=4,
                    review_mode="review",review_context=context)
                self.assertEqual((result["total"],len(result["rows"])),(39,9))
                self.assertTrue(all(row["ledger_only"] for row in result["rows"]))
                self.assertEqual(result["review_summary"]["all"],43)
                self.assertEqual(result["review_summary"]["unknown"],4) # three RF APs lack exact connection evidence + one ledger UNKNOWN
                self.assertNotIn("site:02:",str(result))
                from awqm.ap_incident_review import noc_review_frame
                noc=noc_review_frame(view,ctx,{},source="service",rf_list_reference=(DEFAULT_RF_POLICY,"standard"))
                self.assertEqual(result["review_summary"]["by_reason"], {"down":39})
                self.assertEqual(noc["summary"],result["review_summary"])
                self.assertEqual(len(noc["rows"]),39)
                self.assertEqual(len({row["id"] for row in noc["rows"]}),39)
                self.assertNotIn("site:02:",str(noc))
                status,_=read_query(urlsplit("/api/observations/aps?review=all"),view,None,role="guest",incident_context=ctx)
                self.assertEqual(status,403)
            finally:
                view.store.close()

class CurrentAPStatusTests(TestCase):
    def setUp(self):
        from pathlib import Path
        from tempfile import TemporaryDirectory
        from awqm.model import Radio
        from awqm.storage import Store
        from awqm.diagnostic_view import DiagnosticView
        self.now=1735788840
        root=Path(self.enterContext(TemporaryDirectory()))
        store=Store(root/"data", mode="diagnostic")
        self.addCleanup(store.close)
        self.view=DiagnosticView(store,lambda:self.now, selected_controllers=("A","B"))
        def sample(number, slot, utilization, noise=-96):
            key=f"site:02:00:00:00:00:{number:02x}"
            return Radio(key+":0",key,"Same" if number<3 else f"AP-{number}",slot,"5GHz",44,
                         self.now,utilization,5,noise,7,source="aos8-cli-unvalidated")
        self.samples=[sample(1,"A",88),sample(2,"B",20),sample(3,"B",10,None),sample(4,"B",93)]
        store.save_batch(self.samples)
        self.publish()
        self.tokens=[self.view.token("obs-ap\0"+r.ap_id) for r in self.samples]
        self.ctx=dict(publication=self.now, complete=True,
            connections=[dict(ap_token=token, controller="B", state="connected",
                              occurrences=0, last_valid=self.now) for token in self.tokens[1:]])

    def publish(self):
        self.view.publish({},[(r.radio_id,r.observed_at) for r in self.samples])

    def listing(self, mode="all", **options):
        from awqm.observations_view import summarize_aps
        return summarize_aps(self.view,source="desktop",review_mode=mode,review_context=self.ctx,**options)

    def detail(self, index):
        from awqm.ap_incident_review import project_ap_detail
        from awqm.observations_view import ap_detail
        raw=ap_detail(self.view,self.tokens[index],source="desktop",role="operator",collection=self.ctx)
        return project_ap_detail(raw,self.ctx,maintained=False)

    def test_each_ap_in_one_category_and_valid_danger_wins_over_missing_connection(self):
        summary=self.listing("review",size=1)["review_summary"]
        self.assertEqual((summary["all"],summary["review"],summary["normal"],summary["unknown"]),(4,2,1,1))
        self.assertEqual(summary["by_reason"], {"rf_danger":2})
        seen=set()
        for mode in ("normal","review","unknown"):
            result=self.listing(mode)
            self.assertEqual(result["review_summary"],summary)
            self.assertEqual(result["total"],summary[mode])
            for row in result["rows"]:
                self.assertNotIn(row["id"],seen)
                seen.add(row["id"])
                i=self.tokens.index(row["id"])
                self.assertEqual(row["duplicate_name"],i<2)
                self.assertEqual(row["review"]["status"],mode)
                self.assertEqual(self.detail(i)["review"]["status"],mode)
        self.assertEqual(seen,set(self.tokens))
        mixed=self.detail(0)["review"]
        self.assertTrue(mixed["partial"])
        self.assertFalse(mixed["unknown"])
        self.assertEqual(mixed["connection_state"],"unavailable")
        self.assertEqual(self.listing("normal")["rows"][0]["operator_reading"]["total_clients"],7)

    def test_one_wlc_pause_stale_after_resume_and_first_new_receipt(self):
        self.ctx.update(paused_controllers={"A"},stopped_at={"A":self.now})
        self.ctx["connections"].append(dict(ap_token=self.tokens[0],controller="A",
                                            state="disconnected",last_valid=self.now))
        self.ctx["incidents"]=[dict(id="old",target=self.tokens[0],controller="A",impact=True,started=self.now-60)]
        summary=self.listing()["review_summary"]
        self.assertEqual((summary["normal"],summary["review"],summary["unknown"]),(1,1,2))
        for phase in ("paused","awaiting"):
            row=next(r for r in self.listing("unknown")["rows"] if r["id"]==self.tokens[0])
            for item in (row,self.detail(0)):
                self.assertIsNone(item["operator_reading"]["total_clients"])
                self.assertEqual(item["operator_reading"]["client_total"]["reason"], "no_current_count")
                self.assertEqual(item["operator_reading"]["client_total"]["state"], "delayed")
                self.assertEqual(item["operator_reading"]["clients_by_band"], {})
                self.assertEqual(item["review"]["collection_state"],phase)
                self.assertEqual(item["review"]["status"],"unknown")
                self.assertEqual(item["review"]["reasons"],[])
                self.assertEqual(item["review"]["last_measurement"],dict(
                    observed_at=self.now,utilization=88,interference=5,noise=-96,band="5GHz",channel=44))
            self.ctx["paused_controllers"]=set()
        self.now+=5
        self.samples[0]=replace(self.samples[0],observed_at=self.now)
        self.view.store.save(self.samples[0])
        self.publish()
        self.ctx["publication"]=self.now
        self.assertEqual(self.detail(0)["review"]["status"],"review")
        self.assertEqual(self.detail(0)["review"]["representative"],"rf_danger")
        self.assertEqual(self.listing("review")["total"],2)

    def test_all_paused_or_expired_uses_one_last_radio_sample_without_current_counts(self):
        other=replace(self.samples[0],radio_id=self.samples[0].ap_id+":1",band="2.4GHz",
                      channel=1,observed_at=self.now-30,utilization=99,interference=90,noise=-62)
        self.view.store.save(other)
        self.publish()
        self.now+=21
        for paused in (False,True):
            if paused:
                self.view.publish({"paused":True},available=False)
                self.ctx["publication"]=self.now
            result=self.listing("unknown")
            self.assertEqual(result["total"],4)
            self.assertEqual(result["review_summary"]["review"],0)
            item=next(r for r in result["rows"] if r["id"]==self.tokens[0])
            self.assertEqual(item["review"]["collection_state"],"paused" if paused else "unavailable")
            self.assertEqual(item["review"]["last_measurement"],dict(
                observed_at=self.now-21,utilization=88,interference=5,noise=-96,band="5GHz",channel=44))
            self.assertIsNone(item["operator_reading"]["total_clients"])


class SharedNocReviewTests(TestCase):
    def test_one_review_ap_per_identity_and_separate_case_counts_without_truncation(self):
        from awqm.ap_incident_review import compact_noc_review
        reviewed=[]
        for i in range(32):
            reviewed.append(dict(id=str(i),ap_name="AP-"+str(i),controller="WLC-1",
                review=dict(reasons=[dict(kind="down",first_at=10,last_at=20)],confirmed=False,unknown=False,
                            representative="down"),operator_reading={}))
        cases=[dict(id="case-one",source="availability",target="0",controller="WLC-1",name="AP-0",
                    impact=True,started=10,updated=20,workflow=dict(stage="working")),
               dict(id="case-two",source="hang",target="0",controller="WLC-1",name="AP-0",
                    impact=False,started=11,updated=21,workflow=dict(stage="action_needed")),
               dict(id="case-unknown",source="hang",target=None,controller="WLC-1",name="",
                    impact=True,started=9,updated=20,workflow=dict(stage="action_needed"))]
        summary=dict(all=33,review=32,confirmed=1,unknown=1,complete=True)
        result=compact_noc_review(reviewed,summary,cases,narrow=False,at=20)
        self.assertEqual(len(result["rows"]),32)
        self.assertEqual(result["cases"]["total"],3)
        self.assertEqual(result["cases"]["impact_confirmed"],2)
        self.assertEqual(len(result["confirmed_cases"]),2)
        self.assertEqual(len(result["rows"][0]["cases"]),2)
        self.assertEqual(result["summary"],summary)
        narrow=compact_noc_review(reviewed,summary,cases,narrow=True,at=20)
        self.assertEqual(narrow["cases"]["total"],2)
        self.assertFalse(narrow["cases"]["complete"])
        self.assertNotIn("case-unknown",[row["id"] for row in narrow["confirmed_cases"]])

class ApDetailReviewTests(TestCase):
    def test_sqlite_real_impact_times_are_finite_epoch_seconds_not_unknown(self):
        import sqlite3
        from contextlib import closing
        from awqm.ap_incident_review import normalize_impact_at
        with closing(sqlite3.connect(":memory:")) as db:
            db.execute("CREATE TABLE observations (impact_at REAL)")
            db.execute("INSERT INTO observations VALUES (120.75)")
            value=db.execute("SELECT impact_at FROM observations").fetchone()[0]
        self.assertIs(type(value),float)
        self.assertEqual(normalize_impact_at(value),120)
        for bad in (None,True,False,float("nan"),float("inf"),-1,2**54,"120"):
            self.assertIsNone(normalize_impact_at(bad))

    def test_current_detail_composes_reasons_with_exact_case_and_withholds_down_count(self):
        from awqm.ap_incident_review import project_ap_detail
        detail=dict(id="a",ap_name="AP-F",controller="w",published_at=100,
            operator_reading=dict(fresh_rows=1,scope_rows=1,total_clients=8,
                client_total=dict(state="confirmed",observed_at=60),
                review_rf_reasons=[dict(kind="rf_danger",metric="utilization",value=89,first_at=60,last_at=60)]))
        context=dict(publication=100,coverage=dict(incidents="ready",connection="observed",hang="ready"),
            connections=[dict(ap_token="a",controller="w",state="disconnected",down_since=80,last_valid=100,ref="r",occurrences=2)],
            hangs=[dict(ap_token="a",controller="w",observed_at=90,incident_id="h")],
            incidents=[dict(id="case",source="availability",controller="w",target="a",impact=True,started=80,updated=90),
                       dict(id="foreign",source="availability",controller="other",target="a",impact=True)])
        result=project_ap_detail(detail,context,maintained=False)
        self.assertEqual([r["kind"] for r in result["review"]["reasons"]],["impact","down","hang","repeat","rf_danger"])
        self.assertEqual(result["review"]["service_impact"],"confirmed")
        self.assertEqual(result["review"]["cases"],[dict(id="case",source="availability",controller="w",started=80,updated=90)])
        self.assertEqual(result["prior_client_total"],dict(count=8,observed_at=60,basis="confirmed"))
        self.assertIsNone(result["operator_reading"]["total_clients"])
        self.assertEqual(detail["operator_reading"]["total_clients"],8)
        self.assertTrue(result["review"]["unknown"] is False)
        stale=project_ap_detail(detail,dict(context,publication=101),maintained=False)
        self.assertEqual(stale["review"]["representative"],"unknown")
        self.assertEqual(stale["review"]["service_impact"],"unconfirmed")
        self.assertEqual(stale["review"]["cases"],[])
        self.assertIsNone(stale["operator_reading"]["total_clients"])
        held=project_ap_detail(detail,context,maintained=True)
        self.assertEqual(held, result)
        self.assertEqual(held["review"]["service_impact"],"confirmed")
