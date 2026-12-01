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
import json
import time

from .airtime_contract import (
    COUNTER_CHECKS,
    ESTIMATE_CHECKS,
    estimated_transmission,
    inspect_counter_pair,
)
from .aos8 import ParseError
from .ap_detail_target import binding_from_physical_id
from .collector import AP, MAC
from .counter_epoch import CHECKS as EPOCH_CHECKS, inspect_epoch_pair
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
    if target.get("approval_valid") is False:
        return _withheld("approval_expired_or_revoked", target_code="RF01",
                         source=str(target.get("source") or "unverified"))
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
    if share is None or isinstance(share, bool) or not isinstance(share, (int, float)):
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
    if target.get("approval_valid") is False:
        return _withheld("approval_expired_or_revoked", target_code="RF02",
                         source=str(target.get("source") or "unverified"))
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
    if isinstance(mgmt_curr, dict) and mgmt_curr.get("approval_valid") is False:
        return _withheld("approval_expired_or_revoked", target_code="RF08",
                         source=str(mgmt_curr.get("source") or "unverified"))
    if not isinstance(mgmt_prev, dict) or not isinstance(mgmt_curr, dict) or not isinstance(radio_risk, dict):
        return _withheld("missing_input", target_code="RF08")
    if radio_risk.get("status") not in ("DETECTED", "PERSISTENT"):
        return _withheld("radio_not_in_risk", target_code="RF08")
    risk_radio = radio_risk.get("radio_id")
    if (not risk_radio or not mgmt_prev.get("radio_id") or not mgmt_curr.get("radio_id")
            or mgmt_prev.get("radio_id") != mgmt_curr.get("radio_id")
            or mgmt_curr.get("radio_id") != risk_radio):
        return _withheld("radio_identity_mismatch", target_code="RF08")
    if mgmt_curr.get("counter_reset_or_decrease") is True:
        return _withheld("counter_reset_or_decrease", target_code="RF08",
                         source=str(mgmt_curr.get("source") or "unverified"),
                         contrary=["counter_decreased"])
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
    if isinstance(interference, (int, float)) and not isinstance(interference, bool) and interference >= 30:
        basis.append("interference_at_or_above_30")
    if isinstance(noise, (int, float)) and not isinstance(noise, bool) and noise > -80:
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
    if port_obs.get("port_context_changed") is True:
        basis.append("ap_port_context_changed")
    if port_obs.get("counter_decrease") is True:
        basis.append("ap_port_counter_decrease")
    if not basis:
        return _withheld("no_ap_port_anomaly_observed", target_code="AP02", source=source)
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


def _inspect_neighbor_view(radio, snapshot, neighbor_views, now):
    """Validate LiveNeighbors.publish() view structure without fabricating overlap or absence."""
    nv = (neighbor_views or {}).get(radio.radio_id) if isinstance(neighbor_views, dict) else None
    required = {"radio_at", "context", "observed_at", "until", "truncated", "rows"}
    if not isinstance(nv, dict) or not required.issubset(nv):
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
    # Any unmapped, context-changed, or non-disjoint Wi-Fi neighbor row prevents claiming
    # "no Wi-Fi neighbor explains the interference".
    for row in rows:
        if (not isinstance(row, dict) or row.get("relation") != "disjoint"
                or row.get("reason") in ("neighbor_not_mapped_or_attested", "target_context_changed")):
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
                                neighbor_views=None, now=None, attested_inputs=None):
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
        nb = _inspect_neighbor_view(radio, snapshot, neighbor_views, now_int)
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


@dataclass(frozen=True)
class CauseInputApproval:
    controller: str
    radio_tag: str
    approved_at: int
    valid_until: int
    domains: frozenset
    uplink_ports: dict  # (ap_name, ap_binding) -> frozenset[int]

    def permits(self, radio_tag, domain, at, now):
        return (self.radio_tag == radio_tag and domain in self.domains
                and self.approved_at <= at <= now < self.valid_until)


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
    if not isinstance(rows, list) or not 1 <= len(rows) <= min(4, len(radio_approvals)):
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
        for domain, spec in domains_raw.items():
            req_keys = {"checks", "uplink_ports"} if domain == "ap02" else {"checks"}
            if not isinstance(spec, dict) or set(spec) != req_keys:
                raise ValueError(f"invalid domain specification: {domain}")
            checks = spec["checks"]
            if (not isinstance(checks, dict)
                    or set(checks) != CAUSE_INPUT_DOMAIN_CHECKS[domain]
                    or any(v is not True for v in checks.values())):
                raise ValueError(f"all checks required for domain: {domain}")
            if domain == "ap02":
                ports_list = spec["uplink_ports"]
                if not isinstance(ports_list, list) or not 1 <= len(ports_list) <= 20:
                    raise ValueError("explicit physical uplink port mapping required for ap02")
                for entry in ports_list:
                    if not isinstance(entry, dict) or set(entry) != {"ap_name", "wired_mac", "ports"}:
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
            approved_domains.add(domain)
        out[controller] = CauseInputApproval(
            controller=controller, radio_tag=radio.tag,
            approved_at=at, valid_until=until,
            domains=frozenset(approved_domains), uplink_ports=uplink_ports,
        )
    return out


def _as_json_str(value):
    if isinstance(value, str):
        return value
    if isinstance(value, dict):
        return json.dumps(value, ensure_ascii=False, separators=(",", ":"))
    return None


def _retract_payload(domain_key, radio_id, *, approval_valid=False, observed_at=None):
    if domain_key in ("rf01", "rf02"):
        return {"target": {"radio_id": radio_id, "approval_valid": approval_valid, "observed_at": observed_at}, "peers": []}
    if domain_key == "rf08":
        return {"prev": {"radio_id": radio_id}, "curr": {"radio_id": radio_id, "approval_valid": approval_valid, "observed_at": observed_at}}
    return {"radio_id": radio_id, "approval_valid": approval_valid, "observed_at": observed_at}


class AttestedCauseInputProvider:
    """Service-bound attested cause input normalizer.

    Reuses CauseInputApproval, airtime_contract, counter_epoch, validated D03/D07
    frames, and LiveNeighbors.publish(). Never acts as an unrestricted bypass:
    expired/revoked approvals, counter resets, source changes, or missing fields
    withhold and retract previously active candidates on a new revision.
    """

    def __init__(self, approvals, *, measurement_source=None):
        if not isinstance(approvals, dict) or any(
            not isinstance(k, str) or not isinstance(v, CauseInputApproval)
            for k, v in approvals.items()
        ):
            raise TypeError("approvals must map controller IDs to CauseInputApproval")
        if measurement_source is not None and not callable(measurement_source):
            raise TypeError("measurement_source must be callable or None")
        self.approvals = dict(approvals)
        self.measurement_source = measurement_source
        self._active_domains = {}

    def revoke(self, controller):
        """Revoke normalized cause input approval for one controller."""
        self.approvals.pop(controller, None)

    def resolve(self, radio, quality, *, snapshot=None, detail_frame=None, worker=None,
                neighbor_views=None, now=None):
        """Resolve and validate approved normalized cause inputs for one Radio risk sample."""
        if not isinstance(quality, dict) or quality.get("status") not in ("DETECTED", "PERSISTENT"):
            return {}
        now_int = int(now) if now is not None else int(time.time())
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

        raw = {}
        if self.measurement_source is not None:
            supplied = self.measurement_source(radio, quality, snapshot, detail_frame, neighbor_views, now_int)
            if isinstance(supplied, dict):
                raw = supplied

        out = {}
        ap_binding, radio_num = _physical_radio_identity(radio)
        d03_obs, d07_obs = _extract_validated_detail(radio, snapshot, detail_frame, worker, now_int)

        # 1. RF01: strictly separate measured vs estimated vs indirect Airtime contracts
        if isinstance(raw.get("rf01"), dict):
            item = raw["rf01"]
            kind = item.get("kind")
            peers = item.get("peers") or []
            if kind == "measured":
                if not approval.permits(snapshot.field_tag, "rf01_measured", radio.observed_at, now_int):
                    out["rf01"] = _retract_payload("rf01", radio.radio_id, approval_valid=False, observed_at=radio.observed_at)
                else:
                    manifest = _as_json_str(item.get("counter_manifest"))
                    try:
                        res = inspect_counter_pair(manifest)
                    except (ParseError, ValueError, TypeError):
                        res = None
                    if res is None or res.get("conditional_counter_percent") is None:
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
                    manifest = _as_json_str(item.get("estimate_manifest"))
                    try:
                        res = estimated_transmission(manifest)
                    except (ParseError, ValueError, TypeError):
                        res = None
                    if res is None or res.get("estimated_transmission_percent") is None:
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
                    epoch_ok = True
                    source_conflict = False
                    obs_at = item.get("observed_at", radio.observed_at)
                    if item.get("counter_pair") is not None:
                        try:
                            pair = inspect_epoch_pair(_as_json_str(item["counter_pair"]))
                            if pair["status"] != "conditional_delta":
                                epoch_ok = False
                                source_conflict = True
                            else:
                                obs_at = pair["interval_end"]
                        except (ParseError, ValueError, TypeError):
                            epoch_ok = False
                            source_conflict = True
                    out["rf01"] = {
                        "target": {"radio_id": radio.radio_id, "epoch_valid": epoch_ok, "source_conflict": source_conflict,
                                   "observed_at": obs_at, "overlap_ratio": item.get("overlap_ratio"),
                                   "active_traffic": item.get("active_traffic"), "airtime_method": "indirect",
                                   "field_validated": epoch_ok, "airtime_percent": item.get("airtime_percent"),
                                   "source": "attested-indirect-occupancy"},
                        "peers": peers,
                    }

        # 2. RF02: low-rate active client with counter-epoch verification when pair supplied
        if isinstance(raw.get("rf02"), dict):
            item = raw["rf02"]
            if not approval.permits(snapshot.field_tag, "rf02", radio.observed_at, now_int):
                out["rf02"] = _retract_payload("rf02", radio.radio_id, approval_valid=False, observed_at=radio.observed_at)
            else:
                epoch_ok = bool(item.get("epoch_valid", True))
                source_conflict = bool(item.get("source_conflict", False))
                obs_at = item.get("observed_at", radio.observed_at)
                if item.get("counter_pair") is not None:
                    try:
                        pair = inspect_epoch_pair(_as_json_str(item["counter_pair"]))
                        if pair["status"] != "conditional_delta":
                            epoch_ok = False
                            source_conflict = True
                        else:
                            obs_at = pair["interval_end"]
                    except (ParseError, ValueError, TypeError):
                        epoch_ok = False
                        source_conflict = True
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
            nb = _inspect_neighbor_view(radio, snapshot, neighbor_views, now_int)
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

        # 4. RF08: verified management frame counter pair via counter_epoch.inspect_epoch_pair
        if isinstance(raw.get("rf08"), dict):
            item = raw["rf08"]
            if not approval.permits(snapshot.field_tag, "rf08", radio.observed_at, now_int):
                out["rf08"] = _retract_payload("rf08", radio.radio_id, approval_valid=False, observed_at=radio.observed_at)
            else:
                try:
                    pair = inspect_epoch_pair(_as_json_str(item.get("counter_pair")))
                except (ParseError, ValueError, TypeError):
                    pair = None
                if pair is None:
                    out["rf08"] = {
                        "prev": {"radio_id": radio.radio_id, "counter_verified": False},
                        "curr": {"radio_id": radio.radio_id, "counter_verified": False, "source": "attested-rf08"},
                    }
                elif pair["status"] != "conditional_delta" or pair.get("unit") != "frames":
                    decreased = "counter_decrease" in (pair.get("boundary_reasons") or ())
                    out["rf08"] = {
                        "prev": {"radio_id": radio.radio_id, "counter_verified": True, "epoch": "prev", "source": "attested-rf08"},
                        "curr": {"radio_id": radio.radio_id, "counter_verified": True, "epoch": "changed",
                                 "counter_reset_or_decrease": decreased, "source": "attested-rf08"},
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

        # 5. AP01: validated live D03 context + counter_epoch.inspect_epoch_pair error deltas
        if isinstance(raw.get("ap01"), dict):
            item = raw["ap01"]
            if not approval.permits(snapshot.field_tag, "ap01", radio.observed_at, now_int):
                out["ap01"] = _retract_payload("ap01", radio.radio_id, approval_valid=False, observed_at=radio.observed_at)
            elif d03_obs is not None:
                deltas = {}
                epoch_ok = True
                source_conflict = False
                for field_name, pair_key in (
                    ("reset_delta", "reset_pair"),
                    ("tx_timeout_delta", "tx_timeout_pair"),
                    ("drop_delta", "drop_pair"),
                    ("rx_crc_delta", "rx_crc_pair"),
                ):
                    if item.get(pair_key) is None:
                        continue
                    try:
                        pair = inspect_epoch_pair(_as_json_str(item[pair_key]))
                    except (ParseError, ValueError, TypeError):
                        epoch_ok = False
                        source_conflict = True
                        break
                    if pair["status"] != "conditional_delta":
                        epoch_ok = False
                        source_conflict = True
                        break
                    deltas[field_name] = int(pair["conditional_delta_decimal"])
                out["ap01"] = {
                    "radio_id": radio.radio_id,
                    "requested_radio": d03_obs["requested_radio"],
                    "observed_at": d03_obs["received_at"],
                    "overlap_ratio": item.get("overlap_ratio"),
                    "epoch_valid": epoch_ok and bool(deltas),
                    "counter_epoch_verified": epoch_ok and bool(deltas),
                    "source_conflict": source_conflict,
                    "field_validated": epoch_ok,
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
                half_duplex = any(p.get("duplex") == "half" for p in uplink_rows)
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
            out[missing_key] = _retract_payload(missing_key, radio.radio_id, approval_valid=True, observed_at=None)

        if out:
            self._active_domains[inc_key] = set(out)
            if len(self._active_domains) > 512:
                oldest = next(iter(self._active_domains))
                del self._active_domains[oldest]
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
