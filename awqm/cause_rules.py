"""Approved cause-candidate rule evaluators (RF01, RF02, RF07, RF08, AP01, AP02) and merge helper."""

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


def _eligible_evidence(item, source):
    """Restrict session-based evaluation to its normalized collector and evidence type."""
    return (item.get("field_validated") is True or
            (item.get("field_validated") is False and item.get("aos8_observed") is True
             and item.get("source") == "aos8-observed-" + source))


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
        if not _eligible_evidence(target, "indirect-activity"):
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
    if (target.get("field_validated") is False or source.startswith("aos8-observed-")) and (
            method != "indirect" or not _eligible_evidence(target, "rf02")):
        return _withheld("unverified_low_rate_evidence", target_code="RF02", source=source)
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
    observed = any("aos8_observed" in item or str(item.get("source", "")).startswith("aos8-observed-")
                   for item in (mgmt_prev, mgmt_curr))
    if observed and not all(_eligible_evidence(item, "rf08") for item in (mgmt_prev, mgmt_curr)):
        return _withheld("unverified_management_counter", target_code="RF08", source=mgmt_curr["source"])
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
        "basis": [f"observed_mgmt_delta={delta}" if observed else f"verified_mgmt_delta={delta}",
                  f"window_s={t1 - t0}"],
        "contrary_evidence": [],
        "client_attribution": "none",
        "limit": ("Observed management frame delta with configured threshold. Service impact unverified."
                  if observed else "No client attribution; verified management frame delta only; service impact unverified"),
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
    if not _eligible_evidence(radio_stats_obs, "d03-radio-stats"):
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
    if not _eligible_evidence(rf_obs, "rf-and-neighbors"):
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
    mapped = (port_obs.get("physical_uplink_verified") if port_obs.get("field_validated") is True
              else port_obs.get("physical_uplink_mapped"))
    if mapped is not True or not _eligible_evidence(port_obs, "d07-ap-port"):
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
