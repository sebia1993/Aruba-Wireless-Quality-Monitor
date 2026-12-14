"""Stage 5 verification tests: UI-014 (§15.3–15.5.1, FIX-03, V141-02, V141-09) and UI-020 (V141-11)."""
from __future__ import annotations

from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from awqm.common_cause_analysis import analyze_common_causes
from awqm.hang_investigation import (
    HangAlertDeduplicator,
    HangInvestigationManager,
    build_hang_balloon_payload,
)
from awqm.v15_api import V15Services
from awqm.worker import ControllerWorker


class Stage5Tests(unittest.TestCase):
    def test_fix03_manual_voc_report_zero_ssh_passive_protection_and_recovery_cancel(self):
        now = [1_700_000_000]
        with TemporaryDirectory() as tmp:
            mgr = HangInvestigationManager(Path(tmp), clock=lambda: now[0])
            # 1. Register manual VOC report for an AP with NO auto-candidate (0 extra CLI)
            inc = mgr.register_manual_report(
                physical_ap_id="site1:aa:bb:cc:dd:ee:01",
                ap_name="AP-3F-01",
                owner_wlc_id="WLC-1",
                owner_wlc_ip="192.0.2.1",
                symptom_type="comm_stall",
                channel="voc",
                actual_report_utc=None,  # unrecorded actual time stays None
                note="단말 연결은 유지되나 통신 정체 신고",
                actor="operator-1",
            )
            self.assertFalse(inc["linked_existing"])
            self.assertEqual(inc["origin"], "manual")
            self.assertIsNone(inc["first_auto_utc"])  # NEVER fabricate auto detection time
            self.assertIsNone(inc["first_report_utc"])
            self.assertTrue(inc["first_report_unrecorded"])
            self.assertEqual(inc["state"], "OPEN_MANUAL")

            # Duplicate report on same (AP, symptom) links to existing open incident
            linked = mgr.register_manual_report(
                physical_ap_id="site1:aa:bb:cc:dd:ee:01",
                ap_name="AP-3F-01",
                owner_wlc_id="WLC-1",
                symptom_type="comm_stall",
                channel="operator",
                actual_report_utc=now[0] - 120,
                actor="operator-2",
            )
            self.assertTrue(linked["linked_existing"])
            self.assertEqual(linked["incident_id"], inc["incident_id"])
            self.assertEqual(linked["first_report_utc"], now[0] - 120)

            # 2. Passive auto-eval UNKNOWN / OBSERVED MUST NOT auto-close manual incident!
            after_unk = mgr.apply_passive_observation(inc["incident_id"], "UNKNOWN")
            self.assertEqual(after_unk["state"], "OPEN_MANUAL")
            after_obs = mgr.apply_passive_observation(inc["incident_id"], "OBSERVED")
            self.assertEqual(after_obs["state"], "OPEN_MANUAL")

            # 3. Queue approved single-AP investigation, then field recovery cancels BEFORE dispatch
            job = mgr.approve_and_queue(
                inc["incident_id"],
                physical_ap_id="site1:aa:bb:cc:dd:ee:01",
                ap_name="AP-3F-01",
                owner_wlc_id="WLC-1",
                commands=["show ap debug client-table"],
                actor="operator-1",
            )
            self.assertEqual(job["state"], "QUEUED")

            rec = mgr.record_recovery(inc["incident_id"], source="operator_confirmed", actor="operator-1")
            self.assertEqual(rec["state"], "RECOVERED_CONFIRMED")
            self.assertIn(job["job_id"], rec["cancelled_jobs"])

            # Dequeue must NOT dispatch any CLI command
            res = mgr.dequeue_for_wlc("WLC-1")
            self.assertFalse(res["dispatched"])
            self.assertEqual(res["reason"], "queue_empty")

    def test_t014b_single_ap_approval_concurrency_owner_check_and_core_only_separation(self):
        now = [1_700_010_000]
        with TemporaryDirectory() as tmp:
            mgr = HangInvestigationManager(Path(tmp), wait_limit_seconds=300, exec_limit_seconds=300, clock=lambda: now[0])

            # Register 3 open incidents on WLC-1
            incs = []
            for i in range(1, 4):
                incs.append(mgr.register_manual_report(
                    physical_ap_id=f"site1:aa:bb:cc:dd:ee:0{i}",
                    ap_name=f"AP-{i}",
                    owner_wlc_id="WLC-1",
                    symptom_type="comm_stall",
                ))

            # Forbidden bulk / reboot commands strictly rejected
            for bad_cmd in (
                ["apboot wired-mac aa:bb:cc:dd:ee:01"],
                ["show ap debug association-failure all"],
                ["show ap debug association-failure"],
            ):
                with self.assertRaises(ValueError):
                    mgr.approve_and_queue(
                        incs[0]["incident_id"],
                        physical_ap_id=incs[0]["physical_ap_id"],
                        ap_name="AP-1",
                        owner_wlc_id="WLC-1",
                        commands=bad_cmd,
                    )

            # Approve 3 jobs with idempotency
            j1 = mgr.approve_and_queue(
                incs[0]["incident_id"],
                physical_ap_id=incs[0]["physical_ap_id"],
                ap_name="AP-1",
                owner_wlc_id="WLC-1",
                commands=["show ap debug client-table"],
                idempotency_key="idem-j1",
            )
            j1_dup = mgr.approve_and_queue(
                incs[0]["incident_id"],
                physical_ap_id=incs[0]["physical_ap_id"],
                ap_name="AP-1",
                owner_wlc_id="WLC-1",
                commands=["show ap debug client-table"],
                idempotency_key="idem-j1",
            )
            self.assertTrue(j1_dup.get("idempotent_replay"))
            self.assertEqual(j1_dup["job_id"], j1["job_id"])

            j2 = mgr.approve_and_queue(
                incs[1]["incident_id"],
                physical_ap_id=incs[1]["physical_ap_id"],
                ap_name="AP-2",
                owner_wlc_id="WLC-1",
                commands=["show ap debug client-table"],
            )
            j3 = mgr.approve_and_queue(
                incs[2]["incident_id"],
                physical_ap_id=incs[2]["physical_ap_id"],
                ap_name="AP-3",
                owner_wlc_id="WLC-1",
                commands=["show ap debug client-table"],
            )

            # CPU protection defers dispatch
            deferred = mgr.dequeue_for_wlc("WLC-1", cpu_allowed=False)
            self.assertFalse(deferred["dispatched"])
            self.assertEqual(deferred["reason"], "cpu_protection_deferred")

            # V141-02: core_only worker blocks unapproved submit_detail, allows submit_approved_investigation
            worker = ControllerWorker("WLC-1", lambda: None, core_only=True)
            with self.assertRaises(ValueError):
                worker.submit_detail("unapproved-1", "show ap debug client-table", "AP-1")

            # Dispatch j1 -> succeeds via submit_approved_investigation even with core_only=True
            d1 = mgr.dequeue_for_wlc(
                "WLC-1",
                current_owners={incs[0]["physical_ap_id"]: "WLC-1"},
                worker=worker,
            )
            self.assertTrue(d1["dispatched"])
            self.assertEqual(d1["job"]["job_id"], j1["job_id"])
            self.assertEqual(d1["submitted"][0]["status"], "submitted")

            # Max 1 active investigation per WLC blocks j2 while j1 is RUNNING
            d_busy = mgr.dequeue_for_wlc("WLC-1", worker=worker)
            self.assertFalse(d_busy["dispatched"])
            self.assertEqual(d_busy["reason"], "wlc_concurrency_limit_1")

            # Complete j1 -> note missing failure-table denominator never claims 100% join success
            done1 = mgr.complete_investigation(j1["job_id"], state="COMPLETED", result={"client_count": 12})
            self.assertEqual(done1["state"], "COMPLETED")
            self.assertIn("미산출", done1["result"]["join_success_note"])

            # AP-2 moved to WLC-2 -> HOLD_OWNER_CHANGED, j3 dispatches next!
            d_next = mgr.dequeue_for_wlc(
                "WLC-1",
                current_owners={
                    incs[1]["physical_ap_id"]: "WLC-2",
                    incs[2]["physical_ap_id"]: "WLC-1",
                },
                worker=worker,
            )
            self.assertTrue(d_next["dispatched"])
            self.assertEqual(d_next["job"]["job_id"], j3["job_id"])
            all_jobs = {j["job_id"]: j for j in mgr.list_investigations(owner_wlc_id="WLC-1")}
            self.assertEqual(all_jobs[j2["job_id"]]["state"], "HOLD_OWNER_CHANGED")

            # User cancel on running j3
            cancelled = mgr.cancel_investigation(j3["job_id"], actor="operator-1")
            self.assertEqual(cancelled["state"], "CANCELLED")

    def test_t014_alert_dedup_and_balloon_deep_link(self):
        now = [1_700_020_000]
        dedup = HangAlertDeduplicator(cooldown_seconds=1800, clock=lambda: now[0])
        self.assertEqual(dedup.should_notify("inc-A")[0], True)
        # Same incident within 30m suppressed
        now[0] += 600
        self.assertEqual(dedup.should_notify("inc-A")[0], False)
        # Distinct incident B NOT suppressed
        self.assertEqual(dedup.should_notify("inc-B")[0], True)
        # After 30m, incident A allowed again
        now[0] += 1300
        self.assertEqual(dedup.should_notify("inc-A")[0], True)

        balloon = build_hang_balloon_payload({
            "incident_id": "hang-auto-1234",
            "physical_ap_id": "site1:aa:bb:cc:dd:ee:01",
            "ap_name": "AP-4F-02",
            "owner_wlc_id": "WLC-1",
            "ap_up": True,
            "suspect_level": "Hang 의심",
            "evidence_summary": "단말 수 급감 85%",
        })
        self.assertTrue(balloon["read_only_navigation"])
        self.assertIn("AP-4F-02", balloon["title"])
        self.assertIn("hang_incident=hang-auto-1234", balloon["deep_link_fragment"])

    def test_t020_common_cause_patterns_collection_gap_and_v141_11_multi_wlc_rule(self):
        t0 = 1_700_030_000

        # 1. Same WLC + Same Area + Physical AP dedup + AM/WIPS exclusion + late post-5m followup
        events = [
            # AP-1 has 2 radios + duplicate manual report -> must count ONCE!
            {"physical_ap_id": "s:ap1", "ap_name": "AP-1", "owner_wlc_id": "WLC-1", "area_id": "A-3F", "area_label": "본관 3F", "symptom": "ap_down", "observed_at": t0, "source": "auto", "incident_id": "i1"},
            {"physical_ap_id": "s:ap1", "ap_name": "AP-1", "owner_wlc_id": "WLC-1", "area_id": "A-3F", "area_label": "본관 3F", "symptom": "ap_down", "observed_at": t0 + 10, "source": "manual", "incident_id": "i1"},
            {"physical_ap_id": "s:ap2", "ap_name": "AP-2", "owner_wlc_id": "WLC-1", "area_id": "A-3F", "area_label": "본관 3F", "symptom": "ap_down", "observed_at": t0 + 60, "source": "auto", "incident_id": "i2"},
            # Non-service AM AP -> excluded from service AP denominator
            {"physical_ap_id": "s:am1", "ap_name": "AM-1", "owner_wlc_id": "WLC-1", "area_id": "A-3F", "area_label": "본관 3F", "symptom": "ap_down", "observed_at": t0 + 30, "ap_role": "am"},
            # Late event outside fixed 5-minute window (t0 + 360 > t0 + 300) -> does NOT stretch first window!
            {"physical_ap_id": "s:ap3", "ap_name": "AP-3", "owner_wlc_id": "WLC-1", "area_id": "A-3F", "area_label": "본관 3F", "symptom": "ap_down", "observed_at": t0 + 360, "source": "auto", "incident_id": "i3"},
        ]
        res = analyze_common_causes(
            events,
            wlc_service_ap_totals={"WLC-1": 10},
            area_service_ap_totals={"A-3F": 4},
        )
        self.assertEqual(res["excluded_non_service_aps"], 1)
        by_dim = {c["dimension"]: c for c in res["clusters"]}
        self.assertIn("same_wlc", by_dim)
        self.assertIn("same_area", by_dim)
        self.assertEqual(by_dim["same_wlc"]["affected_ap_count"], 2)  # NOT 3 (deduped AP-1, excluded AM, excluded t0+360)
        self.assertEqual(by_dim["same_wlc"]["primary_candidate"], "WLC 또는 수집 경로")
        self.assertEqual(by_dim["same_area"]["primary_candidate"], "구역 전원, 스위치 또는 업링크")
        self.assertEqual(by_dim["same_area"]["affected_ratio_pct"], 50.0)
        self.assertEqual(len(by_dim["same_wlc"]["followup_observations"]), 1)

        # 2. Collection outage ONLY -> separated into collection_path_notices ("수집 경로 확인 필요")
        gap_events = [
            {"physical_ap_id": "s:g1", "owner_wlc_id": "WLC-9", "symptom": "ap_down", "observed_at": t0, "collection_gap_only": True},
            {"physical_ap_id": "s:g2", "owner_wlc_id": "WLC-9", "symptom": "ap_down", "observed_at": t0 + 30, "collection_gap_only": True},
        ]
        res_gap = analyze_common_causes(
            gap_events,
            wlc_diagnostics={"WLC-9": {"collection_outage": True, "reason": "ssh_timeout"}},
        )
        self.assertEqual(len(res_gap["clusters"]), 0)
        self.assertEqual(len(res_gap["collection_path_notices"]), 1)
        self.assertEqual(res_gap["collection_path_notices"][0]["primary_candidate"], "수집 경로 확인 필요")

        # 3. V141-11 Multi-WLC access/auth failure concentration rule:
        # 3a) 1 AP on WLC-A + 1 AP on WLC-B -> NO noisy cluster (stays individual!)
        noise = [
            {"physical_ap_id": "s:n1", "owner_wlc_id": "WLC-A", "area_label": "구역 미확인", "symptom": "join_fail", "observed_at": t0, "auth_or_join_failure": True},
            {"physical_ap_id": "s:n2", "owner_wlc_id": "WLC-B", "area_label": "구역 미확인", "symptom": "join_fail", "observed_at": t0 + 20, "auth_or_join_failure": True},
        ]
        res_noise = analyze_common_causes(noise)
        self.assertEqual(len(res_noise["clusters"]), 0)
        self.assertEqual(len(res_noise["individual_incidents"]), 2)

        # 3b) 2 APs on WLC-A + 2 APs on WLC-B in disconnect group -> NO multi_wlc_access (only same_wlc per WLC)
        disc_multi = [
            {"physical_ap_id": f"s:d{i}", "owner_wlc_id": "WLC-A" if i < 2 else "WLC-B", "symptom": "ap_down", "observed_at": t0 + i * 10}
            for i in range(4)
        ]
        res_disc = analyze_common_causes(disc_multi)
        self.assertNotIn("multi_wlc_access", [c["dimension"] for c in res_disc["clusters"]])

        # 3c) 2 APs on WLC-A + 2 APs on WLC-B (total 4) in access_hang -> forms multi_wlc_access!
        auth_multi = [
            {"physical_ap_id": f"s:a{i}", "owner_wlc_id": "WLC-A" if i < 2 else "WLC-B", "symptom": "join_fail", "observed_at": t0 + i * 10, "auth_or_join_failure": True}
            for i in range(4)
        ]
        res_auth = analyze_common_causes(auth_multi)
        multi = [c for c in res_auth["clusters"] if c["dimension"] == "multi_wlc_access"]
        self.assertEqual(len(multi), 1)
        self.assertEqual(multi[0]["affected_ap_count"], 4)
        self.assertEqual(multi[0]["primary_candidate"], "공통 인증·네트워크 서비스")

        # 4. Long cadence flags simultaneity_unconfirmed; overlapping maintenance preserves real evidence
        long_cad = [
            {"physical_ap_id": "s:c1", "owner_wlc_id": "WLC-3", "symptom": "rf_quality", "observed_at": t0, "cadence_seconds": 300, "maintenance_active": True},
            {"physical_ap_id": "s:c2", "owner_wlc_id": "WLC-3", "symptom": "rf_quality", "observed_at": t0 + 30, "cadence_seconds": 300},
        ]
        res_long = analyze_common_causes(long_cad)
        self.assertTrue(res_long["clusters"][0]["simultaneity_unconfirmed"])
        self.assertTrue(res_long["clusters"][0]["maintenance_overlap"])

    def test_v15_services_stage5_end_to_end(self):
        now = [1_700_040_000]
        with TemporaryDirectory() as tmp:
            svc = V15Services(Path(tmp), owner="desktop", clock=lambda: now[0])
            try:
                inc1 = svc.register_manual_hang_report({
                    "physical_ap_id": "s:ap1", "ap_name": "AP-1", "owner_wlc_id": "WLC-1",
                    "symptom_type": "join_fail", "channel": "voc",
                })
                inc2 = svc.register_manual_hang_report({
                    "physical_ap_id": "s:ap2", "ap_name": "AP-2", "owner_wlc_id": "WLC-1",
                    "symptom_type": "join_fail", "channel": "voc",
                })
                cc = svc.query_common_causes()
                self.assertEqual(len(cc["clusters"]), 1)
                self.assertEqual(cc["clusters"][0]["affected_ap_count"], 2)
                job = svc.approve_hang_investigation({
                    "incident_id": inc1["incident_id"],
                    "physical_ap_id": "s:ap1",
                    "ap_name": "AP-1",
                    "owner_wlc_id": "WLC-1",
                    "commands": ["show ap debug client-table"],
                })
                self.assertEqual(job["state"], "QUEUED")
                cancelled = svc.cancel_hang_investigation({"job_id": job["job_id"]})
                self.assertEqual(cancelled["state"], "CANCELLED")
            finally:
                svc.close()


if __name__ == "__main__":
    unittest.main()
