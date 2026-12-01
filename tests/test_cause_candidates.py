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


def _peers(impacted=2):
    return [
        {"active": True, "comparable": True, "health_drop_pp": 22, "retry_increase_pp": 5}
        for _ in range(impacted)
    ]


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

        # Estimated max confidence is medium; indirect max confidence is low.
        self.assertEqual(evaluate_rf01(dict(base, airtime_method="estimated"), _peers(2), risk)["confidence"], "medium")
        self.assertEqual(evaluate_rf01(dict(base, airtime_method="indirect"), _peers(2), risk)["confidence"], "low")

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

            # Reports generated from real reopened DB detail carry approved Korean labels & compound notice.
            final_detail = reopened_inc.detail(ident)
            text = summary(final_detail)
            html_out = incident_html(final_detail).decode("utf-8")
            csv_out = incident_csv(final_detail).decode("utf-8-sig")
            for label in ("단말 과점유/고부하", "관리 프레임 과다", "AP Radio 이상"):
                self.assertIn(label, text)
                self.assertIn(label, html_out)
            self.assertIn("복합 원인 후보 관측 : AP01, RF01, RF04, RF08", text)
            self.assertIn("AP01,RF01,RF04,RF08", csv_out)


if __name__ == "__main__":
    unittest.main()
