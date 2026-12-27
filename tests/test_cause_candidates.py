"""FOLLOW-03 / R1 tests: approved 13 cause codes, strict RF01/RF02/RF08/AP01 validation, and real DB/review/report E2E."""
import tempfile
import unittest
from pathlib import Path

from awqm.cause_candidates import (
    CAUSE_LABELS,
    combine_candidates,
    evaluate_ap01,
    evaluate_rf01,
    evaluate_rf02,
    evaluate_rf08,
)
from awqm.diagnostic_view import DiagnosticView
from awqm.incident_reports import CANDIDATES, incident_csv, incident_html, summary
from awqm.incidents import Incidents, ReviewConflict
from awqm.quality_ledger import QualityLedger
from awqm.storage import Store
from test_incidents import observation, snap
from t04_evidence import labels


def _peers(impacted=2):
    return [
        {"active": True, "comparable": True, "health_drop_pp": 22, "retry_increase_pp": 5}
        for _ in range(impacted)
    ]


class TestApprovedCauseCandidates(unittest.TestCase):
    def test_rf08_withholds_rising_management_counter_across_reported_d03_decrease(self):
        from dataclasses import replace
        from awqm.ap_detail_target import binding_from_physical_id
        from awqm.cause_candidates import AttestedCauseInputProvider, CauseInputApproval, ServiceCauseInputAdapter

        radio = observation(1360)
        radio = replace(radio, ap_id=radio.radio_id.rsplit(":", 1)[0])
        binding = binding_from_physical_id(radio.ap_id)
        quality = {"status": "PERSISTENT", "incident_id": "synthetic", "incident_first_at": 1180,
                   "radio_id": radio.radio_id, "observed_at": radio.observed_at}
        approval = CauseInputApproval("w1", "tag", 900, 2000, frozenset(("rf08",)), {},
            domain_params={"rf08": {"mgmt_counter": "tx_mgmt_frames", "excessive_frames_per_second": 10}})
        provider = AttestedCauseInputProvider({"w1": approval}, collector_adapter=ServiceCauseInputAdapter())
        row = {"ap_name": radio.ap_name, "ap_binding": binding, "requested_radio": 0, "radio_tag": "tag",
               "connection": "session", "approved_until": 2000, "received_at": 1360, "previous_received_at": 1300,
               "previous_counters": {"tx_mgmt_frames": "100", "rx_crc_errors": "990"},
               "counters": {"tx_mgmt_frames": "1500", "rx_crc_errors": "1"},
               "counter_boundary_hint": "reported_decrease"}
        frame = {"controller": "w1", "connection": "session", "radio_tag": "tag",
                 "d03": {(radio.ap_name, binding, 0): row}}
        args = provider.resolve(radio, quality, snapshot=snap(1360), detail_frame=frame, now=1360)["rf08"]
        result = evaluate_rf08(args["prev"], args["curr"], quality)
        labels(self, "M09", result["code"], "UNKNOWN", ("RF08",))
        self.assertEqual(result["withhold_reason"], "counter_reset_or_decrease")

    def test_service_prefers_supported_client_cohort_across_ssids_and_persists_evidence(self):
        from dataclasses import replace
        from unittest.mock import Mock
        from awqm.cause_candidates import AttestedCauseInputProvider, CauseInputApproval, ServiceCauseInputAdapter

        # The stronger transmitter belongs to an unaffected SSID. Only the
        # second SSID has aligned, degraded peers on this same physical Radio.
        common = dict(start=1300, end=1360, active_traffic=True, cohort_aligned=True,
                      cohort_reason="aligned", indirect_dominant_tx=True, rf02_aligned_activity_ok=True,
                      cohort_overlap=1.0, sent_prev=0, recent_phy_rates=(6, 6))
        unaffected = dict(common, client_token="client-a", sent_delta=1000, sent_curr=1000,
                          indirect_frame_share=95, peers=[dict(p, health_drop_pp=0) for p in _peers()])
        impacted = dict(common, client_token="client-b", sent_delta=200, sent_curr=200,
                        indirect_frame_share=75, peers=_peers())
        clients = Mock()
        clients.validated_cause_cohorts.return_value = [unaffected, impacted]
        approval = CauseInputApproval("w1", "tag", 900, 2000, frozenset(("rf01_indirect", "rf02")),
                                      {}, domain_params={"rf02": {"low_rate_mbps": 12}})
        provider = AttestedCauseInputProvider({"w1": approval}, collector_adapter=ServiceCauseInputAdapter(live_clients=clients))
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            store = Store(root, mode="diagnostic")
            ledger = QualityLedger(store)
            for t in (1000, 1180, 1360):
                radio = observation(t)
                radio = replace(radio, ap_id=radio.radio_id.rsplit(":", 1)[0])
                snapshot = snap(t)
                store.save(radio)
                q = ledger.evaluate([radio], [snapshot], t, {radio.radio_id: t})[radio.radio_id]
            normalized = provider.resolve(radio, q, snapshot=snapshot, now=1360)
            ctx = f"{snapshot.field_tag}|{snapshot.field_connection}|{radio.epoch}"
            ledger.incidents.record_normalized_candidates(radio, q, ctx, 1360, normalized)
            reopened = Incidents(Store(root, mode="diagnostic"))
            detail = reopened.detail(q["incident_id"])
            codes = {row["code"]: row for row in detail["evidence"]["candidates"]}
            for code in ("RF01", "RF02"):
                self.assertIn(code, codes)
                self.assertEqual((codes[code]["method"], codes[code]["confidence"]), ("indirect", "low"))
            for report in (summary(detail), incident_html(detail).decode(), incident_csv(detail).decode("utf-8-sig")):
                for code in ("RF01", "RF02"):
                    self.assertIn(code, report)
                self.assertNotIn("client-b", report)

    def test_invalid_normalized_airtime_window_identity_or_peer_values_withhold(self):
        risk = {"status": "PERSISTENT", "observed_at": 1000, "radio_id": "site:ap:0"}
        target = dict(risk, epoch_valid=True, overlap_ratio=0.9, active_traffic=True,
                      airtime_method="measured", field_validated=True, airtime_percent=40,
                      sustained_low_rate=True, occupancy_or_indirect_confirmed=True, evidence_method="estimated")
        for method in (evaluate_rf01, evaluate_rf02):
            for change in ({"observed_at": float("nan")}, {"observed_at": "1000"}, {"observed_at": True},
                           {"overlap_ratio": float("nan")}, {"overlap_ratio": 1.01}, {"overlap_ratio": True},
                           {"radio_id": None}):
                with self.subTest(method=method.__name__, change=change):
                    self.assertEqual(method(dict(target, **change), _peers(), risk)["code"], "UNKNOWN")
            for invalid in (float("inf"), 101, True):
                malformed = [dict(p, health_drop_pp=invalid, retry_increase_pp=None) for p in _peers()]
                self.assertEqual(method(target, malformed, risk)["code"], "UNKNOWN")
        for invalid in (float("nan"), float("inf"), 101):
            self.assertEqual(evaluate_rf01(dict(target, airtime_percent=invalid), _peers(), risk)["code"], "UNKNOWN")

    def test_approved_spec_13_code_mapping(self):
        expected = {
            "RF01": "단말 과점유/고부하",
            "RF02": "저속 단말 영향",
            "RF03": "과도한 재전송",
            "RF04": "Radio 혼잡",
            "RF05": "동일 채널 경합",
            "RF06": "중첩 채널 간섭",
            "RF07": "외부 RF 간섭 의심",
            "RF08": "관리 프레임 과다",
            "AP01": "AP Radio 이상",
            "AP02": "AP 업링크 이상",
            "CL01": "컨트롤러 부하",
            "CL02": "클러스터 전환 영향",
            "UNKNOWN": "미확인",
        }
        self.assertEqual(CAUSE_LABELS, expected)
        self.assertTrue(set(expected).issubset(set(CANDIDATES)))

    def test_rf01_valid_active_traffic_caps_and_withhold_boundaries(self):
        risk = {"status": "PERSISTENT", "observed_at": 1000, "radio_id": "site:ap1:0"}
        base = {
            "radio_id": "site:ap1:0",
            "epoch_valid": True,
            "source_conflict": False,
            "observed_at": 1010,
            "overlap_ratio": 0.90,
            "active_traffic": True,
            "airtime_method": "measured",
            "field_validated": True,
            "airtime_percent": 45.0,
            "source": "attested-d11",
        }
        res_m = evaluate_rf01(base, _peers(2), risk)
        self.assertEqual((res_m["code"], res_m["confidence"]), ("RF01", "high"))

        # Estimated max confidence is medium; indirect max confidence is low (qualitative only, never numeric Airtime).
        self.assertEqual(evaluate_rf01(dict(base, airtime_method="estimated"), _peers(2), risk)["confidence"], "medium")
        # Numeric airtime_percent alone on indirect MUST NOT qualify!
        ind_num_only = evaluate_rf01(dict(base, airtime_method="indirect"), _peers(2), risk)
        self.assertEqual((ind_num_only["code"], ind_num_only["withhold_reason"]), ("UNKNOWN", "unaligned_indirect_comparison_cohort"))
        ind_base = {
            k: v for k, v in base.items() if k != "airtime_percent"
        } | {
            "airtime_method": "indirect",
            "indirect_cohort_aligned": True,
            "indirect_cohort_reason": "aligned",
            "indirect_evidence_confirmed": True,
            "indirect_dominant_tx": True,
            "indirect_frame_share": 80.0,
        }
        res_ind = evaluate_rf01(ind_base, _peers(2), risk)
        self.assertEqual((res_ind["code"], res_ind["confidence"]), ("RF01", "low"))
        self.assertIn("indirect_qualitative_activity", res_ind["basis"])
        self.assertNotIn("airtime_indirect", res_ind["basis"])
        # Low indirect frame share withholds WITHOUT emitting airtime_percent=...
        ind_low = evaluate_rf01(dict(ind_base, indirect_evidence_confirmed=False, indirect_dominant_tx=False, indirect_frame_share=12.3), _peers(2), risk)
        self.assertEqual((ind_low["code"], ind_low["withhold_reason"]), ("UNKNOWN", "insufficient_indirect_activity_evidence"))
        self.assertEqual(ind_low["contrary_evidence"], ["indirect_frame_share=12.3pct_not_airtime"])
        self.assertFalse(any("airtime_percent" in x for x in ind_low["contrary_evidence"]))

        # Inactive traffic or contradiction must be withheld (never high-confidence RF01).
        inactive = evaluate_rf01(dict(base, active_traffic=False), _peers(2), risk)
        self.assertEqual((inactive["code"], inactive["withhold_reason"]), ("UNKNOWN", "inactive_or_contradictory_traffic"))
        no_flag = evaluate_rf01({k: v for k, v in base.items() if k != "active_traffic"}, _peers(2), risk)
        self.assertEqual((no_flag["code"], no_flag["withhold_reason"]), ("UNKNOWN", "inactive_or_contradictory_traffic"))

        # Unvalidated field semantics, epoch mismatch, radio mismatch, time > 30s, overlap < 80%, < 2 peers -> UNKNOWN.
        self.assertEqual(evaluate_rf01(dict(base, field_validated=False), _peers(2), risk)["withhold_reason"], "unvalidated_airtime_semantics")
        self.assertEqual(evaluate_rf01(dict(base, epoch_valid=False), _peers(2), risk)["withhold_reason"], "epoch_or_source_mismatch")
        self.assertEqual(evaluate_rf01(dict(base, radio_id="site:ap2:0"), _peers(2), risk)["withhold_reason"], "radio_identity_mismatch")
        self.assertEqual(evaluate_rf01(dict(base, observed_at=1031), _peers(2), risk)["withhold_reason"], "time_alignment_exceeded")
        self.assertEqual(evaluate_rf01(dict(base, overlap_ratio=0.79), _peers(2), risk)["withhold_reason"], "counter_overlap_below_80pct")
        self.assertEqual(evaluate_rf01(base, _peers(1), risk)["withhold_reason"], "insufficient_peer_impact")

    def test_rf02_active_low_rate_vs_idle_negative_case(self):
        risk = {"status": "PERSISTENT", "observed_at": 2000, "radio_id": "site:ap1:0"}
        target = {
            "radio_id": "site:ap1:0",
            "epoch_valid": True,
            "source_conflict": False,
            "observed_at": 2015,
            "overlap_ratio": 0.85,
            "sustained_low_rate": True,
            "active_traffic": True,
            "evidence_method": "estimated",
            "occupancy_or_indirect_confirmed": True,
        }
        res = evaluate_rf02(target, _peers(2), risk)
        self.assertEqual((res["code"], res["confidence"]), ("RF02", "medium"))

        # Negative case: low-rate but idle client must NOT trigger RF02.
        idle = evaluate_rf02(dict(target, active_traffic=False), _peers(2), risk)
        self.assertEqual(idle["code"], "UNKNOWN")
        self.assertEqual(idle["withhold_reason"], "idle_low_rate_client")
        self.assertIn("low_rate_without_active_traffic", idle["contrary_evidence"])

    def test_rf08_same_radio_enforcement_reset_and_unverified(self):
        risk = {"status": "PERSISTENT", "observed_at": 3000, "radio_id": "r1"}
        prev = {"counter_verified": True, "epoch": "ep1", "source": "d03", "radio_id": "r1", "observed_at": 2940, "mgmt_frames": 100}
        curr = {"counter_verified": True, "epoch": "ep1", "source": "d03", "radio_id": "r1", "observed_at": 3000, "overlap_ratio": 0.90, "mgmt_frames": 5000, "excessive_confirmed": True, "method": "indirect"}
        res = evaluate_rf08(prev, curr, risk)
        self.assertEqual((res["code"], res["confidence"], res["client_attribution"]), ("RF08", "low", "none"))

        # Radio A management frames MUST NOT combine with Radio B risk.
        wrong_risk = {"status": "PERSISTENT", "observed_at": 3000, "radio_id": "r2"}
        self.assertEqual(evaluate_rf08(prev, curr, wrong_risk)["withhold_reason"], "radio_identity_mismatch")
        # Missing overlap_ratio must be withheld, not defaulted to 1.0.
        self.assertEqual(evaluate_rf08(prev, {k: v for k, v in curr.items() if k != "overlap_ratio"}, risk)["withhold_reason"], "missing_time_or_window")
        # Unverified counter or reset/decrease -> withheld.
        self.assertEqual(evaluate_rf08(prev, dict(curr, counter_verified=False), risk)["withhold_reason"], "unverified_management_counter")
        dec = evaluate_rf08(prev, dict(curr, mgmt_frames=50), risk)
        self.assertEqual((dec["code"], dec["withhold_reason"]), ("UNKNOWN", "counter_reset_or_decrease"))

    def test_ap01_strict_epoch_overlap_and_field_validation(self):
        risk = {"status": "PERSISTENT", "observed_at": 4000, "radio_id": "site:ap1:0"}
        obs = {
            "radio_id": "site:ap1:0",
            "observed_at": 4010,
            "overlap_ratio": 0.95,
            "epoch_valid": True,
            "counter_epoch_verified": True,
            "field_validated": True,
            "reset_delta": 1,
            "tx_timeout_delta": 12,
            "drop_delta": 5,
            "evidence_method": "estimated",
        }
        res = evaluate_ap01(obs, risk)
        self.assertEqual((res["code"], res["confidence"]), ("AP01", "medium"))
        self.assertIn("d03_reset_delta=1", res["basis"])
        self.assertIn("d03_drop_delta=5", res["basis"])

        # Missing epoch_valid or counter_epoch_verified must be withheld (hint alone never suffices).
        self.assertEqual(evaluate_ap01({k: v for k, v in obs.items() if k != "epoch_valid"}, risk)["withhold_reason"], "epoch_or_source_unverified")
        self.assertEqual(evaluate_ap01(dict(obs, counter_epoch_verified=False, counter_boundary_hint="reported_reset_increase"), risk)["withhold_reason"], "epoch_or_source_unverified")
        # Missing overlap_ratio must NOT default to 1.0.
        self.assertEqual(evaluate_ap01({k: v for k, v in obs.items() if k != "overlap_ratio"}, risk)["withhold_reason"], "missing_time_or_window")
        # Unvalidated field semantics must be withheld.
        self.assertEqual(evaluate_ap01(dict(obs, field_validated=False), risk)["withhold_reason"], "unvalidated_radio_stats_semantics")
        # AP anchor/identity without error evidence must be withheld.
        no_err = {k: v for k, v in obs.items() if k not in ("reset_delta", "tx_timeout_delta", "drop_delta", "rx_crc_delta")}
        self.assertEqual(evaluate_ap01(no_err, risk)["withhold_reason"], "missing_radio_error_evidence")

    def test_end_to_end_normalized_inputs_to_db_reopen_review_and_reports(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "store"
            store = Store(root, mode="diagnostic")
            ledger = QualityLedger(store)
            for t in (1000, 1180, 1360):
                r = observation(t)
                s = snap(t)
                store.save(r)
                q = ledger.evaluate([r], [s], t, {r.radio_id: t})
            ctx = f"{s.field_tag}|{s.field_connection}|{r.epoch}"
            ident = q[r.radio_id]["incident_id"]
            rev_before = ledger.incidents.detail(ident)["revision"]

            # Normalized inputs flow through the real Incidents single-writer SQLite path.
            normalized = {
                "rf01": {
                    "target": {
                        "radio_id": r.radio_id, "epoch_valid": True, "source_conflict": False,
                        "observed_at": 1360, "overlap_ratio": 0.90, "active_traffic": True,
                        "airtime_method": "estimated", "field_validated": True, "airtime_percent": 48.0,
                        "source": "attested-d11",
                    },
                    "peers": _peers(2),
                },
                "rf02": {
                    "target": {
                        "radio_id": r.radio_id, "epoch_valid": True, "source_conflict": False,
                        "observed_at": 1360, "overlap_ratio": 0.90, "sustained_low_rate": True,
                        "active_traffic": False,  # Idle low-rate -> must be withheld!
                        "evidence_method": "estimated", "occupancy_or_indirect_confirmed": True,
                    },
                    "peers": _peers(2),
                },
                "rf08": {
                    "prev": {"counter_verified": True, "epoch": "ep1", "source": "d03", "radio_id": r.radio_id, "observed_at": 1300, "mgmt_frames": 100},
                    "curr": {"counter_verified": True, "epoch": "ep1", "source": "d03", "radio_id": r.radio_id, "observed_at": 1360, "overlap_ratio": 0.92, "mgmt_frames": 9000, "excessive_confirmed": True, "method": "indirect"},
                },
                "ap01": {
                    "radio_id": r.radio_id, "observed_at": 1360, "overlap_ratio": 0.95,
                    "epoch_valid": True, "counter_epoch_verified": True, "field_validated": True,
                    "reset_delta": 1, "tx_timeout_delta": 15, "drop_delta": 4, "evidence_method": "estimated",
                },
            }
            self.assertTrue(ledger.incidents.record_normalized_candidates(r, q[r.radio_id], ctx, 1365, normalized))

            # Reopen SQLite DB from disk and verify codes, basis, and withheld reasons survived.
            reopened_store = Store(root, mode="diagnostic")
            reopened_inc = Incidents(reopened_store)
            detail = reopened_inc.detail(ident)
            rev_after = detail["revision"]
            self.assertEqual(rev_after, rev_before + 1)
            codes = {c["code"] for c in detail["evidence"]["candidates"]}
            self.assertTrue({"RF01", "RF04", "RF08", "AP01"}.issubset(codes))
            self.assertNotIn("RF02", codes)
            self.assertEqual(
                detail["evidence"]["cause_evaluation"]["withheld"],
                [{"evaluated_for": "RF02", "withhold_reason": "idle_low_rate_client",
                  "contrary_evidence": ["low_rate_without_active_traffic"]}],
            )

            # Real review API allows reviewing RF01/RF08/AP01 on rev_after,
            # rejects codes absent from that revision (RF02, CL02) and rejects RF01 on rev_before.
            view = DiagnosticView(reopened_store, lambda: 1400, incidents=reopened_inc)
            for idx, code in enumerate(("RF01", "RF08", "AP01")):
                res = view.incident_review(ident, rev_after, f"req-{idx}", "alice", "supported", "radio_evidence", code)
                self.assertTrue(res["recorded"])
            with self.assertRaises(ValueError):
                view.incident_review(ident, rev_after, "req-absent-rf02", "alice", "supported", "radio_evidence", "RF02")
            with self.assertRaises(ValueError):
                view.incident_review(ident, rev_after, "req-absent-cl02", "alice", "supported", "radio_evidence", "CL02")
            with self.assertRaises(ValueError):
                view.incident_review(ident, rev_before, "req-old-rev", "alice", "supported", "radio_evidence", "RF01")
            with self.assertRaises(ReviewConflict):
                view.incident_review(ident, rev_after + 99, "req-bad-rev", "alice", "supported", "radio_evidence", "RF01")

            # Reports generated from real reopened DB detail carry approved Korean labels, compound notice, and withheld reasons.
            final_detail = reopened_inc.detail(ident)
            text = summary(final_detail)
            html_out = incident_html(final_detail).decode("utf-8")
            csv_out = incident_csv(final_detail).decode("utf-8-sig")
            for label in ("단말 과점유/고부하", "관리 프레임 과다", "AP Radio 이상"):
                self.assertIn(label, text)
                self.assertIn(label, html_out)
            self.assertIn("복합 원인 후보 관측 : AP01, RF01, RF04, RF08", text)
            self.assertIn("AP01,RF01,RF04,RF08", csv_out)
            self.assertIn("원인 후보 보류 사유", text)
            self.assertIn("유휴 저속 단말(활성 트래픽 없음)", text)
            self.assertIn("low_rate_without_active_traffic", text)
            self.assertIn("idle_low_rate_client", csv_out)
            self.assertIn("low_rate_without_active_traffic", csv_out)
            self.assertIn("idle_low_rate_client", html_out)

    def test_rf07_suspected_external_interference_and_withhold_boundaries(self):
        from awqm.cause_candidates import evaluate_rf07

        risk = {"status": "PERSISTENT", "observed_at": 5000, "radio_id": "site:ap1:0"}
        obs = {
            "radio_id": "site:ap1:0",
            "observed_at": 5010,
            "overlap_ratio": 0.90,
            "epoch_valid": True,
            "source_conflict": False,
            "field_validated": True,
            "interference": 45,
            "noise": -76,
            "neighbor_checked": True,
            "wifi_neighbor_explained": False,
            "evidence_method": "indirect",
            "source": "attested-rf",
        }
        res = evaluate_rf07(obs, risk)
        self.assertEqual((res["code"], res["confidence"]), ("RF07", "low"))
        self.assertIn("non-Wi-Fi source unconfirmed", res["limit"])
        self.assertEqual(evaluate_rf07(dict(obs, evidence_method="estimated"), risk)["confidence"], "medium")

        # Explained by Wi-Fi neighbors -> withheld with contrary evidence.
        explained = evaluate_rf07(dict(obs, wifi_neighbor_explained=True), risk)
        self.assertEqual((explained["code"], explained["withhold_reason"]), ("UNKNOWN", "explained_by_wifi_neighbors"))
        self.assertIn("wifi_neighbor_contention_present", explained["contrary_evidence"])

        # Unvalidated, missing neighbor check, no RF anomaly, source conflict, radio mismatch -> withheld.
        self.assertEqual(evaluate_rf07(dict(obs, field_validated=False), risk)["withhold_reason"], "unvalidated_rf_semantics")
        self.assertEqual(evaluate_rf07(dict(obs, neighbor_checked=False), risk)["withhold_reason"], "neighbor_evidence_unverified")
        self.assertEqual(evaluate_rf07(dict(obs, interference=10, noise=-90), risk)["withhold_reason"], "no_interference_or_noise_anomaly")
        self.assertEqual(evaluate_rf07(dict(obs, source_conflict=True), risk)["withhold_reason"], "epoch_or_source_mismatch")
        self.assertEqual(evaluate_rf07(dict(obs, radio_id="site:ap2:0"), risk)["withhold_reason"], "radio_identity_mismatch")

    def test_ap02_uplink_port_observation_and_withhold_boundaries(self):
        from awqm.cause_candidates import evaluate_ap02

        risk = {"status": "PERSISTENT", "observed_at": 6000, "radio_id": "site:ap1:0"}
        obs = {
            "radio_id": "site:ap1:0",
            "observed_at": 6005,
            "overlap_ratio": 0.92,
            "epoch_valid": True,
            "source_conflict": False,
            "physical_uplink_verified": True,
            "field_validated": True,
            "oper_down": False,
            "duplex_mismatch_or_half": True,
            "port_context_changed": True,
            "evidence_method": "estimated",
            "source": "attested-d07",
        }
        res = evaluate_ap02(obs, risk)
        self.assertEqual((res["code"], res["confidence"]), ("AP02", "medium"))
        self.assertIn("ap_port_half_duplex", res["basis"])
        self.assertIn("ap_port_context_changed", res["basis"])
        self.assertIn("switch-side CRC/link errors not inferred", res["limit"])

        # Unverified uplink/field, no port anomaly, missing overlap, radio mismatch -> withheld.
        self.assertEqual(evaluate_ap02(dict(obs, physical_uplink_verified=False), risk)["withhold_reason"], "unvalidated_ap_port_semantics")
        self.assertEqual(evaluate_ap02(dict(obs, field_validated=False), risk)["withhold_reason"], "unvalidated_ap_port_semantics")
        self.assertEqual(
            evaluate_ap02(dict(obs, duplex_mismatch_or_half=False, port_context_changed=False), risk)["withhold_reason"],
            "no_ap_port_anomaly_observed",
        )
        self.assertEqual(evaluate_ap02({k: v for k, v in obs.items() if k != "overlap_ratio"}, risk)["withhold_reason"], "missing_time_or_window")
        self.assertEqual(evaluate_ap02(dict(obs, radio_id="site:ap2:0"), risk)["withhold_reason"], "radio_identity_mismatch")

    def test_compound_evidence_merge_order_independence_and_reopen(self):
        """잔여-03 + FINAL-02: RF07/RF05 contrary reconciliation, independent coexistence, order independence, and past review preservation."""
        def make_normalized(r):
            return {
                "rf01": {
                    "target": {
                        "radio_id": r.radio_id, "epoch_valid": True, "source_conflict": False,
                        "observed_at": 1360, "overlap_ratio": 0.90, "active_traffic": True,
                        "airtime_method": "estimated", "field_validated": True, "airtime_percent": 48.0,
                    },
                    "peers": _peers(2),
                },
                "rf02": {
                    "target": {
                        "radio_id": r.radio_id, "epoch_valid": True, "source_conflict": False,
                        "observed_at": 1360, "overlap_ratio": 0.90, "sustained_low_rate": True,
                        "active_traffic": False, "evidence_method": "estimated",
                        "occupancy_or_indirect_confirmed": True,
                    },
                    "peers": _peers(2),
                },
                "rf07": {
                    "radio_id": r.radio_id, "observed_at": 1360, "overlap_ratio": 0.90,
                    "epoch_valid": True, "source_conflict": False, "field_validated": True,
                    "interference": 40, "noise": -75, "neighbor_checked": True,
                    "wifi_neighbor_explained": False, "evidence_method": "indirect",
                },
                "rf08": {
                    "prev": {"counter_verified": True, "epoch": "ep1", "source": "d03", "radio_id": r.radio_id, "observed_at": 1300, "mgmt_frames": 100},
                    "curr": {"counter_verified": True, "epoch": "ep1", "source": "d03", "radio_id": r.radio_id, "observed_at": 1360, "overlap_ratio": 0.90, "mgmt_frames": 4500, "excessive_confirmed": True, "method": "indirect"},
                },
                "ap01": {
                    "radio_id": r.radio_id, "observed_at": 1360, "overlap_ratio": 0.95,
                    "epoch_valid": True, "counter_epoch_verified": True, "field_validated": True,
                    "reset_delta": 1, "tx_timeout_delta": 10, "evidence_method": "estimated",
                },
                "ap02": {
                    "radio_id": r.radio_id, "observed_at": 1360, "overlap_ratio": 0.95,
                    "epoch_valid": True, "source_conflict": False, "physical_uplink_verified": True,
                    "field_validated": True, "duplex_mismatch_or_half": True, "evidence_method": "indirect",
                },
            }

        client_summary = {"candidate_count": 3, "min_comparable": 4, "min_degraded": 2, "interval_end": 1360}
        neighbor_matches = [{
            "ap_name": "AP-NEIGH", "band": "5GHz", "channel": 36, "width": 40, "snr": 28,
            "discovery": "active", "neighbor_at": 1360, "target_radio_at": 1360,
            "relation": "same_block", "overlap_mhz": 40, "candidate": "RF05", "confidence": "medium",
        }]

        def run_sequence(order, *, review_rf07_before_neighbor=False):
            with tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp) / "store"
                store = Store(root, mode="diagnostic")
                ledger = QualityLedger(store)
                for t in (1000, 1180, 1360):
                    r = observation(t)
                    s = snap(t)
                    store.save(r)
                    q = ledger.evaluate([r], [s], t, {r.radio_id: t})
                ctx = f"{s.field_tag}|{s.field_connection}|{r.epoch}"
                ident = q[r.radio_id]["incident_id"]
                quality = dict(q[r.radio_id], valid_until=2000)
                normalized = make_normalized(r)
                prior_rf07_rev = None

                for idx, step in enumerate(order):
                    at = 1365 + idx
                    if step == "norm":
                        self.assertTrue(ledger.incidents.record_normalized_candidates(r, quality, ctx, at, normalized))
                        if review_rf07_before_neighbor:
                            prior_rf07_rev = ledger.incidents.detail(ident)["revision"]
                            view_early = DiagnosticView(store, lambda: 1368, incidents=ledger.incidents)
                            self.assertTrue(view_early.incident_review(
                                ident, prior_rf07_rev, "rev-rf07-early", "alice", "inconclusive", "radio_evidence", "RF07"
                            )["recorded"])
                    elif step == "rf03":
                        self.assertTrue(ledger.incidents.record_client_summary(r, quality, ctx, at, client_summary))
                    elif step == "rf05":
                        self.assertTrue(ledger.incidents.record_neighbors(r, quality, at, neighbor_matches))

                reopened = Incidents(Store(root, mode="diagnostic"))
                detail = reopened.detail(ident)
                view = DiagnosticView(Store(root, mode="diagnostic"), lambda: 1400, incidents=reopened)
                self.assertTrue(view.incident_review(ident, detail["revision"], "rev-ap02", "alice", "supported", "radio_evidence", "AP02")["recorded"])
                if review_rf07_before_neighbor:
                    # Past revision with RF07 and its operator review remain immutable after RF05 retracted RF07.
                    early_ev = next(x for x in detail["timeline"] if x["revision"] == prior_rf07_rev)
                    self.assertIn("RF07", {c["code"] for c in early_ev["evidence"]["candidates"]})
                    self.assertTrue(any(rv["revision"] == prior_rf07_rev and rv["candidate"] == "RF07" for rv in detail["reviews"]))
                    with self.assertRaises(ValueError):
                        view.incident_review(ident, detail["revision"], "rev-rf07-now", "alice", "supported", "radio_evidence", "RF07")
                return detail["evidence"]

        # 1) With RF05 present: all arrival orders retract RF07 with contrary evidence while preserving independent causes.
        ev_norm_first = run_sequence(("norm", "rf03", "rf05"), review_rf07_before_neighbor=True)
        ev_norm_last = run_sequence(("rf03", "rf05", "norm"))
        ev_rf05_first = run_sequence(("rf05", "norm", "rf03"))

        for other in (ev_norm_last, ev_rf05_first):
            self.assertEqual(ev_norm_first["candidates"], other["candidates"])
            self.assertEqual(ev_norm_first["client_correlation"], other["client_correlation"])
            self.assertEqual(ev_norm_first["neighbor_evidence"], other["neighbor_evidence"])
            self.assertEqual(ev_norm_first["cause_evaluation"]["withheld"], other["cause_evaluation"]["withheld"])

        codes = {c["code"] for c in ev_norm_first["candidates"]}
        labels(self, "M06", codes, {"AP01", "AP02", "RF01", "RF03", "RF04", "RF05", "RF08"}, ("RF07",))
        self.assertNotIn("RF07", codes)
        rf07_wh = [w for w in ev_norm_first["cause_evaluation"]["withheld"] if w["evaluated_for"] == "RF07"]
        self.assertEqual(rf07_wh, [{
            "evaluated_for": "RF07",
            "withhold_reason": "explained_by_wifi_neighbors",
            "contrary_evidence": ["wifi_neighbor_contention_present"],
        }])

        # 2) Without RF05/RF06: RF07 coexists cleanly with independent causes (RF01, RF03, RF04, RF08, AP01, AP02).
        ev_no_neighbor_a = run_sequence(("norm", "rf03"))
        ev_no_neighbor_b = run_sequence(("rf03", "norm"))
        self.assertEqual(ev_no_neighbor_a["candidates"], ev_no_neighbor_b["candidates"])
        self.assertEqual(
            {c["code"] for c in ev_no_neighbor_a["candidates"]},
            {"AP01", "AP02", "RF01", "RF03", "RF04", "RF07", "RF08"},
        )

    def test_final01_dual_radio_d03_d07_identity_generation_expiry_and_port_safety(self):
        """FINAL-01: real ControllerWorker + RadioStats/ApPorts context/project validation, dual-radio isolation, expiry/reconnect exclusion, and unknown-port safety."""
        from dataclasses import replace
        from unittest.mock import patch
        from awqm.ap_port_status import COMMAND as PORT_CMD
        from awqm.cause_candidates import evaluate_ap02, normalize_collection_inputs
        from awqm.engine import Engine
        from awqm.live_radio_stats import COMMAND as STATS_CMD
        from awqm.model import Radio
        from awqm.worker import ControllerWorker
        from test_live_ap_ports import AP, HEADER as PORT_HEADER, KEY, MAC, Session, approval, radio_approval
        from test_radio_stats import FIXTURE as STATS_FIXTURE

        now = [1000]
        session = Session()
        # Dual-port AP: port 0 up, port 1 enabled+down (unconfirmed physical uplink -> MUST NOT trigger oper_down!).
        session.responses[PORT_CMD] = "\n".join([
            f'AP "{AP}" Port Status (updated every 60 seconds)', "-" * 50, PORT_HEADER, " ".join(["----"] * 15),
            f"0 {MAC} GE N/A enabled up 2.5 Gb/s full N/A N/A N/A 10 1000 20 2000",
            "1 02:00:00:00:00:02 GE N/A enabled down N/A N/A N/A N/A N/A 0 0 0 0",
        ])
        session.responses[STATS_CMD] = STATS_FIXTURE

        with patch("awqm.worker.fingerprint", return_value=KEY), tempfile.TemporaryDirectory() as tmp:
            w = ControllerWorker(
                "w1", lambda: session, lambda: now[0], lambda: now[0],
                mode="standard", field_approval=radio_approval(), live_detail=True,
                port_approval=approval(), stats_approval=approval(),
            )
            try:
                for _ in range(len(w.schedule.polls)):
                    self.assertEqual(w.tick().status, "success")
                # Collect D07 (ap_ports) first, then advance 60s and collect D03 ONLY for Radio 0 (NOT Radio 1!).
                first_sel = w.tick()
                self.assertEqual((first_sel.command, first_sel.status), (PORT_CMD, "success"))
                now[0] += 60
                for cmd in tuple(w.latest):
                    w.latest[cmd] = w.outcomes[cmd] = replace(w.latest[cmd], observed_at=now[0])
                w.schedule.due = {k: now[0] + 1000 for k in w.schedule.polls}
                w.schedule.protection.cpu(20, now[0])
                second_sel = w.tick()
                self.assertEqual((second_sel.command, second_sel.status), (STATS_CMD, "success"))

                # Confirm D03 has ONLY Radio 0 and NOT Radio 1 on this dual-radio AP.
                d03_targets = list(w.radio_stats.records.keys())
                self.assertEqual(len(d03_targets), 1)
                self.assertEqual(d03_targets[0][2], 0)

                s = w.snapshot()
                self.assertIsNotNone(s)
                radio0 = Radio(f"fixture:{MAC}:0", f"fixture:{MAC}", AP, "w1", "5GHz", 36, now[0], 85.0, 42.0, -76.0, 12, epoch="w1:5GHz:AP")
                radio1 = Radio(f"fixture:{MAC}:1", f"fixture:{MAC}", AP, "w1", "2.4GHz", 6, now[0], 85.0, 42.0, -76.0, 8, epoch="w1:2.4GHz:AP")
                q0 = {"status": "PERSISTENT", "observed_at": now[0], "incident_id": "a" * 32}
                q1 = {"status": "PERSISTENT", "observed_at": now[0], "incident_id": "b" * 32}

                # 1) Dual-radio exact Radio isolation: Radio 0 gets ap01+ap02, Radio 1 gets ap02 ONLY (NO ap01 bleed!).
                norm0 = normalize_collection_inputs(radio0, q0, snapshot=s, worker=w, now=now[0])
                norm1 = normalize_collection_inputs(radio1, q1, snapshot=s, worker=w, now=now[0])
                self.assertIn("ap01", norm0)
                self.assertEqual(norm0["ap01"]["requested_radio"], 0)
                self.assertIsNone(norm0["ap01"]["overlap_ratio"])
                self.assertNotIn("ap01", norm1)

                # 2) Unverified physical uplink port: oper_down MUST stay False (never infer Down on unconfirmed/unknown port).
                self.assertIn("ap02", norm0)
                self.assertFalse(norm0["ap02"]["physical_uplink_verified"])
                self.assertFalse(norm0["ap02"]["oper_down"])
                self.assertIsNone(norm0["ap02"]["overlap_ratio"])
                res_ap02 = evaluate_ap02(norm0["ap02"], {"status": "PERSISTENT", "observed_at": now[0], "radio_id": radio0.radio_id})
                self.assertEqual((res_ap02["code"], res_ap02["withhold_reason"]), ("UNKNOWN", "unvalidated_ap_port_semantics"))

                # 3) Different physical AP MAC with identical AP display name -> excluded from both D03 and D07!
                other_ap = Radio("fixture:02:00:00:00:00:99:0", "fixture:02:00:00:00:00:99", AP, "w1", "5GHz", 36, now[0], 85.0, 42.0, -76.0, 12, epoch="w1:5GHz:AP")
                norm_other = normalize_collection_inputs(other_ap, q0, snapshot=s, worker=w, now=now[0])
                self.assertNotIn("ap01", norm_other)
                self.assertNotIn("ap02", norm_other)

                # 4) Previous connection / generation mismatch -> excluded!
                stale_conn_snap = replace(s, field_connection="old-instance:99")
                norm_old_conn = normalize_collection_inputs(radio0, q0, snapshot=stale_conn_snap, worker=w, now=now[0])
                self.assertNotIn("ap01", norm_old_conn)
                self.assertNotIn("ap02", norm_old_conn)

                # 5) Stale D03/D07 (> 120s old) -> excluded!
                old_t = now[0] + 125
                norm_stale = normalize_collection_inputs(
                    replace(radio0, observed_at=old_t),
                    dict(q0, observed_at=old_t),
                    snapshot=replace(s, observed_at=old_t),
                    worker=w,
                    now=old_t,
                )
                self.assertNotIn("ap01", norm_stale)
                self.assertNotIn("ap02", norm_stale)

                # 6) Expired approval (now >= valid_until=1900) -> excluded!
                exp_t = 1950
                for cmd in tuple(w.latest):
                    w.latest[cmd] = w.outcomes[cmd] = replace(w.latest[cmd], observed_at=exp_t)
                norm_exp = normalize_collection_inputs(
                    replace(radio0, observed_at=exp_t),
                    dict(q0, observed_at=exp_t),
                    snapshot=replace(s, observed_at=exp_t, field_until=1900),
                    worker=w,
                    now=exp_t,
                )
                self.assertNotIn("ap01", norm_exp)
                self.assertNotIn("ap02", norm_exp)

                # 7) Full Engine.pulse() with real Store + QualityLedger + dual-radio worker isolates D03 to Radio 0.
                now[0] = 1060
                # Ensure BOTH Radio 0 (5GHz) and Radio 1 (2.4GHz) on DEMO-AP-001 are in RF risk so both open incidents.
                rs_rows = [dict(row, utilization=88, interference=42, noise=-75) for row in w.latest["show ap radio-summary"].data]
                w.latest["show ap radio-summary"] = w.outcomes["show ap radio-summary"] = replace(
                    w.latest["show ap radio-summary"], data=rs_rows, observed_at=now[0]
                )
                for cmd in tuple(w.latest):
                    w.latest[cmd] = w.outcomes[cmd] = replace(w.latest[cmd], observed_at=now[0])
                store = Store(Path(tmp) / "store", mode="diagnostic")
                ledger = QualityLedger(store)
                engine = Engine([w], store, site="fixture", clock=lambda: now[0], wall=lambda: now[0], quality_ledger=ledger)
                try:
                    # Feed snapshots at 90s intervals (standard mode) so both Radio 0 & Radio 1 reach PERSISTENT.
                    for step_t in (1060, 1150, 1240, 1330, 1420):
                        if step_t == 1420:
                            # Collect D07 at 1360, then respect the real 60s WLC cooldown and collect D03(radio 0) at 1420.
                            now[0] = 1360
                            for cmd in tuple(w.latest):
                                w.latest[cmd] = w.outcomes[cmd] = replace(w.latest[cmd], observed_at=1360)
                            w.schedule.due = {k: 2000 for k in w.schedule.polls}
                            w.schedule.protection.cpu(20, 1360)
                            w.radio_stats.records.clear()
                            w.ap_ports.records.clear()
                            w.ap_ports.next_round = float("-inf")
                            w.ap_ports.next_ap.clear()
                            w.radio_stats.next_round = 1420
                            self.assertEqual(w.tick().command, PORT_CMD)
                        now[0] = step_t
                        for cmd in tuple(w.latest):
                            w.latest[cmd] = w.outcomes[cmd] = replace(w.latest[cmd], observed_at=step_t)
                        w.schedule.due = {k: step_t + 1000 for k in w.schedule.polls}
                        w.schedule.protection.cpu(20, step_t)
                        if step_t == 1420:
                            w.radio_stats.next_round = float("-inf")
                            w.radio_stats.next_ap.clear()
                            w.ap_ports.next_round = step_t + 1000
                            self.assertEqual(w.tick().command, STATS_CMD)
                        engine.snapshots["w1"] = w.snapshot()
                        engine.next_tick["w1"] = step_t + 999
                        engine.pulse()
                    self.assertIsNone(engine.error)
                    r0_id = f"fixture:{MAC}:0"
                    r1_id = f"fixture:{MAC}:1"
                    self.assertEqual(engine.field_quality[r0_id]["status"], "PERSISTENT")
                    self.assertEqual(engine.field_quality[r1_id]["status"], "PERSISTENT")
                    d0 = ledger.incidents.detail(engine.field_quality[r0_id]["incident_id"])
                    d1 = ledger.incidents.detail(engine.field_quality[r1_id]["incident_id"])
                    wh0 = {x["evaluated_for"]: x["withhold_reason"] for x in d0["evidence"]["cause_evaluation"]["withheld"]}
                    wh1 = {x["evaluated_for"]: x["withhold_reason"] for x in d1["evidence"]["cause_evaluation"]["withheld"]}
                    self.assertEqual(wh0.get("AP01"), "epoch_or_source_unverified")
                    self.assertEqual(wh0.get("AP02"), "unvalidated_ap_port_semantics")
                    self.assertNotIn("AP01", wh1)  # Radio 0's D03 NEVER bleeds into Radio 1!
                    self.assertEqual(wh1.get("AP02"), "unvalidated_ap_port_semantics")
                finally:
                    engine.close()
            finally:
                w.close()

    def test_final02_live_neighbors_publish_rf07_and_edge_cases(self):
        """FINAL-02: real LiveNeighbors.publish() contract -> RF07 evaluation through Engine & normalize_collection_inputs."""
        from dataclasses import replace
        from awqm.cause_candidates import evaluate_rf07, normalize_collection_inputs
        from awqm.live_neighbors import COMMAND as NEIGHBOR_CMD, LiveNeighbors
        from awqm.worker import Reading
        from test_live_neighbors import B1, UNKNOWN as UNKNOWN_BSSID, approvals as nb_approvals, data as nb_data, neighbor as nb_row

        t = 1360
        radios, snaps, frames, quality = nb_data(t)
        # Raise interference so RF07 evaluation activates on r0.
        r0 = replace(radios[0], interference=45.0, noise=-75.0)
        r1 = radios[1]
        radios = [r0, r1]
        s0 = snaps[0]
        q0 = dict(quality[r0.radio_id], incident_id="c" * 32)
        risk0 = {"status": "PERSISTENT", "observed_at": t, "radio_id": r0.radio_id}

        # 1) Unobserved neighbor view (empty dict) -> neighbor_evidence_unverified, overlap_ratio stays None.
        norm_unobs = normalize_collection_inputs(r0, q0, snapshot=s0, neighbor_views={}, now=1365)
        self.assertEqual(norm_unobs["rf07"]["neighbor_state"], "unobserved")
        self.assertIsNone(norm_unobs["rf07"]["overlap_ratio"])
        self.assertIsNone(norm_unobs["rf07"]["wifi_neighbor_explained"])
        self.assertEqual(evaluate_rf07(norm_unobs["rf07"], risk0)["withhold_reason"], "neighbor_evidence_unverified")

        # 2) Real LiveNeighbors.publish() with EMPTY rows (observed empty!) -> distinct from unobserved, overlap_ratio NOT fabricated!
        ln = LiveNeighbors(nb_approvals(), key=b"fixture")
        idx = ln.index(radios, snaps, frames, t)
        ln.ingest(Reading(NEIGHBOR_CMD, "success", 1365, [], generation=1, target=B1), "w1", s0, idx, quality, 1365)
        views_empty = ln.publish(radios, snaps, quality, 1365)
        self.assertIn(r0.radio_id, views_empty)
        self.assertEqual(views_empty[r0.radio_id]["rows"], [])
        norm_empty = normalize_collection_inputs(r0, q0, snapshot=s0, neighbor_views=views_empty, now=1365)
        self.assertEqual(norm_empty["rf07"]["neighbor_state"], "observed_empty")
        self.assertTrue(norm_empty["rf07"]["neighbor_checked"])
        self.assertIs(norm_empty["rf07"]["wifi_neighbor_explained"], False)
        self.assertIsNone(norm_empty["rf07"]["overlap_ratio"])  # MUST NOT fabricate 1.0!
        self.assertEqual(evaluate_rf07(norm_empty["rf07"], risk0)["withhold_reason"], "unvalidated_rf_semantics")
        # Even with field_validated=True, missing overlap_ratio still withholds!
        self.assertEqual(evaluate_rf07(dict(norm_empty["rf07"], field_validated=True), risk0)["withhold_reason"], "missing_time_or_window")

        # 3) Missing or unclear wifi_neighbor_explained MUST NEVER pass as False.
        clear_rf07 = dict(norm_empty["rf07"], field_validated=True, overlap_ratio=0.90)
        labels(self, "M05", evaluate_rf07(clear_rf07, risk0)["code"], "RF07")
        self.assertEqual(evaluate_rf07({k: v for k, v in clear_rf07.items() if k != "wifi_neighbor_explained"}, risk0)["withhold_reason"], "neighbor_explanation_unclear")
        self.assertEqual(evaluate_rf07(dict(clear_rf07, wifi_neighbor_explained=None), risk0)["withhold_reason"], "neighbor_explanation_unclear")

        # 4) Real LiveNeighbors.publish() with unmapped/ambiguous BSSID -> wifi_neighbor_explained is None (withheld).
        ln.ingest(Reading(NEIGHBOR_CMD, "success", 1366, [nb_row(t, UNKNOWN_BSSID)], generation=1, target=B1), "w1", s0, idx, quality, 1366)
        views_ambig = ln.publish(radios, snaps, quality, 1366)
        norm_ambig = normalize_collection_inputs(r0, q0, snapshot=s0, neighbor_views=views_ambig, now=1366)
        self.assertEqual(norm_ambig["rf07"]["neighbor_state"], "observed_ambiguous")
        self.assertIsNone(norm_ambig["rf07"]["wifi_neighbor_explained"])
        self.assertEqual(evaluate_rf07(dict(norm_ambig["rf07"], field_validated=True, overlap_ratio=0.90), risk0)["withhold_reason"], "neighbor_explanation_unclear")

        # 5) Truncated view without RF05/RF06 -> withheld neighbor_evidence_incomplete.
        views_trunc = {r0.radio_id: {**views_empty[r0.radio_id], "truncated": True}}
        norm_trunc = normalize_collection_inputs(r0, q0, snapshot=s0, neighbor_views=views_trunc, now=1365)
        self.assertEqual(evaluate_rf07(dict(norm_trunc["rf07"], field_validated=True, overlap_ratio=0.90), risk0)["withhold_reason"], "neighbor_evidence_incomplete")

        # 6) Context mismatch and expired view -> withheld.
        views_bad_ctx = {r0.radio_id: {**views_empty[r0.radio_id], "context": "other-session"}}
        norm_bad_ctx = normalize_collection_inputs(r0, q0, snapshot=s0, neighbor_views=views_bad_ctx, now=1365)
        self.assertEqual(evaluate_rf07(dict(norm_bad_ctx["rf07"], field_validated=True, overlap_ratio=0.90), risk0)["withhold_reason"], "neighbor_context_mismatch")

        views_exp = {r0.radio_id: {**views_empty[r0.radio_id], "until": 1364}}
        norm_exp = normalize_collection_inputs(r0, q0, snapshot=s0, neighbor_views=views_exp, now=1365)
        self.assertEqual(evaluate_rf07(dict(norm_exp["rf07"], field_validated=True, overlap_ratio=0.90), risk0)["withhold_reason"], "neighbor_observation_expired")

        # 7) Real LiveNeighbors.publish() with RF05 neighbor -> contrary evidence withheld!
        ln.ingest(Reading(NEIGHBOR_CMD, "success", 1367, [nb_row(t)], generation=1, target=B1), "w1", s0, idx, quality, 1367)
        views_rf05 = ln.publish(radios, snaps, quality, 1367)
        self.assertEqual(views_rf05[r0.radio_id]["rows"][0]["candidate"], "RF05")
        norm_rf05 = normalize_collection_inputs(r0, q0, snapshot=s0, neighbor_views=views_rf05, now=1367)
        res_rf05 = evaluate_rf07(norm_rf05["rf07"], risk0)
        labels(self, "M04", (views_rf05[r0.radio_id]["rows"][0]["candidate"], res_rf05["code"]),
               ("RF05", "UNKNOWN"), ("RF07",))
        self.assertEqual(res_rf05["withhold_reason"], "explained_by_wifi_neighbors")
        self.assertEqual(res_rf05["contrary_evidence"], ["wifi_neighbor_contention_present"])

        # 8) Real Engine(live_neighbors=LiveNeighbors(...)).pulse() passes LiveNeighbors.publish() to RF07 evaluation!
        from types import SimpleNamespace
        from awqm.aos8 import ControllerSnapshot
        from awqm.engine import Engine

        with tempfile.TemporaryDirectory() as tmp:
            st = Store(Path(tmp) / "store", mode="diagnostic")
            lg = QualityLedger(st)
            nb_eng = LiveNeighbors(nb_approvals(), lg.incidents, key=b"fixture")
            w_stub = SimpleNamespace(
                controller="w1", enable_cluster=False, generation=1, instance_id="inst1",
                maintenance_requested=False, identity_peers=(), retain_selected_history=False,
                schedule=SimpleNamespace(mode="standard"), latest={}, outcomes={}, detail_disabled=set(),
                jobs=SimpleNamespace(list=lambda _n: []), submit_detail=lambda *a, **k: SimpleNamespace(job_id="j1"),
                close=lambda: None,
            )
            w2_stub = SimpleNamespace(
                controller="w2", enable_cluster=False, generation=1, instance_id="inst2",
                maintenance_requested=False, identity_peers=(), retain_selected_history=False,
                schedule=SimpleNamespace(mode="standard"), latest={}, outcomes={}, detail_disabled=set(),
                jobs=SimpleNamespace(list=lambda _n: []), submit_detail=lambda *a, **k: SimpleNamespace(job_id="j2"),
                close=lambda: None,
            )
            wall_box = [1000]
            eng = Engine([w_stub, w2_stub], st, site="site", clock=lambda: wall_box[0], wall=lambda: wall_box[0],
                         quality_ledger=lg, live_neighbors=nb_eng)
            try:
                for step_t in (1000, 1090, 1180, 1270, 1360):
                    wall_box[0] = step_t
                    s_w1 = ControllerSnapshot(
                        "w1", step_t,
                        inventory=[{"name": "AP1", "ip": "192.0.2.1", "mac": "02:00:00:00:00:01", "switch_ip": "192.0.2.254", "status": "Up", "group": "g", "model": "AP"}],
                        active=[{"name": "AP1", "ip": "192.0.2.1", "roles": "A", "radios": [{"radio_id": 0, "band": "5GHz", "channel": 44, "mode": "AP:44+", "clients": 5}]}],
                        radios=[{"name": "AP1", "ip": "192.0.2.1", "band": "5GHz", "channel": 44, "utilization": 90, "interference": 45, "noise": -75, "clients": 5, "service": True, "mode": "AP:44+"}],
                        inventory_at=step_t, anchor_at=step_t, field_tag="tag-w1", field_until=2000, field_connection="session-w1", field_profile="standard",
                    )
                    s_w2 = ControllerSnapshot(
                        "w2", step_t,
                        inventory=[{"name": "AP2", "ip": "192.0.2.2", "mac": "02:00:00:00:00:02", "switch_ip": "192.0.2.254", "status": "Up", "group": "g", "model": "AP"}],
                        active=[{"name": "AP2", "ip": "192.0.2.2", "roles": "A", "radios": [{"radio_id": 0, "band": "5GHz", "channel": 48, "mode": "AP:48-", "clients": 5}]}],
                        radios=[{"name": "AP2", "ip": "192.0.2.2", "band": "5GHz", "channel": 48, "utilization": 90, "interference": 10, "noise": -92, "clients": 5, "service": True, "mode": "AP:48-"}],
                        inventory_at=step_t, anchor_at=step_t, field_tag="tag-w2", field_until=2000, field_connection="session-w2", field_profile="standard",
                    )
                    bss1 = Reading("show ap bss-table", "success", step_t, [{"bssid": B1, "ap_name": "AP1", "ip": "192.0.2.1", "band": "5GHz", "channel": 44, "width": "40MHz", "service": True}], generation=1)
                    bss2 = Reading("show ap bss-table", "success", step_t, [{"bssid": "02:ff:00:02:00:01", "ap_name": "AP2", "ip": "192.0.2.2", "band": "5GHz", "channel": 48, "width": "40MHz", "service": True}], generation=1)
                    eng.snapshots["w1"] = s_w1
                    eng.snapshots["w2"] = s_w2
                    eng.neighbor_frames["w1"] = (s_w1, bss1)
                    eng.neighbor_frames["w2"] = (s_w2, bss2)
                    eng.next_tick["w1"] = step_t + 999
                    eng.next_tick["w2"] = step_t + 999
                    eng.pulse()
                # Deliver neighbor reading via Engine.neighbor_pending -> Engine.pulse() -> LiveNeighbors.publish() -> RF07!
                wall_box[0] = 1365
                eng.neighbor_pending["w1"] = (Reading(NEIGHBOR_CMD, "success", 1365, [nb_row(1360)], generation=1, target=B1), eng.snapshots["w1"])
                eng.next_tick["w1"] = 2000
                eng.next_tick["w2"] = 2000
                eng.pulse()
                self.assertIsNone(eng.error)
                r_ap1 = "site:02:00:00:00:00:01:0"
                self.assertEqual(eng.field_quality[r_ap1]["status"], "PERSISTENT")
                self.assertIn(r_ap1, eng.neighbor_views)
                self.assertEqual(eng.neighbor_views[r_ap1]["rows"][0]["candidate"], "RF05")
                d_nb = lg.incidents.detail(eng.field_quality[r_ap1]["incident_id"])
                self.assertIn("RF05", {c["code"] for c in d_nb["evidence"]["candidates"]})
                self.assertNotIn("RF07", {c["code"] for c in d_nb["evidence"]["candidates"]})
                rf07_entry = next(w for w in d_nb["evidence"]["cause_evaluation"]["withheld"] if w["evaluated_for"] == "RF07")
                self.assertEqual(rf07_entry["withhold_reason"], "explained_by_wifi_neighbors")
                self.assertEqual(rf07_entry["contrary_evidence"], ["wifi_neighbor_contention_present"])
            finally:
                eng.close()

    def test_final03_service_attested_cause_provider_contracts_and_revocation_e2e(self):
        """FINAL-03: diagnostic_runtime.build_cause_input_provider, measured/estimated/indirect Airtime, Counter Reset, bypass guard, expiry/revocation E2E."""
        import json
        from dataclasses import replace
        from types import SimpleNamespace
        from unittest.mock import patch
        from awqm.airtime_contract import (
            COUNTER_CHECKS,
            ESTIMATE_CHECKS,
            PHYSICAL_COUNTER_MODEL,
            PHYSICAL_ESTIMATE_MODEL,
        )
        from awqm.ap_port_status import COMMAND as PORT_CMD
        from awqm.cause_candidates import (
            CAUSE_INPUT_CONTRACT,
            CAUSE_INPUT_DOMAIN_CHECKS,
            load_cause_input_approvals,
        )
        from awqm.counter_epoch import CHECKS as EPOCH_CHECKS, MODEL as EPOCH_MODEL
        from awqm.engine import Engine
        from awqm.live_radio_stats import COMMAND as STATS_CMD
        from awqm.diagnostic_runtime import build_cause_input_provider
        from awqm.worker import ControllerWorker
        from test_live_ap_ports import AP, HEADER as PORT_HEADER, KEY, MAC, Session, approval, radio_approval
        from test_radio_stats import FIXTURE as STATS_FIXTURE

        def epoch_pair(start, end, v0, v1, unit, *, target_id, generation_id, config_id, metric_id,
                       scope="whole_interval", src1="w1", gen1=None):
            base = {
                "generator_kind": "ap", "generator_id": MAC, "target_id": target_id,
                "session_id": f"{generation_id}:sess", "configuration_id": config_id, "source_id": "w1",
                "generation_id": generation_id, "metric_id": metric_id, "unit": unit,
                "scope": scope, "counter_width_bits": 64, "uac_id": "w1",
            }
            return {
                "version": 1, "model": EPOCH_MODEL,
                "previous": {**base, "at": start, "value": v0},
                "current": {**base, "source_id": src1, "generation_id": gen1 or generation_id, "at": end, "value": v1},
                "checks": {k: True for k in EPOCH_CHECKS},
            }

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "config").mkdir()
            cfg = SimpleNamespace(root=root, site="fixture")
            rad_app = {"w1": radio_approval()}

            # 1) Default-off when manifest absent or disabled.
            self.assertEqual(load_cause_input_approvals(cfg, rad_app, now=1000), {})
            self.assertIsNone(build_cause_input_provider(cfg, rad_app, now=1000))
            manifest_path = root / "config/cause-input-validation.json"
            manifest_path.write_text(json.dumps({"version": 1, "enabled": False}), encoding="utf-8")
            self.assertIsNone(build_cause_input_provider(cfg, rad_app, now=1000))

            # 2) Valid ACL-protected manifest approving all domains (with explicit uplink port 0 for AP02).
            domains_doc = {}
            for dom, req_checks in CAUSE_INPUT_DOMAIN_CHECKS.items():
                entry = {"checks": {k: True for k in req_checks}}
                if dom == "ap02":
                    entry["uplink_ports"] = [{"ap_name": AP, "wired_mac": MAC, "ports": [0]}]
                domains_doc[dom] = entry
            valid_doc = {
                "version": 1, "enabled": True, "site": "fixture",
                "contract": CAUSE_INPUT_CONTRACT,
                "controllers": [{
                    "controller": "w1", "radio_tag": "tag-w1",
                    "approved_at": 950, "valid_until": 1500,
                    "reviewed_by": "field-admin", "domains": domains_doc,
                }],
            }
            manifest_path.write_text(json.dumps(valid_doc), encoding="utf-8")

            # Invalid manifest mutation (wrong radio_tag) must reject fail-closed.
            bad_doc = json.loads(json.dumps(valid_doc))
            bad_doc["controllers"][0]["radio_tag"] = "wrong-tag"
            manifest_path.write_text(json.dumps(bad_doc), encoding="utf-8")
            with self.assertRaises(ValueError):
                build_cause_input_provider(cfg, rad_app, now=1000)

            manifest_path.write_text(json.dumps(valid_doc), encoding="utf-8")

            # 3) Engine MUST reject arbitrary dict/callable bypasses and simulation-mode cause providers.
            store = Store(root / "store", mode="diagnostic")
            ledger = QualityLedger(store)
            now = [1000]
            session = Session()
            # Port 0 (approved uplink) is enabled+down; Port 1 (non-uplink) is up.
            session.responses[PORT_CMD] = "\n".join([
                f'AP "{AP}" Port Status (updated every 60 seconds)', "-" * 50, PORT_HEADER, " ".join(["----"] * 15),
                f"0 {MAC} GE N/A enabled down N/A N/A N/A N/A N/A 10 1000 20 2000",
                "1 02:00:00:00:00:02 GE N/A enabled up 1 Gb/s full N/A N/A N/A 1 100 1 100",
            ])
            session.responses[STATS_CMD] = STATS_FIXTURE

            with patch("awqm.worker.fingerprint", return_value=KEY):
                w = ControllerWorker(
                    "w1", lambda: session, lambda: now[0], lambda: now[0],
                    mode="standard", field_approval=radio_approval(), live_detail=True,
                    port_approval=approval(), stats_approval=approval(),
                )
                try:
                    with self.assertRaises(TypeError):
                        Engine([w], store, site="fixture", quality_ledger=ledger, normalized_cause_inputs={"bypass": {}})
                    with self.assertRaises(TypeError):
                        Engine([w], store, site="fixture", quality_ledger=ledger, normalized_cause_inputs=lambda *a: {})

                    # Dynamic synthetic measurement source exercising measured / estimated / indirect / reset / source-change
                    mode_box = ["measured_full"]

                    def measurement_source(radio, quality, snapshot, detail_frame, neighbor_views, wall_now):
                        if not radio.radio_id.endswith(":0"):
                            return {}
                        m = mode_box[0]
                        conn = snapshot.field_connection
                        cfg_id = f"{snapshot.field_tag}|{radio.epoch}"
                        client_tid = f"{radio.radio_id}:sta-1"
                        if m == "measured_full":
                            return {
                                "rf01": {
                                    "kind": "measured",
                                    "counter_manifest": {
                                        "version": 2, "model": PHYSICAL_COUNTER_MODEL,
                                        "counter_pair": epoch_pair(
                                            1270, 1330, 0, 30_000_000, "us",
                                            target_id=client_tid, generation_id=conn, config_id=cfg_id, metric_id="airtime_us",
                                        ),  # 50% of 60s
                                        "checks": {k: True for k in COUNTER_CHECKS},
                                    },
                                    "active_traffic": True, "overlap_ratio": 0.92, "peers": _peers(2),
                                },
                                "rf07": {"overlap_ratio": 0.90, "evidence_method": "indirect"},
                                "rf08": {
                                    "counter_pair": epoch_pair(
                                        1270, 1330, 100, 8100, "frames",
                                        target_id=radio.radio_id, generation_id=conn, config_id=cfg_id, metric_id="tx_mgmt_frames",
                                    ),
                                    "overlap_ratio": 0.90, "excessive_confirmed": True, "method": "indirect",
                                },
                                "ap01": {
                                    "reset_pair": epoch_pair(
                                        1300, 1360, 1, 3, "events",
                                        target_id=radio.radio_id, generation_id=conn, config_id=cfg_id, metric_id="radio_resets",
                                    ),
                                    "tx_timeout_pair": epoch_pair(
                                        1300, 1360, 10, 25, "events",
                                        target_id=radio.radio_id, generation_id=conn, config_id=cfg_id, metric_id="tx_timeouts",
                                    ),
                                    "overlap_ratio": 0.95, "evidence_method": "estimated",
                                },
                                "ap02": {"overlap_ratio": 0.95, "evidence_method": "estimated"},
                            }
                        if m == "estimated_rf01":
                            return {
                                "rf01": {
                                    "kind": "estimated",
                                    "estimate_manifest": {
                                        "version": 2, "model": PHYSICAL_ESTIMATE_MODEL,
                                        "counter_pair": epoch_pair(
                                            1270, 1330, 0, 30_000_000, "bytes",
                                            target_id=client_tid, generation_id=conn, config_id=cfg_id, metric_id="tx_bytes",
                                        ),
                                        "groups": [{"bytes": 30_000_000, "rate_mbps": 10.0}],  # 24s / 60s = 40%
                                        "overhead_us": 6_000_000,  # +6s -> 50%
                                        "checks": {k: True for k in ESTIMATE_CHECKS},
                                    },
                                    "active_traffic": True, "overlap_ratio": 0.90, "peers": _peers(2),
                                },
                            }
                        if m == "indirect_rf01":
                            return {
                                "rf01": {
                                    "kind": "indirect",
                                    "counter_pair": epoch_pair(
                                        1270, 1330, 10, 200, "frames",
                                        target_id=client_tid, generation_id=conn, config_id=cfg_id, metric_id="station_frames_transmitted",
                                    ),
                                    "active_traffic": True, "overlap_ratio": 0.90,
                                    "indirect_cohort_aligned": True,
                                    "indirect_cohort_reason": "aligned",
                                    "indirect_evidence_confirmed": True,
                                    "indirect_dominant_tx": True,
                                    "indirect_frame_share": 78.0,
                                    "peers": _peers(2),
                                },
                            }
                        if m == "reset_and_source_change":
                            return {
                                "rf01": {
                                    "kind": "measured",
                                    "counter_manifest": {
                                        "version": 2, "model": PHYSICAL_COUNTER_MODEL,
                                        # Counter Reset (decrease: 500 -> 100)
                                        "counter_pair": epoch_pair(
                                            1270, 1330, 500, 100, "us",
                                            target_id=client_tid, generation_id=conn, config_id=cfg_id, metric_id="airtime_us",
                                        ),
                                        "checks": {k: True for k in COUNTER_CHECKS},
                                    },
                                    "active_traffic": True, "overlap_ratio": 0.92, "peers": _peers(2),
                                },
                                "rf08": {
                                    # Counter Reset (decrease)
                                    "counter_pair": epoch_pair(
                                        1270, 1330, 5000, 100, "frames",
                                        target_id=radio.radio_id, generation_id=conn, config_id=cfg_id, metric_id="tx_mgmt_frames",
                                    ),
                                    "overlap_ratio": 0.90, "excessive_confirmed": True, "method": "indirect",
                                },
                                "ap01": {
                                    # Source changed mid-interval (src1="w2")
                                    "reset_pair": epoch_pair(
                                        1300, 1360, 1, 3, "events",
                                        target_id=radio.radio_id, generation_id=conn, config_id=cfg_id, metric_id="radio_resets",
                                        src1="w2",
                                    ),
                                    "overlap_ratio": 0.95, "evidence_method": "estimated",
                                },
                            }
                        return {}

                    provider = build_cause_input_provider(cfg, rad_app, measurement_source=measurement_source, now=1000)
                    self.assertIsNotNone(provider)
                    # Demo/simulation mode MUST reject AttestedCauseInputProvider.
                    from types import SimpleNamespace
                    demo_store = SimpleNamespace(mode="demo")
                    with self.assertRaises(ValueError):
                        Engine([w], demo_store, site="fixture", normalized_cause_inputs=provider)

                    for _ in range(len(w.schedule.polls)):
                        self.assertEqual(w.tick().status, "success")
                    rs_rows = [dict(row, utilization=90, interference=42, noise=-75) for row in w.latest["show ap radio-summary"].data]
                    w.latest["show ap radio-summary"] = w.outcomes["show ap radio-summary"] = replace(
                        w.latest["show ap radio-summary"], data=rs_rows
                    )

                    engine = Engine(
                        [w], store, site="fixture",
                        clock=lambda: now[0], wall=lambda: now[0],
                        quality_ledger=ledger, normalized_cause_inputs=provider,
                    )
                    try:
                        # Advance at 90s intervals (standard mode) to reach PERSISTENT at radio.observed_at=1330:
                        # D07 collected at 1300 (30s before radio 1330), D03 collected at 1360 (60s after D07 & 30s after radio 1330).
                        for step_t in (1000, 1090, 1180, 1270, 1330):
                            if step_t == 1330:
                                now[0] = 1300
                                for cmd in tuple(w.latest):
                                    w.latest[cmd] = w.outcomes[cmd] = replace(w.latest[cmd], observed_at=1300)
                                w.schedule.due = {k: 2000 for k in w.schedule.polls}
                                w.schedule.protection.cpu(20, 1300)
                                w.ap_ports.next_round = float("-inf")
                                w.ap_ports.next_ap.clear()
                                w.radio_stats.next_round = 1360
                                self.assertEqual(w.tick().command, PORT_CMD)
                            now[0] = step_t
                            for cmd in tuple(w.latest):
                                w.latest[cmd] = w.outcomes[cmd] = replace(w.latest[cmd], observed_at=step_t)
                            w.schedule.due = {k: step_t + 1000 for k in w.schedule.polls}
                            w.schedule.protection.cpu(20, step_t)
                            if step_t == 1330:
                                snap_1330 = w.snapshot()
                                # Advance to 1360 (60s after D07 -> real WLC cooldown satisfied) and collect D03(radio 0).
                                now[0] = 1360
                                w.schedule.due = {k: 2500 for k in w.schedule.polls}
                                w.schedule.protection.cpu(20, 1360)
                                w.radio_stats.next_round = float("-inf")
                                w.radio_stats.next_ap.clear()
                                w.ap_ports.next_round = 2500
                                self.assertEqual(w.tick().command, STATS_CMD)
                                r0_id = f"fixture:{MAC}:0"
                                engine.neighbor_views = {
                                    r0_id: {
                                        "radio_at": 1330, "context": f"{w.instance_id}:{w.generation}",
                                        "observed_at": 1330, "until": 1800, "truncated": False, "rows": [],
                                    }
                                }
                                engine.snapshots["w1"] = snap_1330
                            else:
                                engine.snapshots["w1"] = w.snapshot()
                            engine.next_tick["w1"] = 2500
                            engine.pulse()

                        self.assertIsNone(engine.error)
                        r0_id = f"fixture:{MAC}:0"
                        self.assertEqual(engine.field_quality[r0_id]["status"], "PERSISTENT")
                        ident = engine.field_quality[r0_id]["incident_id"]

                        # A) Measured Airtime + RF07 + RF08 + AP01 + AP02 persisted via real service provider -> DB -> review -> reports!
                        reopened = Incidents(Store(root / "store", mode="diagnostic"))
                        d_meas = reopened.detail(ident)
                        by_code = {c["code"]: c for c in d_meas["evidence"]["candidates"]}
                        self.assertTrue({"RF01", "RF04", "RF07", "RF08", "AP01", "AP02"}.issubset(by_code))
                        self.assertEqual((by_code["RF01"]["method"], by_code["RF01"]["confidence"]), ("measured", "high"))
                        self.assertIn("ap_port_oper_down", by_code["AP02"]["basis"])
                        self.assertIn("d03_reset_delta=2", by_code["AP01"]["basis"])
                        view = DiagnosticView(Store(root / "store", mode="diagnostic"), lambda: 1365, incidents=reopened)
                        rev_meas = d_meas["revision"]
                        self.assertTrue(view.incident_review(ident, rev_meas, "req-meas", "alice", "supported", "radio_evidence", "RF01")["recorded"])
                        rep_meas = summary(reopened.detail(ident))
                        self.assertIn("단말 과점유/고부하", rep_meas)
                        self.assertIn("AP 업링크 이상", rep_meas)
                        self.assertIn("외부 RF 간섭 의심", rep_meas)

                        # B) Estimated Airtime -> RF01 confidence capped at medium!
                        mode_box[0] = "estimated_rf01"
                        engine.pulse()
                        d_est = reopened.detail(ident)
                        est_rf01 = next(c for c in d_est["evidence"]["candidates"] if c["code"] == "RF01")
                        self.assertEqual((est_rf01["method"], est_rf01["confidence"]), ("estimated", "medium"))

                        # C) Indirect Occupancy -> RF01 confidence capped at low!
                        mode_box[0] = "indirect_rf01"
                        engine.pulse()
                        d_ind = reopened.detail(ident)
                        ind_rf01 = next(c for c in d_ind["evidence"]["candidates"] if c["code"] == "RF01")
                        self.assertEqual((ind_rf01["method"], ind_rf01["confidence"]), ("indirect", "low"))

                        # D) Counter Reset & source change -> RF01, RF08, AP01 withheld & retracted!
                        mode_box[0] = "reset_and_source_change"
                        engine.pulse()
                        d_rst = reopened.detail(ident)
                        codes_rst = {c["code"] for c in d_rst["evidence"]["candidates"]}
                        self.assertNotIn("RF01", codes_rst)
                        self.assertNotIn("RF08", codes_rst)
                        self.assertNotIn("AP01", codes_rst)
                        wh_rst = {x["evaluated_for"]: x["withhold_reason"] for x in d_rst["evidence"]["cause_evaluation"]["withheld"]}
                        self.assertEqual(wh_rst.get("RF01"), "epoch_or_source_mismatch")
                        self.assertEqual(wh_rst.get("RF08"), "counter_reset_or_decrease")
                        self.assertEqual(wh_rst.get("AP01"), "epoch_or_source_unverified")

                        # E) Natural approval expiration (now >= valid_until) and explicit revocation retract active candidates
                        #    with approval_expired_or_revoked while keeping rev_meas and its operator review intact!
                        fake_d07_unknown_oper = {
                            "controller": "w1", "connection": f"{w.instance_id}:{w.generation}",
                            "radio_tag": "tag-w1", "captured_at": 1360, "d03": {},
                            "d07": {
                                (AP, w.ap_ports.approval.targets[0][1]): {
                                    "ap_name": AP, "ap_binding": w.ap_ports.approval.targets[0][1],
                                    "connection": f"{w.instance_id}:{w.generation}", "radio_tag": "tag-w1",
                                    "approved_until": 1500, "received_at": 1350,
                                    "ports": [
                                        {"port": 0, "admin": "enabled", "oper": None, "duplex": "full", "counter_boundary_hint": "no_boundary_observed"},
                                        {"port": 1, "admin": "enabled", "oper": "down", "duplex": "half", "counter_boundary_hint": "reported_port_context_changed"},
                                    ],
                                }
                            },
                        }
                        from awqm.model import Radio
                        r0_probe = Radio(r0_id, f"fixture:{MAC}", AP, "w1", "5GHz", 44, 1330, 90.0, 42.0, -75.0, 5, epoch="w1:5GHz:AP:44+")
                        resolved_unknown = provider.resolve(
                            r0_probe, {"status": "PERSISTENT", "observed_at": 1330, "incident_id": "e" * 32},
                            snapshot=snap_1330, detail_frame=fake_d07_unknown_oper, now=1360,
                        )
                        self.assertFalse(resolved_unknown["ap02"]["oper_down"])
                        self.assertFalse(resolved_unknown["ap02"]["duplex_mismatch_or_half"])
                        self.assertFalse(resolved_unknown["ap02"]["port_context_changed"])

                        # Natural expiration test (now=1505 >= valid_until=1500) on a separate active provider check:
                        exp_provider = build_cause_input_provider(cfg, rad_app, measurement_source=measurement_source, now=1000)
                        exp_provider._active_domains[(ident, 1330)] = {"rf07", "ap02"}
                        exp_resolved = exp_provider.resolve(
                            r0_probe, {"status": "PERSISTENT", "observed_at": 1330, "incident_id": ident},
                            snapshot=snap_1330, now=1505,
                        )
                        self.assertIs(exp_resolved["rf07"]["approval_valid"], False)
                        self.assertIs(exp_resolved["ap02"]["approval_valid"], False)

                        # Explicit revocation through live Engine.pulse() -> retracted in DB & reports!
                        provider.revoke("w1")
                        engine.pulse()
                        d_rev = reopened.detail(ident)
                        codes_rev = {c["code"] for c in d_rev["evidence"]["candidates"]}
                        self.assertNotIn("RF07", codes_rev)
                        self.assertNotIn("AP02", codes_rev)
                        wh_rev = {x["evaluated_for"]: x["withhold_reason"] for x in d_rev["evidence"]["cause_evaluation"]["withheld"]}
                        self.assertEqual(wh_rev.get("RF07"), "approval_expired_or_revoked")
                        self.assertEqual(wh_rev.get("AP02"), "approval_expired_or_revoked")
                        self.assertTrue(any(rv["revision"] == rev_meas and rv["candidate"] == "RF01" for rv in d_rev["reviews"]))
                        rep_rev = summary(d_rev)
                        self.assertIn("승인 만료 또는 철회", rep_rev)
                        self.assertIn("approval_expired_or_revoked", incident_csv(d_rev).decode("utf-8-sig"))

                        # F) Runtime raw-dict bypass attempt fails closed rather than bypassing approval.
                        engine.normalized_cause_inputs = {"bypass": {}}
                        engine.pulse()
                        self.assertEqual(engine.error, "TypeError")
                    finally:
                        engine.close()
                finally:
                    w.close()

    def test_final02r_neighbor_retraction_expiry_context_change_empty_truncated_and_order_e2e(self):
        """FINAL-02R: LiveNeighbors.ingest/publish -> Engine.pulse -> SQLite retraction of persisted RF05/06 across peer context change, congestion drop, expiry, empty/truncated scans, revocation, and opposite arrival order."""
        import json
        from dataclasses import replace
        from types import SimpleNamespace
        from awqm.aos8 import ControllerSnapshot
        from awqm.cause_candidates import (
            CAUSE_INPUT_CONTRACT,
            CAUSE_INPUT_DOMAIN_CHECKS,
        )
        from awqm.engine import Engine
        from awqm.field_validation import Approval
        from awqm.live_neighbors import COMMAND as NEIGHBOR_CMD, LiveNeighbors, NeighborApproval
        from awqm.rf_neighbors import ChannelBlock
        from awqm.diagnostic_runtime import build_cause_input_provider
        from awqm.worker import Reading
        from test_live_neighbors import B1, B2, neighbor as nb_row

        def make_worker(cid):
            return SimpleNamespace(
                controller=cid, enable_cluster=False, generation=1, instance_id=f"inst-{cid}",
                maintenance_requested=False, identity_peers=(), retain_selected_history=False,
                schedule=SimpleNamespace(mode="standard"), latest={}, outcomes={}, detail_disabled=set(),
                jobs=SimpleNamespace(list=lambda _n: []), submit_detail=lambda *a, **k: SimpleNamespace(job_id=f"j-{cid}"),
                close=lambda: None,
            )

        def make_snaps(step_t, *, w2_conn="session-w2", w2_util=90):
            s_w1 = ControllerSnapshot(
                "w1", step_t,
                inventory=[{"name": "AP1", "ip": "192.0.2.1", "mac": "02:00:00:00:00:01", "switch_ip": "192.0.2.254", "status": "Up", "group": "g", "model": "AP"}],
                active=[{"name": "AP1", "ip": "192.0.2.1", "roles": "A", "radios": [{"radio_id": 0, "band": "5GHz", "channel": 44, "mode": "AP:44+", "clients": 5}]}],
                radios=[{"name": "AP1", "ip": "192.0.2.1", "band": "5GHz", "channel": 44, "utilization": 90, "interference": 45, "noise": -75, "clients": 5, "service": True, "mode": "AP:44+"}],
                inventory_at=step_t, anchor_at=step_t, field_tag="tag-w1", field_until=2000, field_connection="session-w1", field_profile="standard",
            )
            s_w2 = ControllerSnapshot(
                "w2", step_t,
                inventory=[{"name": "AP2", "ip": "192.0.2.2", "mac": "02:00:00:00:00:02", "switch_ip": "192.0.2.254", "status": "Up", "group": "g", "model": "AP"}],
                active=[{"name": "AP2", "ip": "192.0.2.2", "roles": "A", "radios": [{"radio_id": 0, "band": "5GHz", "channel": 48, "mode": "AP:48-", "clients": 5}]}],
                radios=[{"name": "AP2", "ip": "192.0.2.2", "band": "5GHz", "channel": 48, "utilization": w2_util, "interference": 10, "noise": -92, "clients": 5, "service": True, "mode": "AP:48-"}],
                inventory_at=step_t, anchor_at=step_t, field_tag="tag-w2", field_until=2000, field_connection=w2_conn, field_profile="standard",
            )
            bss1 = Reading("show ap bss-table", "success", step_t, [{"bssid": B1, "ap_name": "AP1", "ip": "192.0.2.1", "band": "5GHz", "channel": 44, "width": "40MHz", "service": True}], generation=1)
            bss2 = Reading("show ap bss-table", "success", step_t, [{"bssid": B2, "ap_name": "AP2", "ip": "192.0.2.2", "band": "5GHz", "channel": 48, "width": "40MHz", "service": True}], generation=1)
            return s_w1, s_w2, bss1, bss2

        blocks = {("5GHz", "44+"): ChannelBlock("5GHz", 44, (44, 48), True), ("5GHz", "48-"): ChannelBlock("5GHz", 48, (44, 48), True)}

        def bootstrap(tmp_dir, *, attest_rf07=False, nb_until=1900):
            root = Path(tmp_dir)
            (root / "config").mkdir(exist_ok=True)
            st = Store(root / "store", mode="diagnostic")
            lg = QualityLedger(st)
            nb_apps = {k: NeighborApproval(f"tag-{k}", 900, nb_until, True, 0, blocks) for k in ("w1", "w2")}
            nb_eng = LiveNeighbors(nb_apps, lg.incidents, key=b"fixture")
            provider = None
            if attest_rf07:
                cfg = SimpleNamespace(root=root, site="site")
                rad_apps = {
                    "w1": Approval("w1", "192.0.2.254", "Aruba7240XM", "8.10.0.24", "k1", 900, 2000, "tag-w1"),
                    "w2": Approval("w2", "192.0.2.254", "Aruba7240XM", "8.10.0.24", "k2", 900, 2000, "tag-w2"),
                }
                (root / "config/cause-input-validation.json").write_text(json.dumps({
                    "version": 1, "enabled": True, "site": "site", "contract": CAUSE_INPUT_CONTRACT,
                    "controllers": [{
                        "controller": "w1", "radio_tag": "tag-w1", "approved_at": 950, "valid_until": 1950,
                        "reviewed_by": "field-admin",
                        "domains": {"rf07": {"checks": {k: True for k in CAUSE_INPUT_DOMAIN_CHECKS["rf07"]}}},
                    }],
                }), encoding="utf-8")
                provider = build_cause_input_provider(cfg, rad_apps, live_neighbors=nb_eng, now=1000)
            wall_box = [1000]
            eng = Engine([make_worker("w1"), make_worker("w2")], st, site="site",
                         clock=lambda: wall_box[0], wall=lambda: wall_box[0],
                         quality_ledger=lg, live_neighbors=nb_eng, normalized_cause_inputs=provider)
            for step_t in (1000, 1090, 1180, 1270, 1360):
                wall_box[0] = step_t
                s1, s2, b1, b2 = make_snaps(step_t)
                eng.snapshots["w1"], eng.snapshots["w2"] = s1, s2
                eng.neighbor_frames["w1"], eng.neighbor_frames["w2"] = (s1, b1), (s2, b2)
                eng.next_tick["w1"] = eng.next_tick["w2"] = step_t + 999
                eng.pulse()
            r_ap1 = "site:02:00:00:00:00:01:0"
            return root, st, lg, nb_eng, eng, wall_box, r_ap1, eng.field_quality[r_ap1]["incident_id"]

        # Scenario 1: RF05 positive -> review + independent RF03 -> peer context change on SAME sample!
        # Even with rf07 attested, retraction via peer context change MUST withhold RF07 (NEVER confirm RF07)!
        with tempfile.TemporaryDirectory() as tmp:
            root, st, lg, nb_eng, eng, wall_box, r_ap1, ident = bootstrap(tmp, attest_rf07=True)
            try:
                # Attach independent RF03 compound cause on the same Radio sample
                q1 = dict(eng.field_quality[r_ap1], valid_until=2000)
                r_obj = next(r for r in st.latest_radios() if r.radio_id == r_ap1) if hasattr(st, "latest_radios") else None
                if r_obj is None:
                    from awqm.model import Radio
                    r_obj = Radio(r_ap1, "site:02:00:00:00:00:01", "AP1", "w1", "5GHz", 44, 1360, 90.0, 45.0, -75.0, 5, epoch="w1:5GHz:AP:44+")
                self.assertTrue(lg.incidents.record_client_summary(
                    r_obj, q1, f"tag-w1|session-w1|{r_obj.epoch}", 1362,
                    {"candidate_count": 2, "min_comparable": 3, "min_degraded": 2, "interval_end": 1360},
                ))
                # Deliver valid RF05 neighbor observation at t=1365
                wall_box[0] = 1365
                eng.neighbor_pending["w1"] = (Reading(NEIGHBOR_CMD, "success", 1365, [nb_row(1360)], generation=1, target=B1), eng.snapshots["w1"])
                eng.next_tick["w1"] = eng.next_tick["w2"] = 3000
                eng.pulse()
                self.assertIsNone(eng.error)
                d_pos = lg.incidents.detail(ident)
                rev_rf05 = d_pos["revision"]
                self.assertTrue({"RF03", "RF04", "RF05"}.issubset({c["code"] for c in d_pos["evidence"]["candidates"]}))
                self.assertNotIn("RF07", {c["code"] for c in d_pos["evidence"]["candidates"]})
                self.assertTrue(d_pos["evidence"].get("neighbor_evidence"))
                # Record operator review on rev_rf05
                self.assertTrue(lg.incidents.review(ident, rev_rf05, "rev-rf05", "alice", "supported", "radio_evidence", "RF05")["recorded"])

                # Now peer w2 changes field_connection on the SAME Radio sample (even at the same second or next second)!
                wall_box[0] = 1366
                eng.snapshots["w2"] = replace(eng.snapshots["w2"], field_connection="session-w2-reconnected")
                eng.pulse()
                self.assertIsNone(eng.error)

                # Reopen SQLite fresh and verify current state, past revision, review, and reports!
                reopened = Incidents(Store(root / "store", mode="diagnostic"))
                d_ctx = reopened.detail(ident)
                self.assertGreater(d_ctx["revision"], rev_rf05)
                curr_codes = {c["code"] for c in d_ctx["evidence"]["candidates"]}
                self.assertNotIn("RF05", curr_codes)
                self.assertNotIn("RF07", curr_codes)  # Simple retraction MUST NOT confirm RF07!
                self.assertIn("RF03", curr_codes)     # Independent compound cause preserved!
                self.assertIn("RF04", curr_codes)
                self.assertNotIn("neighbor_evidence", d_ctx["evidence"])
                rf07_wh = next(w for w in d_ctx["evidence"]["cause_evaluation"]["withheld"] if w["evaluated_for"] == "RF07")
                self.assertEqual(rf07_wh["withhold_reason"], "neighbor_explanation_unclear")
                self.assertEqual(rf07_wh["contrary_evidence"], [])
                # Past revision and operator review remain intact & immutable!
                old_rev_ev = next(x for x in d_ctx["timeline"] if x["revision"] == rev_rf05)
                self.assertIn("RF05", {c["code"] for c in old_rev_ev["evidence"]["candidates"]})
                self.assertTrue(old_rev_ev["evidence"].get("neighbor_evidence"))
                self.assertTrue(any(rv["revision"] == rev_rf05 and rv["candidate"] == "RF05" for rv in d_ctx["reviews"]))
                with self.assertRaises(ValueError):
                    reopened.review(ident, d_ctx["revision"], "rev-rf05-after", "alice", "supported", "radio_evidence", "RF05")
                # Summary / HTML / CSV all match current retracted judgment while retaining timeline & reviews!
                rep_txt = summary(d_ctx)
                rep_html = incident_html(d_ctx).decode("utf-8")
                rep_csv = incident_csv(d_ctx).decode("utf-8-sig")
                self.assertNotIn("동일 채널 경합 후보", rep_txt.split("- 조치내용")[0])
                self.assertIn("neighbor_explanation_unclear", rep_txt)
                self.assertIn("neighbor_explanation_unclear", rep_html)
                import csv as _csv, io as _io
                csv_rows = list(_csv.DictReader(_io.StringIO(rep_csv)))
                sum_row = next(r for r in csv_rows if r["record_type"] == "summary")
                self.assertNotIn("RF05", sum_row["candidates"].split(","))
                self.assertNotIn("RF07", sum_row["candidates"].split(","))
                self.assertEqual(sum_row["neighbor_evidence"], "")
                self.assertIn("RF07:neighbor_explanation_unclear", sum_row["cause_withheld_reasons"])
                self.assertNotIn("wifi_neighbor_contention_present", sum_row["cause_contrary_evidence"])
                # Historical RF05 revision is still in CSV evidence rows
                self.assertTrue(any(r["record_type"] == "evidence" and "RF05" in r["candidates"].split(",") for r in csv_rows))
            finally:
                eng.close()

        # Scenario 2: Neighbor approval expiration on SAME sample (nb_until=1380 < radio field_until=2000)
        with tempfile.TemporaryDirectory() as tmp:
            root, st, lg, nb_eng, eng, wall_box, r_ap1, ident = bootstrap(tmp, attest_rf07=True, nb_until=1380)
            try:
                wall_box[0] = 1365
                eng.neighbor_pending["w1"] = (Reading(NEIGHBOR_CMD, "success", 1365, [nb_row(1360)], generation=1, target=B1), eng.snapshots["w1"])
                eng.next_tick["w1"] = eng.next_tick["w2"] = 3000
                eng.pulse()
                self.assertIn("RF05", {c["code"] for c in lg.incidents.detail(ident)["evidence"]["candidates"]})
                # Advance wall to 1385 (>= nb_until=1380; radio 1360 is still fresh 25s <= 90s!)
                wall_box[0] = 1385
                eng.pulse()
                self.assertIsNone(eng.error)
                self.assertNotIn(r_ap1, eng.neighbor_views)
                d_exp = Incidents(Store(root / "store", mode="diagnostic")).detail(ident)
                self.assertNotIn("RF05", {c["code"] for c in d_exp["evidence"]["candidates"]})
                self.assertNotIn("RF07", {c["code"] for c in d_exp["evidence"]["candidates"]})
                rf07_wh = next(w for w in d_exp["evidence"]["cause_evaluation"]["withheld"] if w["evaluated_for"] == "RF07")
                self.assertEqual(rf07_wh["withhold_reason"], "neighbor_observation_expired")
                self.assertEqual(rf07_wh["contrary_evidence"], [])
            finally:
                eng.close()

        # Scenario 3: RF05 -> new empty scan & new truncated scan & revocation on SAME sample
        with tempfile.TemporaryDirectory() as tmp:
            root, st, lg, nb_eng, eng, wall_box, r_ap1, ident = bootstrap(tmp, attest_rf07=False)
            try:
                # Start with RF05
                wall_box[0] = 1365
                eng.neighbor_pending["w1"] = (Reading(NEIGHBOR_CMD, "success", 1365, [nb_row(1360)], generation=1, target=B1), eng.snapshots["w1"])
                eng.next_tick["w1"] = eng.next_tick["w2"] = 3000
                eng.pulse()
                self.assertIn("RF05", {c["code"] for c in lg.incidents.detail(ident)["evidence"]["candidates"]})

                # New EMPTY scan replaces RF05 -> RF05 retracted, RF07 stays withheld (unvalidated_rf_semantics), NOT confirmed!
                wall_box[0] = 1368
                eng.neighbor_pending["w1"] = (Reading(NEIGHBOR_CMD, "success", 1368, [], generation=1, target=B1), eng.snapshots["w1"])
                eng.pulse()
                d_empty = lg.incidents.detail(ident)
                self.assertNotIn("RF05", {c["code"] for c in d_empty["evidence"]["candidates"]})
                self.assertNotIn("RF07", {c["code"] for c in d_empty["evidence"]["candidates"]})
                rf07_wh = next(w for w in d_empty["evidence"]["cause_evaluation"]["withheld"] if w["evaluated_for"] == "RF07")
                self.assertEqual(rf07_wh["withhold_reason"], "unvalidated_rf_semantics")
                self.assertEqual(rf07_wh["contrary_evidence"], [])

                # Re-establish RF05, then replace with TRUNCATED scan (101 unknown neighbors, no RF05/RF06)
                wall_box[0] = 1370
                eng.neighbor_pending["w1"] = (Reading(NEIGHBOR_CMD, "success", 1370, [nb_row(1360)], generation=1, target=B1), eng.snapshots["w1"])
                eng.pulse()
                self.assertIn("RF05", {c["code"] for c in lg.incidents.detail(ident)["evidence"]["candidates"]})

                wall_box[0] = 1372
                many_unknown = [nb_row(1360, f"02:aa:00:00:{i // 256:02x}:{i % 256:02x}") for i in range(101)]
                eng.neighbor_pending["w1"] = (Reading(NEIGHBOR_CMD, "success", 1372, many_unknown, generation=1, target=B1), eng.snapshots["w1"])
                eng.pulse()
                d_trunc = lg.incidents.detail(ident)
                self.assertNotIn("RF05", {c["code"] for c in d_trunc["evidence"]["candidates"]})
                self.assertNotIn("RF07", {c["code"] for c in d_trunc["evidence"]["candidates"]})
                rf07_wh = next(w for w in d_trunc["evidence"]["cause_evaluation"]["withheld"] if w["evaluated_for"] == "RF07")
                self.assertEqual(rf07_wh["withhold_reason"], "neighbor_evidence_incomplete")

                # Re-establish RF05, then revoke neighbor approval -> RF05 retracted & RF07 withheld
                wall_box[0] = 1374
                eng.neighbor_pending["w1"] = (Reading(NEIGHBOR_CMD, "success", 1374, [nb_row(1360)], generation=1, target=B1), eng.snapshots["w1"])
                eng.pulse()
                self.assertIn("RF05", {c["code"] for c in lg.incidents.detail(ident)["evidence"]["candidates"]})

                wall_box[0] = 1376
                nb_eng.approvals.pop("w1", None)
                eng.pulse()
                d_rev = lg.incidents.detail(ident)
                self.assertNotIn("RF05", {c["code"] for c in d_rev["evidence"]["candidates"]})
                self.assertNotIn("RF07", {c["code"] for c in d_rev["evidence"]["candidates"]})
                rf07_wh = next(w for w in d_rev["evidence"]["cause_evaluation"]["withheld"] if w["evaluated_for"] == "RF07")
                self.assertEqual(rf07_wh["withhold_reason"], "neighbor_observation_expired")
            finally:
                eng.close()

        # Scenario 4: Opposite arrival order (attested RF07 positive from 2 consecutive empty scans -> late RF05 arrives -> RF05 retracted via peer context change -> NEITHER RF05 nor RF07 active!)
        with tempfile.TemporaryDirectory() as tmp:
            root, st, lg, nb_eng, eng, wall_box, r_ap1, ident = bootstrap(tmp, attest_rf07=True)
            try:
                # 1st empty scan at 1361 -> single scan NEVER fabricates overlap_ratio -> withheld missing_time_or_window
                wall_box[0] = 1361
                eng.neighbor_pending["w1"] = (Reading(NEIGHBOR_CMD, "success", 1361, [], generation=1, target=B1), eng.snapshots["w1"])
                eng.next_tick["w1"] = eng.next_tick["w2"] = 3000
                eng.pulse()
                d1 = lg.incidents.detail(ident)
                self.assertNotIn("RF07", {c["code"] for c in d1["evidence"]["candidates"]})
                # 2nd consecutive empty scan at 1370 (aligned <=30s to 1360, overlap inside [1000,1360] -> Wait: 1361..1370 is after 1360!
                # Use scans inside [1330, 1360] by delivering consecutive empty scans at 1335 and 1360? Wait: ingest checks 0<=now-obs<=30;
                # let's advance a new radio sample at 1420 after empty scan at 1365 & 1415!)
                wall_box[0] = 1365
                eng.neighbor_pending["w1"] = (Reading(NEIGHBOR_CMD, "success", 1365, [], generation=1, target=B1), eng.snapshots["w1"])
                eng.pulse()
                wall_box[0] = 1420
                s1, s2, b1, b2 = make_snaps(1420)
                eng.snapshots["w1"], eng.snapshots["w2"] = s1, s2
                eng.neighbor_frames["w1"], eng.neighbor_frames["w2"] = (s1, b1), (s2, b2)
                eng.neighbor_pending["w1"] = (Reading(NEIGHBOR_CMD, "success", 1420, [], generation=1, target=B1), s1)
                eng.pulse()
                d_rf07 = lg.incidents.detail(ident)
                self.assertIn("RF07", {c["code"] for c in d_rf07["evidence"]["candidates"]})
                # Now late RF05 arrives on the SAME sample (1420) -> retracts RF07 into explained_by_wifi_neighbors!
                wall_box[0] = 1425
                eng.neighbor_pending["w1"] = (Reading(NEIGHBOR_CMD, "success", 1425, [nb_row(1420)], generation=1, target=B1), eng.snapshots["w1"])
                eng.pulse()
                d_late_rf05 = lg.incidents.detail(ident)
                self.assertIn("RF05", {c["code"] for c in d_late_rf05["evidence"]["candidates"]})
                self.assertNotIn("RF07", {c["code"] for c in d_late_rf05["evidence"]["candidates"]})
                # Now peer w2 changes context -> RF05 retracted AND RF07 stays withheld (NOT restored to RF07!)
                wall_box[0] = 1426
                eng.snapshots["w2"] = replace(eng.snapshots["w2"], field_connection="session-w2-new")
                eng.pulse()
                d_after = lg.incidents.detail(ident)
                self.assertNotIn("RF05", {c["code"] for c in d_after["evidence"]["candidates"]})
                self.assertNotIn("RF07", {c["code"] for c in d_after["evidence"]["candidates"]})
                rf07_wh = next(w for w in d_after["evidence"]["cause_evaluation"]["withheld"] if w["evaluated_for"] == "RF07")
                self.assertEqual(rf07_wh["withhold_reason"], "neighbor_explanation_unclear")
            finally:
                eng.close()

    def test_final03r_production_service_adapter_full_context_binding_and_lifecycle_e2e(self):
        """FINAL-03R: real service build_cause_input_provider (measurement_source=None!) driving D03/D07/LiveNeighbors/LiveClients, concrete context mismatch rejections, manifest narrowing/restart, input disappearance, and >512 cache eviction."""
        import json
        from dataclasses import replace
        from types import SimpleNamespace
        from unittest.mock import patch
        from awqm.ap_port_status import COMMAND as PORT_CMD
        from awqm.cause_candidates import (
            CAUSE_INPUT_CONTRACT,
            CAUSE_INPUT_DOMAIN_CHECKS,
            _validate_bound_epoch_pair,
            _build_epoch_pair,
        )
        from awqm.client_correlation import CorrelationApproval
        from awqm.engine import Engine
        from awqm.live_clients import ClientApproval, LiveClients
        from awqm.live_neighbors import COMMAND as NEIGHBOR_CMD, LiveNeighbors, NeighborApproval
        from awqm.live_radio_stats import COMMAND as STATS_CMD
        from awqm.rf_neighbors import ChannelBlock
        from awqm.diagnostic_runtime import build_cause_input_provider
        from awqm.station_validation import AssociationStamp, StationApproval
        from awqm.worker import ControllerWorker, Reading
        from test_live_ap_ports import AP, HEADER as PORT_HEADER, KEY, MAC, Session, approval, radio_approval
        from test_radio_stats import FIXTURE as STATS_FIXTURE

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "config").mkdir()
            cfg = SimpleNamespace(root=root, site="fixture")
            rad_app = {"w1": radio_approval()}

            # Build production cause-input manifest WITH explicit attested rf08/rf02/ap02 parameters
            domains_doc = {}
            for dom, req_checks in CAUSE_INPUT_DOMAIN_CHECKS.items():
                entry = {"checks": {k: True for k in req_checks}}
                if dom == "ap02":
                    entry["uplink_ports"] = [{"ap_name": AP, "wired_mac": MAC, "ports": [0], "expected_speed_mbps": 1000}]
                elif dom == "rf08":
                    entry["mgmt_counter"] = "tx_mgmt_frames"
                    entry["excessive_frames_per_second"] = 50.0
                elif dom == "rf02":
                    entry["low_rate_mbps"] = 12.0
                domains_doc[dom] = entry
            manifest_path = root / "config/cause-input-validation.json"
            valid_doc = {
                "version": 1, "enabled": True, "site": "fixture",
                "contract": CAUSE_INPUT_CONTRACT,
                "controllers": [{
                    "controller": "w1", "radio_tag": "tag-w1",
                    "approved_at": 950, "valid_until": 1950,
                    "reviewed_by": "field-admin", "domains": domains_doc,
                }],
            }
            manifest_path.write_text(json.dumps(valid_doc), encoding="utf-8")

            # Construct REAL service collectors: LiveClients + LiveNeighbors + ControllerWorker (D03 + D07)
            store = Store(root / "store", mode="diagnostic")
            ledger = QualityLedger(store)
            c_app = {"w1": ClientApproval("tag-w1", 900, 1950, True, "client-tag")}
            s_app = {"w1": StationApproval("client-tag", 900, 1950, "station-tag")}
            corr_app = {"w1": CorrelationApproval("station-tag", 900, 1950, False, "corr-tag")}
            live_clients = LiveClients(c_app, key=b"fixture", station_approvals=s_app, correlation_approvals=corr_app)
            blocks = {("5GHz", "44+"): ChannelBlock("5GHz", 44, (44, 48), True), ("5GHz", "44"): ChannelBlock("5GHz", 44, (44,), True)}
            nb_app = {"w1": NeighborApproval("tag-w1", 900, 1950, True, 0, blocks)}
            live_neighbors = LiveNeighbors(nb_app, ledger.incidents, key=b"fixture")

            # EXACT SAME factory call as run_service() — measurement_source=None!
            provider = build_cause_input_provider(
                cfg, rad_app, live_clients=live_clients, live_neighbors=live_neighbors, now=1000
            )
            self.assertIsNotNone(provider)
            self.assertIsNone(provider.measurement_source)

            now = [1000]
            session = Session()
            d07_t1 = "\n".join([
                f'AP "{AP}" Port Status (updated every 60 seconds)', "-" * 50, PORT_HEADER, " ".join(["----"] * 15),
                f"0 {MAC} GE N/A enabled up 2.5 Gb/s full N/A N/A N/A 100 10000 200 20000",
                "1 02:00:00:00:00:02 GE N/A enabled up 1 Gb/s full N/A N/A N/A 1 100 1 100",
            ])
            d07_t2 = "\n".join([
                f'AP "{AP}" Port Status (updated every 60 seconds)', "-" * 50, PORT_HEADER, " ".join(["----"] * 15),
                f"0 {MAC} GE N/A enabled up 100 Mb/s half N/A N/A N/A 200 20000 300 30000",
                "1 02:00:00:00:00:02 GE N/A enabled up 1 Gb/s full N/A N/A N/A 1 100 1 100",
            ])
            d03_t1 = STATS_FIXTURE
            d03_t2 = (
                STATS_FIXTURE
                .replace("Total Radio Resets 0", "Total Radio Resets 2")
                .replace("TX Timeouts 4", "TX Timeouts 24")
                .replace("Tx Mgmt Frames 2", "Tx Mgmt Frames 8002")
            )
            session.responses[PORT_CMD] = d07_t1
            session.responses[STATS_CMD] = d03_t1

            with patch("awqm.worker.fingerprint", return_value=KEY):
                sel_app = replace(approval(), valid_until=1950)
                w = ControllerWorker(
                    "w1", lambda: session, lambda: now[0], lambda: now[0],
                    mode="standard", enable_bss=True, field_approval=radio_approval(), live_detail=True,
                    port_approval=sel_app, stats_approval=sel_app,
                )
                try:
                    for _ in range(len(w.schedule.polls)):
                        self.assertEqual(w.tick().status, "success")
                    # Ensure radio 0 is on 5GHz CH 44 (matches our NeighborApproval block) with high util + interference
                    rs_rows = []
                    for row in w.latest["show ap radio-summary"].data:
                        rs_rows.append(dict(row, utilization=90, interference=45, noise=-75))
                    w.latest["show ap radio-summary"] = w.outcomes["show ap radio-summary"] = replace(
                        w.latest["show ap radio-summary"], data=rs_rows
                    )
                    r0_id = f"fixture:{MAC}:0"
                    bss_rows = w.latest["show ap bss-table"].data
                    bssid_5g = next(b["bssid"] for b in bss_rows if b["band"] == "5GHz")
                    ssid_5g = next(b["ssid"] for b in bss_rows if b["band"] == "5GHz")
                    ch_5g = next(b["channel"] for b in bss_rows if b["band"] == "5GHz")
                    # Add exact raw channel block from radio 0 to NeighborApproval
                    r0_mode = next(r["mode"] for r in w.latest["show ap radio-summary"].data if r["band"] == "5GHz")
                    r0_raw = r0_mode.split(":", 1)[-1]
                    b5g_width = next(b["width"] for b in bss_rows if b["bssid"] == bssid_5g)
                    subch = (ch_5g, ch_5g + 4) if b5g_width == "40MHz" else (ch_5g,)
                    live_neighbors.approvals["w1"] = NeighborApproval(
                        "tag-w1", 900, 1950, True, 0, {("5GHz", r0_raw.rstrip("*")): ChannelBlock("5GHz", ch_5g, subch, True)}
                    )

                    # Prepare 3 clients on Radio 0: c_dom (dominant active sustained low-rate 6 Mbps), c_p1 & c_p2 (degraded peers)
                    c_dom = "02:aa:bb:cc:00:01"
                    c_p1 = "02:aa:bb:cc:00:02"
                    c_p2 = "02:aa:bb:cc:00:03"
                    c_idle = "02:aa:bb:cc:00:04"
                    assoc_rows = [
                        {"client_mac": m, "ap_name": AP, "bssid": bssid_5g, "ssid": ssid_5g, "active": True}
                        for m in (c_dom, c_p1, c_p2, c_idle)
                    ]

                    engine = Engine(
                        [w], store, site="fixture",
                        clock=lambda: now[0], wall=lambda: now[0],
                        quality_ledger=ledger, live_clients=live_clients, live_neighbors=live_neighbors,
                        normalized_cause_inputs=provider,
                    )
                    try:
                        def sync_snap(t_val, *, include_assoc=True):
                            now[0] = t_val
                            for cmd in tuple(w.latest):
                                if cmd == "show ap association" and include_assoc:
                                    w.latest[cmd] = w.outcomes[cmd] = Reading(cmd, "success", t_val, assoc_rows, generation=w.generation)
                                else:
                                    w.latest[cmd] = w.outcomes[cmd] = replace(w.latest[cmd], observed_at=t_val)
                            w.schedule.due = {k: t_val + 2000 for k in w.schedule.polls}
                            w.schedule.protection.cpu(20, t_val)
                            snap = w.snapshot()
                            engine.snapshots["w1"] = snap
                            engine.inventory_associations["w1"] = w.latest["show ap association"]
                            engine.neighbor_frames["w1"] = (snap, w.latest["show ap bss-table"])
                            engine.next_tick["w1"] = t_val + 2000
                            return snap

                        # Step 1: Reach PERSISTENT by t=1270 (1000, 1090, 1180, 1270)
                        for step_t in (1000, 1090, 1180, 1270):
                            sync_snap(step_t)
                            engine.pulse()
                        self.assertEqual(engine.field_quality[r0_id]["status"], "PERSISTENT")
                        ident = engine.field_quality[r0_id]["incident_id"]

                        # Establish 5-15 min baseline for c_p1 & c_p2 at t=1270..1330 (healthy: health=90, retry=5%)
                        # and first D07/D03/Neighbor polls!
                        s1270 = sync_snap(1270)
                        bss_1270 = w.latest["show ap bss-table"]
                        assoc_1270 = w.latest["show ap association"]
                        ct_base = [
                            {"client_mac": c_dom, "bssid": bssid_5g, "ssid": ssid_5g, "health": 40, "ack_snr": 15, "tx_rate": 6.0},
                            {"client_mac": c_p1, "bssid": bssid_5g, "ssid": ssid_5g, "health": 90, "ack_snr": 30, "tx_rate": 400.0},
                            {"client_mac": c_p2, "bssid": bssid_5g, "ssid": ssid_5g, "health": 90, "ack_snr": 30, "tx_rate": 400.0},
                            {"client_mac": c_idle, "bssid": bssid_5g, "ssid": ssid_5g, "health": 45, "ack_snr": 16, "tx_rate": 6.0},
                        ]
                        engine.live_details["w1"] = (Reading("show ap debug client-table", "success", 1270, ct_base, generation=1, target=AP), s1270, bss_1270, assoc_1270)
                        engine.pulse()
                        for mac_i, sent0 in ((c_dom, 1000), (c_p1, 1000), (c_p2, 1000), (c_idle, 1000)):
                            st0 = AssociationStamp(AP, bssid_5g, ssid_5g, 1, 1, 100, 1270)
                            engine.live_details["w1"] = (
                                Reading("show ap debug client-stats", "success", 1270, {"before": st0, "after": st0, "counters": {"sent": sent0, "retried": 50}}, generation=1, target=mac_i),
                                s1270, bss_1270, assoc_1270,
                            )
                            engine.pulse()

                        s1330 = sync_snap(1330)
                        bss_1330 = w.latest["show ap bss-table"]
                        assoc_1330 = w.latest["show ap association"]
                        engine.live_details["w1"] = (Reading("show ap debug client-table", "success", 1330, ct_base, generation=1, target=AP), s1330, bss_1330, assoc_1330)
                        engine.pulse()
                        for mac_i, sent1, ret1 in ((c_dom, 1600, 100), (c_p1, 1200, 60), (c_p2, 1200, 60), (c_idle, 1000, 50)):
                            st1 = AssociationStamp(AP, bssid_5g, ssid_5g, 1, 1, 160, 1330)
                            engine.live_details["w1"] = (
                                Reading("show ap debug client-stats", "success", 1330, {"before": st1, "after": st1, "counters": {"sent": sent1, "retried": ret1}}, generation=1, target=mac_i),
                                s1330, bss_1330, assoc_1330,
                            )
                            engine.pulse()

                        # Continue observations at 1420, 1510, 1600 so LiveClients/ClientCorrelation maintain continuous
                        # session history (no 180s disappearance gap) and preserve the 5-15 min healthy baseline (1330..1420 -> 1810)!
                        age_base = 160
                        sent_map = {c_dom: 1600, c_p1: 1200, c_p2: 1200, c_idle: 1000}
                        ret_map = {c_dom: 100, c_p1: 60, c_p2: 60, c_idle: 50}
                        for step_t in (1420, 1510, 1600):
                            age_base += 90
                            s_step = sync_snap(step_t)
                            bss_step = w.latest["show ap bss-table"]
                            assoc_step = w.latest["show ap association"]
                            engine.live_details["w1"] = (Reading("show ap debug client-table", "success", step_t, ct_base, generation=1, target=AP), s_step, bss_step, assoc_step)
                            engine.pulse()
                            for mac_i, d_sent, d_ret in ((c_dom, 150, 10), (c_p1, 120, 6), (c_p2, 120, 6), (c_idle, 0, 0)):
                                sent_map[mac_i] += d_sent
                                ret_map[mac_i] += d_ret
                                st_step = AssociationStamp(AP, bssid_5g, ssid_5g, 1, 1, age_base, step_t)
                                engine.live_details["w1"] = (
                                    Reading("show ap debug client-stats", "success", step_t, {"before": st_step, "after": st_step, "counters": {"sent": sent_map[mac_i], "retried": ret_map[mac_i]}}, generation=1, target=mac_i),
                                    s_step, bss_step, assoc_step,
                                )
                                engine.pulse()

                        # At t=1630: 1st D07 poll (2.5 Gb/s up), 1st Neighbor empty scan, and 1st client-stats bracket for current episode!
                        from awqm.jobs import Jobs
                        now[0] = 1630
                        for cmd in ("show version", "show ap database long", "show ap active details", "show ap association", "show ap bss-table"):
                            w.latest[cmd] = w.outcomes[cmd] = replace(w.latest[cmd], observed_at=1630)
                        w.jobs = Jobs()
                        w.schedule.due = {k: 3000 for k in w.schedule.polls}
                        w.schedule.protection.cpu(20, 1630)
                        w.ap_ports.next_round = float("-inf"); w.ap_ports.next_ap.clear(); w.radio_stats.next_round = 3000
                        self.assertEqual(w.tick().command, PORT_CMD)  # 1st D07 @ 1630

                        # Verify single D07 scan alone does NOT fabricate overlap_ratio!
                        s1630 = sync_snap(1630)
                        engine.neighbor_pending["w1"] = (Reading(NEIGHBOR_CMD, "success", 1630, [], generation=1, target=bssid_5g), s1630)
                        engine.pulse()
                        d_single = ledger.incidents.detail(ident)
                        self.assertNotIn("AP02", {c["code"] for c in d_single["evidence"]["candidates"]})
                        self.assertNotIn("RF07", {c["code"] for c in d_single["evidence"]["candidates"]})

                        # At t=1690: 1st D03 poll (60s after D07), and client-table/client-stats start of degraded window
                        now[0] = 1690
                        for cmd in ("show version", "show ap database long", "show ap active details", "show ap association", "show ap bss-table", "show ap radio-summary"):
                            if cmd == "show ap association":
                                w.latest[cmd] = w.outcomes[cmd] = Reading(cmd, "success", 1690, assoc_rows, generation=w.generation)
                            else:
                                w.latest[cmd] = w.outcomes[cmd] = replace(w.latest[cmd], observed_at=1690)
                        w.jobs = Jobs()
                        w.schedule.due = {k: 3000 for k in w.schedule.polls}
                        w.schedule.protection.cpu(20, 1690)
                        w.radio_stats.next_round = float("-inf"); w.radio_stats.next_ap.clear(); w.ap_ports.next_round = 3000
                        self.assertEqual(w.tick().command, STATS_CMD)  # 1st D03 @ 1690

                        s1690 = sync_snap(1690)
                        bss_1690 = w.latest["show ap bss-table"]
                        assoc_1690 = w.latest["show ap association"]
                        ct_deg_1 = [
                            {"client_mac": c_dom, "bssid": bssid_5g, "ssid": ssid_5g, "health": 35, "ack_snr": 14, "tx_rate": 6.0},
                            {"client_mac": c_p1, "bssid": bssid_5g, "ssid": ssid_5g, "health": 60, "ack_snr": 22, "tx_rate": 200.0},
                            {"client_mac": c_p2, "bssid": bssid_5g, "ssid": ssid_5g, "health": 55, "ack_snr": 20, "tx_rate": 200.0},
                            {"client_mac": c_idle, "bssid": bssid_5g, "ssid": ssid_5g, "health": 45, "ack_snr": 16, "tx_rate": 6.0},
                        ]
                        engine.live_details["w1"] = (Reading("show ap debug client-table", "success", 1690, ct_deg_1, generation=1, target=AP), s1690, bss_1690, assoc_1690)
                        engine.pulse()
                        for mac_i, d_sent, d_ret in ((c_dom, 150, 10), (c_p1, 120, 6), (c_p2, 120, 6), (c_idle, 0, 0)):
                            sent_map[mac_i] += d_sent
                            ret_map[mac_i] += d_ret
                            st2 = AssociationStamp(AP, bssid_5g, ssid_5g, 1, 1, 520, 1690)
                            engine.live_details["w1"] = (
                                Reading("show ap debug client-stats", "success", 1690, {"before": st2, "after": st2, "counters": {"sent": sent_map[mac_i], "retried": ret_map[mac_i]}}, generation=1, target=mac_i),
                                s1690, bss_1690, assoc_1690,
                            )
                            engine.pulse()

                        # Verify single D03 sample does NOT invent AP01 or RF08 deltas!
                        d_d03_1 = ledger.incidents.detail(ident)
                        self.assertNotIn("AP01", {c["code"] for c in d_d03_1["evidence"]["candidates"]})
                        self.assertNotIn("RF08", {c["code"] for c in d_d03_1["evidence"]["candidates"]})

                        # At t=1750: 2nd D07 poll (100 Mb/s half -> speed degraded + half duplex! 120s after 1630 -> interval [1630,1750])
                        session.responses[PORT_CMD] = d07_t2
                        session.responses[STATS_CMD] = d03_t2
                        now[0] = 1750
                        for cmd in ("show version", "show ap database long", "show ap active details", "show ap association", "show ap bss-table", "show ap radio-summary"):
                            if cmd == "show ap association":
                                w.latest[cmd] = w.outcomes[cmd] = Reading(cmd, "success", 1750, assoc_rows, generation=w.generation)
                            else:
                                w.latest[cmd] = w.outcomes[cmd] = replace(w.latest[cmd], observed_at=1750)
                        w.jobs = Jobs()
                        w.schedule.due = {k: 3000 for k in w.schedule.polls}
                        w.schedule.protection.cpu(20, 1750)
                        w.ap_ports.next_round = float("-inf"); w.ap_ports.next_ap.clear(); w.radio_stats.next_round = 3000
                        self.assertEqual(w.tick().command, PORT_CMD)  # 2nd D07 @ 1750

                        s1760 = sync_snap(1760)
                        bss_1760 = w.latest["show ap bss-table"]
                        assoc_1760 = w.latest["show ap association"]
                        engine.live_details["w1"] = (Reading("show ap debug client-table", "success", 1760, ct_deg_1, generation=1, target=AP), s1760, bss_1760, assoc_1760)
                        engine.pulse()
                        for mac_i, d_sent, d_ret in ((c_dom, 150, 10), (c_p1, 120, 6), (c_p2, 120, 6), (c_idle, 0, 0)):
                            sent_map[mac_i] += d_sent
                            ret_map[mac_i] += d_ret
                            st2b = AssociationStamp(AP, bssid_5g, ssid_5g, 1, 1, 590, 1760)
                            engine.live_details["w1"] = (
                                Reading("show ap debug client-stats", "success", 1760, {"before": st2b, "after": st2b, "counters": {"sent": sent_map[mac_i], "retried": ret_map[mac_i]}}, generation=1, target=mac_i),
                                s1760, bss_1760, assoc_1760,
                            )
                            engine.pulse()

                        now[0] = 1810
                        for cmd in ("show version", "show ap database long", "show ap active details", "show ap association", "show ap bss-table", "show ap radio-summary"):
                            if cmd == "show ap association":
                                w.latest[cmd] = w.outcomes[cmd] = Reading(cmd, "success", 1810, assoc_rows, generation=w.generation)
                            else:
                                w.latest[cmd] = w.outcomes[cmd] = replace(w.latest[cmd], observed_at=1810)
                        w.jobs = Jobs()
                        w.schedule.due = {k: 3000 for k in w.schedule.polls}
                        w.schedule.protection.cpu(20, 1810)
                        w.radio_stats.next_round = float("-inf"); w.radio_stats.next_ap.clear(); w.ap_ports.next_round = 3000
                        self.assertEqual(w.tick().command, STATS_CMD)  # 2nd D03 @ 1810 (interval [1690, 1810] = 120s, overlap 1.0!)

                        s1810 = sync_snap(1810)
                        bss_1810 = w.latest["show ap bss-table"]
                        assoc_1810 = w.latest["show ap association"]
                        ct_deg_2 = [
                            {"client_mac": c_dom, "bssid": bssid_5g, "ssid": ssid_5g, "health": 30, "ack_snr": 14, "tx_rate": 6.0},
                            {"client_mac": c_p1, "bssid": bssid_5g, "ssid": ssid_5g, "health": 50, "ack_snr": 20, "tx_rate": 180.0},  # drop 40pp >= 20pp!
                            {"client_mac": c_p2, "bssid": bssid_5g, "ssid": ssid_5g, "health": 50, "ack_snr": 20, "tx_rate": 180.0},  # drop 40pp >= 20pp!
                            {"client_mac": c_idle, "bssid": bssid_5g, "ssid": ssid_5g, "health": 45, "ack_snr": 16, "tx_rate": 6.0},
                        ]
                        engine.live_details["w1"] = (Reading("show ap debug client-table", "success", 1810, ct_deg_2, generation=1, target=AP), s1810, bss_1810, assoc_1810)
                        engine.neighbor_pending["w1"] = (Reading(NEIGHBOR_CMD, "success", 1805, [], generation=1, target=bssid_5g), s1810)
                        engine.pulse()
                        # First deliver only c_p1, c_p2, and c_idle (NO active low-rate c_dom yet) -> idle low-rate c_idle MUST withhold as idle_low_rate_client!
                        for mac_i, d_sent, d_ret in ((c_p1, 120, 48), (c_p2, 120, 48), (c_idle, 0, 0)):
                            sent_map[mac_i] += d_sent
                            ret_map[mac_i] += d_ret
                            st3 = AssociationStamp(AP, bssid_5g, ssid_5g, 1, 1, 640, 1810)
                            engine.live_details["w1"] = (
                                Reading("show ap debug client-stats", "success", 1810, {"before": st3, "after": st3, "counters": {"sent": sent_map[mac_i], "retried": ret_map[mac_i]}}, generation=1, target=mac_i),
                                s1810, bss_1810, assoc_1810,
                            )
                            engine.pulse()
                        d_idle_check = ledger.incidents.detail(ident)
                        self.assertNotIn("RF02", {c["code"] for c in d_idle_check["evidence"]["candidates"]})
                        wh_idle = {x["evaluated_for"]: x["withhold_reason"] for x in d_idle_check["evidence"]["cause_evaluation"]["withheld"]}
                        self.assertEqual(wh_idle.get("RF02"), "idle_low_rate_client")

                        # Now deliver active dominant low-rate c_dom (+1000 frames -> >80% share!) -> RF01 (indirect/low) + RF02 (indirect/low)!
                        sent_map[c_dom] += 1000
                        ret_map[c_dom] += 50
                        st3_dom = AssociationStamp(AP, bssid_5g, ssid_5g, 1, 1, 640, 1810)
                        engine.live_details["w1"] = (
                            Reading("show ap debug client-stats", "success", 1810, {"before": st3_dom, "after": st3_dom, "counters": {"sent": sent_map[c_dom], "retried": ret_map[c_dom]}}, generation=1, target=c_dom),
                            s1810, bss_1810, assoc_1810,
                        )
                        engine.pulse()

                        self.assertIsNone(engine.error)
                        reopened = Incidents(Store(root / "store", mode="diagnostic"))
                        d_all = reopened.detail(ident)
                        by_code = {c["code"]: c for c in d_all["evidence"]["candidates"]}
                        # The reported Radio reset supports AP01. The same interval
                        # cannot establish the management-frame delta for RF08.
                        self.assertTrue({"RF01", "RF02", "RF04", "RF07", "AP01"}.issubset(by_code))
                        self.assertNotIn("RF08", by_code)
                        rf08_withheld = next(w for w in d_all["evidence"]["cause_evaluation"]["withheld"]
                                             if w["evaluated_for"] == "RF08")
                        self.assertEqual(rf08_withheld["withhold_reason"], "counter_reset_or_decrease")
                        self.assertEqual(rf08_withheld["contrary_evidence"], ["reported_reset_increase"])
                        self.assertEqual((by_code["RF01"]["method"], by_code["RF01"]["confidence"]), ("indirect", "low"))
                        self.assertEqual((by_code["RF02"]["method"], by_code["RF02"]["confidence"]), ("indirect", "low"))
                        self.assertEqual((by_code["RF07"]["method"], by_code["RF07"]["confidence"]), ("indirect", "low"))
                        self.assertEqual((by_code["AP01"]["method"], by_code["AP01"]["confidence"]), ("estimated", "medium"))
                        self.assertIn("d03_reset_delta=2", by_code["AP01"]["basis"])
                        self.assertIn("d03_tx_timeout_delta=20", by_code["AP01"]["basis"])
                        # Also verify AP02 was persisted on the 1780 revision (speed degraded + half duplex from real D07x2)!
                        ap02_revs = [ev for ev in d_all["timeline"] if any(c["code"] == "AP02" for c in ev["evidence"]["candidates"])]
                        self.assertTrue(ap02_revs)
                        ap02_cand = next(c for c in ap02_revs[-1]["evidence"]["candidates"] if c["code"] == "AP02")
                        self.assertIn("ap_port_half_duplex", ap02_cand["basis"])
                        self.assertIn("ap_port_speed_degraded", ap02_cand["basis"])
                        # No raw client MAC/BSSID/SSID leaked into SQLite!
                        d_json = json.dumps(d_all)
                        for secret_val in (c_dom, c_p1, c_p2, c_idle, bssid_5g, ssid_5g):
                            self.assertNotIn(secret_val, d_json)

                        # Operator review + reports on production-adapter revision
                        rev_prod = d_all["revision"]
                        self.assertTrue(reopened.review(ident, rev_prod, "req-prod", "alice", "supported", "radio_evidence", "RF02")["recorded"])
                        rep_s = summary(reopened.detail(ident))
                        self.assertIn("단말 과점유/고부하", rep_s)
                        self.assertIn("저속 단말 영향", rep_s)
                        self.assertIn("외부 RF 간섭 의심", rep_s)
                        self.assertIn("관리 프레임 과다", rep_s)
                        self.assertIn("AP Radio 이상", rep_s)

                        # Concrete context binding rejection matrix (target/radio/AP/source/generation/config/metric/unit/interval/reset)
                        r0_live = next(r for r in store.snapshot()["radios"] if r["radio_id"] == r0_id)
                        from awqm.model import Radio
                        r0_model = Radio(r0_id, f"fixture:{MAC}", AP, "w1", "5GHz", ch_5g, 1810, 90.0, 45.0, -75.0, 5, epoch=f"w1:5GHz:{r0_mode}")
                        ap_bind = w.ap_ports.approval.targets[0][1]
                        app_w1 = provider.approvals["w1"]
                        good_pair = _build_epoch_pair(
                            generator_kind="ap", generator_id=ap_bind, target_id=r0_id,
                            session_id=f"{s1810.field_connection}:{r0_id}", configuration_id=f"{s1810.field_tag}|{r0_model.epoch}",
                            source_id="w1", generation_id=s1810.field_connection, metric_id="radio_resets",
                            unit="events", scope="whole_interval", uac_id="w1",
                            start_at=1690, end_at=1810, start_value=0, end_value=2,
                        )
                        _, ok_good, _ = _validate_bound_epoch_pair(
                            good_pair, radio=r0_model, snapshot=s1810, approval=app_w1, now_int=1810,
                            ap_binding=ap_bind, radio_num=0, expected_generator_kinds=("ap",),
                            target_scope="radio", expected_units=frozenset(("events",)),
                            expected_metrics=frozenset(("radio_resets",)), expected_interval_end=1810,
                        )
                        self.assertTrue(ok_good)

                        bad_mutations = [
                            ("bare_sta1_target", lambda p: (p["previous"].__setitem__("target_id", "sta-1"), p["current"].__setitem__("target_id", "sta-1"))),
                            ("wrong_radio_1", lambda p: (p["previous"].__setitem__("target_id", f"fixture:{MAC}:1"), p["current"].__setitem__("target_id", f"fixture:{MAC}:1"))),
                            ("wrong_ap_mac", lambda p: (p["previous"].__setitem__("generator_id", "02:ff:ff:ff:ff:ff"), p["current"].__setitem__("generator_id", "02:ff:ff:ff:ff:ff"))),
                            ("wrong_source", lambda p: (p["previous"].__setitem__("source_id", "w2"), p["current"].__setitem__("source_id", "w2"))),
                            ("wrong_generation", lambda p: (p["previous"].__setitem__("generation_id", "old-inst:0"), p["current"].__setitem__("generation_id", "old-inst:0"))),
                            ("wrong_config", lambda p: (p["previous"].__setitem__("configuration_id", "other-tag"), p["current"].__setitem__("configuration_id", "other-tag"))),
                            ("wrong_metric", lambda p: (p["previous"].__setitem__("metric_id", "tx_data_frames"), p["current"].__setitem__("metric_id", "tx_data_frames"))),
                            ("wrong_unit", lambda p: (p["previous"].__setitem__("unit", "bytes"), p["current"].__setitem__("unit", "bytes"))),
                            ("stale_interval_end", lambda p: (p["previous"].__setitem__("at", 1600), p["current"].__setitem__("at", 1700))),
                            ("counter_reset", lambda p: (p["previous"].__setitem__("value", 10), p["current"].__setitem__("value", 2))),
                        ]
                        for label, mut in bad_mutations:
                            with self.subTest(bad_binding=label):
                                mutated = json.loads(json.dumps(good_pair))
                                mut(mutated)
                                _, ok_bad, _ = _validate_bound_epoch_pair(
                                    mutated, radio=r0_model, snapshot=s1810, approval=app_w1, now_int=1810,
                                    ap_binding=ap_bind, radio_num=0, expected_generator_kinds=("ap",),
                                    target_scope="radio", expected_units=frozenset(("events",)),
                                    expected_metrics=frozenset(("radio_resets",)), expected_interval_end=1810,
                                )
                                self.assertFalse(ok_bad, msg=f"{label} MUST be rejected")

                        # A third real D03 poll keeps Total Radio Resets at 2. The
                        # next clean interval can support RF08 and fresh AP01 evidence.
                        sync_snap(1870)
                        engine.pulse()
                        sync_snap(1930)
                        session.responses[STATS_CMD] = (d03_t2.replace("Tx Mgmt Frames 8002", "Tx Mgmt Frames 16002")
                                                       .replace("TX Timeouts 24", "TX Timeouts 25"))
                        w.jobs = Jobs()
                        w.radio_stats.next_ap.clear()  # Same target as the first two fixture polls.
                        tick3 = w.tick()
                        self.assertEqual((tick3.command, tick3.status), (STATS_CMD, "success"))
                        engine.pulse()
                        clean = reopened.detail(ident)
                        clean_codes = {c["code"]: c for c in clean["evidence"]["candidates"]}
                        self.assertGreater(clean["revision"], rev_prod)
                        self.assertIn("RF08", clean_codes, clean["evidence"].get("cause_evaluation"))
                        rf08_clean = clean_codes["RF08"]
                        self.assertEqual((rf08_clean["method"], rf08_clean["confidence"]), ("indirect", "low"))
                        self.assertIn("verified_mgmt_delta=8000", rf08_clean["basis"])
                        self.assertIn("window_s=120", rf08_clean["basis"])
                        self.assertIn("d03_tx_timeout_delta=1", clean_codes["AP01"]["basis"])
                        self.assertFalse(any(item["evaluated_for"] == "RF08"
                                             for item in clean["evidence"]["cause_evaluation"]["withheld"]))

                        # Test >512 _active_domains capacity boundary + input disappearance -> SQLite STILL retracts cleanly!
                        for idx_k in range(600):
                            provider._active_domains[(f"{idx_k:032x}", 1000)] = {"rf01", "ap01"}
                        provider._active_domains.pop((ident, 1930), None)
                        self.assertNotIn((ident, 1930), provider._active_domains)
                        # Remove D03 (source/input disappears!) and pulse -> AP01 & RF08 MUST be retracted in SQLite even though evicted from _active_domains!
                        w.radio_stats.clear()
                        now[0] = 1931
                        engine.pulse()
                        d_drop = reopened.detail(ident)
                        self.assertNotIn("AP01", {c["code"] for c in d_drop["evidence"]["candidates"]})
                        self.assertNotIn("RF08", {c["code"] for c in d_drop["evidence"]["candidates"]})

                        # Live manifest narrowing/disable (one-way fail-closed, never hot-enables):
                        # Rewrite config/cause-input-validation.json to disabled -> next pulse revokes & retracts RF01/RF02/RF07!
                        manifest_path.write_text(json.dumps({"version": 1, "enabled": False}), encoding="utf-8")
                        now[0] = 1932
                        engine.pulse()
                        d_disabled = reopened.detail(ident)
                        codes_dis = {c["code"] for c in d_disabled["evidence"]["candidates"]}
                        for revoked_code in ("RF01", "RF02", "RF07", "RF08", "AP01", "AP02"):
                            self.assertNotIn(revoked_code, codes_dis)
                        # Attempt to hot-re-enable manifest on disk WITHOUT restarting service -> MUST NOT re-enable!
                        manifest_path.write_text(json.dumps(valid_doc), encoding="utf-8")
                        now[0] = 1933
                        engine.pulse()
                        self.assertEqual(provider.approvals, {})
                        self.assertNotIn("RF01", {c["code"] for c in reopened.detail(ident)["evidence"]["candidates"]})
                        # Past revision & review preserved!
                        self.assertTrue(any(rv["revision"] == rev_prod and rv["candidate"] == "RF02" for rv in reopened.detail(ident)["reviews"]))
                    finally:
                        engine.close()

                    # Service restart after manifest disabled -> build_cause_input_provider returns None and new Engine stays safe!
                    manifest_path.write_text(json.dumps({"version": 1, "enabled": False}), encoding="utf-8")
                    restarted_provider = build_cause_input_provider(cfg, rad_app, live_clients=live_clients, live_neighbors=live_neighbors, now=1940)
                    self.assertIsNone(restarted_provider)
                    # Even if a new worker restarts (new instance_id -> CONTEXT_LOST for prior incident), old incident + reviews stay intact
                    # and new observations stay default-off without any stale candidates.
                    w2 = ControllerWorker(
                        "w1", lambda: session, lambda: now[0], lambda: now[0],
                        mode="standard", enable_bss=True, field_approval=radio_approval(), live_detail=True,
                        port_approval=approval(), stats_approval=approval(),
                    )
                    try:
                        now[0] = 1945
                        for _ in range(len(w2.schedule.polls)):
                            self.assertEqual(w2.tick().status, "success")
                        rs2 = [dict(row, utilization=90, interference=45, noise=-75) for row in w2.latest["show ap radio-summary"].data]
                        w2.latest["show ap radio-summary"] = w2.outcomes["show ap radio-summary"] = replace(
                            w2.latest["show ap radio-summary"], data=rs2
                        )
                        eng2 = Engine([w2], Store(root / "store", mode="diagnostic"), site="fixture",
                                      clock=lambda: now[0], wall=lambda: now[0],
                                      quality_ledger=QualityLedger(Store(root / "store", mode="diagnostic")),
                                      normalized_cause_inputs=restarted_provider)
                        try:
                            eng2.snapshots["w1"] = w2.snapshot()
                            eng2.next_tick["w1"] = 3000
                            eng2.pulse()
                            self.assertIsNone(eng2.error)
                            prior_after_restart = Incidents(Store(root / "store", mode="diagnostic")).detail(ident)
                            self.assertEqual(prior_after_restart["state"], "CONTEXT_LOST")
                            self.assertTrue(any(rv["revision"] == rev_prod and rv["candidate"] == "RF02" for rv in prior_after_restart["reviews"]))
                            new_inc_id = eng2.field_quality[r0_id]["incident_id"]
                            new_inc = Incidents(Store(root / "store", mode="diagnostic")).detail(new_inc_id)
                            self.assertFalse({"RF01", "RF02", "RF07", "RF08", "AP01", "AP02"} & {c["code"] for c in new_inc["evidence"]["candidates"]})
                        finally:
                            eng2.close()
                    finally:
                        w2.close()
                finally:
                    w.close()

    def test_final03r_indirect01_qualitative_semantics_aligned_cohort_and_non_airtime_reports_e2e(self):
        """FINAL-03R-INDIRECT-01: qualitative non-Airtime RF01/RF02 indirect path through real service factory + LiveClients across 30/180s windows, incomparable huge delta, overlap<80%, <2 peers, low indirect share, reset/source change, idle low-rate, and legacy report compat."""
        import json
        from dataclasses import replace
        from types import SimpleNamespace
        from unittest.mock import patch
        from awqm.cause_candidates import CAUSE_INPUT_CONTRACT, CAUSE_INPUT_DOMAIN_CHECKS
        from awqm.client_correlation import CorrelationApproval
        from awqm.engine import Engine
        from awqm.live_clients import ClientApproval, LiveClients
        from awqm.diagnostic_runtime import build_cause_input_provider
        from awqm.station_validation import AssociationStamp, StationApproval
        from awqm.worker import ControllerWorker, Reading
        from test_live_ap_ports import AP, KEY, MAC, Session, radio_approval

        def run_cohort_scenario(case_name, *, client_specs, final_t=1810, drop_second_peer=False,
                                reset_target=False, change_source=False):
            with tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                (root / "config").mkdir()
                cfg = SimpleNamespace(root=root, site="fixture")
                rad_app_w1 = replace(radio_approval(), valid_until=2200)
                rad_app = {"w1": rad_app_w1}
                (root / "config/cause-input-validation.json").write_text(json.dumps({
                    "version": 1, "enabled": True, "site": "fixture",
                    "contract": CAUSE_INPUT_CONTRACT,
                    "controllers": [{
                        "controller": "w1", "radio_tag": "tag-w1",
                        "approved_at": 950, "valid_until": 2100,
                        "reviewed_by": "field-admin",
                        "domains": {
                            "rf01_indirect": {"checks": {k: True for k in CAUSE_INPUT_DOMAIN_CHECKS["rf01_indirect"]}},
                            "rf02": {"checks": {k: True for k in CAUSE_INPUT_DOMAIN_CHECKS["rf02"]}, "low_rate_mbps": 12.0},
                        },
                    }],
                }), encoding="utf-8")

                store = Store(root / "store", mode="diagnostic")
                ledger = QualityLedger(store)
                c_apps = {"w1": ClientApproval("tag-w1", 900, 2100, True, "c-tag-w1")}
                s_apps = {"w1": StationApproval("c-tag-w1", 900, 2100, "s-tag-w1")}
                corr_apps = {"w1": CorrelationApproval("s-tag-w1", 900, 2100, False, "corr-tag-w1")}
                live_clients = LiveClients(c_apps, station_approvals=s_apps, correlation_approvals=corr_apps)
                # Production service factory (measurement_source=None!)
                provider = build_cause_input_provider(cfg, rad_app, live_clients=live_clients, now=1000)
                self.assertIsNotNone(provider)

                now = [1000]
                session = Session()

                with patch("awqm.worker.fingerprint", return_value=KEY):
                    w = ControllerWorker(
                        "w1", lambda: session, lambda: now[0], lambda: now[0],
                        mode="standard", enable_bss=True, field_approval=rad_app_w1, live_detail=True,
                    )
                    try:
                        for _ in range(len(w.schedule.polls)):
                            self.assertEqual(w.tick().status, "success")
                        bss_rows = w.latest["show ap bss-table"].data
                        bssid_5g = next(b["bssid"] for b in bss_rows if b["band"] == "5GHz")
                        ssid_5g = next(b["ssid"] for b in bss_rows if b["band"] == "5GHz")
                        assoc_rows = [
                            {"client_mac": sp["mac"], "ap_name": AP, "bssid": bssid_5g, "ssid": ssid_5g, "active": True}
                            for sp in client_specs
                        ]
                        ch_5g = next(row["channel"] for row in w.latest["show ap radio-summary"].data if row["band"] == "5GHz")
                        rs_rows = [
                            dict(row, utilization=90, interference=10, noise=-90) if row["band"] == "5GHz" else dict(row)
                            for row in w.latest["show ap radio-summary"].data
                        ]
                        w.latest["show ap radio-summary"] = w.outcomes["show ap radio-summary"] = replace(
                            w.latest["show ap radio-summary"], data=rs_rows
                        )
                        w.latest["show ap association"] = w.outcomes["show ap association"] = Reading(
                            "show ap association", "success", 1000, assoc_rows, generation=w.generation
                        )

                        engine = Engine(
                            [w], store, site="fixture",
                            clock=lambda: now[0], wall=lambda: now[0],
                            quality_ledger=ledger, live_clients=live_clients,
                            normalized_cause_inputs=provider,
                        )
                        try:
                            def sync_snap(t):
                                now[0] = t
                                for cmd in tuple(w.latest):
                                    if cmd == "show ap association":
                                        w.latest[cmd] = w.outcomes[cmd] = Reading(cmd, "success", t, assoc_rows, generation=w.generation)
                                    else:
                                        w.latest[cmd] = w.outcomes[cmd] = replace(w.latest[cmd], observed_at=t)
                                w.schedule.due = {k: t + 2000 for k in w.schedule.polls}
                                w.schedule.protection.cpu(20, t)
                                snap_t = w.snapshot()
                                engine.snapshots["w1"] = snap_t
                                engine.inventory_associations["w1"] = w.latest["show ap association"]
                                engine.next_tick["w1"] = t + 2000
                                return snap_t

                            # Reach PERSISTENT by 1360
                            for step_t in (1000, 1090, 1180, 1270, 1360):
                                sync_snap(step_t)
                                engine.pulse()
                            r0_id = f"fixture:{MAC}:0"
                            self.assertEqual(engine.field_quality[r0_id]["status"], "PERSISTENT")
                            ident = engine.field_quality[r0_id]["incident_id"]

                            # Build 5-15 min peer baselines at 1360 -> 1420 -> ... -> 1630 (every <=90s)
                            sent = {sp["mac"]: 100 for sp in client_specs}
                            ret = {sp["mac"]: 5 for sp in client_specs}
                            # Deliver baseline ticks for clients with has_baseline=True (and keep all visible)
                            for bt in (1360, 1420, 1510, 1600, 1630):
                                sb = sync_snap(bt)
                                bss_b = w.latest["show ap bss-table"]
                                assoc_b = w.latest["show ap association"]
                                ct_b = []
                                for sp in client_specs:
                                    if sp.get("join_at", 1360) > bt:
                                        continue
                                    ct_b.append({
                                        "client_mac": sp["mac"], "bssid": bssid_5g, "ssid": ssid_5g,
                                        "health": sp.get("base_health", 90), "ack_snr": 32,
                                        "tx_rate": sp.get("base_rate", 180.0),
                                    })
                                engine.live_details["w1"] = (Reading("show ap debug client-table", "success", bt, ct_b, generation=1, target=AP), sb, bss_b, assoc_b)
                                engine.pulse()
                                for sp in client_specs:
                                    if sp.get("join_at", 1360) > bt:
                                        continue
                                    if not sp.get("has_baseline", True) and bt < 1630:
                                        continue
                                    # Clients whose final bracket starts at 1630 (180s window) get their start sample at 1630!
                                    if bt == 1630 and sp["start_at"] > 1630:
                                        sent[sp["mac"]] += 120
                                        ret[sp["mac"]] += 6
                                    elif bt > 1360:
                                        sent[sp["mac"]] += 120
                                        ret[sp["mac"]] += 6
                                    st_b = AssociationStamp(AP, bssid_5g, ssid_5g, 1, 1, bt - 1170, bt)
                                    engine.live_details["w1"] = (
                                        Reading("show ap debug client-stats", "success", bt,
                                                {"before": st_b, "after": st_b, "counters": {"sent": sent[sp["mac"]], "retried": ret[sp["mac"]]}},
                                                generation=1, target=sp["mac"]),
                                        sb, bss_b, assoc_b,
                                    )
                                    engine.pulse()

                            # Intermediate tick at 1710 so 1630->1710 stays <=90s for clients whose final start_at > 1710
                            # and gather all distinct start_at / end_at timestamps cleanly!
                            event_times = sorted({
                                1710,
                                *(sp["start_at"] for sp in client_specs if sp["start_at"] > 1630),
                                *(sp["end_at"] for sp in client_specs),
                                final_t,
                            })
                            for et in event_times:
                                se = sync_snap(et)
                                bss_e = w.latest["show ap bss-table"]
                                assoc_e = w.latest["show ap association"]
                                active_specs = [
                                    sp for sp in client_specs
                                    if not (drop_second_peer and sp.get("is_second_peer") and et >= 1750)
                                ]
                                ct_e = [
                                    {
                                        "client_mac": sp["mac"], "bssid": bssid_5g, "ssid": ssid_5g,
                                        "health": sp["final_health"] if et >= sp["start_at"] else sp.get("base_health", 90),
                                        "ack_snr": sp.get("final_snr", 18) if et >= sp["start_at"] else 32,
                                        "tx_rate": sp["final_rate"] if et >= sp["start_at"] else sp.get("base_rate", 180.0),
                                    }
                                    for sp in active_specs
                                ]
                                engine.live_details["w1"] = (Reading("show ap debug client-table", "success", et, ct_e, generation=1, target=AP), se, bss_e, assoc_e)
                                engine.pulse()
                                for sp in active_specs:
                                    # Deliver start sample at start_at (and intermediate keepalive at 1710 if start_at > 1710)
                                    if et == 1710 and sp["start_at"] > 1710:
                                        sent[sp["mac"]] += 120
                                        ret[sp["mac"]] += 6
                                    elif et == sp["start_at"] and sp["start_at"] > 1630:
                                        sent[sp["mac"]] += 120
                                        ret[sp["mac"]] += 6
                                    elif et == sp["end_at"]:
                                        if reset_target and sp.get("is_target"):
                                            # Counter decrease / reset!
                                            sent[sp["mac"]] = max(0, sent[sp["mac"]] - 50)
                                            ret[sp["mac"]] = 0
                                        else:
                                            sent[sp["mac"]] += sp["final_delta"]
                                            ret[sp["mac"]] += sp.get("final_ret_delta", 0)
                                    else:
                                        continue
                                    st_e = AssociationStamp(AP, bssid_5g, ssid_5g, 1, 1, et - 1170, et)
                                    engine.live_details["w1"] = (
                                        Reading("show ap debug client-stats", "success", et,
                                                {"before": st_e, "after": st_e, "counters": {"sent": sent[sp["mac"]], "retried": ret[sp["mac"]]}},
                                                generation=1, target=sp["mac"]),
                                        se, bss_e, assoc_e,
                                    )
                                    engine.pulse()

                            if change_source:
                                # Connection/source changes with a new observation -> prior incident enters CONTEXT_LOST
                                # and new connection incident MUST NOT inherit stale RF01/RF02!
                                now[0] = final_t + 1
                                engine.snapshots["w1"] = replace(
                                    engine.snapshots["w1"],
                                    observed_at=final_t + 1,
                                    inventory_at=final_t + 1,
                                    anchor_at=final_t + 1,
                                    field_connection="new-conn-after-source-change",
                                )
                                engine.pulse()
                                new_inc_id = engine.field_quality[r0_id]["incident_id"]
                                self.assertNotEqual(new_inc_id, ident)
                                new_det = Incidents(Store(root / "store", mode="diagnostic")).detail(new_inc_id)
                                self.assertFalse({"RF01", "RF02"} & {c["code"] for c in new_det["evidence"]["candidates"]})

                            self.assertIsNone(engine.error, msg=f"case={case_name}")
                            reopened = Incidents(Store(root / "store", mode="diagnostic"))
                            detail = reopened.detail(ident)
                            return (
                                detail,
                                summary(detail),
                                incident_html(detail).decode("utf-8"),
                                incident_csv(detail).decode("utf-8-sig"),
                                ch_5g,
                            )
                        finally:
                            engine.close()
                    finally:
                        w.close()

        # 1) Aligned 30s cohort [1780,1810] + UNALIGNED 180s client (delta=50000!) + INCOMPARABLE client (health=None, delta=50000!)
        #    -> Aligned target MUST NOT be wrongly withheld by unaligned/incomparable huge deltas, AND produces qualitative non-Airtime RF01 & RF02!
        d1, s1, h1, c1, _ = run_cohort_scenario("aligned_with_unaligned_and_incomparable_noise", client_specs=[
            {"mac": "02:aa:bb:cc:dd:01", "start_at": 1780, "end_at": 1810, "final_delta": 1000, "final_ret_delta": 40, "final_health": 30, "final_rate": 6.0, "base_rate": 6.0},
            {"mac": "02:aa:bb:cc:dd:02", "start_at": 1780, "end_at": 1810, "final_delta": 120, "final_ret_delta": 48, "final_health": 50, "final_rate": 180.0},
            {"mac": "02:aa:bb:cc:dd:03", "start_at": 1780, "end_at": 1810, "final_delta": 120, "final_ret_delta": 48, "final_health": 50, "final_rate": 180.0},
            {"mac": "02:aa:bb:cc:dd:04", "start_at": 1630, "end_at": 1810, "final_delta": 50000, "final_ret_delta": 500, "final_health": 50, "final_rate": 180.0},  # 180s unaligned!
            {"mac": "02:aa:bb:cc:dd:05", "start_at": 1780, "end_at": 1810, "final_delta": 50000, "final_ret_delta": 500, "final_health": None, "base_health": None, "final_rate": 180.0, "has_baseline": False},  # incomparable health=None!
        ])
        by1 = {c["code"]: c for c in d1["evidence"]["candidates"]}
        labels(self, "M01", {"RF01", "RF02"} & by1.keys(), ("RF01", "RF02"))
        self.assertEqual((by1["RF01"]["method"], by1["RF01"]["confidence"]), ("indirect", "low"))
        self.assertEqual((by1["RF02"]["method"], by1["RF02"]["confidence"]), ("indirect", "low"))
        self.assertIn("indirect_qualitative_activity", by1["RF01"]["basis"])
        self.assertIn("aligned_cohort_dominant_tx_frames", by1["RF01"]["basis"])
        self.assertNotIn("airtime_indirect", by1["RF01"]["basis"])
        self.assertIn("간접 정성 후보 · 수치 Airtime 아님", s1)
        for blob in (json.dumps(d1), s1, h1, c1):
            self.assertNotIn("airtime_percent", blob)
            self.assertNotIn("airtime_indirect", blob)

        # 2) Unaligned 180s client (delta=50000!) alone with two 30s peers -> MUST NOT falsely activate RF01 or RF02!
        d2, s2, h2, c2, _ = run_cohort_scenario("unaligned_180s_vs_30s_peers", client_specs=[
            {"mac": "02:aa:bb:cc:dd:11", "start_at": 1630, "end_at": 1810, "final_delta": 50000, "final_ret_delta": 100, "final_health": 30, "final_rate": 6.0, "base_rate": 6.0},
            {"mac": "02:aa:bb:cc:dd:12", "start_at": 1780, "end_at": 1810, "final_delta": 120, "final_ret_delta": 48, "final_health": 50, "final_rate": 180.0},
            {"mac": "02:aa:bb:cc:dd:13", "start_at": 1780, "end_at": 1810, "final_delta": 120, "final_ret_delta": 48, "final_health": 50, "final_rate": 180.0},
        ])
        codes2 = {c["code"] for c in d2["evidence"]["candidates"]}
        self.assertNotIn("RF01", codes2)
        self.assertNotIn("RF02", codes2)
        wh2 = {x["evaluated_for"]: x["withhold_reason"] for x in d2["evidence"]["cause_evaluation"]["withheld"]}
        self.assertEqual(wh2.get("RF01"), "unaligned_indirect_comparison_cohort")
        self.assertEqual(wh2.get("RF02"), "unaligned_indirect_comparison_cohort")
        self.assertNotIn("airtime_percent", json.dumps(d2))

        # 3) Overlap < 80% (target [1770,1810]=40s vs peers [1745,1805]=60s -> overlap 35/60=58.3% < 80%) -> withheld!
        d3, _, _, _, _ = run_cohort_scenario("overlap_below_80pct", client_specs=[
            {"mac": "02:aa:bb:cc:dd:21", "start_at": 1770, "end_at": 1810, "final_delta": 1000, "final_ret_delta": 40, "final_health": 30, "final_rate": 6.0, "base_rate": 6.0},
            {"mac": "02:aa:bb:cc:dd:22", "start_at": 1745, "end_at": 1805, "final_delta": 120, "final_ret_delta": 48, "final_health": 50, "final_rate": 180.0},
            {"mac": "02:aa:bb:cc:dd:23", "start_at": 1745, "end_at": 1805, "final_delta": 120, "final_ret_delta": 48, "final_health": 50, "final_rate": 180.0},
        ])
        self.assertFalse({"RF01", "RF02"} & {c["code"] for c in d3["evidence"]["candidates"]})
        wh3 = {x["evaluated_for"]: x["withhold_reason"] for x in d3["evidence"]["cause_evaluation"]["withheld"]}
        self.assertEqual(wh3.get("RF01"), "unaligned_indirect_comparison_cohort")
        self.assertEqual(wh3.get("RF02"), "unaligned_indirect_comparison_cohort")

        # 4) Fewer than 2 comparable peers -> withheld as insufficient_peer_impact!
        d4, _, _, _, _ = run_cohort_scenario("fewer_than_two_peers", client_specs=[
            {"mac": "02:aa:bb:cc:dd:31", "start_at": 1780, "end_at": 1810, "final_delta": 1000, "final_ret_delta": 40, "final_health": 30, "final_rate": 6.0, "base_rate": 6.0},
            {"mac": "02:aa:bb:cc:dd:32", "start_at": 1780, "end_at": 1810, "final_delta": 120, "final_ret_delta": 48, "final_health": 50, "final_rate": 180.0},
        ])
        self.assertFalse({"RF01", "RF02"} & {c["code"] for c in d4["evidence"]["candidates"]})
        wh4 = {x["evaluated_for"]: x["withhold_reason"] for x in d4["evidence"]["cause_evaluation"]["withheld"]}
        self.assertEqual(wh4.get("RF01"), "insufficient_peer_impact")
        self.assertEqual(wh4.get("RF02"), "insufficient_peer_impact")

        # 5) Low aligned indirect share (50 vs 300/300 -> 7.7% for low-rate target, and peers tie at 300 so nobody dominates!)
        #    -> RF01 & RF02 withheld WITHOUT emitting airtime_percent=... anywhere in DB, summary, HTML, or CSV!
        d5, s5, h5, c5, _ = run_cohort_scenario("low_indirect_share_non_airtime", client_specs=[
            {"mac": "02:aa:bb:cc:dd:41", "start_at": 1780, "end_at": 1810, "final_delta": 50, "final_ret_delta": 2, "final_health": 40, "final_rate": 6.0, "base_rate": 6.0},
            {"mac": "02:aa:bb:cc:dd:42", "start_at": 1780, "end_at": 1810, "final_delta": 300, "final_ret_delta": 120, "final_health": 50, "final_rate": 180.0},
            {"mac": "02:aa:bb:cc:dd:43", "start_at": 1780, "end_at": 1810, "final_delta": 300, "final_ret_delta": 120, "final_health": 50, "final_rate": 180.0},
        ])
        self.assertFalse({"RF01", "RF02"} & {c["code"] for c in d5["evidence"]["candidates"]})
        wh5 = {x["evaluated_for"]: x for x in d5["evidence"]["cause_evaluation"]["withheld"]}
        self.assertEqual(wh5["RF01"]["withhold_reason"], "insufficient_indirect_activity_evidence")
        self.assertEqual(wh5["RF02"]["withhold_reason"], "missing_occupancy_or_indirect_evidence")
        self.assertTrue(any("indirect_frame_share=" in x and "pct_not_airtime" in x for x in wh5["RF01"]["contrary_evidence"]))
        self.assertTrue(any("indirect_frame_share=7.7pct_not_airtime" in x for x in wh5["RF02"]["contrary_evidence"]))
        for blob in (json.dumps(d5), s5, h5, c5):
            self.assertNotIn("airtime_percent", blob)
            self.assertNotIn("below_occupancy_candidate_floor", blob)
            self.assertIn("indirect_frame_share=", blob)
        self.assertIn("간접 활동·점유 정성 근거 부족", s5)

        # 6) Counter reset on target -> cannot activate RF01/RF02!
        d6, _, _, _, _ = run_cohort_scenario("counter_reset_target", reset_target=True, client_specs=[
            {"mac": "02:aa:bb:cc:dd:51", "is_target": True, "start_at": 1780, "end_at": 1810, "final_delta": 1000, "final_ret_delta": 40, "final_health": 30, "final_rate": 6.0, "base_rate": 6.0},
            {"mac": "02:aa:bb:cc:dd:52", "start_at": 1780, "end_at": 1810, "final_delta": 120, "final_ret_delta": 48, "final_health": 50, "final_rate": 180.0},
            {"mac": "02:aa:bb:cc:dd:53", "start_at": 1780, "end_at": 1810, "final_delta": 120, "final_ret_delta": 48, "final_health": 50, "final_rate": 180.0},
        ])
        self.assertFalse({"RF01", "RF02"} & {c["code"] for c in d6["evidence"]["candidates"]})

        # 7) Source / connection change -> prior incident enters CONTEXT_LOST without retaining live RF01/RF02 on new connection!
        d7, _, _, _, _ = run_cohort_scenario("source_change", change_source=True, client_specs=[
            {"mac": "02:aa:bb:cc:dd:61", "start_at": 1780, "end_at": 1810, "final_delta": 1000, "final_ret_delta": 40, "final_health": 30, "final_rate": 6.0, "base_rate": 6.0},
            {"mac": "02:aa:bb:cc:dd:62", "start_at": 1780, "end_at": 1810, "final_delta": 120, "final_ret_delta": 48, "final_health": 50, "final_rate": 180.0},
            {"mac": "02:aa:bb:cc:dd:63", "start_at": 1780, "end_at": 1810, "final_delta": 120, "final_ret_delta": 48, "final_health": 50, "final_rate": 180.0},
        ])
        self.assertEqual(d7["state"], "CONTEXT_LOST")

        # 8) Idle low-rate client negative case -> withheld as idle_low_rate_client!
        d8, _, _, _, _ = run_cohort_scenario("idle_low_rate", client_specs=[
            {"mac": "02:aa:bb:cc:dd:71", "start_at": 1780, "end_at": 1810, "final_delta": 0, "final_ret_delta": 0, "final_health": 45, "final_rate": 6.0, "base_rate": 6.0},
            {"mac": "02:aa:bb:cc:dd:72", "start_at": 1780, "end_at": 1810, "final_delta": 120, "final_ret_delta": 48, "final_health": 50, "final_rate": 180.0},
            {"mac": "02:aa:bb:cc:dd:73", "start_at": 1780, "end_at": 1810, "final_delta": 120, "final_ret_delta": 48, "final_health": 50, "final_rate": 180.0},
        ])
        idle_codes = {c["code"] for c in d8["evidence"]["candidates"]}
        labels(self, "M02", {"RF01", "RF02"} & idle_codes, (), ("RF01", "RF02"))
        wh8 = {x["evaluated_for"]: x["withhold_reason"] for x in d8["evidence"]["cause_evaluation"]["withheld"]}
        self.assertEqual(wh8.get("RF02"), "idle_low_rate_client")

        # Heavy, fast transmitter on a congested Radio, with two active and healthy peers.
        healthy = dict(start_at=1780, end_at=1810, final_health=90, final_snr=32,
                       final_rate=180.0)
        stations = [
            dict(healthy, mac="02:aa:bb:cc:dd:81", final_delta=1000, final_ret_delta=50),
            dict(healthy, mac="02:aa:bb:cc:dd:82", final_delta=120, final_ret_delta=6),
            dict(healthy, mac="02:aa:bb:cc:dd:83", final_delta=120, final_ret_delta=6),
        ]
        healthy_detail, _, _, _, _ = run_cohort_scenario("healthy_dominant_sender", client_specs=stations)
        healthy_evidence = healthy_detail["evidence"]
        labels(self, "M03", {row["code"] for row in healthy_evidence["candidates"]},
               ("RF04",), ("RF01", "RF02", "RF03"))
        healthy_withheld = {row["evaluated_for"]: row for row in healthy_evidence["cause_evaluation"]["withheld"]}
        self.assertEqual(healthy_withheld["RF01"]["withhold_reason"], "insufficient_peer_impact")
        self.assertIn("comparable_peers=2,impacted=0", healthy_withheld["RF01"]["contrary_evidence"])

        # 9) Measured/estimated Airtime contract preserved & legacy indirect read-only report compat (no DB mutation)!
        risk = {"status": "PERSISTENT", "observed_at": 1810, "radio_id": "fixture:ap1:0"}
        meas_low = evaluate_rf01({
            "radio_id": "fixture:ap1:0", "epoch_valid": True, "source_conflict": False,
            "observed_at": 1810, "overlap_ratio": 0.9, "active_traffic": True,
            "airtime_method": "measured", "field_validated": True, "airtime_percent": 20.0,
        }, _peers(2), risk)
        self.assertEqual(meas_low["withhold_reason"], "below_occupancy_candidate_floor")
        self.assertEqual(meas_low["contrary_evidence"], ["airtime_percent=20.0"])
        legacy_detail = json.loads(json.dumps(d5))
        legacy_detail["evidence"]["cause_evaluation"]["withheld"] = [
            {"evaluated_for": "RF01", "method": "indirect", "withhold_reason": "below_occupancy_candidate_floor", "contrary_evidence": ["airtime_percent=12.0"]},
        ]
        legacy_sum = summary(legacy_detail)
        legacy_csv = incident_csv(legacy_detail).decode("utf-8-sig")
        self.assertIn("legacy_indirect_ratio_not_airtime", legacy_sum)
        self.assertNotIn("airtime_percent=12.0", legacy_sum)
        self.assertIn("legacy_indirect_ratio_not_airtime", legacy_csv)

    def test_final03r_indirect02_legacy_methodless_sqlite_reopen_provenance_and_malformed_compat(self):
        """FINAL-03R-INDIRECT-02: real SQLite legacy methodless below_occupancy_candidate_floor + airtime_percent=... reopen, new provenance propagation (measured/estimated/indirect), review/history preservation, and malformed input safety."""
        import csv
        import io
        import json

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "store"
            store = Store(root, mode="diagnostic")
            ledger = QualityLedger(store)
            for t in (1000, 1180, 1360):
                r = observation(t)
                s = snap(t)
                store.save(r)
                q = ledger.evaluate([r], [s], t, {r.radio_id: t})
            ctx = f"{s.field_tag}|{s.field_connection}|{r.epoch}"
            ident = q[r.radio_id]["incident_id"]

            # 1) Persist an exact legacy pre-FINAL-03R-INDIRECT-02 revision directly into SQLite:
            #    method-less below_occupancy_candidate_floor with raw airtime_percent=12.0!
            with store.lock, store._db(store.root / "core.db") as c:
                row = c.execute(
                    "SELECT evidence_rev, evidence FROM rf_incidents WHERE incident_id=?",
                    (ident,),
                ).fetchone()
                legacy_rev = row[0] + 1
                legacy_ev = json.loads(row[1])
                legacy_ev["cause_evaluation"] = {
                    "evaluated_at": 1362,
                    "service_impact": "unverified",
                    "withheld": [{
                        "evaluated_for": "RF01",
                        "withhold_reason": "below_occupancy_candidate_floor",
                        "contrary_evidence": ["airtime_percent=12.0"],
                    }],
                }
                legacy_payload = json.dumps(legacy_ev, sort_keys=True, allow_nan=False)
                c.execute(
                    "UPDATE rf_incidents SET evidence_rev=?, evidence=? WHERE incident_id=?",
                    (legacy_rev, legacy_payload, ident),
                )
                c.execute(
                    "INSERT INTO rf_incident_events VALUES(?,?,?,?,?)",
                    (ident, legacy_rev, 1362, "PERSISTENT", legacy_payload),
                )

            # Record an operator review against the legacy revision (must stay immutable forever).
            self.assertTrue(
                ledger.incidents.review(ident, legacy_rev, "rev-legacy", "alice", "inconclusive", "insufficient_evidence", "RF04")["recorded"]
            )

            # 2) Reopen SQLite fresh: raw stored DB JSON stays untouched, while summary/HTML/CSV
            #    label the method-less record as measurement-method unverified (NEVER raw airtime_percent=12.0
            #    and NEVER guessing measured/estimated/indirect!).
            reopened = Incidents(Store(root, mode="diagnostic"))
            d_legacy = reopened.detail(ident)
            wh_legacy_raw = d_legacy["evidence"]["cause_evaluation"]["withheld"][0]
            self.assertNotIn("method", wh_legacy_raw)
            self.assertEqual(wh_legacy_raw["contrary_evidence"], ["airtime_percent=12.0"])

            sum_legacy = summary(d_legacy)
            html_legacy = incident_html(d_legacy).decode("utf-8")
            csv_legacy = incident_csv(d_legacy).decode("utf-8-sig")
            for rep in (sum_legacy, html_legacy, csv_legacy):
                self.assertIn("legacy_unverified_method_ratio(측정 방식 미확인 과거 기록)", rep)
                self.assertNotIn("airtime_percent=12.0", rep)
                self.assertNotIn("legacy_indirect_ratio_not_airtime", rep)

            # 3) New save -> reopen path: verified measured & estimated preserve method provenance in SQLite
            #    and preserve exact numeric airtime_percent=... meaning, while prior method-less revision stays intact!
            self.assertTrue(reopened.record_normalized_candidates(
                r, q[r.radio_id], ctx, 1365,
                {
                    "rf01": {
                        "target": {
                            "radio_id": r.radio_id, "epoch_valid": True, "source_conflict": False,
                            "observed_at": 1360, "overlap_ratio": 0.92, "active_traffic": True,
                            "airtime_method": "measured", "field_validated": True, "airtime_percent": 20.0,
                            "source": "attested-measured-counter-v2",
                        },
                        "peers": _peers(2),
                    }
                },
            ))
            d_meas = Incidents(Store(root, mode="diagnostic")).detail(ident)
            rev_meas = d_meas["revision"]
            self.assertGreater(rev_meas, legacy_rev)
            wh_meas = d_meas["evidence"]["cause_evaluation"]["withheld"][0]
            self.assertEqual(wh_meas["method"], "measured")
            self.assertEqual(wh_meas["contrary_evidence"], ["airtime_percent=20.0"])
            sum_meas = summary(d_meas)
            html_meas = incident_html(d_meas).decode("utf-8")
            csv_meas = incident_csv(d_meas).decode("utf-8-sig")
            for rep in (sum_meas, html_meas, csv_meas):
                self.assertIn("airtime_percent=20.0", rep)
            # In CSV timeline rows: current measured row preserves airtime_percent=20.0,
            # while historical legacy_rev evidence row STILL renders as method-unverified!
            csv_rows = list(csv.DictReader(io.StringIO(csv_meas)))
            sum_row = next(x for x in csv_rows if x["record_type"] == "summary")
            hist_legacy_row = next(x for x in csv_rows if x["record_type"] == "evidence" and x["revision"] == str(legacy_rev))
            self.assertIn("airtime_percent=20.0", sum_row["cause_contrary_evidence"])
            self.assertIn("legacy_unverified_method_ratio(측정 방식 미확인 과거 기록)", hist_legacy_row["cause_contrary_evidence"])
            self.assertNotIn("airtime_percent=12.0", hist_legacy_row["cause_contrary_evidence"])

            # Verified estimated provenance via real record_normalized_candidates -> SQLite -> reopen!
            self.assertTrue(reopened.record_normalized_candidates(
                r, q[r.radio_id], ctx, 1366,
                {
                    "rf01": {
                        "target": {
                            "radio_id": r.radio_id, "epoch_valid": True, "source_conflict": False,
                            "observed_at": 1360, "overlap_ratio": 0.92, "active_traffic": True,
                            "airtime_method": "estimated", "field_validated": True, "airtime_percent": 18.5,
                            "source": "attested-estimated-tx-v2",
                        },
                        "peers": _peers(2),
                    }
                },
            ))
            d_est = Incidents(Store(root, mode="diagnostic")).detail(ident)
            wh_est = d_est["evidence"]["cause_evaluation"]["withheld"][0]
            self.assertEqual(wh_est["method"], "estimated")
            self.assertIn("airtime_percent=18.5", summary(d_est))
            self.assertIn("airtime_percent=18.5", incident_csv(d_est).decode("utf-8-sig"))

            # Verified indirect low-share via real record_normalized_candidates -> SQLite -> reopen!
            self.assertTrue(reopened.record_normalized_candidates(
                r, q[r.radio_id], ctx, 1367,
                {
                    "rf01": {
                        "target": {
                            "radio_id": r.radio_id, "epoch_valid": True, "source_conflict": False,
                            "observed_at": 1360, "overlap_ratio": 0.92, "active_traffic": True,
                            "airtime_method": "indirect", "field_validated": True,
                            "indirect_cohort_aligned": True, "indirect_cohort_reason": "aligned",
                            "indirect_evidence_confirmed": False, "indirect_dominant_tx": False,
                            "indirect_frame_share": 7.7,
                            "source": "attested-indirect-activity",
                        },
                        "peers": _peers(2),
                    }
                },
            ))
            d_ind = Incidents(Store(root, mode="diagnostic")).detail(ident)
            wh_ind = d_ind["evidence"]["cause_evaluation"]["withheld"][0]
            self.assertEqual(wh_ind["method"], "indirect")
            self.assertEqual(wh_ind["contrary_evidence"], ["indirect_frame_share=7.7pct_not_airtime"])
            self.assertIn("indirect_frame_share=7.7pct_not_airtime", summary(d_ind))
            self.assertNotIn("airtime_percent=", summary(d_ind))
            # Verify raw historical legacy revision & operator review in SQLite remained completely untouched!
            hist_tl = next(x for x in d_ind["timeline"] if x["revision"] == legacy_rev)
            self.assertNotIn("method", hist_tl["evidence"]["cause_evaluation"]["withheld"][0])
            self.assertEqual(hist_tl["evidence"]["cause_evaluation"]["withheld"][0]["contrary_evidence"], ["airtime_percent=12.0"])
            self.assertTrue(any(rv["revision"] == legacy_rev and rv["candidate"] == "RF04" for rv in d_ind["reviews"]))

            # 4) Explicit indirect legacy record vs malformed/corrupted inputs fail safely without guessing!
            explicit_ind = json.loads(json.dumps(d_legacy))
            explicit_ind["evidence"]["cause_evaluation"]["withheld"] = [{
                "evaluated_for": "RF01", "method": "indirect",
                "withhold_reason": "below_occupancy_candidate_floor",
                "contrary_evidence": ["airtime_percent=12.0"],
            }]
            self.assertIn("legacy_indirect_ratio_not_airtime", summary(explicit_ind))
            self.assertNotIn("airtime_percent=12.0", summary(explicit_ind))

            malformed = json.loads(json.dumps(d_legacy))
            malformed["evidence"]["candidates"] = [None, "bad", {"code": "RF04", "label": "Radio congestion", "confidence": "medium", "basis": [], "limit": "unverified"}]
            malformed["evidence"]["cause_evaluation"]["withheld"] = [
                None,
                "not-a-dict",
                {"evaluated_for": "RF01", "withhold_reason": "", "contrary_evidence": ["airtime_percent=1.0"]},
                {"evaluated_for": "RF01", "method": None, "withhold_reason": "below_occupancy_candidate_floor", "contrary_evidence": "not-a-list"},
                {"evaluated_for": "RF01", "method": 123, "withhold_reason": "below_occupancy_candidate_floor", "contrary_evidence": [None, 42, "  AIRTIME_PERCENT=9.5  "]},
                {"evaluated_for": "RF01", "method": "MEASURED", "withhold_reason": "below_occupancy_candidate_floor", "contrary_evidence": ["airtime_percent=8.0"]},
            ]
            mal_sum = summary(malformed)
            mal_html = incident_html(malformed).decode("utf-8")
            mal_csv = incident_csv(malformed).decode("utf-8-sig")
            for rep in (mal_sum, mal_html, mal_csv):
                self.assertIn("legacy_unverified_method_ratio(측정 방식 미확인 과거 기록)", rep)
                self.assertNotIn("AIRTIME_PERCENT=9.5", rep)
                self.assertNotIn("airtime_percent=8.0", rep)


if __name__ == "__main__":
    unittest.main()
