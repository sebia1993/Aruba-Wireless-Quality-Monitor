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
from dataclasses import dataclass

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
    if obs_at is None or risk_at is None or overlap_ratio is None:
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
        if (isinstance(h_drop, (int, float)) and h_drop >= MIN_HEALTH_DROP_PP) or (
            isinstance(r_inc, (int, float)) and r_inc >= MIN_RETRY_INCREASE_PP
        ):
            impacted += 1
    return impacted >= MIN_COMPARABLE_PEERS, len(comparable), impacted


def evaluate_rf01(target, peers, radio_risk):
    """RF01 = 단말 과점유/고부하 (Airtime/Counter Epoch normalized input -> candidate)."""
    if not isinstance(target, dict) or not isinstance(radio_risk, dict):
        return _withheld("missing_input", target_code="RF01")
    if radio_risk.get("status") not in ("DETECTED", "PERSISTENT"):
        return _withheld("radio_not_in_risk", target_code="RF01")
    if radio_risk.get("radio_id") and target.get("radio_id") and target.get("radio_id") != radio_risk.get("radio_id"):
        return _withheld("radio_identity_mismatch", target_code="RF01")
    if target.get("epoch_valid") is not True or target.get("source_conflict") is True:
        return _withheld("epoch_or_source_mismatch", target_code="RF01",
                         source=str(target.get("source") or "unverified"))
    win_err = _check_window(target.get("observed_at"), radio_risk.get("observed_at"), target.get("overlap_ratio"))
    if win_err:
        return _withheld(win_err, target_code="RF01", source=str(target.get("source") or "unverified"))
    if target.get("active_traffic") is not True:
        return _withheld("inactive_or_contradictory_traffic", target_code="RF01",
                         source=str(target.get("source") or "unverified"),
                         contrary=["inactive_traffic"])
    method = target.get("airtime_method")
    if method not in ("measured", "estimated", "indirect") or target.get("field_validated") is not True:
        return _withheld("unvalidated_airtime_semantics", target_code="RF01",
                         method=str(method or "unknown"), source=str(target.get("source") or "unverified"))
    share = target.get("airtime_percent")
    if share is None or not isinstance(share, (int, float)):
        return _withheld("missing_airtime_value", target_code="RF01", method=method,
                         source=str(target.get("source") or "unverified"))
    impacted_ok, comp_count, imp_count = _peer_impact(peers)
    if not impacted_ok:
        return _withheld("insufficient_peer_impact", target_code="RF01", method=method,
                         source=str(target.get("source") or "unverified"),
                         contrary=[f"comparable_peers={comp_count},impacted={imp_count}"])
    if share < 30:
        return _withheld("below_occupancy_candidate_floor", target_code="RF01", method=method,
                         source=str(target.get("source") or "unverified"),
                         contrary=[f"airtime_percent={share}"])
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
    if radio_risk.get("radio_id") and target.get("radio_id") and target.get("radio_id") != radio_risk.get("radio_id"):
        return _withheld("radio_identity_mismatch", target_code="RF02")
    if target.get("epoch_valid") is not True or target.get("source_conflict") is True:
        return _withheld("epoch_or_source_mismatch", target_code="RF02")
    win_err = _check_window(target.get("observed_at"), radio_risk.get("observed_at"), target.get("overlap_ratio"))
    if win_err:
        return _withheld(win_err, target_code="RF02")
    if target.get("sustained_low_rate") is not True:
        return _withheld("no_sustained_low_rate", target_code="RF02")
    # Idle low-rate clients must NEVER be flagged as RF02.
    if target.get("active_traffic") is not True:
        return _withheld("idle_low_rate_client", target_code="RF02",
                         contrary=["low_rate_without_active_traffic"])
    method = target.get("evidence_method")
    if method not in ("measured", "estimated", "indirect") or target.get("occupancy_or_indirect_confirmed") is not True:
        return _withheld("missing_occupancy_or_indirect_evidence", target_code="RF02",
                         method=str(method or "unknown"))
    impacted_ok, comp_count, imp_count = _peer_impact(peers)
    if not impacted_ok:
        return _withheld("insufficient_peer_impact", target_code="RF02", method=method,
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
    if not isinstance(mgmt_prev, dict) or not isinstance(mgmt_curr, dict) or not isinstance(radio_risk, dict):
        return _withheld("missing_input", target_code="RF08")
    if radio_risk.get("status") not in ("DETECTED", "PERSISTENT"):
        return _withheld("radio_not_in_risk", target_code="RF08")
    risk_radio = radio_risk.get("radio_id")
    if (not risk_radio or not mgmt_prev.get("radio_id") or not mgmt_curr.get("radio_id")
            or mgmt_prev.get("radio_id") != mgmt_curr.get("radio_id")
            or mgmt_curr.get("radio_id") != risk_radio):
        return _withheld("radio_identity_mismatch", target_code="RF08")
    if mgmt_prev.get("counter_verified") is not True or mgmt_curr.get("counter_verified") is not True:
        return _withheld("unverified_management_counter", target_code="RF08",
                         source=str(mgmt_curr.get("source") or "unverified"))
    if (mgmt_prev.get("epoch") != mgmt_curr.get("epoch") or not mgmt_curr.get("epoch")
            or mgmt_prev.get("source") != mgmt_curr.get("source")):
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
    if (radio_stats_obs.get("epoch_valid") is not True
            or radio_stats_obs.get("counter_epoch_verified") is not True
            or radio_stats_obs.get("source_conflict") is True):
        return _withheld("epoch_or_source_unverified", target_code="AP01")
    if radio_stats_obs.get("field_validated") is not True:
        return _withheld("unvalidated_radio_stats_semantics", target_code="AP01")
    win_err = _check_window(radio_stats_obs.get("observed_at"), radio_risk.get("observed_at"),
                            radio_stats_obs.get("overlap_ratio"))
    if win_err:
        return _withheld(win_err, target_code="AP01")
    basis = []
    if isinstance(radio_stats_obs.get("reset_delta"), int) and radio_stats_obs["reset_delta"] > 0:
        basis.append(f"d03_reset_delta={radio_stats_obs['reset_delta']}")
    if isinstance(radio_stats_obs.get("tx_timeout_delta"), int) and radio_stats_obs["tx_timeout_delta"] > 0:
        basis.append(f"d03_tx_timeout_delta={radio_stats_obs['tx_timeout_delta']}")
    if isinstance(radio_stats_obs.get("drop_delta"), int) and radio_stats_obs["drop_delta"] > 0:
        basis.append(f"d03_drop_delta={radio_stats_obs['drop_delta']}")
    if isinstance(radio_stats_obs.get("rx_crc_delta"), int) and radio_stats_obs["rx_crc_delta"] > 0:
        basis.append(f"d03_rx_crc_delta={radio_stats_obs['rx_crc_delta']}")
    if not basis:
        return _withheld("missing_radio_error_evidence", target_code="AP01")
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
