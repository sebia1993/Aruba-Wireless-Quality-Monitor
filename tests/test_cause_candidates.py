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
        self.assertEqual(codes, {"AP01", "AP02", "RF01", "RF03", "RF04", "RF05", "RF08"})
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
        self.assertEqual(evaluate_rf07(clear_rf07, risk0)["code"], "RF07")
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
        self.assertEqual((res_rf05["code"], res_rf05["withhold_reason"]), ("UNKNOWN", "explained_by_wifi_neighbors"))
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
        """FINAL-03: service_runtime.build_cause_input_provider, measured/estimated/indirect Airtime, Counter Reset, bypass guard, expiry/revocation E2E."""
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
        from awqm.service_runtime import build_cause_input_provider
        from awqm.worker import ControllerWorker
        from test_live_ap_ports import AP, HEADER as PORT_HEADER, KEY, MAC, Session, approval, radio_approval
        from test_radio_stats import FIXTURE as STATS_FIXTURE

        def epoch_pair(start, end, v0, v1, unit, scope="whole_interval", *, src1="w1", gen1="g1"):
            base = {
                "generator_kind": "ap", "generator_id": MAC, "target_id": "sta-1",
                "session_id": "sess-1", "configuration_id": "cfg-1", "source_id": "w1",
                "generation_id": "g1", "metric_id": f"m-{unit}", "unit": unit,
                "scope": scope, "counter_width_bits": 64, "uac_id": "w1",
            }
            return {
                "version": 1, "model": EPOCH_MODEL,
                "previous": {**base, "at": start, "value": v0},
                "current": {**base, "source_id": src1, "generation_id": gen1, "at": end, "value": v1},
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
                        if m == "measured_full":
                            return {
                                "rf01": {
                                    "kind": "measured",
                                    "counter_manifest": {
                                        "version": 2, "model": PHYSICAL_COUNTER_MODEL,
                                        "counter_pair": epoch_pair(1270, 1330, 0, 30_000_000, "us"),  # 50% of 60s
                                        "checks": {k: True for k in COUNTER_CHECKS},
                                    },
                                    "active_traffic": True, "overlap_ratio": 0.92, "peers": _peers(2),
                                },
                                "rf07": {"overlap_ratio": 0.90, "evidence_method": "indirect"},
                                "rf08": {
                                    "counter_pair": epoch_pair(1270, 1330, 100, 8100, "frames"),
                                    "overlap_ratio": 0.90, "excessive_confirmed": True, "method": "indirect",
                                },
                                "ap01": {
                                    "reset_pair": epoch_pair(1270, 1330, 1, 3, "events"),
                                    "tx_timeout_pair": epoch_pair(1270, 1330, 10, 25, "events"),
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
                                        "counter_pair": epoch_pair(1270, 1330, 0, 30_000_000, "bytes"),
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
                                    "counter_pair": epoch_pair(1270, 1330, 10, 200, "frames"),
                                    "airtime_percent": 45.0,
                                    "active_traffic": True, "overlap_ratio": 0.90, "peers": _peers(2),
                                },
                            }
                        if m == "reset_and_source_change":
                            return {
                                "rf01": {
                                    "kind": "measured",
                                    "counter_manifest": {
                                        "version": 2, "model": PHYSICAL_COUNTER_MODEL,
                                        # Counter Reset (decrease: 500 -> 100)
                                        "counter_pair": epoch_pair(1270, 1330, 500, 100, "us"),
                                        "checks": {k: True for k in COUNTER_CHECKS},
                                    },
                                    "active_traffic": True, "overlap_ratio": 0.92, "peers": _peers(2),
                                },
                                "rf08": {
                                    # Counter Reset (decrease)
                                    "counter_pair": epoch_pair(1270, 1330, 5000, 100, "frames"),
                                    "overlap_ratio": 0.90, "excessive_confirmed": True, "method": "indirect",
                                },
                                "ap01": {
                                    # Source changed mid-interval (src1="w2")
                                    "reset_pair": epoch_pair(1270, 1330, 1, 3, "events", src1="w2"),
                                    "overlap_ratio": 0.95, "evidence_method": "estimated",
                                },
                            }
                        return {}

                    provider = build_cause_input_provider(cfg, rad_app, measurement_source=measurement_source, now=1000)
                    self.assertIsNotNone(provider)
                    # Demo/simulation mode MUST reject AttestedCauseInputProvider.
                    demo_store = Store(root / "demo-store", mode="demo")
                    with self.assertRaises(ValueError):
                        Engine([w], demo_store, site="fixture", simulation=True, normalized_cause_inputs=provider)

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
                        # First verify unknown port oper & non-uplink port down are NEVER treated as AP02 oper_down.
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


if __name__ == "__main__":
    unittest.main()
