import json,tempfile,unittest,sqlite3
from pathlib import Path
from contextlib import closing
from unittest.mock import patch
from dataclasses import replace

from awqm.aos8 import ControllerSnapshot,merge_radios
from awqm.cluster_transition_review import ClusterTransitionReview
from awqm.cluster_transition_archive import ClusterTransitionArchive
from awqm.diagnostic_view import DiagnosticView
from awqm.quality_ledger import QualityLedger
from awqm.storage import Store
from awqm.cluster import MEMBERSHIP,group_membership
from awqm.worker import Reading


class ClusterTransitionReviewTests(unittest.TestCase):
    def setUp(self):
        self.review=ClusterTransitionReview(("w1","w2"))
        self.frames={n:{"connected":True,"_field_connection":n+":1"} for n in ("w1","w2")}
        self.tmp=tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.store=Store(self.tmp.name,mode="diagnostic")
        self.ledger=QualityLedger(self.store)

    def sample(self,at,owner,*,risk=False,channel=44,split=False,controls=False,prior_risk_controls=False,reverse=False):
        inv=[{"name":"private-ap","ip":"192.0.2.10","mac":"00:11:22:33:44:55"}]
        active=[{"name":"private-ap","ip":"192.0.2.10","roles":["A"],
                 "radios":[{"band":"5GHz","channel":channel,"radio_id":0,"clients":1}]}]
        rf=[{"name":"private-ap","ip":"192.0.2.10","service":True,"band":"5GHz",
             "channel":channel,"mode":"AP","utilization":90 if risk else 20,
             "interference":30 if risk else 2,"noise":-95}]
        act={n:list(active) if n==owner or split else [] for n in ("w1","w2")}
        readings={n:list(rf) if n==owner else [] for n in ("w1","w2")}
        control_rows=[]
        if controls:
            control_rows.extend(((1,owner,False),(2,"w2",False),(3,"w1",risk)))
        if prior_risk_controls:
            control_rows.extend(((4,owner,True),(5,owner,not risk)))
        if reverse:
            control_rows.append((6,"w2" if owner=="w1" else "w1",False))
        if control_rows:
            for i,control_owner,control_risk in control_rows:
                name="control-ap-"+str(i)
                ip="192.0.2."+str(10+i)
                inv.append({"name":name,"ip":ip,"mac":"00:11:22:33:44:"+str(55+i)})
                act[control_owner].append({"name":name,"ip":ip,"roles":["A"],
                    "radios":[{"band":"5GHz","channel":44,"radio_id":0,"clients":1}]})
                readings[control_owner].append({"name":name,"ip":ip,"service":True,"band":"5GHz",
                    "channel":44,"mode":"AP","utilization":90 if control_risk else 20,
                    "interference":30 if control_risk else 2,"noise":-95})
        snaps=[ControllerSnapshot(n,at,inv,act[n],
                    readings[n],inventory_at=at,anchor_at=at,
                    field_tag="approval-"+n,field_until=1400,field_connection=n+":1",
                    field_profile="standard") for n in ("w1","w2")]
        radios,_=merge_radios(snaps,site="test-site")
        self.store.save_batch(radios)
        q=self.ledger.evaluate(radios,snaps,at,{r.radio_id:r.observed_at for r in radios})
        return snaps,radios,q

    def observe(self,sample,now):
        return self.review.observe(sample[0],self.frames,sample[1],sample[2],now)

    def test_merge_ledger_transition_and_web_expiry(self):
        self.assertEqual(self.observe(self.sample(1000,"w1"),1000)["status"],"not_evaluated")
        after=self.sample(1060,"w2",risk=True)
        observed=self.observe(after,1060)
        self.assertEqual(observed["rows"],[{"from":"w1","to":"w2","ap_count":1,"radio_count":1}])
        self.assertEqual(observed["gauge_comparisons"],[{
            "from":"w1","to":"w2","radio_count":1,
            "prior":{"utilization":{"min":20,"max":20},"interference":{"min":2,"max":2},
                     "noise":{"min":-95,"max":-95}},
            "current":{"utilization":{"min":90,"max":90},"interference":{"min":30,"max":30},
                       "noise":{"min":-95,"max":-95}}}])
        self.assertEqual(observed["cause_assessment"],"withheld_epoch_change")
        self.assertEqual(observed["service_impact"],"unverified")
        self.assertFalse(observed["verified"])
        self.assertNotIn("private-ap",json.dumps(observed))
        self.assertNotIn("00:11",json.dumps(observed))
        self.assertEqual(self.observe(after,1061),observed)
        clock=[1061]
        view=DiagnosticView(self.store,lambda:clock[0])
        meta={"cluster":{"nodes":[],"transition_review":observed}}
        view.publish(meta)
        public=view.page()["cluster"]["transition_review"]
        self.assertEqual(public["rows"],observed["rows"])
        self.assertEqual(public["gauge_comparisons"],observed["gauge_comparisons"])
        observed["gauge_comparisons"][0]["prior"]["noise"]["min"]=-1
        self.assertEqual(self.observe(after,1062)["gauge_comparisons"][0]["prior"]["noise"]["min"],-95)
        self.assertNotIn("valid_until",public)
        clock[0]=observed["valid_until"]
        view.publish(meta)
        self.assertEqual(view.page()["cluster"]["transition_review"],
            {"status":"not_evaluated","reason":"stale_or_paused"})
        clock[0]=1061
        view.publish(dict(meta,paused=True))
        self.assertEqual(view.page()["cluster"]["transition_review"]["status"],"not_evaluated")
        self.assertIn("valid_until",observed)

    def test_same_window_shortened_baseline_cannot_be_renewed(self):
        before=self.sample(1000,"w1")
        self.observe(before,1000)
        shortened=([replace(s,field_until=1030) for s in before[0]],before[1],before[2])
        self.observe(shortened,1001)
        self.observe(before,1002)
        self.assertEqual(self.observe(self.sample(1060,"w2",risk=True),1060),
                         {"status":"not_evaluated","reason":"new_window_required"})
        # Fresh, nonoverlapping windows can still form a new comparison.
        self.assertEqual(self.observe(self.sample(1120,"w1"),1120)["status"],
                         "comparison_observation")
        self.assertEqual(self.observe(self.sample(1180,"w2",risk=True),1180)["status"],
                         "transition_observation")

    def test_same_window_shortened_result_cannot_be_renewed(self):
        self.observe(self.sample(1000,"w1"),1000)
        after=self.sample(1060,"w2",risk=True)
        initial=self.observe(after,1060)
        self.assertGreater(initial["valid_until"],1065)
        shortened=(after[0],after[1],
                   {rid:dict(q,valid_until=1065) for rid,q in after[2].items()})
        clipped=self.observe(shortened,1061)
        self.assertEqual(clipped["valid_until"],1065)
        # A later publication of the original metadata cannot resurrect
        # the original deadline, even without observing the expiry itself.
        restored=self.observe(after,1064)
        self.assertEqual(restored["valid_until"],1065)
        self.assertEqual(restored["rows"],initial["rows"])
        clock=[1064]
        view=DiagnosticView(self.store,lambda:clock[0])
        view.publish({"cluster":{"nodes":[],"transition_review":restored}})
        self.assertEqual(view.page()["cluster"]["transition_review"]["status"],
                         "transition_observation")
        clock[0]=1065
        self.assertEqual(view.page()["cluster"]["transition_review"],
                         {"status":"not_evaluated","reason":"stale_or_paused"})
        self.assertEqual(self.observe(after,1066),
                         {"status":"not_evaluated","reason":"new_window_required"})
        self.assertEqual(self.observe(self.sample(1120,"w1"),1120)["status"],
                         "not_evaluated")

    def test_disjoint_matched_controls_and_authenticated_projection(self):
        before=self.sample(1000,"w1",controls=True)
        self.observe(before,1000)
        after=self.sample(1060,"w2",risk=True,controls=True)
        observed=self.observe(after,1060)
        self.assertEqual(observed["rows"],[
            {"from":"w1","to":"w2","ap_count":1,"radio_count":1}])
        expected=[{"from":"w1","to":"w2","moved_normal_radio_count":1,
            "source_unchanged_normal_radio_count":0,"source_unchanged_risk_radio_count":1,
            "destination_unchanged_normal_radio_count":1,"destination_unchanged_risk_radio_count":0}]
        self.assertEqual(observed["comparison_context"],expected)
        view=DiagnosticView(self.store,lambda:1061)
        view.publish({"cluster":{"nodes":[],"transition_review":observed}})
        public=view.page()["cluster"]["transition_review"]
        self.assertEqual(public["comparison_context"],expected)
        self.assertNotIn("control-ap",json.dumps(public))
        self.assertNotIn("192.0.2.",json.dumps(public))
        observed["comparison_context"][0]["moved_normal_radio_count"]=999
        self.assertEqual(self.observe(after,1062)["comparison_context"],expected)
        # Missing a baseline Radio must never be interpreted as normal.
        self.review.clear()
        partial=([s for s in before[0]],
                 [r for r in before[1] if r.ap_name!="control-ap-1"],before[2])
        self.observe(partial,1000)
        reduced=self.observe(after,1060)
        self.assertEqual(reduced["comparison_context"][0]["moved_normal_radio_count"],0)

    def test_preexisting_risk_is_separate_from_new_risk_and_normal_controls(self):
        before=self.sample(1000,"w1",controls=True,prior_risk_controls=True)
        self.observe(before,1000)
        after=self.sample(1060,"w2",risk=True,controls=True,prior_risk_controls=True)
        observed=self.observe(after,1060)
        self.assertEqual(observed["rows"],[
            {"from":"w1","to":"w2","ap_count":1,"radio_count":1}])
        self.assertEqual(observed["comparison_context"][0]["moved_normal_radio_count"],1)
        expected=[{"from":"w1","to":"w2",
            "moved_prior_risk_current_risk_radio_count":1,
            "moved_prior_risk_current_normal_radio_count":1}]
        self.assertEqual(observed["prior_risk_context"],expected)
        self.assertEqual(observed["cause_assessment"],"withheld_epoch_change")
        self.assertEqual(observed["service_impact"],"unverified")
        view=DiagnosticView(self.store,lambda:1061)
        view.publish({"cluster":{"nodes":[],"transition_review":observed}})
        public=view.page()["cluster"]["transition_review"]
        self.assertEqual(public["prior_risk_context"],expected)
        self.assertNotIn("control-ap",json.dumps(public))
        observed["prior_risk_context"][0]["moved_prior_risk_current_risk_radio_count"]=999
        self.assertEqual(self.observe(after,1062)["prior_risk_context"],expected)

        # Missing prior observation is not proof of a preexisting risk.
        self.review.clear()
        partial=(before[0],[r for r in before[1] if r.ap_name!="control-ap-4"],before[2])
        self.observe(partial,1000)
        reduced=self.observe(after,1060)
        self.assertEqual(reduced["prior_risk_context"][0]["moved_prior_risk_current_risk_radio_count"],0)
        # Prior-risk-only changes never create a new-risk group.
        self.review.clear()
        only_before=(before[0],[r for r in before[1] if r.ap_name.startswith("control-ap-4") or r.ap_name.startswith("control-ap-5")],before[2])
        only_after=(after[0],[r for r in after[1] if r.ap_name.startswith("control-ap-4") or r.ap_name.startswith("control-ap-5")],after[2])
        self.observe(only_before,1000)
        comparison=self.observe(only_after,1060)
        self.assertEqual(comparison["status"],"comparison_observation")
        self.assertEqual(comparison["reason"],"no_matched_change_observed")
        self.assertEqual(comparison["rows"],[])
        self.assertEqual(comparison["comparison_outcomes"]["aac_changed"],
            {"normal_to_normal":0,"normal_to_risk":0,"risk_to_normal":1,"risk_to_risk":1})

    def test_pair_states_require_same_configuration_and_explicit_policy(self):
        old=("ap","w1","5GHz",44,"5GHz:AP",1000,20,2,-95,"NORMAL")
        new=("ap","w2","5GHz",44,"5GHz:AP",1060,90,30,-95,"DETECTED")
        self.assertEqual(ClusterTransitionReview._pair_states(old,new),
                         ("comparable","normal","risk"))
        for index,value in ((0,"another-ap"),(2,"2.4GHz"),(3,48),
                            (4,"5GHz:monitor"),(5,1000)):
            with self.subTest(index=index):
                changed=list(new);changed[index]=value
                self.assertEqual(ClusterTransitionReview._pair_states(old,tuple(changed)),
                                 ("incompatible",None,None))
        ambiguous=list(new);ambiguous[9]="UNKNOWN"
        self.assertEqual(ClusterTransitionReview._pair_states(old,tuple(ambiguous)),
                         ("ambiguous",None,None))

    def test_coverage_is_disjoint_bounded_and_only_accepted_records(self):
        before=self.sample(1000,"w1",controls=True,prior_risk_controls=True)
        before=(before[0],[r for r in before[1] if r.ap_name!="control-ap-1"],before[2])
        self.observe(before,1000)
        after=self.sample(1060,"w2",risk=True,controls=True,prior_risk_controls=True)
        radios=[replace(r,channel=48) if r.ap_name=="control-ap-3" else r
                for r in after[1] if r.ap_name!="control-ap-2"]
        quality={rid:dict(q) for rid,q in after[2].items()}
        ambiguous=next(r for r in radios if r.ap_name=="control-ap-4")
        quality[ambiguous.radio_id]["status"]="UNKNOWN"
        sample=(after[0],radios,quality)
        result=self.observe(sample,1060)
        expected={"scope":"accepted_radio_records_only",
                  "prior_accepted_radio_count":5,"current_accepted_radio_count":5,
                  "prior_only_radio_count":1,"current_only_radio_count":1,
                  "incompatible_radio_count":1,"ambiguous_radio_count":1,
                  "comparable_radio_count":2}
        self.assertEqual(result["comparison_coverage"],expected)
        self.assertEqual(result["rows"],[
            {"from":"w1","to":"w2","ap_count":1,"radio_count":1}])
        self.assertEqual(result["prior_risk_context"][0]["moved_prior_risk_current_risk_radio_count"],0)
        self.assertEqual(result["prior_risk_context"][0]["moved_prior_risk_current_normal_radio_count"],1)
        view=DiagnosticView(self.store,lambda:1061)
        view.publish({"cluster":{"nodes":[],"transition_review":result}})
        public=view.page()["cluster"]["transition_review"]
        self.assertEqual(public["comparison_coverage"],expected)
        self.assertNotIn("control-ap",json.dumps(public))
        self.assertNotIn("192.0.2.",json.dumps(public))
        result["comparison_coverage"]["comparable_radio_count"]=999
        self.assertEqual(self.observe(sample,1062)["comparison_coverage"],expected)
        self.assertEqual(public["service_impact"],"unverified")
        self.assertFalse(public["verified"])

    def test_comparison_without_new_risk_group_is_bounded_and_expires(self):
        before=self.sample(1000,"w1",controls=True)
        self.with_membership(before,1000)
        after=self.sample(1060,"w2",controls=True)
        result=self.with_membership(after,1060,peer_state="DISCONNECTED")
        self.assertEqual(result["status"],"comparison_observation")
        self.assertEqual(result["reason"],"no_matched_change_observed")
        for key in ("rows","gauge_comparisons","comparison_context","prior_risk_context"):
            self.assertEqual(result[key],[])
        expected={"aac_changed":{"normal_to_normal":2,"normal_to_risk":0,
                                "risk_to_normal":0,"risk_to_risk":0},
                  "aac_unchanged":{"normal_to_normal":2,"normal_to_risk":0,
                                  "risk_to_normal":0,"risk_to_risk":0}}
        self.assertEqual(result["comparison_outcomes"],expected)
        self.assertEqual([(r["from"],r["to"],r["radio_count"]) for r in result["directional_outcomes"]],
                         [("w1","w1",1),("w1","w2",2),("w2","w2",1)])
        self.assertEqual(result["comparison_coverage"]["comparable_radio_count"],4)
        self.assertEqual(result["membership_context"]["new_peer_self_disagreements"],1)
        self.assertEqual(result["service_impact"],"unverified")
        self.assertFalse(result["verified"])
        clock=[1061]
        view=DiagnosticView(self.store,lambda:clock[0])
        meta={"cluster":{"nodes":[],"transition_review":result}}
        view.publish(meta)
        public=view.page()["cluster"]["transition_review"]
        self.assertEqual(public["comparison_outcomes"],expected)
        self.assertNotIn("valid_until",public)
        self.assertNotIn("private-ap",json.dumps(public))
        self.assertNotIn("192.0.2.",json.dumps(public))
        result["comparison_outcomes"]["aac_changed"]["normal_to_normal"]=999
        cached=self.review.observe(after[0],self.frames,after[1],after[2],1062,
                                   targets={"w1":"192.0.2.1","w2":"192.0.2.2"})
        self.assertEqual(cached["comparison_outcomes"],expected)
        view.publish(dict(meta,paused=True))
        self.assertEqual(view.page()["cluster"]["transition_review"],
                         {"status":"not_evaluated","reason":"stale_or_paused"})
        clock[0]=result["valid_until"]
        view.publish(meta)
        self.assertEqual(view.page()["cluster"]["transition_review"],
                         {"status":"not_evaluated","reason":"stale_or_paused"})

    def test_comparison_outcomes_partition_every_comparable_pair(self):
        self.observe(self.sample(1000,"w1",controls=True,prior_risk_controls=True),1000)
        result=self.observe(self.sample(1060,"w2",risk=True,controls=True,prior_risk_controls=True),1060)
        self.assertEqual(result["comparison_outcomes"],{
            "aac_changed":{"normal_to_normal":1,"normal_to_risk":1,"risk_to_normal":1,"risk_to_risk":1},
            "aac_unchanged":{"normal_to_normal":1,"normal_to_risk":1,"risk_to_normal":0,"risk_to_risk":0}})
        self.assertEqual(sum(sum(row.values()) for row in result["comparison_outcomes"].values()),
                         result["comparison_coverage"]["comparable_radio_count"])
        self.assertEqual(result["status"],"transition_observation")
        self.assertEqual(result["rows"],[{"from":"w1","to":"w2","ap_count":1,"radio_count":1}])

    def test_directional_outcomes_partition_and_public_cache(self):
        before=self.sample(1000,"w1",controls=True,prior_risk_controls=True,reverse=True)
        self.observe(before,1000)
        after=self.sample(1060,"w2",risk=True,controls=True,prior_risk_controls=True,reverse=True)
        result=self.observe(after,1060)
        def row(a,b,nn,nr,rn,rr):
            return {"from":a,"to":b,"radio_count":nn+nr+rn+rr,
                    "normal_to_normal":nn,"normal_to_risk":nr,
                    "risk_to_normal":rn,"risk_to_risk":rr}
        expected=[row("w1","w1",0,1,0,0),row("w1","w2",1,1,1,1),
                  row("w2","w1",1,0,0,0),row("w2","w2",1,0,0,0)]
        self.assertEqual(result["directional_outcomes"],expected)
        self.assertEqual(sum(r["radio_count"] for r in expected),
                         result["comparison_coverage"]["comparable_radio_count"])
        for kind in ("aac_changed","aac_unchanged"):
            cohort=[r for r in expected if (r["from"]!=r["to"])==(kind=="aac_changed")]
            self.assertEqual({k:sum(r[k] for r in cohort) for k in result["comparison_outcomes"][kind]},
                             result["comparison_outcomes"][kind])
        view=DiagnosticView(self.store,lambda:1061)
        view.publish({"cluster":{"nodes":[],"transition_review":result}})
        public=view.page()["cluster"]["transition_review"]
        self.assertEqual(public["directional_outcomes"],expected)
        self.assertNotIn("control-ap",json.dumps(public))
        result["directional_outcomes"][0]["radio_count"]=999
        self.assertEqual(self.observe(after,1062)["directional_outcomes"],expected)
        # No observed direction is invented when the baseline is incomplete.
        self.review.clear()
        reduced=(before[0],[r for r in before[1] if r.ap_name=="private-ap"],before[2])
        self.observe(reduced,1000)
        self.assertEqual(self.observe(after,1060)["directional_outcomes"],
                         [row("w1","w2",0,1,0,0)])

    def test_gauge_state_excludes_unknown_and_ambiguous_controls(self):
        def record(u,i,n,status):
            return (None,None,None,None,None,None,u,i,n,status)
        self.assertEqual(ClusterTransitionReview._gauge_state(record(49,9,-90,"NORMAL")),"normal")
        self.assertIsNone(ClusterTransitionReview._gauge_state(record(50,9,-90,"NORMAL")))
        self.assertIsNone(ClusterTransitionReview._gauge_state(record(20,2,-95,"UNKNOWN")))
        self.assertEqual(ClusterTransitionReview._gauge_state(record(75,2,-95,"DETECTED")),"risk")
        self.assertIsNone(ClusterTransitionReview._gauge_state(record(74,2,-95,"DETECTED")))

    def test_matched_gauge_ranges_are_independent_per_phase(self):
        def record(utilization,interference,noise):
            return (None,None,None,None,None,None,utilization,interference,noise,None)
        ranges=ClusterTransitionReview._gauge_ranges([
            (record(20,2,-95),record(90,30,-85)),
            (record(35,5,-100),record(80,40,-90))])
        self.assertEqual(ranges,{
            "prior":{"utilization":{"min":20,"max":35},"interference":{"min":2,"max":5},
                     "noise":{"min":-100,"max":-95}},
            "current":{"utilization":{"min":80,"max":90},"interference":{"min":30,"max":40},
                       "noise":{"min":-90,"max":-85}}})

    def test_partial_cluster_conflict_changed_channel_and_approval(self):
        self.observe(self.sample(1000,"w1"),1000)
        after=self.sample(1060,"w2",risk=True)
        self.assertEqual(self.observe((after[0][:1],after[1],after[2]),1060)["reason"],
                         "complete_cluster_required")
        self.assertEqual(self.observe(after,1060)["status"],"not_evaluated")
        self.review.clear()
        self.observe(self.sample(1000,"w1"),1000)
        # Both WLCs claim active ownership: no merged physical Radio.
        conflict=self.sample(1060,"w2",risk=True,split=True)
        self.assertFalse(conflict[1])
        comparison=self.observe(conflict,1060)
        self.assertEqual(comparison["status"],"comparison_observation")
        self.assertEqual(comparison["rows"],[])
        self.assertEqual(comparison["comparison_coverage"]["comparable_radio_count"],0)
        self.review.clear()
        self.observe(self.sample(1120,"w1"),1120)
        moved=self.sample(1180,"w2",risk=True,channel=48)
        comparison=self.observe(moved,1180)
        self.assertEqual(comparison["status"],"comparison_observation")
        self.assertEqual(comparison["rows"],[])
        self.assertEqual(comparison["comparison_coverage"]["incompatible_radio_count"],1)
        self.review.clear()
        self.observe(self.sample(1240,"w1"),1240)
        moved=self.sample(1300,"w2",risk=True)
        self.frames["w1"]["_field_connection"]="w1:2"
        self.assertEqual(self.observe(moved,1300)["reason"],"matching_attestation_required")

    def test_replay_and_unaligned_window(self):
        self.observe(self.sample(1000,"w1"),1000)
        after=self.sample(1060,"w2",risk=True)
        self.assertEqual(self.observe(after,1060)["status"],"transition_observation")
        changed=(after[0],[replace(after[1][0],utilization=91)],after[2])
        self.assertEqual(self.observe(changed,1060)["reason"],"radio_observation_unusable")
        self.assertEqual(self.observe(after,1061)["status"],"not_evaluated")
        later=self.sample(1120,"w2",risk=True)
        bad=([replace(later[0][0],anchor_at=1089),later[0][1]],later[1],later[2])
        self.assertEqual(self.observe(bad,1120)["reason"],"time_unaligned")

    def test_old_window_replay_cannot_recreate_transition(self):
        before=self.sample(1000,"w1")
        self.observe(before,1000)
        after=self.sample(1060,"w2",risk=True)
        result=self.observe(after,1060)
        self.assertEqual(result["status"],"transition_observation")
        self.assertEqual(self.observe(after,1061),result)
        self.assertEqual(self.observe(before,1062)["reason"],"window_replay_or_overlap")
        self.assertEqual(self.observe(after,1063)["reason"],"window_replay_or_overlap")
        # A previously seen frame must not become a new baseline even
        # after a complete-cluster failure clears the comparison state.
        self.assertEqual(self.observe((after[0][:1],after[1],after[2]),1064)["reason"],
                         "complete_cluster_required")
        self.assertEqual(self.observe(before,1065)["reason"],"window_replay_or_overlap")
        new_before=self.sample(1120,"w2")
        self.assertEqual(self.observe(new_before,1120)["reason"],"new_window_required")
        new_after=self.sample(1180,"w1",risk=True)
        self.assertEqual(self.observe(new_after,1180)["rows"],
                         [{"from":"w2","to":"w1","ap_count":1,"radio_count":1}])

    def test_overlap_and_same_envelope_source_time_change(self):
        before=self.sample(1000,"w1")
        self.observe(before,1000)
        overlap=self.sample(1020,"w2")
        mixed=([replace(overlap[0][0],anchor_at=995),overlap[0][1]],overlap[1],overlap[2])
        self.assertEqual(self.observe(mixed,1020)["reason"],"window_replay_or_overlap")
        self.assertEqual(self.observe(overlap,1021)["reason"],"window_replay_or_overlap")
        after=self.sample(1060,"w1",risk=True)
        self.assertEqual(self.observe(after,1060)["reason"],"new_window_required")
        # Identical min/max times do not establish identical source windows.
        self.review.clear()
        normal=self.sample(1120,"w2")
        original=([replace(normal[0][0],anchor_at=1110),normal[0][1]],normal[1],normal[2])
        changed=([original[0][0],replace(original[0][1],anchor_at=1115)],normal[1],normal[2])
        self.assertEqual(self.observe(original,1120)["reason"],"new_window_required")
        self.assertEqual(self.observe(changed,1121)["reason"],"window_replay_or_overlap")
        self.assertEqual(self.observe(original,1122)["reason"],"window_replay_or_overlap")
        self.assertEqual(self.observe(self.sample(1180,"w1",risk=True),1180)["reason"],
                         "new_window_required")

    def test_clock_rollback_withholds_public_evidence_until_fresh_windows(self):
        before=self.sample(1000,"w1")
        self.observe(before,1000)
        after=self.sample(1060,"w2",risk=True)
        self.assertEqual(self.observe(after,1060)["status"],"transition_observation")
        withheld=self.observe(before,1059)
        self.assertEqual(withheld,{"status":"not_evaluated","reason":"window_replay_or_overlap"})
        self.assertEqual(self.observe(after,1060),withheld)
        view=DiagnosticView(self.store,lambda:1060)
        view.publish({"cluster":{"nodes":[],"transition_review":withheld}})
        self.assertEqual(view.page()["cluster"]["transition_review"],withheld)
        self.assertEqual(self.observe(self.sample(1120,"w2"),1120)["reason"],"new_window_required")
        self.assertEqual(self.observe(self.sample(1180,"w1",risk=True),1180)["status"],
                         "transition_observation")

    def membership(self,at,*,peer_state="CONNECTED",omit=False,skew=0):
        targets={"w1":"192.0.2.1","w2":"192.0.2.2"}
        for name,address in targets.items():
            peer=next(n for n in targets if n!=name)
            raw=("Cluster Info Table\n------------------\n"
                 "Type IPv4 Address Priority Connection-Type STATUS\n"
                 "---- --------------- -------- --------------- ------\n"
                 f"self {address} 128 N/A CONNECTED (Member)\n")
            if not (omit and name=="w1"):
                raw+=f"peer {targets[peer]} 128 L2-Connected {peer_state if name=='w1' else 'CONNECTED'}\n"
            self.frames[name]["readings"]={MEMBERSHIP:Reading(MEMBERSHIP,"success",
                at+skew if name=="w1" else at,group_membership(raw))}
        return targets

    def with_membership(self,sample,now,**kwargs):
        targets=self.membership(now,**kwargs)
        return self.review.observe(sample[0],self.frames,sample[1],sample[2],now,targets=targets)

    def test_independent_membership_comparison_and_publication(self):
        self.with_membership(self.sample(1000,"w1"),1000)
        after=self.sample(1060,"w2",risk=True)
        result=self.with_membership(after,1060,peer_state="DISCONNECTED")
        evidence=result["membership_context"]
        self.assertEqual(evidence,{"status":"observed","scope":"field_unvalidated_cluster_observations",
            "prior_start":1000,"prior_end":1000,"current_start":1060,"current_end":1060,
            "directional_observations":4,"changed_observations":1,
            "prior_peer_self_disagreements":0,"current_peer_self_disagreements":1,
            "new_peer_self_disagreements":1,"ceased_peer_self_disagreements":0,
            "persistent_peer_self_disagreements":0})
        self.assertEqual(result["cause_assessment"],"withheld_epoch_change")
        self.assertFalse(result["verified"])
        view=DiagnosticView(self.store,lambda:1060)
        view.publish({"cluster":{"nodes":[],"transition_review":result}})
        public=view.page()["cluster"]["transition_review"]
        self.assertEqual(public["membership_context"],evidence)
        self.assertNotIn("192.0.2.",json.dumps(public))
        changed=self.with_membership(after,1060)
        self.assertEqual(changed["status"],"transition_observation")
        self.assertEqual(changed["membership_context"]["reason"],"membership_observation_changed")
        self.assertEqual(self.with_membership(after,1060,peer_state="DISCONNECTED")["membership_context"],
                         changed["membership_context"])

    def test_incomplete_unaligned_and_overlapping_membership_not_compared(self):
        for at,options in ((1000,{"omit":True}),(1120,{"skew":-31})):
            with self.subTest(options=options):
                self.review.clear()
                self.with_membership(self.sample(at,"w1"),at)
                result=self.with_membership(self.sample(at+60,"w2",risk=True),at+60,**options)
                self.assertEqual(result["status"],"transition_observation")
                self.assertEqual(result["membership_context"],{"status":"not_evaluated",
                    "reason":"complete_aligned_membership_required"})
        self.review.clear()
        self.with_membership(self.sample(1240,"w1"),1240)
        result=self.with_membership(self.sample(1270,"w2",risk=True),1270,skew=-30)
        self.assertEqual(result["status"],"transition_observation")
        self.assertEqual(result["membership_context"]["status"],"not_evaluated")
        self.review.clear()
        self.with_membership(self.sample(1300,"w1"),1300)
        result=self.with_membership(self.sample(1360,"w2",risk=True),1360)
        self.assertEqual(result["membership_context"]["changed_observations"],0)
        self.assertEqual(result["cause_assessment"],"withheld_epoch_change")

    def test_membership_disagreement_history_is_not_recovery(self):
        for at,later_state,expected in ((1000,"CONNECTED",(1,0,0,1,0)),
                                        (1120,"DISCONNECTED",(1,1,0,0,1))):
            with self.subTest(later_state=later_state):
                self.review.clear()
                self.with_membership(self.sample(at,"w1"),at,peer_state="DISCONNECTED")
                result=self.with_membership(self.sample(at+60,"w2",risk=True),at+60,
                                            peer_state=later_state)
                evidence=result["membership_context"]
                keys=("prior_peer_self_disagreements","current_peer_self_disagreements",
                      "new_peer_self_disagreements","ceased_peer_self_disagreements",
                      "persistent_peer_self_disagreements")
                self.assertEqual(tuple(evidence[k] for k in keys),expected)
                self.assertEqual(result["cause_assessment"],"withheld_epoch_change")
                self.assertEqual(result["service_impact"],"unverified")
                view=DiagnosticView(self.store,lambda:at+61)
                view.publish({"cluster":{"nodes":[],"transition_review":result}})
                public=view.page()["cluster"]["transition_review"]
                self.assertEqual(public["membership_context"],evidence)
                self.assertNotIn("192.0.2.",json.dumps(public))

    def test_membership_target_remapping_withholds_only_membership_comparison(self):
        self.with_membership(self.sample(1000,"w1"),1000)
        after=self.sample(1060,"w2",risk=True)
        original=self.membership(1060)
        swapped={n:original["w2" if n=="w1" else "w1"] for n in original}
        for name in swapped:
            reading=self.frames[name]["readings"][MEMBERSHIP]
            rows=[dict(row,address=swapped["w1" if row["address"]==original["w1"] else "w2"])
                  for row in reading.data]
            self.frames[name]["readings"][MEMBERSHIP]=replace(reading,data=rows)
        result=self.review.observe(after[0],self.frames,after[1],after[2],1060,targets=swapped)
        self.assertEqual(result["status"],"transition_observation")
        self.assertEqual(result["membership_context"],{"status":"not_evaluated",
            "reason":"complete_aligned_membership_required"})
        self.assertEqual(result["service_impact"],"unverified")

    def test_durable_comparison_receipt_replay_backup_and_no_baseline_restore(self):
        archive=ClusterTransitionArchive(self.store)
        self.review=ClusterTransitionReview(("w1","w2"),archive=archive)
        before=self.sample(1000,"w1")
        after=self.sample(1060,"w2",risk=True)
        with patch("awqm.cluster_transition_archive.shutil.disk_usage",
                   return_value=type("Space",(),{"free":100*10**9,"total":200*10**9})()):
            self.assertEqual(self.observe(before,1000)["status"],"not_evaluated")
            observed=self.observe(after,1060)
            self.assertEqual(observed["archive_status"],"recorded")
            self.assertEqual(self.observe(after,1061),observed)
            reopened=ClusterTransitionArchive(Store(self.tmp.name,mode="diagnostic"))
            result={k:v for k,v in observed.items() if k!="archive_status"}
            self.assertEqual(reopened.record(result,1062),"recorded")
            changed=dict(result,valid_until=result["valid_until"]-1)
            self.assertEqual(reopened.record(changed,1062),"recorded")
        with self.store.lock,self.store._db(self.store.root/"core.db") as db:
            rows=db.execute("SELECT captured_at,payload FROM cl02_comparison_receipts ORDER BY captured_at").fetchall()
        self.assertEqual([r[0] for r in rows],[1060,1062])
        for _,payload in rows:
            doc=json.loads(payload)
            self.assertEqual(doc["scope"],"historical_observation_only")
            self.assertFalse(doc["comparison"]["verified"])
            self.assertNotIn("private-ap",payload)
            self.assertNotIn("00:11",payload)
        with tempfile.TemporaryDirectory() as backup_dir:
            backup=self.store.backup(Path(backup_dir)/"snapshot")
            # sqlite3.Connection context management commits/rolls back, but does not close.
            # Close the read handle before TemporaryDirectory cleanup on Windows.
            with closing(sqlite3.connect(backup/"core.db")) as db:
                self.assertEqual(db.execute("SELECT captured_at,payload FROM cl02_comparison_receipts ORDER BY captured_at").fetchall(),rows)
            with self.assertRaises(sqlite3.ProgrammingError):
                db.execute("SELECT 1")
        self.review=ClusterTransitionReview(("w1","w2"),archive=reopened)
        self.assertEqual(self.observe(after,1062)["status"],"not_evaluated")

    def test_receipt_capacity_disk_and_insert_failure_preserve_existing(self):
        archive=ClusterTransitionArchive(self.store)
        self.observe(self.sample(1000,"w1"),1000)
        result=self.observe(self.sample(1060,"w2",risk=True),1060)
        good=type("Space",(),{"free":100*10**9,"total":200*10**9})()
        critical=type("Space",(),{"free":1,"total":200*10**9})()
        with patch("awqm.cluster_transition_archive.shutil.disk_usage",return_value=critical):
            self.assertEqual(archive.record(result,1060),"disk_protection")
        with patch("awqm.cluster_transition_archive.shutil.disk_usage",return_value=good):
            self.assertEqual(archive.record(result,1060),"recorded")
            changed=dict(result,valid_until=result["valid_until"]-1)
            with patch.object(archive,"MAX_ROWS",1):
                self.assertEqual(archive.record(changed,1061),"capacity_reached")
            with self.store.lock,self.store._db(self.store.root/"core.db") as db:
                db.execute("""CREATE TRIGGER reject_cl02 BEFORE INSERT ON cl02_comparison_receipts
                    BEGIN SELECT RAISE(ABORT,'fixture write failure'); END""")
            with self.assertRaises(sqlite3.Error):
                archive.record(changed,1061)
            with self.store.lock,self.store._db(self.store.root/"core.db") as db:
                self.assertEqual(db.execute("SELECT COUNT(*) FROM cl02_comparison_receipts").fetchone()[0],1)
                db.execute("DROP TRIGGER reject_cl02")
            self.assertEqual(archive.record(changed,1061),"recorded")
        with self.store.lock,self.store._db(self.store.root/"core.db") as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM cl02_comparison_receipts").fetchone()[0],2)



    def test_historical_page_is_bounded_private_and_not_live(self):
        self.observe(self.sample(1000,"w1"),1000)
        comparison=self.observe(self.sample(1060,"w2",risk=True),1060)
        view=DiagnosticView(self.store,lambda:2000)
        missing=view.cluster_transition_history(1000,1100)
        self.assertFalse(missing["available"])
        archive=ClusterTransitionArchive(self.store)
        with patch("awqm.cluster_transition_archive.shutil.disk_usage",
                   return_value=type("Space",(),{"free":100*10**9,"total":200*10**9})()):
            archive.record(comparison,1060)
            archive.record(dict(comparison,valid_until=comparison["valid_until"]-1),1061)
        page=view.cluster_transition_history(1000,1100,1,1)
        self.assertTrue(page["available"])
        self.assertFalse(page["snapshot"])
        self.assertEqual(page["next_page"],2)
        second=view.cluster_transition_history(1000,1100,2,1)
        self.assertIsNone(second["next_page"])
        self.assertEqual([page["rows"][0]["captured_at"],second["rows"][0]["captured_at"]],[1061,1060])
        row=page["rows"][0]
        self.assertEqual(row["comparison_outcomes"],comparison["comparison_outcomes"])
        self.assertEqual(row["comparison_coverage"],comparison["comparison_coverage"])
        self.assertEqual(row["scope"],"historical_observation_only")
        self.assertFalse(row["verified"])
        self.assertEqual(row["service_impact"],"unverified")
        for private in ("private-ap","00:11","w1","w2","valid_until","digest"):
            self.assertNotIn(private,json.dumps(page))
        self.assertEqual(view.cluster_transition_history(1061,1100)["rows"],[])
        for args in ((1100,1000),(0,31*86400),(1000,1100,0,20),(1000,1100,1,21)):
            with self.assertRaises(ValueError):
                view.cluster_transition_history(*args)
        older=DiagnosticView(self.store,lambda:2000+365*86400)
        clipped=older.cluster_transition_history(1000,1100)
        self.assertTrue(clipped["disclosure_limited"])
        self.assertEqual(clipped["rows"],[])
        self.assertEqual(view.cluster_transition_history(1000,1100)["rows"][0],row)
        with self.store.lock,self.store._db(self.store.root/"core.db") as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM cl02_comparison_receipts").fetchone()[0],2)
            db.execute("UPDATE cl02_comparison_receipts SET payload='corrupted' WHERE captured_at=1061")
        with self.assertRaisesRegex(RuntimeError,"historical evidence unavailable"):
            view.cluster_transition_history(1000,1100)

    def test_restore_validates_all_cl02_receipts_without_republishing_old_evidence(self):
        from awqm.maintenance import verified_backup, restore_new, verify, digest
        import hashlib

        # A legacy core remains restorable without creating an archive.
        with tempfile.TemporaryDirectory() as root:
            p=Path(root)
            legacy=restore_new(verified_backup(self.store,p/"legacy"),p/"legacy-restored")
            legacy_view=DiagnosticView(Store(legacy,mode="diagnostic"),lambda:2000)
            self.assertFalse(legacy_view.cluster_transition_history(1000,1100)["available"])

        self.observe(self.sample(1000,"w1"),1000)
        comparison=self.observe(self.sample(1060,"w2",risk=True),1060)
        archive=ClusterTransitionArchive(self.store)
        with patch("awqm.cluster_transition_archive.shutil.disk_usage",
                   return_value=type("Space",(),{"free":100*10**9,"total":200*10**9})()):
            self.assertEqual(archive.record(comparison,1060),"recorded")
            self.assertEqual(archive.record(dict(comparison,valid_until=comparison["valid_until"]-1),1061),"recorded")
        with tempfile.TemporaryDirectory() as root:
            p=Path(root)
            backup=verified_backup(self.store,p/"backup")
            restored=restore_new(backup,p/"restored")
            restored_store=Store(restored,mode="diagnostic")
            original=DiagnosticView(self.store,lambda:2000).cluster_transition_history(1000,1100)
            self.assertEqual(DiagnosticView(restored_store,lambda:2000).cluster_transition_history(1000,1100),original)
            expired=DiagnosticView(restored_store,lambda:2000+365*86400)
            self.assertEqual(expired.cluster_transition_history(1000,1100)["rows"],[])
            with self.store.lock,self.store._db(self.store.root/"core.db") as db:
                expected=db.execute("SELECT * FROM cl02_comparison_receipts ORDER BY digest").fetchall()
            with restored_store.lock,restored_store._db(restored/"core.db") as db:
                self.assertEqual(db.execute("SELECT * FROM cl02_comparison_receipts ORDER BY digest").fetchall(),expected)
            # Capacity is a restore safety bound, not permission to evict evidence.
            with patch.object(ClusterTransitionArchive,"MAX_ROWS",1):
                with self.assertRaisesRegex(ValueError,"restore CL02 archive capacity exceeded"):
                    restore_new(backup,p/"over-capacity")
            self.assertFalse((p/"over-capacity").exists())

            for case in ("bad_digest","bad_partitions","oversized"):
                with self.subTest(case=case):
                    bad=verified_backup(self.store,p/case)
                    with closing(sqlite3.connect(bad/"core.db")) as db:
                        with db:
                            payload=db.execute("SELECT payload FROM cl02_comparison_receipts WHERE captured_at=1061").fetchone()[0]
                            if case=="bad_digest":
                                db.execute("UPDATE cl02_comparison_receipts SET digest=? WHERE captured_at=1061",("0"*64,))
                            else:
                                doc=json.loads(payload)
                                if case=="bad_partitions":
                                    doc["comparison"]["comparison_coverage"]["comparable_radio_count"]+=1
                                else:
                                    doc["padding"]="x"*ClusterTransitionArchive.MAX_PAYLOAD
                                payload=json.dumps(doc,sort_keys=True,ensure_ascii=True,allow_nan=False,separators=(",",":"))
                                db.execute("UPDATE cl02_comparison_receipts SET digest=?,payload=? WHERE captured_at=1061",
                                           (hashlib.sha256(payload.encode("ascii")).hexdigest(),payload))
                    manifest=bad/"manifest.json"
                    data=json.loads(manifest.read_text(encoding="utf-8"))
                    data["sha256"]["core.db"]=digest(bad/"core.db")
                    manifest.write_text(json.dumps(data),encoding="utf-8")
                    # File hashes and quick_check alone still pass.
                    verify(bad)
                    before=digest(bad/"core.db")
                    dst=p/(case+"-restore")
                    with self.assertRaisesRegex(ValueError,"restore CL02 receipt invalid"):
                        restore_new(bad,dst)
                    self.assertFalse(dst.exists())
                    self.assertEqual(digest(bad/"core.db"),before)
                    self.assertFalse(list(p.glob(".awqm-restore-*")))
            self.assertEqual(DiagnosticView(self.store,lambda:2000).cluster_transition_history(1000,1100),original)

    def test_retention_review_bounds_age_and_matches_verified_backup_without_deletion(self):
        from awqm.maintenance import verified_backup
        from awqm.retention import Retention
        from awqm.cluster_transition_archive import HISTORY_DAYS
        self.observe(self.sample(1000,"w1"),1000)
        comparison=self.observe(self.sample(1060,"w2",risk=True),1060)
        archive=ClusterTransitionArchive(self.store)
        with tempfile.TemporaryDirectory() as root:
            p=Path(root)
            retention=Retention(self.store,p)
            with patch("awqm.cluster_transition_archive.shutil.disk_usage",
                       return_value=type("Space",(),{"free":100*10**9,"total":200*10**9})()):
                self.assertEqual(archive.record(comparison,1060),"recorded")
                verified_backup(self.store,p/"core-first")
                self.assertEqual(archive.record(dict(comparison,valid_until=comparison["valid_until"]-1),1061),"recorded")
            def review(now, name=None, limit=7):
                return retention.run(now,max_days=limit,common_backup_name=name)["cl02_receipt_review"]
            def rows():
                with self.store.lock,self.store._db(self.store.root/"core.db") as db:
                    return db.execute("SELECT * FROM cl02_comparison_receipts ORDER BY digest").fetchall()
            original=rows()
            cutoff=HISTORY_DAYS*86400+1061
            boundary=review(cutoff,"core-first")
            self.assertEqual((boundary["stored"],boundary["aged"],boundary["checked"]),(2,1,1))
            self.assertEqual(boundary["outcomes"],{"age_and_backup_matched":1})
            limited=review(cutoff+1,"core-first",1)
            self.assertTrue(limited["truncated"])
            self.assertEqual(limited["aged"],2)
            self.assertEqual(limited["outcomes"],{"age_and_backup_matched":1})
            full=review(cutoff+1,"core-first")
            self.assertEqual(full["outcomes"],{"age_and_backup_matched":1,"backup_receipt_mismatch":1})
            self.assertFalse(full["retirement_authorized"])
            missing=review(cutoff+1,"core-missing")
            self.assertEqual(missing["outcomes"],{"verified_backup_required":2})
            self.assertEqual(rows(),original)
            verified_backup(self.store,p/"core-current")
            self.assertEqual(review(cutoff+1,"core-current")["outcomes"],{"age_and_backup_matched":2})
            self.assertEqual(rows(),original)
            with patch.object(ClusterTransitionArchive,"MAX_ROWS",1):
                self.assertEqual(review(cutoff+1)["status"],"capacity_exceeded")
            self.assertEqual(rows(),original)
            # Even a correctly identified row must not be accepted if its payload is invalid.
            with self.store.lock,self.store._db(self.store.root/"core.db") as db:
                db.execute("UPDATE cl02_comparison_receipts SET payload='corrupt' WHERE captured_at=1061")
            corrupted=rows()
            self.assertEqual(review(cutoff+1,"core-current")["outcomes"],
                             {"age_and_backup_matched":1,"invalid_receipt":1})
            self.assertEqual(rows(),corrupted)

    def test_explicit_cl02_atomic_retirement_and_rollback(self):
        from awqm.maintenance import verified_backup,restore_new
        from awqm.retention import Retention
        from awqm.cluster_transition_archive import HISTORY_DAYS,validate_restore_receipts
        self.observe(self.sample(1000,"w1"),1000)
        comparison=self.observe(self.sample(1060,"w2",risk=True),1060)
        with tempfile.TemporaryDirectory() as backup_dir:
            p=Path(backup_dir)
            archive=ClusterTransitionArchive(self.store)
            retention=Retention(self.store,p)
            with patch("awqm.cluster_transition_archive.shutil.disk_usage",
                       return_value=type("Space",(),{"free":100*10**9,"total":200*10**9})()):
                self.assertEqual(archive.record(comparison,1060),"recorded")
                verified_backup(self.store,p/"core-first")
                self.assertEqual(archive.record(dict(comparison,valid_until=comparison["valid_until"]-1),1061),"recorded")
                bak=verified_backup(self.store,p/"core-both")
            def count():
                with self.store.lock,self.store._db(self.store.root/"core.db") as db:
                    return db.execute("SELECT COUNT(*) FROM cl02_comparison_receipts").fetchone()[0]
            cutoff=HISTORY_DAYS*86400+1062
            # Without verified backup: nothing retired.
            no_bak=retention.run(cutoff,retire_cl02=True)
            self.assertEqual(no_bak["cl02_receipt_retirement"],{"retired":0,"held":{}})
            self.assertEqual(count(),2)
            # Injected post-check failure rolls back savepoint completely.
            with patch("awqm.cluster_transition_archive.validate_restore_receipts",side_effect=ValueError("injected")):
                rolled=retention.run(cutoff,common_backup_name=bak.name,retire_cl02=True)
            self.assertEqual(rolled["cl02_receipt_retirement"],{"retired":0,"held":{"retirement_rolled_back":2}})
            self.assertEqual(count(),2)
            # Partial backup retires only the matched receipt, holding the unmatched one.
            partial=retention.run(cutoff,common_backup_name="core-first",retire_cl02=True)
            self.assertEqual(partial["cl02_receipt_retirement"],{"retired":1,"held":{}})
            self.assertEqual(count(),1)
            # Full verified backup retires the remaining receipt cleanly.
            done=retention.run(cutoff,common_backup_name=bak.name,retire_cl02=True)
            self.assertEqual(done["cl02_receipt_retirement"],{"retired":1,"held":{}})
            self.assertEqual(count(),0)
            # Backup remains completely restorable with both receipts intact.
            restored=restore_new(bak,p/"restored")
            with self.store._db(restored/"core.db") as copy:
                validate_restore_receipts(copy)
                self.assertEqual(copy.execute("SELECT COUNT(*) FROM cl02_comparison_receipts").fetchone()[0],2)

    def test_cl02_policy_loader_and_maintenance_tick_integration(self):
        from types import SimpleNamespace
        from awqm.maintenance import Maintenance, restore_new
        from awqm.retention import CL02_POLICY, Retention, load_cl02_retention
        from awqm.cluster_transition_archive import HISTORY_DAYS, validate_restore_receipts

        with tempfile.TemporaryDirectory() as cfg_dir:
            root = Path(cfg_dir)
            (root / "config").mkdir()
            cfg = SimpleNamespace(root=root)
            self.assertFalse(load_cl02_retention(cfg))
            pol = root / "config/cl02-retention.json"
            pol.write_text(json.dumps({"version": 1, "enabled": False}), encoding="utf-8")
            self.assertFalse(load_cl02_retention(cfg))
            pol.write_text(json.dumps({"version": 1, "enabled": True}), encoding="utf-8")
            with self.assertRaises(ValueError):
                load_cl02_retention(cfg)
            pol.write_text(json.dumps(CL02_POLICY), encoding="utf-8")
            self.assertTrue(load_cl02_retention(cfg))

        self.observe(self.sample(1000, "w1"), 1000)
        comparison = self.observe(self.sample(1060, "w2", risk=True), 1060)
        with tempfile.TemporaryDirectory() as work_dir:
            p = Path(work_dir)
            maint_store = Store(p / "maint-data", mode="diagnostic")
            backup_root = p / "backup"
            archive = ClusterTransitionArchive(maint_store)
            ok_usage = lambda _p: SimpleNamespace(free=100 * 10**9, total=200 * 10**9)
            with patch("awqm.cluster_transition_archive.shutil.disk_usage", side_effect=ok_usage):
                self.assertEqual(archive.record(comparison, 1060), "recorded")

            def count():
                with maint_store.lock, maint_store._db(maint_store.root / "core.db") as db:
                    return db.execute("SELECT COUNT(*) FROM cl02_comparison_receipts").fetchone()[0]

            cutoff = HISTORY_DAYS * 86400 + 2000
            # Default Maintenance(retire_cl02=False) must NOT delete CL02 receipts even with retention enabled.
            maint_default = Maintenance(
                maint_store, backup_root, clock=lambda: cutoff, usage=ok_usage,
                retention=Retention(maint_store, backup_root), retire_cl02=False,
            )
            st_default = maint_default.tick(force=True)
            self.assertEqual(st_default["status"], "ok", st_default)
            self.assertNotIn("cl02_receipt_retirement", st_default["retention"])
            self.assertEqual(count(), 1)

            # A legacy retention flag cannot authorize the current deletion.
            maint_auth = Maintenance(
                maint_store, backup_root, clock=lambda: cutoff + 86400, usage=ok_usage,
                retention=Retention(maint_store, backup_root), retire_cl02=True,
            )
            st_auth = maint_auth.tick(force=True)
            self.assertEqual(st_auth["status"], "ok", st_auth)
            self.assertEqual(st_auth["retention"], "manual_approval_required")
            self.assertEqual(count(), 1)

            # Explicit backup and restore still preserve the protected receipt.
            from awqm.maintenance import verified_backup
            protected = verified_backup(maint_store,backup_root/"operator-request")
            restored = restore_new(protected, p / "restored-from-maint")
            with maint_store._db(restored / "core.db") as copy:
                validate_restore_receipts(copy)
                self.assertEqual(copy.execute("SELECT COUNT(*) FROM cl02_comparison_receipts").fetchone()[0], 1)


