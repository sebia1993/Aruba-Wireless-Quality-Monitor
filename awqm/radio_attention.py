"""Separated observation-based Radio attention candidates vs. locally-attested policy quality.

Read-only reference evaluator built on the baseline unvalidated Radio thresholds
from awqm.analysis (utilization 50/75%, interference 10/30%, noise floor >-90/>-80 dBm).

Strict invariants:
- Explicitly marked field_validated=False and reference_only=True.
- Uses only valid numeric fields; missing/invalid fields are NEVER treated as normal.
- Never writes to Store, QualityLedger, Incidents, LiveClients, LiveNeighbors, or job queues.
- Never weakens or bypasses local operator attestation or risk_status filter semantics.
"""
from math import isfinite

from .model import number

UTILIZATION_RANGE = (0, 100)
UTILIZATION_WATCH = 50
UTILIZATION_DANGER = 75

INTERFERENCE_RANGE = (0, 100)
INTERFERENCE_WATCH = 10
INTERFERENCE_DANGER = 30

NOISE_RANGE = (-130, 0)
NOISE_WATCH = -90
NOISE_DANGER = -80

OBSERVATION_ATTENTION_LIMIT = 12

# Unknown/partial evidence is ungraded, not a current warning.
_REFERENCE_SEVERITY_ORDER = {"danger": 0, "watch": 1, "normal_reference": 2}


def reference_severity_rank(status):
    return _REFERENCE_SEVERITY_ORDER.get(status, 3)


REFERENCE_THRESHOLDS = {
    "utilization": {"watch": UTILIZATION_WATCH, "danger": UTILIZATION_DANGER, "operator": ">=", "unit": "%"},
    "interference": {"watch": INTERFERENCE_WATCH, "danger": INTERFERENCE_DANGER, "operator": ">=", "unit": "%"},
    "noise": {"watch": NOISE_WATCH, "danger": NOISE_DANGER, "operator": ">", "unit": "dBm"},
}

OBSERVATION_ATTENTION_STATUSES = (
    "danger",
    "watch",
    "normal_reference",
    "measurement_check_needed",
    "incomplete",
    "unmeasured",
    "unavailable",
)

OBSERVATION_ATTENTION_REASON_LABELS = {
    "ok": "기준선 참고 평가 완료",
    "threshold_exceeded": "기준선 참고 임계치 초과",
    "threshold_exceeded_partial_metrics": "기준선 참고 임계치 초과 (일부 지표 누락)",
    "simultaneous_zero_nf_danger": "사용률·간섭률 동시 0% · NF 위험 초과(측정 확인 필요 · 위험 참고 제외)",
    "within_reference_thresholds": "유효 3개 지표 모두 기준선 이내 (현장 미검증 참고)",
    "missing_metrics_not_assumed_normal": "일부 지표 누락 · 정상으로 간주하지 않음",
    "all_metrics_missing": "사용률·간섭률·NF 유효 측정값 없음",
    "no_observations_in_scope": "선택 범위에 저장된 Radio 관측 없음",
    "partial_coverage": "일부 Radio만 완전 평가됨 (부분 coverage)",
    "field_approval_missing_or_expired": "현재 연결에서 유효한 품질 평가 없음",
    "candidate_period_unconfirmed": "해당 관측의 실효 수집 주기 미확인",
    "candidate_period_elapsed": "해당 관측의 수집 주기 3회 경과",
    "stale_or_unconfirmed": "현재 유효한 관측 미확인",
}


def _metric_trigger(metric, value, watch, danger, *, strict_gt=False, unit=""):
    if strict_gt:
        if value > danger:
            level, threshold, op = "danger", danger, ">"
        elif value > watch:
            level, threshold, op = "watch", watch, ">"
        else:
            return None
    else:
        if value >= danger:
            level, threshold, op = "danger", danger, ">="
        elif value >= watch:
            level, threshold, op = "watch", watch, ">="
        else:
            return None
    label = {"utilization": "사용률", "interference": "간섭률", "noise": "NF"}[metric]
    formatted = int(value) if float(value).is_integer() else round(value, 1)
    thr_fmt = int(threshold) if float(threshold).is_integer() else round(threshold, 1)
    return {
        "metric": metric,
        "value": formatted,
        "unit": unit,
        "level": level,
        "threshold": thr_fmt,
        "operator": op,
        "summary": f"{label} {formatted}{unit} ({op}{thr_fmt}{unit})",
    }


def _trigger_margin(trigger):
    """Normalized exceedance margin for deterministic priority ordering within same severity."""
    metric = trigger["metric"]
    val = float(trigger["value"])
    threshold = float(trigger["threshold"])
    if metric == "utilization":
        return (val - threshold) / 25.0
    if metric == "interference":
        return (val - threshold) / 20.0
    return (val - threshold) / 10.0


def evaluate_radio_observation_attention(row, *, eligible, unavailable_reason=None, policy=None):
    """Evaluate one Radio row against unvalidated baseline reference thresholds.

    Only valid in-range fields are evaluated. Missing or invalid fields are tracked in
    `missing_fields` and are never treated as normal.
    Applies UI-015 / FIX-01: when pre-rounding utilization == 0 AND interference == 0
    AND noise > danger threshold, classifies as `measurement_check_needed` and excludes
    from reference danger candidates/alerts while preserving raw NF value and reason.
    """
    from .rf_quality_policy import DEFAULT_RF_POLICY, is_simultaneous_zero_nf_danger

    eff_policy = policy if policy is not None else DEFAULT_RF_POLICY
    observed_at = row.get("observed_at")
    if not eligible:
        return {
            "reference_only": True,
            "field_validated": False,
            "status": "unavailable",
            "reason": unavailable_reason or "stale_or_unconfirmed",
            "candidate": False,
            "evaluated": False,
            "complete_metrics": False,
            "partial_metrics": False,
            "measurement_check_needed": False,
            "valid_fields": [],
            "missing_fields": [],
            "triggers": [],
            "excluded_triggers": [],
            "observed_at": observed_at,
        }

    specs = (
        ("utilization", UTILIZATION_RANGE, eff_policy.util_watch, eff_policy.util_danger, False, "%"),
        ("interference", INTERFERENCE_RANGE, eff_policy.interf_watch, eff_policy.interf_danger, False, "%"),
        ("noise", NOISE_RANGE, eff_policy.noise_watch, eff_policy.noise_danger, True, "dBm"),
    )
    valid_fields = []
    missing_fields = []
    triggers = []
    parsed_vals = {}
    for name, (lo, hi), watch, danger, strict_gt, unit in specs:
        val = number(row.get(name), lo, hi)
        parsed_vals[name] = val
        if val is None:
            missing_fields.append(name)
            continue
        valid_fields.append(name)
        trig = _metric_trigger(name, val, watch, danger, strict_gt=strict_gt, unit=unit)
        if trig is not None:
            triggers.append(trig)

    if not valid_fields:
        return {
            "reference_only": True,
            "field_validated": False,
            "status": "unmeasured",
            "reason": "all_metrics_missing",
            "candidate": False,
            "evaluated": False,
            "complete_metrics": False,
            "partial_metrics": False,
            "measurement_check_needed": False,
            "valid_fields": [],
            "missing_fields": missing_fields,
            "triggers": [],
            "excluded_triggers": [],
            "observed_at": observed_at,
        }

    # UI-015 / FIX-01: Simultaneous pre-rounding 0% util & 0% interference with NF danger.
    if is_simultaneous_zero_nf_danger(
        parsed_vals.get("utilization"),
        parsed_vals.get("interference"),
        parsed_vals.get("noise"),
        policy=eff_policy,
    ):
        return {
            "reference_only": True,
            "field_validated": False,
            "status": "measurement_check_needed",
            "reason": "simultaneous_zero_nf_danger",
            "candidate": False,
            "evaluated": True,
            "complete_metrics": True,
            "partial_metrics": False,
            "measurement_check_needed": True,
            "valid_fields": valid_fields,
            "missing_fields": [],
            "triggers": [],
            "excluded_triggers": triggers,
            "observed_at": observed_at,
        }

    if triggers:
        has_danger = any(t["level"] == "danger" for t in triggers)
        return {
            "reference_only": True,
            "field_validated": False,
            "status": "danger" if has_danger else "watch",
            "reason": "threshold_exceeded_partial_metrics" if missing_fields else "threshold_exceeded",
            "candidate": True,
            "evaluated": True,
            "complete_metrics": not missing_fields,
            "partial_metrics": bool(missing_fields),
            "measurement_check_needed": False,
            "valid_fields": valid_fields,
            "missing_fields": missing_fields,
            "triggers": triggers,
            "excluded_triggers": [],
            "observed_at": observed_at,
        }

    if missing_fields:
        # Valid observed metrics are below watch, but missing fields cannot be assumed normal.
        return {
            "reference_only": True,
            "field_validated": False,
            "status": "incomplete",
            "reason": "missing_metrics_not_assumed_normal",
            "candidate": False,
            "evaluated": True,
            "complete_metrics": False,
            "partial_metrics": True,
            "measurement_check_needed": False,
            "valid_fields": valid_fields,
            "missing_fields": missing_fields,
            "triggers": [],
            "excluded_triggers": [],
            "observed_at": observed_at,
        }

    return {
        "reference_only": True,
        "field_validated": False,
        "status": "normal_reference",
        "reason": "within_reference_thresholds",
        "candidate": False,
        "evaluated": True,
        "complete_metrics": True,
        "partial_metrics": False,
        "measurement_check_needed": False,
        "valid_fields": valid_fields,
        "missing_fields": [],
        "triggers": [],
        "excluded_triggers": [],
        "observed_at": observed_at,
    }


def evaluate_current_candidate(row, *, now, publication, controller):
    """Use only the actual cadence of the matching committed service sample.

    This is a read-only reference window, not an extension to approval or SLA
    freshness. A failed, reconnected, or withheld source remains unconfirmed.
    """
    state = controller or {}
    if publication.get("status") != "ok":
        reason = publication.get("reason", "stale_or_unconfirmed")
    else:
        status, source_reason = state.get("observation_status"), state.get("reason")
        at = row.get("observed_at")
        interval = state.get("sample_radio_interval")
        if not state.get("connected") or not (status == "observed" or
                                              (status == "delayed" and source_reason == "refresh_delayed")):
            reason = source_reason or "stale_or_unconfirmed"
        elif at is None or at != state.get("last_radio_success_at") or at != state.get("last_db_commit_at"):
            reason = "stale_or_unconfirmed"
        elif type(interval) not in (int, float) or not isfinite(interval) or interval <= 0:
            reason = "candidate_period_unconfirmed"
        elif not 0 <= now - at <= 3 * interval:
            reason = "candidate_period_elapsed"
        else:
            reason = None
    return evaluate_radio_observation_attention(row, eligible=reason is None, unavailable_reason=reason)


def _candidate_sort_key(item):
    triggers = item["triggers"]
    danger_count = sum(1 for t in triggers if t["level"] == "danger")
    max_margin = max((_trigger_margin(t) for t in triggers), default=0.0)
    return (
        0 if item["status"] == "danger" else 1,
        -danger_count,
        -len(triggers),
        -round(max_margin, 6),
        -(int(item["observed_at"]) if isinstance(item.get("observed_at"), (int, float)) else 0),
        item["id"],
    )


def suspected_ap_summary(entries, *, total, page, limit):
    """Project the same ordered, eligible Radio observations into verified APs."""
    groups = {}
    unknown = 0
    for physical, radio in entries:
        if not physical:
            unknown += 1
            continue
        if physical not in groups:
            groups[physical] = {
                "ap_name": radio.get("ap_name"), "observed_at": radio.get("observed_at"),
                "radios": [], "controllers": [], "partial": False,
            }
        ap = groups[physical]
        ap["radios"].append(radio)
        stamp = radio.get("observed_at")
        if stamp is not None and (ap["observed_at"] is None or stamp > ap["observed_at"]):
            ap["observed_at"] = stamp
            ap["ap_name"] = radio.get("ap_name")
        controller = radio.get("controller")
        if controller and controller not in ap["controllers"]:
            ap["controllers"].append(controller)
        ap["partial"] |= bool(radio.get("partial_metrics"))
    offset = (page - 1) * limit
    return {
        "total": len(groups) if total is not None else None,
        "items": list(groups.values())[offset:offset + limit] if total is not None else [],
        "has_next": total is not None and offset + limit < len(groups),
        "unidentified_radios": unknown if total is not None else None,
    }


def summarize_radio_attention(
    scoped_records,
    *,
    available,
    publication_reason="ok",
    attested_items_all=(),
    attested_items_top=(),
    attested_assessed_rows=0,
    display_limit=OBSERVATION_ATTENTION_LIMIT,
    page=1,
    review_mode=None,
    include_suspected_aps=False,
):
    """Build separated observation-candidate and attested-policy summaries with explicit coverage."""
    scope_rows = len(scoped_records)
    eligible_rows = 0
    complete_metric_rows = 0
    partial_metric_rows = 0
    unmeasured_rows = 0
    unavailable_rows = 0
    danger_count = 0
    watch_count = 0
    normal_reference_count = 0
    measurement_check_needed_count = 0
    incomplete_count = 0
    unattested_eligible_rows = 0
    observed_rows = 0
    first_unavailable_reason = None
    candidates = []
    physical_by_radio = {}
    review_items = []

    for row, row_cls, obs_eval in scoped_records:
        st = obs_eval["status"]
        if st == "unavailable":
            unavailable_rows += 1
            if first_unavailable_reason is None:
                first_unavailable_reason = obs_eval["reason"]
            continue
        eligible_rows += 1
        if row_cls.get("attestation_status") == "aos8_observed":
            observed_rows += 1
        elif row_cls.get("attestation_status") != "attested":
            unattested_eligible_rows += 1
        if st == "unmeasured":
            unmeasured_rows += 1
            continue
        if obs_eval["complete_metrics"]:
            complete_metric_rows += 1
        elif obs_eval["partial_metrics"]:
            partial_metric_rows += 1
        if st == "danger":
            danger_count += 1
        elif st == "watch":
            watch_count += 1
        elif st == "normal_reference":
            normal_reference_count += 1
        elif st == "measurement_check_needed":
            measurement_check_needed_count += 1
        elif st == "incomplete":
            incomplete_count += 1

        if obs_eval["candidate"] or review_mode is not None:
            item = {
                "id": row["id"],
                "ap_name": row.get("ap_name"),
                "band": row.get("band"),
                "channel": row.get("channel"),
                "controller": row.get("controller"),
                "observed_at": row.get("observed_at"),
                "status": st,
                "reason": obs_eval["reason"],
                "triggers": obs_eval["triggers"],
                "excluded_triggers": obs_eval.get("excluded_triggers", []),
                "measurement_check_needed": bool(obs_eval.get("measurement_check_needed", False)),
                "valid_fields": obs_eval["valid_fields"],
                "missing_fields": obs_eval["missing_fields"],
                "partial_metrics": obs_eval["partial_metrics"],
                "utilization": row.get("utilization"),
                "interference": row.get("interference"),
                "noise": row.get("noise"),
                "observation_status": row_cls.get("observation_status"),
                "attestation_status": row_cls.get("attestation_status"),
                "risk_status": row.get("effective_risk_status", "UNKNOWN"),
                "incident_id": row.get("effective_incident_id"),
                "reference_only": True,
                "field_validated": False,
            }
            if obs_eval["candidate"]:
                candidates.append(item)
                if include_suspected_aps:
                    physical_by_radio[item["id"]] = row.get("_candidate_physical_ap")
            if review_mode is not None:
                utilization = number(row.get("utilization"), *UTILIZATION_RANGE)
                if review_mode == "attention" and not obs_eval["candidate"]:
                    continue
                if review_mode == "high_utilization" and (utilization is None or utilization < UTILIZATION_DANGER):
                    continue
                clients = row.get("clients")
                clients = clients if row_cls.get("display_fresh") and type(clients) is int and clients >= 0 else None
                review_items.append({**item, "clients": clients})

    if review_mode is None or include_suspected_aps:
        candidates.sort(key=_candidate_sort_key)
    evaluated_rows = complete_metric_rows + partial_metric_rows
    has_gaps = unavailable_rows > 0 or unmeasured_rows > 0 or partial_metric_rows > 0

    if not available:
        obs_status = "unavailable"
        obs_reason = publication_reason or "publication_expired"
        obs_total = None
    elif scope_rows == 0:
        obs_status = "unavailable"
        obs_reason = "no_observations_in_scope"
        obs_total = None
    elif eligible_rows == 0:
        obs_status = "unavailable"
        obs_reason = first_unavailable_reason or "stale_or_unconfirmed"
        obs_total = None
    elif evaluated_rows == 0:
        obs_status = "unmeasured"
        obs_reason = "all_metrics_missing"
        obs_total = None
    elif candidates:
        obs_status = "candidates_found"
        obs_reason = "partial_coverage" if has_gaps else "ok"
        obs_total = len(candidates)
    elif complete_metric_rows == 0:
        # Missing fields must never be treated as normal/0 confirmed.
        obs_status = "incomplete_metrics_only"
        obs_reason = "missing_metrics_not_assumed_normal"
        obs_total = None
    elif normal_reference_count == 0 and measurement_check_needed_count > 0:
        obs_status = "measurement_check_needed"
        obs_reason = "simultaneous_zero_nf_danger"
        obs_total = 0
    else:
        obs_status = "none_exceeded"
        obs_reason = "partial_coverage" if has_gaps else "ok"
        obs_total = 0

    if evaluated_rows == 0:
        coverage_status = "none"
    elif complete_metric_rows == scope_rows and scope_rows > 0:
        coverage_status = "full"
    else:
        coverage_status = "partial"

    offset = (page - 1) * display_limit
    if review_mode == "clients":
        review_items.sort(key=lambda item: (item["clients"] is None,
                          -(item["clients"] or 0), _candidate_sort_key(item)))
    elif review_mode is not None:
        review_items.sort(key=lambda item: (
            {"danger": 0, "watch": 1, "measurement_check_needed": 2, "incomplete": 3, "normal_reference": 4}.get(item["status"], 5),
            _candidate_sort_key(item)))
    listed = candidates if review_mode is None else review_items if available else []
    displayed_candidates = listed[offset:offset + display_limit]

    attested_total = len(attested_items_all) if attested_assessed_rows > 0 else None
    if not available:
        attested_reason = publication_reason or "publication_expired"
    elif attested_assessed_rows > 0:
        attested_reason = "ok"
    elif scope_rows == 0:
        attested_reason = "no_observations_in_scope"
    elif eligible_rows > 0:
        attested_reason = "field_approval_missing_or_expired"
    else:
        attested_reason = first_unavailable_reason or "stale_or_unconfirmed"

    return {
        "field_validated": False,
        "thresholds": REFERENCE_THRESHOLDS,
        "observation_candidates": {
            "reference_only": True,
            "field_validated": False,
            "basis": "current_valid_radio_observations_unvalidated_reference",
            "status": obs_status,
            "reason": obs_reason,
            "coverage_status": coverage_status,
            "scope_rows": scope_rows,
            "eligible_rows": eligible_rows,
            "evaluated_rows": evaluated_rows,
            "complete_metric_rows": complete_metric_rows,
            "partial_metric_rows": partial_metric_rows,
            "unmeasured_rows": unmeasured_rows,
            "unavailable_rows": unavailable_rows,
            "candidate_total": obs_total,
            "danger_count": danger_count,
            "watch_count": watch_count,
            "normal_reference_count": normal_reference_count,
            "measurement_check_needed_count": measurement_check_needed_count,
            "incomplete_count": incomplete_count,
            "display_limit": display_limit,
            "displayed_count": len(displayed_candidates),
            "truncated": len(listed) > display_limit,
            "page": page,
            "has_next": offset + display_limit < len(listed),
            "items": displayed_candidates,
            **({"suspected_aps": suspected_ap_summary(
                ((physical_by_radio[item["id"]], item) for item in candidates),
                total=obs_total, page=page, limit=display_limit,
            )} if include_suspected_aps else {}),
            **({"review_mode": review_mode, "review_matches": len(listed) if available else None}
               if review_mode is not None else {}),
        },
        "attested_policy": {
            "reference_only": False,
            "field_validated": False,
            "basis": "current_radio_quality",
            "observed_rows": observed_rows,
            "reason": attested_reason,
            "scope_rows": scope_rows,
            "assessed_rows": attested_assessed_rows,
            "unattested_rows": unattested_eligible_rows,
            "candidate_total": attested_total,
            "display_limit": display_limit,
            "displayed_count": len(attested_items_top),
            "truncated": len(attested_items_all) > display_limit,
            "items": list(attested_items_top),
        },
    }
