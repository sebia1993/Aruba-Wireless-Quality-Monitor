import csv,io,json,tempfile,unittest
from dataclasses import replace
from awqm.storage import Store
from awqm.quality_ledger import QualityLedger
from awqm.incident_reports import summary,incident_csv,incident_html
from test_incidents import observation,snap

class IncidentReportTests(unittest.TestCase):
    def test_report_provenance_and_escape(self):
        with tempfile.TemporaryDirectory() as root:
            s=Store(root,mode="diagnostic");l=QualityLedger(s)
            for t in (1000,1180,1360):
                r=replace(observation(t),ap_name="=FORMULA<script>alert(1)</script>")
                s.save(r);q=l.evaluate([r],[snap(t)],t,{r.radio_id:t})
            ident=q[r.radio_id]["incident_id"];d=l.incidents.detail(ident)
            l.incidents.review(ident,d["revision"],"review","fixture-private-id","supported","radio_evidence","RF04")
            d=l.incidents.detail(ident);d["display_state"]="UNCONFIRMED"
            result=summary(d)
            self.assertIn("□ ",result);self.assertIn("- 관측시간",result);self.assertIn("현재 확인 불가",result)
            self.assertIn("실제 서비스 영향 미확인",result);self.assertIn("실제 장비 조치",result)
            self.assertNotIn("fixture-private-id",result)
            raw=incident_csv(d).decode("utf-8-sig")
            values=list(csv.DictReader(io.StringIO(raw)))
            self.assertEqual(values[0]["state"],"UNCONFIRMED")
            self.assertEqual(values[0]["service_impact"],"unverified")
            self.assertTrue(values[0]["ap_name"].startswith("'=FORMULA"))
            self.assertEqual(values[-1]["record_type"],"review")
            rendered=incident_html(d).decode("utf-8")
            self.assertNotIn("<script>",rendered);self.assertIn("&lt;script&gt;",rendered)
            for forbidden in ("fixture-private-id","02:00:00:00:00:01"):
                self.assertNotIn(forbidden,raw);self.assertNotIn(forbidden,rendered)

    def test_cl01_export_missing_initial_never_reconstructs(self):
        from awqm.incident_reports import _cl01_comparisons
        members=[{"incident_id":"a"*32,"initial_revision":1,"resolved_at":10},
                 {"incident_id":"b"*32,"initial_revision":1,"resolved_at":20}]
        group={"members":members,"status":"all_children_resolved_observed"}
        detail={"common_incident_lifecycle":{"initial_observation":None,
                "pre_risk_observation":{"resource":{"cpu_percent":99}},
                "post_recovery_observation":{"cpu_percent":88}}}
        rows=_cl01_comparisons(detail,group)
        self.assertEqual([r["common_cl01_stage"] for r in rows],
                         ["pre_risk","initial","post_recovery"])
        self.assertTrue(all(r["common_cl01_status"]=="unavailable"
                            and "common_cpu_percent" not in r for r in rows))

    def test_recurrence_export_preserves_distinct_retained_and_initial_assessments(self):
        from test_incidents import feed
        from awqm.incidents import Incidents
        from awqm.reporting import timestamp
        with tempfile.TemporaryDirectory() as root:
            s=Store(root,mode="diagnostic");l=QualityLedger(s)
            for t in (1000,1180,1360):old=feed(s,l,t)["incident_id"]
            for t in (1540,1720,1900):feed(s,l,t,20)
            self.assertEqual(l.incidents.detail(old)["state"],"RESOLVED")
            ident=feed(s,l,2080)["incident_id"]
            d=Incidents(s).detail(ident)
            def relations(detail):
                records=list(csv.DictReader(io.StringIO(incident_csv(detail).decode("utf-8-sig"))))
                return {r["record_type"]:r for r in records if r["record_type"] in
                        ("prior_resolved_observation","repeat_observation")}
            result=relations(d)
            prior=result["prior_resolved_observation"];repeat=result["repeat_observation"]
            for row,window in ((prior,30*86400),(repeat,1800)):
                self.assertEqual(row["relation_status"],"historical_observation")
                self.assertEqual(row["related_incident_id"],old)
                self.assertEqual(row["relation_window_seconds"],str(window))
                self.assertEqual(row["relation_gap_seconds"],"180")
                self.assertEqual(row["related_ended_at_kst"],timestamp(1900))
                self.assertEqual(row["service_impact"],"unverified")
                self.assertEqual(row["utilization_percent"],"")
            self.assertEqual(prior["related_first_at_kst"],timestamp(1000))
            self.assertEqual(prior["related_persistent_at_kst"],timestamp(1360))
            self.assertEqual(repeat["related_first_at_kst"],"")
            rendered=incident_html(d).decode("utf-8")
            self.assertIn("prior_resolved_observation",rendered)
            self.assertIn("repeat_observation",rendered)
            self.assertIn(old,rendered)
            self.assertNotIn("02:00:00:00:00:01",rendered)
            self.assertIn("30분 이내 반복 RF 위험 관측",summary(d))
            # Retained lookup can be absent while the initial immutable
            # assessment still references the old opaque ID. Never infer
            # that absence of retained data invalidates the recorded relation.
            absent=dict(d,prior_resolved_observation=None)
            result=relations(absent)
            self.assertEqual(result["prior_resolved_observation"]["relation_status"],
                             "not_found_in_retained_window")
            self.assertEqual(result["repeat_observation"]["related_incident_id"],old)
            self.assertIn("이전 장애 없음으로 판정하지 않음",summary(absent))
            # Actual earlier episode was assessed with no recorded repeat.
            self.assertEqual(relations(l.incidents.detail(old))["repeat_observation"]["relation_status"],
                             "no_repeat_recorded_at_creation")
            legacy=dict(d,repeat_observation_assessed=False,repeat_observation=None)
            self.assertEqual(relations(legacy)["repeat_observation"]["relation_status"],"not_recorded")
            # Inconsistent timestamps and unapproved fields never leak into
            # either summary or structured output.
            bad=dict(d,prior_resolved_observation=dict(d["prior_resolved_observation"],
                gap_seconds=181,incident_id="=private-marker"),
                repeat_observation=dict(d["repeat_observation"],prior_ended_at=1901,
                                        private="private-marker"))
            result=relations(bad)
            for row in result.values():
                self.assertEqual(row["relation_status"],"unavailable")
                self.assertEqual(row["related_incident_id"],"")
                self.assertEqual(row["relation_gap_seconds"],"")
            self.assertNotIn("private-marker",incident_csv(bad).decode("utf-8-sig"))
            self.assertNotIn("private-marker",incident_html(bad).decode("utf-8"))
            self.assertNotIn("30분 이내 반복 RF 위험 관측",summary(bad))

    def test_compound_cause_and_contrary_review_summary(self):
        base={
            "incident_id":"a"*32,"ap_name":"AP-1","controller":"w1","band":"5GHz",
            "state":"PERSISTENT","revision":2,"first_at":1000,"last_at":1360,"ended_at":None,
            "evidence":{"observed_at":1360,"utilization":88,"interference":35,"noise":-82,
                        "quality_score":30,"candidates":[{"code":"RF04"},{"code":"RF05"}]},
            "reviews":[{"revision":2,"at":1400,"verdict":"not_supported","reason":"conflicting_evidence","candidate":"RF04"}],
            "timeline":[],"prior_resolved_observation":None,"repeat_observation_assessed":True,
            "repeat_observation":None,
        }
        text=summary(base)
        self.assertIn("복합 원인 후보 관측 : RF04, RF05 (단일 원인 확정 불가)",text)
        self.assertIn("반대 증거 기록 존재 (원인 후보 재검토 필요)",text)
        single=dict(base,evidence=dict(base["evidence"],candidates=[{"code":"RF04"},{"code":"UNKNOWN"}]),reviews=[])
        text_single=summary(single)
        self.assertNotIn("복합 원인 후보 관측",text_single)
        self.assertNotIn("반대 증거 기록 존재",text_single)

    def test_real_review_api_db_to_report_contrary_combinations(self):
        from pathlib import Path
        with tempfile.TemporaryDirectory() as tmp:
            store=Store(Path(tmp)/"s1",mode="diagnostic")
            ledger=QualityLedger(store)
            for t in (1000,1180,1360):
                r=observation(t)
                store.save(r);q=ledger.evaluate([r],[snap(t)],t,{r.radio_id:t})
            ident=q[r.radio_id]["incident_id"]
            rev=ledger.incidents.detail(ident)["revision"]

            # Disallowed verdict must be rejected by real ledger validation.
            with self.assertRaises(ValueError):
                ledger.incidents.review(ident,rev,"req-bad","alice","contradicted","conflicting_evidence","RF04")

            # Supported review with radio_evidence must NOT emit contrary-evidence warning.
            ledger.incidents.review(ident,rev,"req-sup","alice","supported","radio_evidence","RF04")
            d_sup=ledger.incidents.detail(ident)
            self.assertNotIn("반대 증거 기록 존재",summary(d_sup))
            self.assertNotIn("반대 증거 기록 존재",incident_html(d_sup).decode("utf-8"))

            # Allowed verdict='not_supported' with reason='radio_evidence' MUST emit contrary-evidence warning.
            ledger.incidents.review(ident,rev,"req-ns","bob","not_supported","radio_evidence","RF04")
            d_ns=ledger.incidents.detail(ident)
            self.assertIn("반대 증거 기록 존재 (원인 후보 재검토 필요)",summary(d_ns))
            self.assertIn("반대 증거 기록 존재 (원인 후보 재검토 필요)",incident_html(d_ns).decode("utf-8"))
            csv_text=incident_csv(d_ns).decode("utf-8-sig")
            self.assertIn("not_supported",csv_text)

            # Separate incident: verdict='inconclusive' with reason='conflicting_evidence' MUST emit warning.
            store2=Store(Path(tmp)/"s2",mode="diagnostic")
            ledger2=QualityLedger(store2)
            for t in (1000,1180,1360):
                r2=observation(t)
                store2.save(r2);q2=ledger2.evaluate([r2],[snap(t)],t,{r2.radio_id:t})
            ident2=q2[r2.radio_id]["incident_id"]
            rev2=ledger2.incidents.detail(ident2)["revision"]
            ledger2.incidents.review(ident2,rev2,"req-conf","alice","inconclusive","conflicting_evidence","RF04")
            d_conf=ledger2.incidents.detail(ident2)
            self.assertIn("반대 증거 기록 존재 (원인 후보 재검토 필요)",summary(d_conf))
            self.assertIn("반대 증거 기록 존재 (원인 후보 재검토 필요)",incident_html(d_conf).decode("utf-8"))


