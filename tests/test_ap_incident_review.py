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
