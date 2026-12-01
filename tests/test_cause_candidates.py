"""FOLLOW-03 unit and report-integration tests for approved v1.0 cause candidates."""
import unittest

from awqm.cause_candidates import (
    CAUSE_LABELS,
    combine_candidates,
    evaluate_ap01,
    evaluate_rf01,
    evaluate_rf02,
    evaluate_rf08,
)
from awqm.incident_reports import CANDIDATES, incident_csv, incident_html, summary


def _peers(impacted=2):
    rows = []
    for i in range(impacted):
        rows.append({"active": True, "comparable": True, "health_drop_pp": 22, "retry_increase_pp": 5})
    return rows


class TestApprovedCauseCandidates(unittest.TestCase):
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

    def test_rf01_valid_caps_and_withhold_boundaries(self):
        risk = {"status": "PERSISTENT", "observed_at": 1000}
        base = {
            "epoch_valid": True,
            "source_conflict": False,
            "observed_at": 1010,
            "overlap_ratio": 0.90,
            "airtime_method": "measured",
            "field_validated": True,
            "airtime_percent": 45.0,
            "source": "attested-d11",
        }
        res_m = evaluate_rf01(base, _peers(2), risk)
        self.assertEqual((res_m["code"], res_m["confidence"]), ("RF01", "high"))

        # Estimated max confidence is medium; indirect max confidence is low.
        self.assertEqual(evaluate_rf01(dict(base, airtime_method="estimated"), _peers(2), risk)["confidence"], "medium")
        self.assertEqual(evaluate_rf01(dict(base, airtime_method="indirect"), _peers(2), risk)["confidence"], "low")

        # Unvalidated field semantics, epoch mismatch, time > 30s, overlap < 80%, < 2 peers -> UNKNOWN.
        self.assertEqual(evaluate_rf01(dict(base, field_validated=False), _peers(2), risk)["withhold_reason"], "unvalidated_airtime_semantics")
        self.assertEqual(evaluate_rf01(dict(base, epoch_valid=False), _peers(2), risk)["withhold_reason"], "epoch_or_source_mismatch")
        self.assertEqual(evaluate_rf01(dict(base, observed_at=1031), _peers(2), risk)["withhold_reason"], "time_alignment_exceeded")
        self.assertEqual(evaluate_rf01(dict(base, overlap_ratio=0.79), _peers(2), risk)["withhold_reason"], "counter_overlap_below_80pct")
        self.assertEqual(evaluate_rf01(base, _peers(1), risk)["withhold_reason"], "insufficient_peer_impact")

    def test_rf02_active_low_rate_vs_idle_negative_case(self):
        risk = {"status": "PERSISTENT", "observed_at": 2000}
        target = {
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

    def test_rf08_verified_mgmt_delta_reset_and_unverified(self):
        risk = {"status": "PERSISTENT", "observed_at": 3000}
        prev = {"counter_verified": True, "epoch": "ep1", "source": "d03", "radio_id": "r1", "observed_at": 2940, "mgmt_frames": 100}
        curr = {"counter_verified": True, "epoch": "ep1", "source": "d03", "radio_id": "r1", "observed_at": 3000, "mgmt_frames": 5000, "excessive_confirmed": True, "method": "indirect"}
        res = evaluate_rf08(prev, curr, risk)
        self.assertEqual((res["code"], res["confidence"], res["client_attribution"]), ("RF08", "low", "none"))

        # Unverified counter -> withheld.
        self.assertEqual(evaluate_rf08(prev, dict(curr, counter_verified=False), risk)["withhold_reason"], "unverified_management_counter")
        # Counter reset/decrease -> withheld.
        dec = evaluate_rf08(prev, dict(curr, mgmt_frames=50), risk)
        self.assertEqual((dec["code"], dec["withhold_reason"]), ("UNKNOWN", "counter_reset_or_decrease"))

    def test_ap01_d03_radio_errors_vs_anchor_only(self):
        risk = {"status": "PERSISTENT", "observed_at": 4000, "radio_id": "site:ap1:0"}
        obs = {
            "radio_id": "site:ap1:0",
            "observed_at": 4010,
            "counter_boundary_hint": "reported_reset_increase",
            "tx_timeout_delta": 12,
            "field_validated": False,
        }
        res = evaluate_ap01(obs, risk)
        self.assertEqual((res["code"], res["confidence"]), ("AP01", "low"))
        self.assertIn("d03_reported_reset_increase", res["basis"])

        # AP identity/anchor alone with no Radio error evidence must stay UNKNOWN.
        no_err = evaluate_ap01({"radio_id": "site:ap1:0", "observed_at": 4010}, risk)
        self.assertEqual((no_err["code"], no_err["withhold_reason"]), ("UNKNOWN", "missing_radio_error_evidence"))
        # Different radio_id must stay UNKNOWN.
        wrong_radio = evaluate_ap01(dict(obs, radio_id="site:ap2:0"), risk)
        self.assertEqual((wrong_radio["code"], wrong_radio["withhold_reason"]), ("UNKNOWN", "radio_identity_mismatch"))

    def test_combine_candidates_into_report_summary_html_csv(self):
        risk = {"status": "PERSISTENT", "observed_at": 4000, "radio_id": "site:ap1:0"}
        rf01 = evaluate_rf01({
            "epoch_valid": True, "source_conflict": False, "observed_at": 4005,
            "overlap_ratio": 0.9, "airtime_method": "estimated", "field_validated": True, "airtime_percent": 50.0,
        }, _peers(2), risk)
        ap01 = evaluate_ap01({
            "radio_id": "site:ap1:0", "observed_at": 4005, "counter_boundary_hint": "reported_reset_increase",
        }, risk)
        combined = combine_candidates([rf01, ap01])
        self.assertTrue(combined["compound"])
        self.assertEqual(combined["distinct_codes"], ["AP01", "RF01"])
        detail = {
            "incident_id": "b" * 32, "ap_name": "AP-01", "controller": "w1", "band": "5GHz",
            "state": "PERSISTENT", "revision": 1, "first_at": 3800, "last_at": 4005, "ended_at": None,
            "evidence": {"observed_at": 4005, "utilization": 85, "interference": 10, "noise": -90,
                         "quality_score": 40, "candidates": combined["candidates"]},
            "reviews": [], "timeline": [], "prior_resolved_observation": None,
            "repeat_observation_assessed": True, "repeat_observation": None,
        }
        text = summary(detail)
        self.assertIn("단말 과점유/고부하", text)
        self.assertIn("AP Radio 이상", text)
        self.assertIn("복합 원인 후보 관측 : AP01, RF01", text)
        self.assertIn("AP01", incident_html(detail).decode("utf-8"))
        self.assertIn("RF01,AP01", incident_csv(detail).decode("utf-8-sig"))


if __name__ == "__main__":
    unittest.main()
