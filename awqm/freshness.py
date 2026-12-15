"""Unified observation freshness classifier (UI-017 & AGENTS.md 6-state alignment).

Distinguishes real observation age (normal / delayed / stale), waiting for first
due slot, uncollected / failed, deferred (preserving underlying data age),
field approval required, unsupported capability, and clock anomaly.

Pure read-only helper: never triggers collection, AP Down, Hang, or recovery.
"""
from math import isfinite

# Default grace period beyond scheduled interval before classifying as delayed.
DEFAULT_ALLOWED_DELAY_SECONDS = 10.0

FRESHNESS_LABELS = {
    "normal": "정상 수집",
    "delayed": "수집 지연",
    "stale": "데이터 오래됨",
    "waiting": "수집 대기",
    "uncollected": "미수집",
    "failed": "수집 실패",
    "deferred": "수집 보류",
    "approval_required": "현장 승인 필요",
    "unsupported": "기능 미지원",
    "clock_check_needed": "시각 확인 필요",
    "unknown": "확인 불가",
}

DEFER_REASON_LABELS = {
    "cpu_protection": "CPU 보호로 보류",
    "budget_deferred": "시간 예산으로 보류",
    "user_paused": "사용자 일시 중지",
    "paused": "사용자 일시 중지",
    "planned_maintenance": "계획 점검 중",
    "publish_failed": "화면 게시 실패",
}


def format_age_ko(seconds: float | None) -> str:
    if seconds is None or not isfinite(seconds) or seconds < 0:
        return "경과시간 미확인"
    whole = int(seconds)
    if whole < 60:
        return f"{whole}초 전"
    minutes, rem_s = divmod(whole, 60)
    if minutes < 60:
        return f"{minutes}분 {rem_s}초 전" if rem_s else f"{minutes}분 전"
    hours, rem_m = divmod(minutes, 60)
    if hours < 24:
        return f"{hours}시간 {rem_m}분 전" if rem_m else f"{hours}시간 전"
    days, rem_h = divmod(hours, 24)
    return f"{days}일 {rem_h}시간 전" if rem_h else f"{days}일 전"


def evaluate_freshness(
    *,
    last_observed_at: float | None,
    now: float,
    interval_seconds: float | None,
    allowed_delay: float = DEFAULT_ALLOWED_DELAY_SECONDS,
    metric_ttl: float | None = None,
    deferred_reason: str | None = None,
    approval_required: bool = False,
    unsupported: bool = False,
    last_attempt_at: float | None = None,
    last_attempt_status: str | None = None,
    last_attempt_reason: str | None = None,
    next_due_at: float | None = None,
    first_due_at: float | None = None,
    frozen_at: float | None = None,
    historical_ref_at: float | None = None,
    publish_failed: bool = False,
) -> dict:
    """Evaluate observation freshness for a single metric or target scope.

    Never mutates observation time on view open or publish retry.
    """
    ref_time = historical_ref_at if historical_ref_at is not None else (
        frozen_at if frozen_at is not None else now
    )
    frozen = frozen_at is not None
    historical = historical_ref_at is not None

    base = {
        "last_observed_at": last_observed_at,
        "reference_at": ref_time,
        "frozen": frozen,
        "historical": historical,
        "interval_seconds": interval_seconds,
        "allowed_delay": allowed_delay,
        "next_due_at": next_due_at,
        "last_attempt_at": last_attempt_at,
        "last_attempt_status": last_attempt_status,
        "last_attempt_reason": last_attempt_reason,
        "deferred_reason": deferred_reason,
        "publish_failed": bool(publish_failed),
        "age_seconds": None,
        "age_text": None,
        "underlying_age_state": None,
    }

    if unsupported:
        return {
            **base,
            "state": "unsupported",
            "agents_state": "기능 미지원",
            "label": FRESHNESS_LABELS["unsupported"],
            "short_text": "기능 미지원 · 이 장비에서 미제공",
        }

    if approval_required:
        return {
            **base,
            "state": "approval_required",
            "agents_state": "현장 승인 필요",
            "label": FRESHNESS_LABELS["approval_required"],
            "short_text": "현장 승인 필요 · 기본 수집만 유지",
        }

    if not isfinite(ref_time) or ref_time < 0:
        return {
            **base,
            "state": "unknown",
            "agents_state": "미측정",
            "label": FRESHNESS_LABELS["unknown"],
            "short_text": "확인 불가",
        }

    # Compute underlying data age if a valid observation exists.
    age_seconds = None
    age_state = None
    if last_observed_at is not None:
        if type(last_observed_at) not in (int, float) or not isfinite(last_observed_at):
            return {
                **base,
                "state": "unknown",
                "agents_state": "미측정",
                "label": FRESHNESS_LABELS["unknown"],
                "short_text": "확인 불가",
            }
        # Allow a tiny 2-second tolerance for monotonic/wall jitter; future timestamps are clock anomalies.
        if last_observed_at > ref_time + 2.0:
            return {
                **base,
                "state": "clock_check_needed",
                "agents_state": "미측정",
                "label": FRESHNESS_LABELS["clock_check_needed"],
                "short_text": "시각 확인 필요",
            }
        age_seconds = max(0.0, ref_time - last_observed_at)
        base["age_seconds"] = round(age_seconds, 1)
        base["age_text"] = format_age_ko(age_seconds)
        period = interval_seconds if (type(interval_seconds) in (int, float) and isfinite(interval_seconds) and interval_seconds > 0) else None
        delay_grace = max(0.0, float(allowed_delay)) if isfinite(allowed_delay) else DEFAULT_ALLOWED_DELAY_SECONDS
        if period is None:
            if metric_ttl is not None and age_seconds > metric_ttl:
                age_state = "stale"
            else:
                age_state = "unknown"
        else:
            one_deadline = period + delay_grace
            two_deadlines = 2.0 * period + delay_grace
            if (metric_ttl is not None and age_seconds > metric_ttl) or age_seconds > two_deadlines:
                age_state = "stale"
            elif age_seconds > one_deadline:
                age_state = "delayed"
            else:
                age_state = "normal"
        base["underlying_age_state"] = age_state

    # Deferred state preserves the underlying age status alongside the deferral reason.
    if deferred_reason:
        reason_text = DEFER_REASON_LABELS.get(deferred_reason, deferred_reason)
        if age_seconds is not None:
            age_suffix = f" · 마지막 정상 {base['age_text']}"
            if age_state == "stale":
                age_suffix += " (오래됨)"
            elif age_state == "delayed":
                age_suffix += " (지연)"
        else:
            age_suffix = " · 유효 관측 없음"
        return {
            **base,
            "state": "deferred",
            "agents_state": "실제 관측" if age_seconds is not None else "수집 대기",
            "label": FRESHNESS_LABELS["deferred"],
            "short_text": f"{reason_text}{age_suffix}",
        }

    # No valid observation yet.
    if last_observed_at is None:
        if last_attempt_status and last_attempt_status not in ("not_run", "scheduled", "running", "parsed", "success"):
            return {
                **base,
                "state": "failed",
                "agents_state": "수집 실패",
                "label": FRESHNESS_LABELS["failed"],
                "short_text": "미수집 · 마지막 시도 실패" + (f" ({last_attempt_reason})" if last_attempt_reason else ""),
            }
        if first_due_at is not None and ref_time < first_due_at + max(0.0, float(allowed_delay)):
            return {
                **base,
                "state": "waiting",
                "agents_state": "수집 대기",
                "label": FRESHNESS_LABELS["waiting"],
                "short_text": "수집 대기 · 첫 관측 예정",
            }
        if first_due_at is None and last_attempt_at is None and last_attempt_status in (None, "not_run", "scheduled"):
            return {
                **base,
                "state": "waiting",
                "agents_state": "수집 대기",
                "label": FRESHNESS_LABELS["waiting"],
                "short_text": "수집 대기",
            }
        return {
            **base,
            "state": "uncollected",
            "agents_state": "미측정",
            "label": FRESHNESS_LABELS["uncollected"],
            "short_text": "미수집 · 유효 관측 없음",
        }

    # Have a valid observation: classify by computed age state.
    if age_state == "unknown":
        return {
            **base,
            "state": "unknown",
            "agents_state": "실제 관측",
            "label": FRESHNESS_LABELS["unknown"],
            "short_text": f"확인 불가 · {base['age_text']}",
        }

    prefix = {"normal": "정상", "delayed": "지연", "stale": "오래됨"}[age_state]
    suffix = " · 화면 고정" if frozen else (" · 게시 실패" if publish_failed else "")
    return {
        **base,
        "state": age_state,
        "agents_state": "실제 관측",
        "label": FRESHNESS_LABELS[age_state],
        "short_text": f"{prefix} · {base['age_text']}{suffix}",
    }
