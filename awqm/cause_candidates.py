"""Approved v1.0 cause candidate evaluators (RF01, RF02, RF08, AP01) and combination helper.

Implements the initial correlation policy from AWQM Final Development Specification
§6.2 and §6.3 without fabricating unverified field semantics:
- Pre-incident baseline: 5-15 min, post-recovery: 5 min
- Observation time alignment target: <= 30s
- Counter interval overlap: >= 80% (0.80)
- Comparable active peer clients: >= 2
- Peer impact threshold: Health drop >= 20%p or Retry increase >= 15%p
- Confidence caps: estimated <= medium, indirect <= low
- Unvalidated field meaning, epoch/source mismatch, reset/decrease, or window
  mismatch always withhold into UNKNOWN with an explicit withhold_reason.
"""
from dataclasses import dataclass, field
import hashlib
import json
import time
from types import SimpleNamespace

from .airtime_contract import (
    COUNTER_CHECKS,
    ESTIMATE_CHECKS,
    PHYSICAL_COUNTER_MODEL,
    PHYSICAL_ESTIMATE_MODEL,
    estimated_transmission,
    inspect_counter_pair,
)
from .aos8 import ParseError
from .ap_detail_target import binding_from_physical_id
from .collector import AP, MAC
from .counter_epoch import CHECKS as EPOCH_CHECKS, MODEL as EPOCH_MODEL, inspect_epoch_pair
from .manual_jobs import bind_ap
from .service_config import safe_path

CAUSE_LABELS = {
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

MAX_TIME_DIFF_SECONDS = 30
MIN_OVERLAP_RATIO = 0.80
MIN_COMPARABLE_PEERS = 2
MIN_HEALTH_DROP_PP = 20
MIN_RETRY_INCREASE_PP = 15

CONFIDENCE_RANK = {"low": 1, "medium": 2, "high": 3}


def _cap_confidence(level, method):
    cap = {"measured": "high", "estimated": "medium", "indirect": "low"}.get(method, "low")
    return level if CONFIDENCE_RANK[level] <= CONFIDENCE_RANK[cap] else cap


def _withheld(reason, *, target_code=None, basis=(), contrary=(), method="unknown", source="unverified"):
    return {
        "code": "UNKNOWN",
        "label": CAUSE_LABELS["UNKNOWN"],
        "evaluated_for": target_code,
        "confidence": "low",
        "method": method,
        "source": source,
        "withhold_reason": reason,
        "basis": list(basis),
        "contrary_evidence": list(contrary),
        "limit": f"Withheld ({reason}); service impact unverified",
        "service_impact": "unverified",
    }


def _check_window(obs_at, risk_at, overlap_ratio):
    if (type(obs_at) is not int or type(risk_at) is not int
            or type(overlap_ratio) not in (float, int) or not 0 <= overlap_ratio <= 1):
        return "missing_time_or_window"
    if abs(obs_at - risk_at) > MAX_TIME_DIFF_SECONDS:
        return "time_alignment_exceeded"
    if overlap_ratio < MIN_OVERLAP_RATIO:
        return "counter_overlap_below_80pct"
    return None


def _peer_impact(peers):
    comparable = [p for p in (peers or ()) if isinstance(p, dict) and p.get("active") is True and p.get("comparable") is True]
    if len(comparable) < MIN_COMPARABLE_PEERS:
        return False, len(comparable), 0
    impacted = 0
    for p in comparable:
        h_drop = p.get("health_drop_pp")
        r_inc = p.get("retry_increase_pp")
        if (type(h_drop) in (int, float) and MIN_HEALTH_DROP_PP <= h_drop <= 100) or (
            type(r_inc) in (int, float) and MIN_RETRY_INCREASE_PP <= r_inc <= 100
        ):
            impacted += 1
    return impacted >= MIN_COMPARABLE_PEERS, len(comparable), impacted


def evaluate_rf01(target, peers, radio_risk):
    """RF01 = 단말 과점유/고부하 (measured/estimated numeric Airtime vs qualitative indirect candidate)."""
    if not isinstance(target, dict) or not isinstance(radio_risk, dict):
        return _withheld("missing_input", target_code="RF01")
    if radio_risk.get("status") not in ("DETECTED", "PERSISTENT"):
        return _withheld("radio_not_in_risk", target_code="RF01")
    if not target.get("radio_id") or target["radio_id"] != radio_risk.get("radio_id"):
        return _withheld("radio_identity_mismatch", target_code="RF01")
    source = str(target.get("source") or "unverified")
    if target.get("approval_valid") is False:
        return _withheld("approval_expired_or_revoked", target_code="RF01", source=source)
    if target.get("epoch_valid") is not True or target.get("source_conflict") is True:
        return _withheld("epoch_or_source_mismatch", target_code="RF01", source=source)
    method = target.get("airtime_method")
    if method == "indirect":
        # Airtime C (indirect): qualitative candidate only; never produce or emit numeric Airtime.
        if target.get("active_traffic") is not True:
            return _withheld("inactive_or_contradictory_traffic", target_code="RF01",
                             method="indirect", source=source, contrary=["inactive_traffic"])
        if target.get("field_validated") is not True:
            return _withheld("unvalidated_airtime_semantics", target_code="RF01",
                             method="indirect", source=source)
        cohort_reason = target.get("indirect_cohort_reason")
        if cohort_reason == "unaligned_comparison_window":
            return _withheld("unaligned_indirect_comparison_cohort", target_code="RF01",
                             method="indirect", source=source)
        impacted_ok, comp_count, imp_count = _peer_impact(peers)
        if cohort_reason == "insufficient_comparable_peers" or not impacted_ok:
            return _withheld("insufficient_peer_impact", target_code="RF01",
                             method="indirect", source=source,
                             contrary=[f"comparable_peers={comp_count},impacted={imp_count}"])
        if target.get("indirect_cohort_aligned") is False:
            return _withheld("unaligned_indirect_comparison_cohort", target_code="RF01",
                             method="indirect", source=source)
        win_err = _check_window(target.get("observed_at"), radio_risk.get("observed_at"), target.get("overlap_ratio"))
        if win_err:
            return _withheld(win_err, target_code="RF01", method="indirect", source=source)
        if target.get("indirect_cohort_aligned") is not True:
            return _withheld("unaligned_indirect_comparison_cohort", target_code="RF01",
                             method="indirect", source=source)
        if target.get("indirect_evidence_confirmed") is not True:
            frame_share = target.get("indirect_frame_share")
            if type(frame_share) in (int, float) and 0 <= frame_share <= 100:
                contrary = [f"indirect_frame_share={round(float(frame_share), 1)}pct_not_airtime"]
            else:
                contrary = ["indirect_activity_not_confirmed"]
            return _withheld("insufficient_indirect_activity_evidence", target_code="RF01",
                             method="indirect", source=source, contrary=contrary)
        basis = ["indirect_qualitative_activity", "active_traffic"]
        if target.get("indirect_dominant_tx") is True:
            basis.append("aligned_cohort_dominant_tx_frames")
        basis.append(f"aligned_peers_impacted={imp_count}/{comp_count}")
        return {
            "code": "RF01",
            "label": CAUSE_LABELS["RF01"],
            "confidence": _cap_confidence("low", "indirect"),
            "method": "indirect",
            "source": str(target.get("source") or "attested-indirect-activity"),
            "withhold_reason": None,
            "basis": basis,
            "contrary_evidence": [],
            "limit": "Qualitative indirect candidate (no numeric Airtime; aligned cohort only); service impact unverified",
            "service_impact": "unverified",
        }

    # Airtime A/B (measured/estimated): preserve strict numeric Airtime/transmission-estimate contracts.
    win_err = _check_window(target.get("observed_at"), radio_risk.get("observed_at"), target.get("overlap_ratio"))
    if win_err:
        return _withheld(win_err, target_code="RF01", source=source)
    if target.get("active_traffic") is not True:
        return _withheld("inactive_or_contradictory_traffic", target_code="RF01",
                         source=source, contrary=["inactive_traffic"])
    if method not in ("measured", "estimated") or target.get("field_validated") is not True:
        return _withheld("unvalidated_airtime_semantics", target_code="RF01",
                         method=str(method or "unknown"), source=source)
    share = target.get("airtime_percent")
    if type(share) not in (int, float) or not 0 <= share <= 100:
        return _withheld("missing_airtime_value", target_code="RF01", method=method, source=source)
    impacted_ok, comp_count, imp_count = _peer_impact(peers)
    if not impacted_ok:
        return _withheld("insufficient_peer_impact", target_code="RF01", method=method,
                         source=source, contrary=[f"comparable_peers={comp_count},impacted={imp_count}"])
    if share < 30:
        return _withheld("below_occupancy_candidate_floor", target_code="RF01", method=method,
                         source=source, contrary=[f"airtime_percent={share}"])
    conf = _cap_confidence("high" if radio_risk.get("status") == "PERSISTENT" else "medium", method)
    return {
        "code": "RF01",
        "label": CAUSE_LABELS["RF01"],
        "confidence": conf,
        "method": method,
        "source": str(target.get("source") or "attested"),
        "withhold_reason": None,
        "basis": [f"airtime_{method}", "active_traffic", f"impacted_peers={imp_count}/{comp_count}"],
        "contrary_evidence": [],
        "limit": f"Normalized {method} occupancy candidate; service impact unverified",
        "service_impact": "unverified",
    }


def evaluate_rf02(target, peers, radio_risk):
    """RF02 = 저속 단말 영향 (sustained low rate + active traffic + occupancy/indirect + peer impact)."""
    if not isinstance(target, dict) or not isinstance(radio_risk, dict):
        return _withheld("missing_input", target_code="RF02")
    if radio_risk.get("status") not in ("DETECTED", "PERSISTENT"):
        return _withheld("radio_not_in_risk", target_code="RF02")
    if not target.get("radio_id") or target["radio_id"] != radio_risk.get("radio_id"):
        return _withheld("radio_identity_mismatch", target_code="RF02")
    source = str(target.get("source") or "unverified")
    if target.get("approval_valid") is False:
        return _withheld("approval_expired_or_revoked", target_code="RF02", source=source)
    if target.get("epoch_valid") is not True or target.get("source_conflict") is True:
        return _withheld("epoch_or_source_mismatch", target_code="RF02", source=source)
    method = target.get("evidence_method")
    if method == "indirect":
        if target.get("sustained_low_rate") is not True:
            return _withheld("no_sustained_low_rate", target_code="RF02", method="indirect", source=source)
        # Idle low-rate clients must NEVER be flagged as RF02.
        if target.get("active_traffic") is not True:
            return _withheld("idle_low_rate_client", target_code="RF02", method="indirect", source=source,
                             contrary=["low_rate_without_active_traffic"])
        cohort_reason = target.get("indirect_cohort_reason")
        if cohort_reason == "unaligned_comparison_window":
            return _withheld("unaligned_indirect_comparison_cohort", target_code="RF02",
                             method="indirect", source=source)
        impacted_ok, comp_count, imp_count = _peer_impact(peers)
        if cohort_reason == "insufficient_comparable_peers" or not impacted_ok:
            return _withheld("insufficient_peer_impact", target_code="RF02",
                             method="indirect", source=source,
                             contrary=[f"comparable_peers={comp_count},impacted={imp_count}"])
        if target.get("indirect_cohort_aligned") is False:
            return _withheld("unaligned_indirect_comparison_cohort", target_code="RF02",
                             method="indirect", source=source)
        win_err = _check_window(target.get("observed_at"), radio_risk.get("observed_at"), target.get("overlap_ratio"))
        if win_err:
            return _withheld(win_err, target_code="RF02", method="indirect", source=source)
        if target.get("occupancy_or_indirect_confirmed") is not True:
            frame_share = target.get("indirect_frame_share")
            contrary = (
                [f"indirect_frame_share={round(float(frame_share), 1)}pct_not_airtime"]
                if type(frame_share) in (int, float) and 0 <= frame_share <= 100
                else []
            )
            return _withheld("missing_occupancy_or_indirect_evidence", target_code="RF02",
                             method="indirect", source=source, contrary=contrary)
        return {
            "code": "RF02",
            "label": CAUSE_LABELS["RF02"],
            "confidence": _cap_confidence("medium", "indirect"),
            "method": "indirect",
            "source": str(target.get("source") or "attested-rf02"),
            "withhold_reason": None,
            "basis": ["sustained_low_rate", "active_traffic", "indirect_qualitative_activity",
                      f"aligned_peers_impacted={imp_count}/{comp_count}"],
            "contrary_evidence": [],
            "limit": "Qualitative indirect low-rate candidate (no numeric Airtime; aligned cohort only); service impact unverified",
            "service_impact": "unverified",
        }

    win_err = _check_window(target.get("observed_at"), radio_risk.get("observed_at"), target.get("overlap_ratio"))
    if win_err:
        return _withheld(win_err, target_code="RF02", source=source)
    if target.get("sustained_low_rate") is not True:
        return _withheld("no_sustained_low_rate", target_code="RF02", source=source)
    # Idle low-rate clients must NEVER be flagged as RF02.
    if target.get("active_traffic") is not True:
        return _withheld("idle_low_rate_client", target_code="RF02", source=source,
                         contrary=["low_rate_without_active_traffic"])
    if method not in ("measured", "estimated") or target.get("occupancy_or_indirect_confirmed") is not True:
        return _withheld("missing_occupancy_or_indirect_evidence", target_code="RF02",
                         method=str(method or "unknown"), source=source)
    impacted_ok, comp_count, imp_count = _peer_impact(peers)
    if not impacted_ok:
        return _withheld("insufficient_peer_impact", target_code="RF02", method=method, source=source,
                         contrary=[f"comparable_peers={comp_count},impacted={imp_count}"])
    conf = _cap_confidence("medium", method)
    return {
        "code": "RF02",
        "label": CAUSE_LABELS["RF02"],
        "confidence": conf,
        "method": method,
        "source": str(target.get("source") or "attested"),
        "withhold_reason": None,
        "basis": ["sustained_low_rate", "active_traffic", f"impacted_peers={imp_count}/{comp_count}"],
        "contrary_evidence": [],
        "limit": f"Normalized {method} low-rate candidate; service impact unverified",
        "service_impact": "unverified",
    }


def evaluate_rf08(mgmt_prev, mgmt_curr, radio_risk):
    """RF08 = 관리 프레임 과다 (verified management frame delta + same Radio + epoch; no client attribution)."""
    if isinstance(mgmt_curr, dict) and mgmt_curr.get("approval_valid") is False:
        return _withheld("approval_expired_or_revoked", target_code="RF08",
                         source=str(mgmt_curr.get("source") or "unverified"))
    if not isinstance(mgmt_prev, dict) or not isinstance(mgmt_curr, dict) or not isinstance(radio_risk, dict):
        return _withheld("missing_input", target_code="RF08")
    if mgmt_prev.get("approval_valid") is False:
        return _withheld("approval_expired_or_revoked", target_code="RF08")
    if radio_risk.get("status") not in ("DETECTED", "PERSISTENT"):
        return _withheld("radio_not_in_risk", target_code="RF08")
    risk_radio = radio_risk.get("radio_id")
    if (not risk_radio or not mgmt_prev.get("radio_id") or not mgmt_curr.get("radio_id")
            or mgmt_prev.get("radio_id") != mgmt_curr.get("radio_id")
            or mgmt_curr.get("radio_id") != risk_radio):
        return _withheld("radio_identity_mismatch", target_code="RF08")
    if mgmt_curr.get("counter_reset_or_decrease") is True:
        evidence = ("reported_reset_increase" if mgmt_curr.get("counter_boundary_hint") == "reported_reset_increase"
                    else "counter_decreased")
        return _withheld("counter_reset_or_decrease", target_code="RF08",
                         source=str(mgmt_curr.get("source") or "unverified"),
                         contrary=[evidence])
    if mgmt_prev.get("counter_verified") is not True or mgmt_curr.get("counter_verified") is not True:
        return _withheld("unverified_management_counter", target_code="RF08",
                         source=str(mgmt_curr.get("source") or "unverified"))
    if (mgmt_prev.get("epoch") != mgmt_curr.get("epoch") or not mgmt_curr.get("epoch")
            or not mgmt_curr.get("source") or mgmt_prev.get("source") != mgmt_curr.get("source")):
        return _withheld("epoch_or_source_mismatch", target_code="RF08")
    t0, t1 = mgmt_prev.get("observed_at"), mgmt_curr.get("observed_at")
    if type(t0) is not int or type(t1) is not int or t1 <= t0:
        return _withheld("invalid_observation_interval", target_code="RF08")
    win_err = _check_window(t1, radio_risk.get("observed_at"), mgmt_curr.get("overlap_ratio"))
    if win_err:
        return _withheld(win_err, target_code="RF08")
    c0, c1 = mgmt_prev.get("mgmt_frames"), mgmt_curr.get("mgmt_frames")
    if type(c0) is not int or type(c1) is not int or c0 < 0 or c1 < 0:
        return _withheld("missing_management_counter", target_code="RF08")
    if c1 < c0:
        return _withheld("counter_reset_or_decrease", target_code="RF08",
                         contrary=["counter_decreased"])
    delta = c1 - c0
    if delta == 0 or mgmt_curr.get("excessive_confirmed") is not True:
        return _withheld("no_excessive_management_frames", target_code="RF08")
    method = mgmt_curr.get("method", "indirect")
    if method not in ("estimated", "indirect"):
        method = "indirect"
    return {
        "code": "RF08",
        "label": CAUSE_LABELS["RF08"],
        "confidence": _cap_confidence("medium", method),
        "method": method,
        "source": str(mgmt_curr.get("source") or "attested"),
        "withhold_reason": None,
        "basis": [f"verified_mgmt_delta={delta}", f"window_s={t1 - t0}"],
        "contrary_evidence": [],
        "client_attribution": "none",
        "limit": "No client attribution; verified management frame delta only; service impact unverified",
        "service_impact": "unverified",
    }


def evaluate_ap01(radio_stats_obs, radio_risk):
    """AP01 = AP Radio 이상 (same-Radio verified D03 Reset/Tx Timeout/Drop/CRC aligned with quality risk)."""
    if not isinstance(radio_stats_obs, dict) or not isinstance(radio_risk, dict):
        return _withheld("missing_input", target_code="AP01")
    if radio_risk.get("status") not in ("DETECTED", "PERSISTENT"):
        return _withheld("radio_not_in_risk", target_code="AP01")
    if not radio_stats_obs.get("radio_id") or radio_stats_obs.get("radio_id") != radio_risk.get("radio_id"):
        return _withheld("radio_identity_mismatch", target_code="AP01")
    if radio_stats_obs.get("approval_valid") is False:
        return _withheld("approval_expired_or_revoked", target_code="AP01",
                         source=str(radio_stats_obs.get("source") or "d03-radio-stats"))
    if (radio_stats_obs.get("epoch_valid") is not True
            or radio_stats_obs.get("counter_epoch_verified") is not True
            or radio_stats_obs.get("source_conflict") is True):
        return _withheld("epoch_or_source_unverified", target_code="AP01",
                         source=str(radio_stats_obs.get("source") or "d03-radio-stats"))
    if radio_stats_obs.get("field_validated") is not True:
        return _withheld("unvalidated_radio_stats_semantics", target_code="AP01",
                         source=str(radio_stats_obs.get("source") or "d03-radio-stats"))
    win_err = _check_window(radio_stats_obs.get("observed_at"), radio_risk.get("observed_at"),
                            radio_stats_obs.get("overlap_ratio"))
    if win_err:
        return _withheld(win_err, target_code="AP01",
                         source=str(radio_stats_obs.get("source") or "d03-radio-stats"))
    basis = []
    if type(radio_stats_obs.get("reset_delta")) is int and radio_stats_obs["reset_delta"] > 0:
        basis.append(f"d03_reset_delta={radio_stats_obs['reset_delta']}")
    if type(radio_stats_obs.get("tx_timeout_delta")) is int and radio_stats_obs["tx_timeout_delta"] > 0:
        basis.append(f"d03_tx_timeout_delta={radio_stats_obs['tx_timeout_delta']}")
    if type(radio_stats_obs.get("drop_delta")) is int and radio_stats_obs["drop_delta"] > 0:
        basis.append(f"d03_drop_delta={radio_stats_obs['drop_delta']}")
    if type(radio_stats_obs.get("rx_crc_delta")) is int and radio_stats_obs["rx_crc_delta"] > 0:
        basis.append(f"d03_rx_crc_delta={radio_stats_obs['rx_crc_delta']}")
    if not basis:
        return _withheld("missing_radio_error_evidence", target_code="AP01",
                         source=str(radio_stats_obs.get("source") or "d03-radio-stats"))
    method = radio_stats_obs.get("evidence_method", "estimated")
    if method not in ("estimated", "indirect"):
        method = "indirect"
    return {
        "code": "AP01",
        "label": CAUSE_LABELS["AP01"],
        "confidence": _cap_confidence("medium", method),
        "method": method,
        "source": str(radio_stats_obs.get("source") or "d03-radio-stats"),
        "withhold_reason": None,
        "basis": basis,
        "contrary_evidence": [],
        "limit": "Same-Radio D03 error alignment only; hardware fault and service impact unverified",
        "service_impact": "unverified",
    }


def evaluate_rf07(rf_obs, radio_risk):
    """RF07 = 외부 RF 간섭 의심 (suspected external RF interference; never confirms non-Wi-Fi source)."""
    if not isinstance(rf_obs, dict) or not isinstance(radio_risk, dict):
        return _withheld("missing_input", target_code="RF07")
    if radio_risk.get("status") not in ("DETECTED", "PERSISTENT"):
        return _withheld("radio_not_in_risk", target_code="RF07")
    if not rf_obs.get("radio_id") or rf_obs.get("radio_id") != radio_risk.get("radio_id"):
        return _withheld("radio_identity_mismatch", target_code="RF07")
    source = str(rf_obs.get("source") or "unverified")
    if rf_obs.get("approval_valid") is False:
        return _withheld("approval_expired_or_revoked", target_code="RF07", source=source)
    if rf_obs.get("epoch_valid") is not True or rf_obs.get("source_conflict") is True:
        return _withheld("epoch_or_source_mismatch", target_code="RF07", source=source)
    interference = rf_obs.get("interference")
    noise = rf_obs.get("noise")
    basis = []
    if type(interference) in (int, float) and 30 <= interference <= 100:
        basis.append("interference_at_or_above_30")
    if type(noise) in (int, float) and -80 < noise <= 0:
        basis.append("noise_above_minus_80")
    if not basis:
        return _withheld("no_interference_or_noise_anomaly", target_code="RF07", source=source)
    explained = rf_obs.get("wifi_neighbor_explained")
    if explained is True:
        return _withheld("explained_by_wifi_neighbors", target_code="RF07",
                         source=source, contrary=["wifi_neighbor_contention_present"])
    if rf_obs.get("neighbor_state") == "context_mismatch":
        return _withheld("neighbor_context_mismatch", target_code="RF07", source=source)
    if rf_obs.get("neighbor_state") == "expired_or_stale":
        return _withheld("neighbor_observation_expired", target_code="RF07", source=source)
    if rf_obs.get("neighbor_checked") is not True:
        return _withheld("neighbor_evidence_unverified", target_code="RF07", source=source)
    if rf_obs.get("neighbor_truncated") is True:
        return _withheld("neighbor_evidence_incomplete", target_code="RF07", source=source)
    # Missing or unclear wifi_neighbor_explained MUST NEVER be treated as "no contrary evidence".
    if explained is not False:
        return _withheld("neighbor_explanation_unclear", target_code="RF07", source=source)
    if rf_obs.get("field_validated") is not True:
        return _withheld("unvalidated_rf_semantics", target_code="RF07", source=source)
    win_err = _check_window(rf_obs.get("observed_at"), radio_risk.get("observed_at"),
                            rf_obs.get("overlap_ratio"))
    if win_err:
        return _withheld(win_err, target_code="RF07", source=source)
    basis.append("no_aligned_wifi_neighbor_explanation")
    if rf_obs.get("neighbor_state") == "observed_empty":
        basis.append("neighbor_scan_observed_empty")
    method = rf_obs.get("evidence_method", "indirect")
    if method not in ("estimated", "indirect"):
        method = "indirect"
    return {
        "code": "RF07",
        "label": CAUSE_LABELS["RF07"],
        "confidence": _cap_confidence("medium", method),
        "method": method,
        "source": str(rf_obs.get("source") or "attested-rf-observation"),
        "withhold_reason": None,
        "basis": basis,
        "contrary_evidence": [],
        "limit": "Suspected external RF interference only; non-Wi-Fi source unconfirmed and service impact unverified",
        "service_impact": "unverified",
    }


def evaluate_ap02(port_obs, radio_risk):
    """AP02 = AP 업링크 이상 (AP port observation only; switch-side CRC/errors never inferred)."""
    if not isinstance(port_obs, dict) or not isinstance(radio_risk, dict):
        return _withheld("missing_input", target_code="AP02")
    if radio_risk.get("status") not in ("DETECTED", "PERSISTENT"):
        return _withheld("radio_not_in_risk", target_code="AP02")
    if not port_obs.get("radio_id") or port_obs.get("radio_id") != radio_risk.get("radio_id"):
        return _withheld("radio_identity_mismatch", target_code="AP02")
    source = str(port_obs.get("source") or "d07-ap-port")
    if port_obs.get("approval_valid") is False:
        return _withheld("approval_expired_or_revoked", target_code="AP02", source=source)
    if port_obs.get("source_conflict") is True:
        return _withheld("epoch_or_source_mismatch", target_code="AP02", source=source)
    if port_obs.get("physical_uplink_verified") is not True or port_obs.get("field_validated") is not True:
        return _withheld("unvalidated_ap_port_semantics", target_code="AP02", source=source)
    if port_obs.get("epoch_valid") is not True:
        return _withheld("epoch_or_source_mismatch", target_code="AP02", source=source)
    win_err = _check_window(port_obs.get("observed_at"), radio_risk.get("observed_at"),
                            port_obs.get("overlap_ratio"))
    if win_err:
        return _withheld(win_err, target_code="AP02", source=source)
    basis = []
    if port_obs.get("oper_down") is True:
        basis.append("ap_port_oper_down")
    if port_obs.get("duplex_mismatch_or_half") is True:
        basis.append("ap_port_half_duplex")
    if port_obs.get("speed_degraded") is True:
        basis.append("ap_port_speed_degraded")
    if port_obs.get("counter_decrease") is True:
        basis.append("ap_port_counter_decrease")
    if not basis:
        return _withheld("no_ap_port_anomaly_observed", target_code="AP02", source=source)
    if port_obs.get("port_context_changed") is True:
        basis.append("ap_port_context_changed")
    method = port_obs.get("evidence_method", "indirect")
    if method not in ("estimated", "indirect"):
        method = "indirect"
    return {
        "code": "AP02",
        "label": CAUSE_LABELS["AP02"],
        "confidence": _cap_confidence("medium", method),
        "method": method,
        "source": source,
        "withhold_reason": None,
        "basis": basis,
        "contrary_evidence": [],
        "limit": "AP port observation only; switch-side CRC/link errors not inferred and service impact unverified",
        "service_impact": "unverified",
    }


def _physical_radio_identity(radio):
    """Extract canonical (ap_binding, physical_radio_id) strictly from physical ap_id/radio_id."""
    ap_id = getattr(radio, "ap_id", None)
    radio_id = getattr(radio, "radio_id", None)
    if not isinstance(ap_id, str) or not isinstance(radio_id, str):
        return None, None
    try:
        ap_binding = binding_from_physical_id(ap_id)
    except Exception:
        return None, None
    prefix = ap_id + ":"
    if not radio_id.startswith(prefix):
        return None, None
    suffix = radio_id[len(prefix):]
    if suffix not in ("0", "1", "2"):
        return None, None
    return ap_binding, int(suffix)


def _inspect_neighbor_view(radio, snapshot, neighbor_views, now, *, invalidation=None):
    """Validate LiveNeighbors.publish() view structure without fabricating overlap or absence."""
    nv = (neighbor_views or {}).get(radio.radio_id) if isinstance(neighbor_views, dict) else None
    required = {"radio_at", "context", "observed_at", "until", "truncated", "rows"}
    if not isinstance(nv, dict) or not required.issubset(nv):
        if invalidation == "expired_or_stale":
            return {"state": "expired_or_stale", "checked": False, "explained": None, "truncated": False}
        if invalidation == "context_mismatch":
            return {"state": "context_mismatch", "checked": False, "explained": None, "truncated": False}
        return {"state": "unobserved", "checked": False, "explained": None, "truncated": False}
    radio_at = nv["radio_at"]
    context = nv["context"]
    obs_at = nv["observed_at"]
    until = nv["until"]
    truncated = nv["truncated"]
    rows = nv["rows"]
    if type(truncated) is not bool or not isinstance(rows, list):
        return {"state": "unobserved", "checked": False, "explained": None, "truncated": False}
    if (type(radio_at) is not int or radio_at != radio.observed_at
            or snapshot is None or not isinstance(context, str)
            or not getattr(snapshot, "field_connection", None)
            or context != snapshot.field_connection):
        return {"state": "context_mismatch", "checked": False, "explained": None, "truncated": False}
    if (now is None or type(obs_at) is not int or type(until) is not int
            or now >= until or not 0 <= now - obs_at <= 180
            or abs(obs_at - radio.observed_at) > MAX_TIME_DIFF_SECONDS):
        return {"state": "expired_or_stale", "checked": False, "explained": None, "truncated": False}
    # Positive RF05/RF06 neighbor explanation takes precedence as explicit contrary evidence.
    if any(isinstance(row, dict) and row.get("candidate") in ("RF05", "RF06") for row in rows):
        return {"state": "observed_wifi_explained", "checked": True, "explained": True, "truncated": truncated}
    if truncated:
        return {"state": "observed_truncated", "checked": True, "explained": None, "truncated": True}
    if not rows:
        return {"state": "observed_empty", "checked": True, "explained": False, "truncated": False}
    if any(isinstance(row, dict) and row.get("reason") in ("stale_neighbor_evidence", "target_attestation_expired")
           for row in rows):
        return {"state": "expired_or_stale", "checked": False, "explained": None, "truncated": False}
    # Any unmapped, context-changed, congestion-ended, or non-disjoint Wi-Fi neighbor row
    # prevents claiming "no Wi-Fi neighbor explains the interference".
    for row in rows:
        if (not isinstance(row, dict) or row.get("relation") != "disjoint"
                or row.get("reason") in ("neighbor_not_mapped_or_attested", "target_context_changed",
                                         "target_congestion_not_current")):
            return {"state": "observed_ambiguous", "checked": True, "explained": None, "truncated": False}
    return {"state": "observed_disjoint", "checked": True, "explained": False, "truncated": False}


def _extract_validated_detail(radio, snapshot, detail_frame, worker, now_int):
    """Return exact validated (d03_obs, d07_obs) for this physical AP & Radio or (None, None)."""
    ap_binding, radio_num = _physical_radio_identity(radio)
    if ap_binding is None or radio_num is None or snapshot is None or now_int is None:
        return None, None
    if snapshot.controller != radio.controller or not snapshot.field_connection or not snapshot.field_tag:
        return None, None
    if now_int >= (snapshot.field_until or 0):
        return None, None
    max_radio = 360 if getattr(snapshot, "field_profile", "safe") == "safe" else 90
    if not 0 <= now_int - radio.observed_at <= max_radio:
        return None, None
    frame = detail_frame
    if frame is None and worker is not None and hasattr(worker, "validated_detail_frame"):
        frame = worker.validated_detail_frame(now_int, blocking=False)
    if (not isinstance(frame, dict)
            or frame.get("controller") != radio.controller
            or frame.get("connection") != snapshot.field_connection
            or frame.get("radio_tag") != snapshot.field_tag):
        return None, None

    d03_obs = None
    d03_map = frame.get("d03")
    if isinstance(d03_map, dict):
        cand = d03_map.get((radio.ap_name, ap_binding, radio_num))
        if (isinstance(cand, dict)
                and cand.get("ap_name") == radio.ap_name
                and cand.get("ap_binding") == ap_binding
                and cand.get("requested_radio") == radio_num
                and cand.get("connection") == snapshot.field_connection
                and cand.get("radio_tag") == snapshot.field_tag
                and type(cand.get("approved_until")) is int and now_int < cand["approved_until"]
                and type(cand.get("received_at")) is int and 0 <= now_int - cand["received_at"] <= 120):
            d03_obs = cand

    d07_obs = None
    d07_map = frame.get("d07")
    if isinstance(d07_map, dict):
        cand = d07_map.get((radio.ap_name, ap_binding))
        if (isinstance(cand, dict)
                and cand.get("ap_name") == radio.ap_name
                and cand.get("ap_binding") == ap_binding
                and cand.get("connection") == snapshot.field_connection
                and cand.get("radio_tag") == snapshot.field_tag
                and type(cand.get("approved_until")) is int and now_int < cand["approved_until"]
                and type(cand.get("received_at")) is int and 0 <= now_int - cand["received_at"] <= 120):
            d07_obs = cand

    return d03_obs, d07_obs


def normalize_collection_inputs(radio, quality, *, snapshot=None, worker=None, detail_frame=None,
                                neighbor_views=None, neighbor_invalidation=None, now=None, attested_inputs=None):
    """Adapt real collection outputs into the approved normalized cause contract.

    Reuses RadioStats/ApPorts context/freshness validation and LiveNeighbors.publish()
    structure. Never matches D03/D07 by AP name alone, never fabricates overlap_ratio
    or Counter Epoch, never treats unknown port state as Down, and never activates
    unverified field semantics.
    """
    out = {}
    if not isinstance(quality, dict) or quality.get("status") not in ("DETECTED", "PERSISTENT"):
        return out
    now_int = int(now) if now is not None else None

    # 1. RF07 adapter from live Radio metrics + validated LiveNeighbors.publish() view
    if getattr(radio, "valid", False) and (
        (isinstance(radio.interference, (int, float)) and not isinstance(radio.interference, bool) and radio.interference >= 30)
        or (isinstance(radio.noise, (int, float)) and not isinstance(radio.noise, bool) and radio.noise > -80)
    ):
        nb = _inspect_neighbor_view(radio, snapshot, neighbor_views, now_int, invalidation=neighbor_invalidation)
        out["rf07"] = {
            "radio_id": radio.radio_id,
            "observed_at": radio.observed_at,
            "overlap_ratio": None,  # Never fabricate 1.0 from neighbor scan presence alone
            "epoch_valid": bool(getattr(radio, "epoch", None)),
            "source_conflict": False,
            "field_validated": False,  # Field attestation required before live RF07 scoring
            "interference": radio.interference,
            "noise": radio.noise,
            "neighbor_state": nb["state"],
            "neighbor_checked": nb["checked"],
            "neighbor_truncated": nb["truncated"],
            "wifi_neighbor_explained": nb["explained"],
            "source": "live-rf-and-neighbors",
        }

    # 2. Validated D03/D07 observations (exact physical AP, exact Radio, same generation, fresh, approved)
    d03_obs, d07_obs = _extract_validated_detail(radio, snapshot, detail_frame, worker, now_int)
    if d03_obs is not None:
        out["ap01"] = {
            "radio_id": radio.radio_id,
            "requested_radio": d03_obs["requested_radio"],
            "observed_at": d03_obs["received_at"],
            "overlap_ratio": None,  # Sample time & counter epoch not yet field-verified
            "epoch_valid": False,
            "counter_epoch_verified": False,
            "source_conflict": False,
            "field_validated": False,
            "counter_boundary_hint": d03_obs.get("counter_boundary_hint", "not_assessed"),
            "source": "d03-radio-stats",
        }

    if d07_obs is not None:
        # Unconfirmed physical uplink ports MUST NOT be treated as uplink failures,
        # and unknown/missing port oper status MUST NEVER be interpreted as Down.
        out["ap02"] = {
            "radio_id": radio.radio_id,
            "observed_at": d07_obs["received_at"],
            "overlap_ratio": None,  # Sample time not yet field-verified
            "epoch_valid": False,
            "source_conflict": False,
            "physical_uplink_verified": False,
            "field_validated": False,
            "oper_down": False,
            "duplex_mismatch_or_half": False,
            "speed_degraded": False,
            "port_context_changed": False,
            "counter_decrease": False,
            "source": "d07-ap-port",
        }

    # 3. Overlay explicitly validated outputs resolved by AttestedCauseInputProvider
    if isinstance(attested_inputs, dict):
        for key in ("rf01", "rf02", "rf07", "rf08", "ap01", "ap02"):
            if key in attested_inputs and attested_inputs[key] is not None:
                out[key] = attested_inputs[key]
    return out


CAUSE_INPUT_CONTRACT = "aos8-normalized-cause-inputs-v1"
CAUSE_INPUT_DOMAIN_CHECKS = {
    "rf01_measured": frozenset((*COUNTER_CHECKS, *EPOCH_CHECKS,
                                "field_airtime_unit_verified", "field_physical_occupancy_verified")),
    "rf01_estimated": frozenset((*ESTIMATE_CHECKS, *EPOCH_CHECKS,
                                 "field_overhead_model_verified")),
    "rf01_indirect": frozenset(("field_indirect_occupancy_verified",
                                "peer_impact_baseline_verified", "observation_window_verified")),
    "rf02": frozenset(("field_low_rate_active_traffic_verified",
                       "occupancy_or_indirect_semantics_verified", "peer_impact_baseline_verified")),
    "rf07": frozenset(("field_rf_interference_semantics_verified",
                       "neighbor_completeness_verified", "observation_window_verified")),
    "rf08": frozenset((*EPOCH_CHECKS, "field_mgmt_counter_semantics_verified",
                       "excessive_threshold_verified")),
    "ap01": frozenset((*EPOCH_CHECKS, "field_d03_radio_stats_semantics_verified",
                       "d03_radio_binding_verified", "d03_sample_time_verified")),
    "ap02": frozenset(("field_d07_port_semantics_verified",
                       "d07_physical_uplink_verified", "d07_sample_time_verified")),
}

RF08_ALLOWED_COUNTERS = frozenset(("tx_mgmt_frames", "rx_mgmt_frames", "rx_total_mgmt_frames"))
AP01_PAIR_SPECS = (
    ("reset_delta", "reset_pair", frozenset(("events",)),
     frozenset(("radio_resets", "beacon_fail_resets", "tx_timeout_resets", "fatal_intr_resets"))),
    ("tx_timeout_delta", "tx_timeout_pair", frozenset(("events",)),
     frozenset(("tx_timeouts",))),
    ("drop_delta", "drop_pair", frozenset(("frames",)),
     frozenset(("tx_frames_dropped", "rx_frames_dropped"))),
    ("rx_crc_delta", "rx_crc_pair", frozenset(("frames", "events")),
     frozenset(("rx_crc_errors",))),
)
_CODE_TO_DOMAINS = {
    "RF01": ("rf01_measured", "rf01_estimated", "rf01_indirect"),
    "RF02": ("rf02",),
    "RF07": ("rf07",),
    "RF08": ("rf08",),
    "AP01": ("ap01",),
    "AP02": ("ap02",),
}


@dataclass(frozen=True)
class CauseInputApproval:
    controller: str
    radio_tag: str
    approved_at: int
    valid_until: int
    domains: frozenset
    uplink_ports: dict  # (ap_name, ap_binding) -> frozenset[int]
    tag: str = ""
    domain_params: dict = field(default_factory=dict)
    expected_uplink_speeds: dict = field(default_factory=dict)  # (ap_name, ap_binding, port) -> int Mbps

    def permits(self, radio_tag, domain, at, now):
        return (self.radio_tag == radio_tag and domain in self.domains
                and self.approved_at <= at <= now < self.valid_until)


def _port_speed_targets(entry, ports):
    """Resolve the legacy AP-wide default and explicit overrides for approved ports only."""
    def speed(value):
        if type(value) is not int or not 1 <= value <= 100_000:
            raise ValueError("invalid ap02 expected_speed_mbps")
        return value

    targets = {}
    if "expected_speed_mbps" in entry:
        targets = dict.fromkeys(ports, speed(entry["expected_speed_mbps"]))
    if "port_speed_targets" in entry:
        overrides = entry["port_speed_targets"]
        if not isinstance(overrides, list) or not 1 <= len(overrides) <= len(ports):
            raise ValueError("invalid ap02 port speed targets")
        seen = set()
        for override in overrides:
            if not isinstance(override, dict) or set(override) != {"port", "expected_speed_mbps"}:
                raise ValueError("invalid ap02 port speed target")
            port = override["port"]
            if type(port) is not int or port not in ports or port in seen:
                raise ValueError("unapproved or duplicate ap02 port speed target")
            seen.add(port)
            targets[port] = speed(override["expected_speed_mbps"])
    return targets


def _live_port_speed(row):
    if not row or row.get("admin") != "enabled" or row.get("oper") != "up":
        return None
    speed = row.get("speed_mbps")
    return speed if type(speed) is int and 1 <= speed <= 100_000 else None


def load_cause_input_approvals(cfg, radio_approvals, now=None):
    """Load optional ACL-protected normalized cause-input attestation manifest (default-off)."""
    path = safe_path(cfg.root, "config/cause-input-validation.json")
    if not path.exists():
        return {}
    if path.stat().st_size > 128000:
        raise ValueError("cause input approval too large")
    doc = json.loads(path.read_text(encoding="utf-8"))
    if doc == {"version": 1, "enabled": False}:
        return {}
    if (not isinstance(doc, dict)
            or set(doc) != {"version", "enabled", "site", "contract", "controllers"}
            or type(doc["version"]) is not int or doc["version"] != 1
            or doc["enabled"] is not True
            or doc["site"] != cfg.site
            or doc["contract"] != CAUSE_INPUT_CONTRACT):
        raise ValueError("invalid cause input approval manifest")
    now = int(time.time()) if now is None else int(now)
    rows = doc["controllers"]
    if not isinstance(rows, list) or not 1 <= len(rows) <= len(radio_approvals):
        raise ValueError("invalid cause input controllers")
    out = {}
    for row in rows:
        keys = {"controller", "radio_tag", "approved_at", "valid_until", "reviewed_by", "domains"}
        if not isinstance(row, dict) or set(row) != keys or type(row["controller"]) is not str:
            raise ValueError("invalid cause input controller entry")
        controller = row["controller"]
        radio = radio_approvals.get(controller)
        if not radio or controller in out or row["radio_tag"] != radio.tag:
            raise ValueError("exact Radio approval required")
        at, until = row["approved_at"], row["valid_until"]
        if (type(at) is not int or type(until) is not int
                or not radio.approved_at <= at <= now < until <= radio.valid_until):
            raise ValueError("invalid cause input approval lifetime")
        reviewer = row["reviewed_by"]
        if (type(reviewer) is not str or not 1 <= len(reviewer) <= 128
                or any(ord(c) < 32 or ord(c) == 127 for c in reviewer)):
            raise ValueError("local reviewer reference required")
        domains_raw = row["domains"]
        if (not isinstance(domains_raw, dict) or not domains_raw
                or not set(domains_raw).issubset(CAUSE_INPUT_DOMAIN_CHECKS)):
            raise ValueError("invalid cause input domains")
        approved_domains = set()
        uplink_ports = {}
        expected_uplink_speeds = {}
        domain_params = {}
        for domain, spec in domains_raw.items():
            if not isinstance(spec, dict) or "checks" not in spec:
                raise ValueError(f"invalid domain specification: {domain}")
            if domain == "ap02":
                allowed_keys = {"checks", "uplink_ports"}
                req_keys = {"checks", "uplink_ports"}
            elif domain == "rf08":
                allowed_keys = {"checks", "mgmt_counter", "excessive_frames_per_second"}
                req_keys = {"checks"}
            elif domain == "rf02":
                allowed_keys = {"checks", "low_rate_mbps"}
                req_keys = {"checks"}
            else:
                allowed_keys = {"checks"}
                req_keys = {"checks"}
            if not req_keys <= set(spec) <= allowed_keys:
                raise ValueError(f"invalid domain specification: {domain}")
            checks = spec["checks"]
            if (not isinstance(checks, dict)
                    or set(checks) != CAUSE_INPUT_DOMAIN_CHECKS[domain]
                    or any(v is not True for v in checks.values())):
                raise ValueError(f"all checks required for domain: {domain}")
            if domain == "rf08" and ("mgmt_counter" in spec or "excessive_frames_per_second" in spec):
                mc = spec.get("mgmt_counter")
                fps = spec.get("excessive_frames_per_second")
                if (mc not in RF08_ALLOWED_COUNTERS
                        or isinstance(fps, bool) or not isinstance(fps, (int, float))
                        or not 0 < fps <= 1_000_000):
                    raise ValueError("invalid rf08 attested parameters")
                domain_params["rf08"] = {"mgmt_counter": mc, "excessive_frames_per_second": float(fps)}
            if domain == "rf02" and "low_rate_mbps" in spec:
                lr = spec["low_rate_mbps"]
                if isinstance(lr, bool) or not isinstance(lr, (int, float)) or not 0 < lr <= 1000:
                    raise ValueError("invalid rf02 attested low_rate_mbps")
                domain_params["rf02"] = {"low_rate_mbps": float(lr)}
            if domain == "ap02":
                ports_list = spec["uplink_ports"]
                if not isinstance(ports_list, list) or not 1 <= len(ports_list) <= 20:
                    raise ValueError("explicit physical uplink port mapping required for ap02")
                for entry in ports_list:
                    if (not isinstance(entry, dict)
                            or not {"ap_name", "wired_mac", "ports"} <= set(entry) <= {
                                "ap_name", "wired_mac", "ports", "expected_speed_mbps", "port_speed_targets"}):
                        raise ValueError("invalid ap02 uplink port entry")
                    ap_name, wired_mac, ports = entry["ap_name"], entry["wired_mac"], entry["ports"]
                    if (type(ap_name) is not str or not AP.fullmatch(ap_name)
                            or type(wired_mac) is not str or not MAC.fullmatch(wired_mac)
                            or not isinstance(ports, list) or not 1 <= len(ports) <= 16
                            or any(type(p) is not int or not 0 <= p <= 128 for p in ports)):
                        raise ValueError("invalid ap02 uplink port target")
                    key = (ap_name, bind_ap(wired_mac))
                    if key in uplink_ports:
                        raise ValueError("duplicate ap02 uplink target")
                    uplink_ports[key] = frozenset(ports)
                    for port, speed in _port_speed_targets(entry, uplink_ports[key]).items():
                        expected_uplink_speeds[(*key, port)] = speed
            approved_domains.add(domain)
        tag = hashlib.sha256(
            json.dumps({"site": cfg.site, "contract": CAUSE_INPUT_CONTRACT, "record": row},
                       sort_keys=True, ensure_ascii=False).encode("utf-8")
        ).hexdigest()
        out[controller] = CauseInputApproval(
            controller=controller, radio_tag=radio.tag,
            approved_at=at, valid_until=until,
            domains=frozenset(approved_domains), uplink_ports=uplink_ports,
            tag=tag, domain_params=domain_params,
            expected_uplink_speeds=expected_uplink_speeds,
        )
    return out


def _as_json_str(value):
    if isinstance(value, str):
        return value
    if isinstance(value, dict):
        return json.dumps(value, ensure_ascii=False, separators=(",", ":"))
    return None


def _as_dict_obj(value):
    if isinstance(value, dict):
        return value
    if isinstance(value, str):
        try:
            parsed = json.loads(value)
        except (ValueError, RecursionError):
            return None
        return parsed if isinstance(parsed, dict) else None
    return None


def _interval_overlap_ratio(start, end, risk_first_at, risk_observed_at):
    """Compute real overlap fraction of [start, end] against active risk window [risk_first_at, risk_observed_at]."""
    if (type(start) is not int or type(end) is not int or end <= start
            or type(risk_first_at) is not int or type(risk_observed_at) is not int
            or risk_observed_at <= risk_first_at):
        return None
    covered = max(0, min(end, risk_observed_at) - max(start, risk_first_at))
    return covered / (end - start)


def _matches_physical_ap(generator_id, ap_binding):
    """Verify generator_id binds to this exact physical AP (opaque binding or matching wired MAC)."""
    if not isinstance(generator_id, str) or not ap_binding:
        return False
    if generator_id == ap_binding:
        return True
    if MAC.fullmatch(generator_id):
        try:
            return bind_ap(generator_id) == ap_binding
        except ValueError:
            return False
    return False


def _build_epoch_pair(*, generator_kind, generator_id, target_id, session_id, configuration_id,
                      source_id, generation_id, metric_id, unit, scope, uac_id,
                      start_at, end_at, start_value, end_value, width_bits=64):
    """Construct a canonical physical-counter-epoch-pair-v1 manifest from verified collector samples."""
    common = {
        "generator_kind": generator_kind,
        "generator_id": generator_id,
        "target_id": target_id,
        "session_id": session_id,
        "configuration_id": configuration_id,
        "source_id": source_id,
        "generation_id": generation_id,
        "metric_id": metric_id,
        "unit": unit,
        "scope": scope,
        "counter_width_bits": width_bits,
        "uac_id": uac_id,
    }
    return {
        "version": 1,
        "model": EPOCH_MODEL,
        "previous": {**common, "at": int(start_at), "value": int(start_value)},
        "current": {**common, "at": int(end_at), "value": int(end_value)},
        "checks": {k: True for k in EPOCH_CHECKS},
    }


def _validate_bound_epoch_pair(
    pair_raw, *, radio, snapshot, approval, now_int, ap_binding, radio_num,
    expected_generator_kinds, target_scope, expected_units, expected_metrics=None,
    expected_interval_end=None,
):
    """Reuse inspect_epoch_pair and enforce concrete physical/context/metric/interval binding.

    Returns (pair_result_or_None, bound_ok, reasons_tuple).
    """
    raw_str = _as_json_str(pair_raw)
    obj = _as_dict_obj(pair_raw)
    if raw_str is None or obj is None:
        return None, False, ("invalid_manifest",)
    try:
        pair = inspect_epoch_pair(raw_str)
    except (ParseError, ValueError, TypeError):
        return None, False, ("invalid_epoch_pair",)
    if pair["status"] != "conditional_delta":
        return pair, False, tuple(pair.get("boundary_reasons") or ("epoch_boundary",))
    prev = obj.get("previous")
    curr = obj.get("current")
    if not isinstance(prev, dict) or not isinstance(curr, dict):
        return pair, False, ("invalid_epoch_samples",)
    reasons = []
    if prev.get("generator_kind") not in expected_generator_kinds:
        reasons.append("generator_kind_mismatch")
    if not _matches_physical_ap(prev.get("generator_id"), ap_binding):
        reasons.append("generator_id_mismatch")
    target_id = prev.get("target_id")
    if target_scope == "radio":
        valid_targets = {radio.radio_id, f"{ap_binding}:radio:{radio_num}"}
        if target_id not in valid_targets:
            reasons.append("target_radio_mismatch")
    elif target_scope == "client":
        prefix = radio.radio_id + ":"
        if (not isinstance(target_id, str) or not target_id.startswith(prefix)
                or len(target_id) <= len(prefix)):
            reasons.append("target_client_radio_mismatch")
    else:
        reasons.append("unsupported_target_scope")
    if prev.get("source_id") != radio.controller or curr.get("source_id") != radio.controller:
        reasons.append("source_id_mismatch")
    if prev.get("generation_id") != snapshot.field_connection or curr.get("generation_id") != snapshot.field_connection:
        reasons.append("generation_id_mismatch")
    valid_configs = {snapshot.field_tag, f"{snapshot.field_tag}|{radio.epoch}"}
    if prev.get("configuration_id") not in valid_configs:
        reasons.append("configuration_id_mismatch")
    if pair.get("unit") not in expected_units:
        reasons.append("unit_mismatch")
    if expected_metrics is not None and prev.get("metric_id") not in expected_metrics:
        reasons.append("metric_id_mismatch")
    start_at, end_at = pair["interval_start"], pair["interval_end"]
    if not (approval.approved_at <= start_at < end_at <= now_int < approval.valid_until):
        reasons.append("approval_window_mismatch")
    if not (0 <= now_int - end_at <= 120):
        reasons.append("interval_stale")
    if abs(end_at - radio.observed_at) > MAX_TIME_DIFF_SECONDS:
        reasons.append("interval_radio_misaligned")
    if expected_interval_end is not None and end_at != expected_interval_end:
        reasons.append("interval_end_mismatch")
    return pair, (not reasons), tuple(reasons)


def _retract_payload(domain_key, radio_id, *, approval_valid=False, observed_at=None):
    if domain_key in ("rf01", "rf02"):
        return {"target": {"radio_id": radio_id, "approval_valid": approval_valid, "observed_at": observed_at}, "peers": []}
    if domain_key == "rf08":
        return {"prev": {"radio_id": radio_id}, "curr": {"radio_id": radio_id, "approval_valid": approval_valid, "observed_at": observed_at}}
    return {"radio_id": radio_id, "approval_valid": approval_valid, "observed_at": observed_at}


class ServiceCauseInputAdapter:
    """Production collector adapter sourcing attested cause inputs strictly from protected collectors.

    Reuses RadioStats (D03), ApPorts (D07), LiveNeighbors, and LiveClients + ClientCorrelation.
    Never issues SSH commands, never fabricates unverified field semantics or overlap ratios,
    and only produces normalized inputs for domains explicitly attested in CauseInputApproval.
    """

    def __init__(self, *, live_clients=None, live_neighbors=None):
        self.live_clients = live_clients
        self.live_neighbors = live_neighbors

    def collect(self, radio, quality, snapshot, d03_obs, d07_obs, neighbor_views, approval, now_int):
        out = {}
        ap_binding, radio_num = _physical_radio_identity(radio)
        if ap_binding is None or radio_num is None or snapshot is None or approval is None:
            return out
        risk_first = quality.get("incident_first_at")
        risk_at = radio.observed_at
        config_id = f"{snapshot.field_tag}|{radio.epoch}"
        gen_id = snapshot.field_connection

        # 1. AP01 from consecutive validated D03 RadioStats observations
        if (d03_obs is not None
                and d03_obs.get("previous_received_at") is not None
                and isinstance(d03_obs.get("previous_counters"), dict)
                and isinstance(d03_obs.get("counters"), dict)
                and approval.permits(snapshot.field_tag, "ap01", d03_obs["previous_received_at"], now_int)
                and approval.permits(snapshot.field_tag, "ap01", d03_obs["received_at"], now_int)):
            t0 = d03_obs["previous_received_at"]
            t1 = d03_obs["received_at"]
            prev_c = d03_obs["previous_counters"]
            curr_c = d03_obs["counters"]
            ap01_item = {
                "overlap_ratio": _interval_overlap_ratio(t0, t1, risk_first, risk_at),
                "evidence_method": "estimated",
            }
            pair_map = (
                ("reset_pair", "radio_resets", "events"),
                ("tx_timeout_pair", "tx_timeouts", "events"),
                ("drop_pair", "tx_frames_dropped", "frames"),
                ("rx_crc_pair", "rx_crc_errors", "frames"),
            )
            has_pair = False
            for pair_key, counter_key, unit in pair_map:
                v0_raw, v1_raw = prev_c.get(counter_key), curr_c.get(counter_key)
                if v0_raw is None or v1_raw is None:
                    continue
                try:
                    v0, v1 = int(v0_raw), int(v1_raw)
                except (TypeError, ValueError):
                    continue
                ap01_item[pair_key] = _build_epoch_pair(
                    generator_kind="ap", generator_id=ap_binding, target_id=radio.radio_id,
                    session_id=f"{gen_id}:{radio.radio_id}", configuration_id=config_id,
                    source_id=radio.controller, generation_id=gen_id,
                    metric_id=counter_key, unit=unit, scope="whole_interval",
                    uac_id=radio.controller, start_at=t0, end_at=t1, start_value=v0, end_value=v1,
                )
                has_pair = True
            if has_pair:
                out["ap01"] = ap01_item

        # 2. RF08 from consecutive validated D03 RadioStats observations + attested manifest parameters
        rf08_params = approval.domain_params.get("rf08")
        if (rf08_params and d03_obs is not None
                and d03_obs.get("previous_received_at") is not None
                and isinstance(d03_obs.get("previous_counters"), dict)
                and isinstance(d03_obs.get("counters"), dict)
                and approval.permits(snapshot.field_tag, "rf08", d03_obs["previous_received_at"], now_int)
                and approval.permits(snapshot.field_tag, "rf08", d03_obs["received_at"], now_int)):
            mc = rf08_params["mgmt_counter"]
            fps_threshold = rf08_params["excessive_frames_per_second"]
            v0_raw = d03_obs["previous_counters"].get(mc)
            v1_raw = d03_obs["counters"].get(mc)
            if v0_raw is not None and v1_raw is not None:
                try:
                    v0, v1 = int(v0_raw), int(v1_raw)
                except (TypeError, ValueError):
                    v0 = v1 = None
                if v0 is not None and v1 is not None:
                    t0, t1 = d03_obs["previous_received_at"], d03_obs["received_at"]
                    dt = t1 - t0
                    pair = _build_epoch_pair(
                        generator_kind="ap", generator_id=ap_binding, target_id=radio.radio_id,
                        session_id=f"{gen_id}:{radio.radio_id}", configuration_id=config_id,
                        source_id=radio.controller, generation_id=gen_id,
                        metric_id=mc, unit="frames", scope="whole_interval",
                        uac_id=radio.controller, start_at=t0, end_at=t1, start_value=v0, end_value=v1,
                    )
                    excessive = bool(dt > 0 and v1 >= v0 and ((v1 - v0) / dt) >= fps_threshold)
                    out["rf08"] = {
                        "counter_pair": pair,
                        "overlap_ratio": _interval_overlap_ratio(t0, t1, risk_first, risk_at),
                        "excessive_confirmed": excessive,
                        "method": "indirect",
                    }

        # 3. AP02 from consecutive validated D07 ApPorts observations on explicitly approved uplink ports
        if (d07_obs is not None
                and "ap02" in approval.domains
                and approval.permits(snapshot.field_tag, "ap02", d07_obs["received_at"], now_int)):
            approved_ports = approval.uplink_ports.get((radio.ap_name, ap_binding))
            prev_at = d07_obs.get("previous_received_at")
            if approved_ports and prev_at is not None and approval.permits(snapshot.field_tag, "ap02", prev_at, now_int):
                ov = _interval_overlap_ratio(prev_at, d07_obs["received_at"], risk_first, risk_at)
                prev_by_port = {p["port"]: p for p in (d07_obs.get("previous_ports") or ()) if isinstance(p, dict)}
                speed_degraded = False
                for p in d07_obs.get("ports", ()):
                    pnum = p.get("port")
                    if pnum not in approved_ports:
                        continue
                    curr_spd = _live_port_speed(p)
                    prev_spd = _live_port_speed(prev_by_port.get(pnum))
                    if curr_spd is None or prev_spd is None:
                        continue
                    expected_spd = approval.expected_uplink_speeds.get((radio.ap_name, ap_binding, pnum))
                    if curr_spd < prev_spd or (expected_spd is not None and curr_spd < expected_spd):
                        speed_degraded = True
                out["ap02"] = {
                    "overlap_ratio": ov,
                    "speed_degraded": speed_degraded,
                    "evidence_method": "indirect",
                }

        # 4. RF07 from consecutive validated non-truncated clear LiveNeighbors scans (never fabricates 1.0)
        if ("rf07" in approval.domains
                and self.live_neighbors is not None
                and hasattr(self.live_neighbors, "validated_rf07_window")
                and approval.permits(snapshot.field_tag, "rf07", radio.observed_at, now_int)):
            win = self.live_neighbors.validated_rf07_window(radio, snapshot, now_int)
            if win is not None and approval.permits(snapshot.field_tag, "rf07", win[0], now_int):
                out["rf07"] = {
                    "overlap_ratio": _interval_overlap_ratio(win[0], win[1], risk_first, risk_at),
                    "evidence_method": "indirect",
                }

        # 5. RF01 (qualitative indirect) and RF02 from real LiveClients + ClientCorrelation aligned cohorts
        if self.live_clients is not None and hasattr(self.live_clients, "validated_cause_cohorts"):
            cohorts = self.live_clients.validated_cause_cohorts(radio, snapshot, quality, now_int)
            if cohorts:
                def supported_cohort(cohort, domain, activity_flag):
                    # A stronger transmitter on another SSID cannot explain
                    # this candidate without its own aligned, impacted peers.
                    incident_overlap = _interval_overlap_ratio(cohort["start"], cohort["end"], risk_first, risk_at)
                    return (cohort["active_traffic"] and cohort["cohort_aligned"] and cohort[activity_flag]
                            and approval.permits(snapshot.field_tag, domain, cohort["start"], now_int)
                            and _check_window(cohort["end"], risk_at, incident_overlap) is None
                            and _peer_impact(cohort["peers"])[0])

                if approval.permits(snapshot.field_tag, "rf01_indirect", radio.observed_at, now_int):
                    ranked_rf01 = sorted(
                        cohorts,
                        key=lambda c: (
                            not supported_cohort(c, "rf01_indirect", "indirect_dominant_tx"),
                            not (c["active_traffic"] and c["cohort_aligned"] and len(c["peers"]) >= MIN_COMPARABLE_PEERS),
                            not c["indirect_dominant_tx"],
                            -(c["indirect_frame_share"] if c["indirect_frame_share"] is not None else -1.0),
                            c["cohort_reason"] != "unaligned_comparison_window",
                            -c["sent_delta"],
                            c["client_token"],
                        ),
                    )
                    top = ranked_rf01[0]
                    inc_ov = _interval_overlap_ratio(top["start"], top["end"], risk_first, risk_at)
                    coh_ov = top["cohort_overlap"]
                    ov = min(inc_ov, coh_ov) if (inc_ov is not None and coh_ov is not None) else None
                    pair = _build_epoch_pair(
                        generator_kind="ap", generator_id=ap_binding,
                        target_id=f"{radio.radio_id}:{top['client_token']}",
                        session_id=f"{gen_id}:{top['client_token']}",
                        configuration_id=config_id, source_id=radio.controller,
                        generation_id=gen_id, metric_id="station_frames_transmitted",
                        unit="frames", scope="tx", uac_id=radio.controller,
                        start_at=top["start"], end_at=top["end"],
                        start_value=top["sent_prev"], end_value=top["sent_curr"],
                    )
                    out["rf01"] = {
                        "kind": "indirect",
                        "counter_pair": pair,
                        "active_traffic": top["active_traffic"],
                        "overlap_ratio": ov,
                        "indirect_cohort_aligned": top["cohort_aligned"],
                        "indirect_cohort_reason": top["cohort_reason"],
                        "indirect_frame_share": top["indirect_frame_share"],
                        "indirect_dominant_tx": top["indirect_dominant_tx"],
                        "indirect_evidence_confirmed": bool(
                            top["active_traffic"] and top["cohort_aligned"] and top["indirect_dominant_tx"]
                        ),
                        "peers": top["peers"],
                    }

                rf02_params = approval.domain_params.get("rf02")
                if rf02_params and approval.permits(snapshot.field_tag, "rf02", radio.observed_at, now_int):
                    low_rate = rf02_params["low_rate_mbps"]
                    sustained = [
                        c for c in cohorts
                        if len(c["recent_phy_rates"]) >= 2
                        and all(r <= low_rate for r in c["recent_phy_rates"])
                    ]
                    if sustained:
                        ranked_rf02 = sorted(
                            sustained,
                            key=lambda c: (
                                not supported_cohort(c, "rf02", "rf02_aligned_activity_ok"),
                                not (c["active_traffic"] and c["cohort_aligned"] and len(c["peers"]) >= MIN_COMPARABLE_PEERS),
                                not c["rf02_aligned_activity_ok"],
                                not c["active_traffic"],
                                c["cohort_reason"] != "unaligned_comparison_window",
                                max(c["recent_phy_rates"]),
                                c["client_token"],
                            ),
                        )
                        cand = ranked_rf02[0]
                        inc_ov = _interval_overlap_ratio(cand["start"], cand["end"], risk_first, risk_at)
                        coh_ov = cand["cohort_overlap"]
                        ov = min(inc_ov, coh_ov) if (inc_ov is not None and coh_ov is not None) else None
                        pair = _build_epoch_pair(
                            generator_kind="ap", generator_id=ap_binding,
                            target_id=f"{radio.radio_id}:{cand['client_token']}",
                            session_id=f"{gen_id}:{cand['client_token']}",
                            configuration_id=config_id, source_id=radio.controller,
                            generation_id=gen_id, metric_id="station_frames_transmitted",
                            unit="frames", scope="tx", uac_id=radio.controller,
                            start_at=cand["start"], end_at=cand["end"],
                            start_value=cand["sent_prev"], end_value=cand["sent_curr"],
                        )
                        out["rf02"] = {
                            "counter_pair": pair,
                            "overlap_ratio": ov,
                            "sustained_low_rate": True,
                            "active_traffic": cand["active_traffic"],
                            "evidence_method": "indirect",
                            "indirect_cohort_aligned": cand["cohort_aligned"],
                            "indirect_cohort_reason": cand["cohort_reason"],
                            "indirect_frame_share": cand["indirect_frame_share"],
                            "occupancy_or_indirect_confirmed": bool(
                                cand["active_traffic"] and cand["cohort_aligned"] and cand["rf02_aligned_activity_ok"]
                            ),
                            "peers": cand["peers"],
                        }
        return out


class AttestedCauseInputProvider:
    """Service-bound attested cause input normalizer.

    Reuses CauseInputApproval, airtime_contract, counter_epoch, validated D03/D07
    frames, LiveClients, and LiveNeighbors.publish(). Never acts as an unrestricted bypass:
    expired/revoked approvals, counter resets, source/target/generation/metric/unit
    mismatches, or missing fields withhold and retract previously active candidates.
    """

    def __init__(self, approvals, *, collector_adapter=None, measurement_source=None,
                 manifest_cfg=None, radio_approvals=None):
        if not isinstance(approvals, dict) or any(
            not isinstance(k, str) or not isinstance(v, CauseInputApproval)
            for k, v in approvals.items()
        ):
            raise TypeError("approvals must map controller IDs to CauseInputApproval")
        if collector_adapter is not None and not isinstance(collector_adapter, ServiceCauseInputAdapter):
            raise TypeError("collector_adapter must be ServiceCauseInputAdapter or None")
        if measurement_source is not None and not callable(measurement_source):
            raise TypeError("measurement_source must be callable or None")
        self.approvals = dict(approvals)
        self.collector_adapter = collector_adapter
        self.measurement_source = measurement_source
        self._active_domains = {}
        self._manifest_guard = None
        if manifest_cfg is not None and radio_approvals is not None:
            path = safe_path(manifest_cfg.root, "config/cause-input-validation.json")
            if path.is_file():
                st = path.stat()
                raw_bytes = path.read_bytes()
                self._manifest_guard = {
                    "root": manifest_cfg.root,
                    "site": manifest_cfg.site,
                    "path": path,
                    "radio_approvals": dict(radio_approvals),
                    "stat": (st.st_mtime_ns, st.st_size),
                    "digest": hashlib.sha256(raw_bytes).hexdigest(),
                    "last_checked": None,
                }

    def revoke(self, controller, domain=None):
        """Revoke normalized cause input approval for one controller or one domain."""
        if domain is None:
            self.approvals.pop(controller, None)
            return
        app = self.approvals.get(controller)
        if app is None or domain not in app.domains:
            return
        remaining = app.domains - {domain}
        if not remaining:
            self.approvals.pop(controller, None)
            return
        self.approvals[controller] = CauseInputApproval(
            controller=app.controller, radio_tag=app.radio_tag,
            approved_at=app.approved_at, valid_until=app.valid_until,
            domains=frozenset(remaining),
            uplink_ports=app.uplink_ports if "ap02" in remaining else {},
            tag=app.tag,
            domain_params={k: v for k, v in app.domain_params.items() if k in remaining},
            expected_uplink_speeds=app.expected_uplink_speeds if "ap02" in remaining else {},
        )

    def check_manifest_revocation(self, now_int):
        """One-way fail-closed check of the startup manifest: narrows/revokes on removal/change, never hot-enables."""
        guard = self._manifest_guard
        if guard is None or not self.approvals:
            return
        if guard["last_checked"] == now_int:
            return
        guard["last_checked"] = now_int
        path = guard["path"]
        try:
            if not path.is_file():
                self.approvals.clear()
                return
            st = path.stat()
            sig = (st.st_mtime_ns, st.st_size)
            if sig == guard["stat"]:
                return
            raw_bytes = path.read_bytes()
            digest = hashlib.sha256(raw_bytes).hexdigest()
            guard["stat"] = sig
            if digest == guard["digest"]:
                return
            guard["digest"] = digest
            reloaded = load_cause_input_approvals(
                SimpleNamespace(root=guard["root"], site=guard["site"]),
                guard["radio_approvals"], now=now_int,
            )
        except (OSError, ValueError, TypeError):
            self.approvals.clear()
            return
        # Strictly one-way narrowing: never add controllers/domains or extend valid_until at runtime.
        narrowed = {}
        for cid, old in self.approvals.items():
            new = reloaded.get(cid)
            if new is None or new.radio_tag != old.radio_tag:
                continue
            kept_domains = old.domains & new.domains
            if not kept_domains:
                continue
            kept_uplinks = {}
            if "ap02" in kept_domains:
                for target, old_ports in old.uplink_ports.items():
                    new_ports = new.uplink_ports.get(target)
                    if new_ports:
                        inter = old_ports & new_ports
                        if inter:
                            kept_uplinks[target] = frozenset(inter)
                if not kept_uplinks:
                    kept_domains = kept_domains - {"ap02"}
            if not kept_domains:
                continue
            kept_params = {}
            for dom in ("rf08", "rf02"):
                if dom in kept_domains:
                    if dom in old.domain_params and new.domain_params.get(dom) == old.domain_params[dom]:
                        kept_params[dom] = old.domain_params[dom]
                    elif dom in old.domain_params or dom in new.domain_params:
                        kept_domains = kept_domains - {dom}
            if not kept_domains:
                continue
            kept_speeds = {
                k: v for k, v in old.expected_uplink_speeds.items()
                if k[2] in kept_uplinks.get(k[:2], ()) and new.expected_uplink_speeds.get(k) == v
            }
            narrowed[cid] = CauseInputApproval(
                controller=old.controller, radio_tag=old.radio_tag,
                approved_at=max(old.approved_at, new.approved_at),
                valid_until=min(old.valid_until, new.valid_until),
                domains=frozenset(kept_domains),
                uplink_ports=kept_uplinks,
                tag=old.tag,
                domain_params=kept_params,
                expected_uplink_speeds=kept_speeds,
            )
        self.approvals = narrowed

    def permits_code(self, controller, radio_tag, code, at, now):
        """Return True iff the current approval permits at least one domain for this cause code."""
        approval = self.approvals.get(controller)
        if approval is None:
            return False
        doms = _CODE_TO_DOMAINS.get(code, ())
        return any(approval.permits(radio_tag, dom, at, now) for dom in doms)

    def resolve(self, radio, quality, *, snapshot=None, detail_frame=None, worker=None,
                neighbor_views=None, neighbor_invalidation=None, now=None):
        """Resolve and validate approved normalized cause inputs for one Radio risk sample."""
        if not isinstance(quality, dict) or quality.get("status") not in ("DETECTED", "PERSISTENT"):
            return {}
        now_int = int(now) if now is not None else int(time.time())
        self.check_manifest_revocation(now_int)
        inc_key = (quality.get("incident_id"), radio.observed_at)
        prior_domains = set(self._active_domains.get(inc_key, ()))
        approval = self.approvals.get(radio.controller)
        approval_ok = bool(
            approval is not None
            and snapshot is not None
            and snapshot.controller == radio.controller
            and snapshot.field_tag == approval.radio_tag
            and now_int < (snapshot.field_until or 0)
            and approval.approved_at <= radio.observed_at <= now_int < approval.valid_until
        )
        if not approval_ok:
            if not prior_domains:
                return {}
            self._active_domains.pop(inc_key, None)
            return {
                k: _retract_payload(k, radio.radio_id, approval_valid=False, observed_at=radio.observed_at)
                for k in sorted(prior_domains)
            }

        ap_binding, radio_num = _physical_radio_identity(radio)
        d03_obs, d07_obs = _extract_validated_detail(radio, snapshot, detail_frame, worker, now_int)

        raw = {}
        if self.collector_adapter is not None:
            adapted = self.collector_adapter.collect(
                radio, quality, snapshot, d03_obs, d07_obs, neighbor_views, approval, now_int
            )
            if isinstance(adapted, dict):
                raw.update(adapted)
        if self.measurement_source is not None:
            supplied = self.measurement_source(radio, quality, snapshot, detail_frame, neighbor_views, now_int)
            if isinstance(supplied, dict):
                raw.update(supplied)

        out = {}

        # 1. RF01: strictly separate measured vs estimated vs indirect Airtime contracts + concrete context binding
        if isinstance(raw.get("rf01"), dict):
            item = raw["rf01"]
            kind = item.get("kind")
            peers = item.get("peers") or []
            if kind == "measured":
                if not approval.permits(snapshot.field_tag, "rf01_measured", radio.observed_at, now_int):
                    out["rf01"] = _retract_payload("rf01", radio.radio_id, approval_valid=False, observed_at=radio.observed_at)
                else:
                    manifest_obj = _as_dict_obj(item.get("counter_manifest"))
                    manifest = _as_json_str(item.get("counter_manifest"))
                    pair_raw = manifest_obj.get("counter_pair") if (manifest_obj and manifest_obj.get("model") == PHYSICAL_COUNTER_MODEL) else None
                    _pair, bound_ok, _reasons = _validate_bound_epoch_pair(
                        pair_raw, radio=radio, snapshot=snapshot, approval=approval, now_int=now_int,
                        ap_binding=ap_binding, radio_num=radio_num,
                        expected_generator_kinds=("ap", "wlc"), target_scope="client",
                        expected_units=frozenset(("us", "ms", "ns")),
                    )
                    res = None
                    if bound_ok and manifest is not None:
                        try:
                            res = inspect_counter_pair(manifest)
                        except (ParseError, ValueError, TypeError):
                            res = None
                    if not bound_ok or res is None or res.get("conditional_counter_percent") is None:
                        out["rf01"] = {
                            "target": {"radio_id": radio.radio_id, "epoch_valid": False, "source_conflict": True,
                                       "observed_at": radio.observed_at, "overlap_ratio": item.get("overlap_ratio"),
                                       "active_traffic": item.get("active_traffic"), "airtime_method": "measured",
                                       "field_validated": False, "source": "attested-measured-counter-v2"},
                            "peers": peers,
                        }
                    else:
                        out["rf01"] = {
                            "target": {"radio_id": radio.radio_id, "epoch_valid": True, "source_conflict": False,
                                       "observed_at": res["interval_end"], "overlap_ratio": item.get("overlap_ratio"),
                                       "active_traffic": item.get("active_traffic"), "airtime_method": "measured",
                                       "field_validated": True, "airtime_percent": res["conditional_counter_percent"],
                                       "source": "attested-measured-counter-v2"},
                            "peers": peers,
                        }
            elif kind == "estimated":
                if not approval.permits(snapshot.field_tag, "rf01_estimated", radio.observed_at, now_int):
                    out["rf01"] = _retract_payload("rf01", radio.radio_id, approval_valid=False, observed_at=radio.observed_at)
                else:
                    manifest_obj = _as_dict_obj(item.get("estimate_manifest"))
                    manifest = _as_json_str(item.get("estimate_manifest"))
                    pair_raw = manifest_obj.get("counter_pair") if (manifest_obj and manifest_obj.get("model") == PHYSICAL_ESTIMATE_MODEL) else None
                    _pair, bound_ok, _reasons = _validate_bound_epoch_pair(
                        pair_raw, radio=radio, snapshot=snapshot, approval=approval, now_int=now_int,
                        ap_binding=ap_binding, radio_num=radio_num,
                        expected_generator_kinds=("ap", "wlc"), target_scope="client",
                        expected_units=frozenset(("bytes",)),
                    )
                    res = None
                    if bound_ok and manifest is not None:
                        try:
                            res = estimated_transmission(manifest)
                        except (ParseError, ValueError, TypeError):
                            res = None
                    if not bound_ok or res is None or res.get("estimated_transmission_percent") is None:
                        out["rf01"] = {
                            "target": {"radio_id": radio.radio_id, "epoch_valid": False, "source_conflict": True,
                                       "observed_at": radio.observed_at, "overlap_ratio": item.get("overlap_ratio"),
                                       "active_traffic": item.get("active_traffic"), "airtime_method": "estimated",
                                       "field_validated": False, "source": "attested-estimated-tx-v2"},
                            "peers": peers,
                        }
                    else:
                        out["rf01"] = {
                            "target": {"radio_id": radio.radio_id, "epoch_valid": True, "source_conflict": False,
                                       "observed_at": res["interval_end"], "overlap_ratio": item.get("overlap_ratio"),
                                       "active_traffic": item.get("active_traffic"), "airtime_method": "estimated",
                                       "field_validated": True, "airtime_percent": res["estimated_transmission_percent"],
                                       "source": "attested-estimated-tx-v2"},
                            "peers": peers,
                        }
            elif kind == "indirect":
                if not approval.permits(snapshot.field_tag, "rf01_indirect", radio.observed_at, now_int):
                    out["rf01"] = _retract_payload("rf01", radio.radio_id, approval_valid=False, observed_at=radio.observed_at)
                else:
                    pair, bound_ok, _reasons = _validate_bound_epoch_pair(
                        item.get("counter_pair"), radio=radio, snapshot=snapshot, approval=approval, now_int=now_int,
                        ap_binding=ap_binding, radio_num=radio_num,
                        expected_generator_kinds=("ap", "wlc"), target_scope="client",
                        expected_units=frozenset(("frames", "bytes", "events", "us", "ms", "ns")),
                    )
                    obs_at = pair["interval_end"] if (bound_ok and pair is not None) else radio.observed_at
                    out["rf01"] = {
                        "target": {
                            "radio_id": radio.radio_id, "epoch_valid": bound_ok, "source_conflict": not bound_ok,
                            "observed_at": obs_at, "overlap_ratio": item.get("overlap_ratio"),
                            "active_traffic": item.get("active_traffic"), "airtime_method": "indirect",
                            "field_validated": bound_ok,
                            "indirect_cohort_aligned": item.get("indirect_cohort_aligned") is True,
                            "indirect_cohort_reason": item.get("indirect_cohort_reason"),
                            "indirect_evidence_confirmed": item.get("indirect_evidence_confirmed") is True,
                            "indirect_dominant_tx": item.get("indirect_dominant_tx") is True,
                            "indirect_frame_share": item.get("indirect_frame_share"),
                            "source": "attested-indirect-activity",
                        },
                        "peers": peers,
                    }

        # 2. RF02: low-rate active client with concrete counter-epoch context binding
        if isinstance(raw.get("rf02"), dict):
            item = raw["rf02"]
            if not approval.permits(snapshot.field_tag, "rf02", radio.observed_at, now_int):
                out["rf02"] = _retract_payload("rf02", radio.radio_id, approval_valid=False, observed_at=radio.observed_at)
            else:
                pair, bound_ok, _reasons = _validate_bound_epoch_pair(
                    item.get("counter_pair"), radio=radio, snapshot=snapshot, approval=approval, now_int=now_int,
                    ap_binding=ap_binding, radio_num=radio_num,
                    expected_generator_kinds=("ap", "wlc"), target_scope="client",
                    expected_units=frozenset(("frames", "bytes", "events", "us", "ms", "ns")),
                )
                epoch_ok = bound_ok and bool(item.get("epoch_valid", True))
                source_conflict = (not bound_ok) or bool(item.get("source_conflict", False))
                obs_at = pair["interval_end"] if (bound_ok and pair is not None) else radio.observed_at
                method = item.get("evidence_method", "indirect")
                if method not in ("measured", "estimated", "indirect"):
                    method = "indirect"
                out["rf02"] = {
                    "target": {
                        "radio_id": radio.radio_id, "epoch_valid": epoch_ok, "source_conflict": source_conflict,
                        "observed_at": obs_at, "overlap_ratio": item.get("overlap_ratio"),
                        "sustained_low_rate": item.get("sustained_low_rate") is True,
                        "active_traffic": item.get("active_traffic") is True,
                        "evidence_method": method,
                        "indirect_cohort_aligned": item.get("indirect_cohort_aligned") if method == "indirect" else None,
                        "indirect_cohort_reason": item.get("indirect_cohort_reason") if method == "indirect" else None,
                        "indirect_frame_share": item.get("indirect_frame_share") if method == "indirect" else None,
                        "occupancy_or_indirect_confirmed": item.get("occupancy_or_indirect_confirmed") is True,
                        "source": "attested-rf02",
                    },
                    "peers": item.get("peers") or [],
                }

        # 3. RF07: combine real LiveNeighbors.publish() view with attested RF07 approval
        if "rf07" in approval.domains and getattr(radio, "valid", False) and (
            (isinstance(radio.interference, (int, float)) and not isinstance(radio.interference, bool) and radio.interference >= 30)
            or (isinstance(radio.noise, (int, float)) and not isinstance(radio.noise, bool) and radio.noise > -80)
        ):
            nb = _inspect_neighbor_view(radio, snapshot, neighbor_views, now_int, invalidation=neighbor_invalidation)
            rf07_meta = raw.get("rf07") if isinstance(raw.get("rf07"), dict) else {}
            if approval.permits(snapshot.field_tag, "rf07", radio.observed_at, now_int):
                out["rf07"] = {
                    "radio_id": radio.radio_id,
                    "observed_at": radio.observed_at,
                    "overlap_ratio": rf07_meta.get("overlap_ratio"),
                    "epoch_valid": bool(getattr(radio, "epoch", None)),
                    "source_conflict": bool(rf07_meta.get("source_conflict", False)),
                    "field_validated": True,
                    "interference": radio.interference,
                    "noise": radio.noise,
                    "neighbor_state": nb["state"],
                    "neighbor_checked": nb["checked"],
                    "neighbor_truncated": nb["truncated"],
                    "wifi_neighbor_explained": nb["explained"],
                    "evidence_method": rf07_meta.get("evidence_method", "indirect"),
                    "source": "attested-rf-and-neighbors",
                }

        # 4. RF08: verified management frame counter pair with concrete physical Radio binding
        if isinstance(raw.get("rf08"), dict):
            item = raw["rf08"]
            if not approval.permits(snapshot.field_tag, "rf08", radio.observed_at, now_int):
                out["rf08"] = _retract_payload("rf08", radio.radio_id, approval_valid=False, observed_at=radio.observed_at)
            else:
                pair, bound_ok, reasons = _validate_bound_epoch_pair(
                    item.get("counter_pair"), radio=radio, snapshot=snapshot, approval=approval, now_int=now_int,
                    ap_binding=ap_binding, radio_num=radio_num,
                    expected_generator_kinds=("ap",), target_scope="radio",
                    expected_units=frozenset(("frames",)), expected_metrics=RF08_ALLOWED_COUNTERS,
                )
                boundary_hint = None
                if (bound_ok and d03_obs is not None
                        and d03_obs.get("previous_received_at") == pair["interval_start"]
                        and d03_obs["received_at"] == pair["interval_end"]):
                    boundary_hint = d03_obs.get("counter_boundary_hint")
                boundary_observed = boundary_hint in ("reported_decrease", "reported_reset_increase")
                if pair is None:
                    out["rf08"] = {
                        "prev": {"radio_id": radio.radio_id, "counter_verified": False},
                        "curr": {"radio_id": radio.radio_id, "counter_verified": False, "source": "attested-rf08"},
                    }
                elif not bound_ok or boundary_observed:
                    out["rf08"] = {
                        "prev": {"radio_id": radio.radio_id, "counter_verified": True, "epoch": "prev", "source": "attested-rf08"},
                        "curr": {"radio_id": radio.radio_id, "counter_verified": True, "epoch": "changed",
                                 "counter_reset_or_decrease": boundary_observed or "counter_decrease" in reasons,
                                 "counter_boundary_hint": boundary_hint, "source": "attested-rf08"},
                    }
                else:
                    delta_frames = int(pair["conditional_delta_decimal"])
                    ep_tag = f"{pair['model']}:{snapshot.field_connection}"
                    out["rf08"] = {
                        "prev": {"radio_id": radio.radio_id, "counter_verified": True, "epoch": ep_tag,
                                 "source": "attested-rf08", "observed_at": pair["interval_start"], "mgmt_frames": 0},
                        "curr": {"radio_id": radio.radio_id, "counter_verified": True, "epoch": ep_tag,
                                 "source": "attested-rf08", "observed_at": pair["interval_end"],
                                 "overlap_ratio": item.get("overlap_ratio"), "mgmt_frames": delta_frames,
                                 "excessive_confirmed": item.get("excessive_confirmed") is True,
                                 "method": item.get("method", "indirect")},
                    }

        # 5. AP01: validated live D03 context + concretely bound counter_epoch pairs
        if isinstance(raw.get("ap01"), dict):
            item = raw["ap01"]
            if not approval.permits(snapshot.field_tag, "ap01", radio.observed_at, now_int):
                out["ap01"] = _retract_payload("ap01", radio.radio_id, approval_valid=False, observed_at=radio.observed_at)
            elif d03_obs is not None:
                deltas = {}
                epoch_ok = True
                source_conflict = False
                pair_window = None
                for field_name, pair_key, exp_units, exp_metrics in AP01_PAIR_SPECS:
                    if item.get(pair_key) is None:
                        continue
                    pair, bound_ok, _reasons = _validate_bound_epoch_pair(
                        item[pair_key], radio=radio, snapshot=snapshot, approval=approval, now_int=now_int,
                        ap_binding=ap_binding, radio_num=radio_num,
                        expected_generator_kinds=("ap",), target_scope="radio",
                        expected_units=exp_units, expected_metrics=exp_metrics,
                        expected_interval_end=d03_obs["received_at"],
                    )
                    if not bound_ok or pair is None:
                        epoch_ok = False
                        source_conflict = True
                        break
                    win = (pair["interval_start"], pair["interval_end"])
                    if pair_window is None:
                        pair_window = win
                    elif pair_window != win:
                        epoch_ok = False
                        source_conflict = True
                        break
                    deltas[field_name] = int(pair["conditional_delta_decimal"])
                out["ap01"] = {
                    "radio_id": radio.radio_id,
                    "requested_radio": d03_obs["requested_radio"],
                    "observed_at": pair_window[1] if (epoch_ok and pair_window is not None) else None,
                    "overlap_ratio": item.get("overlap_ratio"),
                    "epoch_valid": epoch_ok and bool(deltas),
                    "counter_epoch_verified": epoch_ok and bool(deltas),
                    "source_conflict": source_conflict,
                    "field_validated": epoch_ok and bool(deltas),
                    "evidence_method": item.get("evidence_method", "estimated"),
                    "source": "attested-d03-radio-stats",
                    **deltas,
                }

        # 6. AP02: validated live D07 observation restricted strictly to approved physical uplink ports
        if "ap02" in approval.domains and d07_obs is not None and ap_binding is not None:
            approved_ports = approval.uplink_ports.get((radio.ap_name, ap_binding))
            ap02_meta = raw.get("ap02") if isinstance(raw.get("ap02"), dict) else {}
            if approved_ports and approval.permits(snapshot.field_tag, "ap02", d07_obs["received_at"], now_int):
                uplink_rows = [p for p in d07_obs.get("ports", ()) if p.get("port") in approved_ports]
                # Only confirmed physical uplink ports with explicit oper == "down" count as Down.
                oper_down = any(p.get("admin") == "enabled" and p.get("oper") == "down" for p in uplink_rows)
                half_duplex = any(p.get("admin") == "enabled" and p.get("oper") == "up"
                                  and p.get("duplex") == "half" for p in uplink_rows)
                ctx_changed = any(p.get("counter_boundary_hint") == "reported_port_context_changed" for p in uplink_rows)
                cnt_dec = any(p.get("counter_boundary_hint") == "reported_decrease" for p in uplink_rows)
                out["ap02"] = {
                    "radio_id": radio.radio_id,
                    "observed_at": d07_obs["received_at"],
                    "overlap_ratio": ap02_meta.get("overlap_ratio"),
                    "epoch_valid": d07_obs["connection"] == snapshot.field_connection,
                    "source_conflict": bool(ap02_meta.get("source_conflict", False)),
                    "physical_uplink_verified": bool(uplink_rows),
                    "field_validated": True,
                    "oper_down": oper_down,
                    "duplex_mismatch_or_half": half_duplex,
                    "speed_degraded": ap02_meta.get("speed_degraded") is True,
                    "port_context_changed": ctx_changed,
                    "counter_decrease": cnt_dec,
                    "evidence_method": ap02_meta.get("evidence_method", "indirect"),
                    "source": "attested-d07-ap-port",
                }

        # Retract any previously active domain whose measurement or validated observation disappeared.
        for missing_key in sorted(prior_domains - set(out)):
            code = missing_key.upper()
            still_approved = self.permits_code(radio.controller, snapshot.field_tag, code, radio.observed_at, now_int)
            out[missing_key] = _retract_payload(missing_key, radio.radio_id, approval_valid=still_approved, observed_at=None)

        if out:
            self._active_domains.pop(inc_key, None)
            self._active_domains[inc_key] = set(out)
            if len(self._active_domains) > 512:
                oldest = next(iter(self._active_domains))
                del self._active_domains[oldest]
        else:
            self._active_domains.pop(inc_key, None)
        return out


def combine_candidates(evaluated):
    """Combine normalized candidate results without dropping UNKNOWN/withheld or contrary evidence."""
    active = [c for c in evaluated if isinstance(c, dict) and c.get("code") and c["code"] != "UNKNOWN"]
    withheld = [c for c in evaluated if isinstance(c, dict) and c.get("code") == "UNKNOWN"]
    distinct_codes = sorted({c["code"] for c in active})
    contrary = []
    for c in evaluated:
        if isinstance(c, dict):
            contrary.extend(c.get("contrary_evidence") or ())
    return {
        "candidates": active if active else (withheld[:1] if withheld else [_withheld("no_candidate_evidence")]),
        "compound": len(distinct_codes) >= 2,
        "distinct_codes": distinct_codes,
        "withheld_reasons": [c["withhold_reason"] for c in withheld if c.get("withhold_reason")],
        "contrary_evidence": contrary,
        "service_impact": "unverified",
    }
