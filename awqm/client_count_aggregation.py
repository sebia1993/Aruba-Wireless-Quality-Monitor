"""Policy-linked display aggregation for unique active clients from show ap association.

Separates display-level active client totals (full / partial / last-full-success /
single-controller scope) from the strict RF correlation time-alignment contract
(150s / max_skew=45s). Never mixes BSS connection sums with unique active MACs
and never exposes raw client MACs, BSSIDs, or SSIDs into read models.
"""
from math import isfinite

from .cli_response import PARSE_REASON_LABELS
from .radio_observation_status import evaluate_publication_status

ASSOCIATION_COMMAND = "show ap association"
ASSOCIATION_DISPLAY_GRACE_SECONDS = 30
STRICT_RF_ASSOCIATION_TTL_SECONDS = 150
CLUSTER_CLIENT_MAX_SKEW_SECONDS = 45

CLIENT_COUNT_MODES = (
    "full",
    "partial",
    "stale_last_full",
    "unavailable",
    "scope_unsupported",
)

CLIENT_COUNT_REASON_LABELS = {
    "ok": "등록 전체 WLC 최신 집계",
    "partial_coverage": "일부 WLC만 최신 관측 (부분 집계 · 전체 합계 아님)",
    "no_current_coverage": "현재 유효한 단말 관측 없음",
    "refresh_delayed": "예정 단말 수집 주기 초과",
    "clock_skew": "시스템 시각 역전 또는 미래 시각 감지",
    "awaiting_first_collection": "첫 단말 수집 대기",
    "disconnected": "장비 연결 종료",
    "reconnecting": "장비 재접속 대기",
    "session_reconnected": "재접속 후 새 단말 관측 대기",
    "paused": "수집 일시 중지",
    "parse_error": "단말 응답 해석 실패",
    "partial": "일부 단말 행 제외로 미확정",
    "transport_error": "CLI 통신 실패",
    "worker_error": "수집 워커 처리 오류",
    "auth_blocked": "인증 또는 호스트 키 확인 필요",
    "cpu_protection": "CPU 보호 정책으로 보류",
    "budget_deferred": "CLI 시간 예산으로 보류",
    "withheld": "보호 정책 또는 권한 조건으로 보류",
    "permission_denied": "단말 명령 권한 부족",
    "unsupported": "단말 명령 미지원",
    "storage_error": "진단 DB 저장 실패",
    "pending_writes": "진단 DB 쓰기 미완료",
    "disk_protection": "디스크 공간 부족으로 저장 중지",
    "publication_expired": "대시보드 게시 주기(20초) 초과",
    "never_published": "초기 게시 대기",
    "single_controller_observed": "선택 WLC 단독 고유 활성 단말 집계",
    "single_controller_unavailable": "선택 WLC의 최신 단말 관측 없음",
    "filter_not_supported_for_unique_clients": "대역·검색·Radio 상태 필터에서는 WLC 고유 단말 합계를 분리 집계할 수 없음",
    **PARSE_REASON_LABELS,
}


def cluster_association_cohorts(groups, samples, *, max_skew=CLUSTER_CLIENT_MAX_SKEW_SECONDS):
    """Independently deduplicate already-fresh snapshots in mutually proven groups."""
    from .aos8 import merge_association_tables
    scopes = []
    for members in groups:
        slots = tuple(sorted(members))
        observed = tuple(slot for slot in slots if slot in samples)
        if not observed:
            continue
        times = [samples[slot].observed_at for slot in observed]
        if max(times) - min(times) > max_skew:
            continue
        active, conflicts = merge_association_tables(samples[slot].data for slot in observed)
        scopes.append({"members": slots, "observed_members": observed, "active": len(active),
                       "conflicts": len(conflicts), "observed_at": min(times), "newest_at": max(times)})
    return tuple(scopes)


def scheduled_association_window(scheduled_interval, mode="safe", *, grace=ASSOCIATION_DISPLAY_GRACE_SECONDS):
    """Single source of truth for association display freshness window in seconds."""
    if isinstance(scheduled_interval, (int, float)) and isfinite(scheduled_interval) and 1 <= scheduled_interval <= 7200:
        base = float(scheduled_interval)
    else:
        base = 300.0 if mode == "safe" else 120.0
    return int(base + grace)


def evaluate_association_freshness(
    observed_at,
    now,
    *,
    scheduled_interval=None,
    mode="safe",
    next_due_at=None,
    grace=ASSOCIATION_DISPLAY_GRACE_SECONDS,
):
    """Evaluate display-level freshness of show ap association against its real poll policy."""
    limit = scheduled_association_window(scheduled_interval, mode, grace=grace)
    if observed_at is None:
        return False, "awaiting_first_collection", limit
    age = int(now) - int(observed_at)
    if age < 0:
        return False, "clock_skew", limit
    effective_limit = limit
    if (
        isinstance(next_due_at, (int, float))
        and isfinite(next_due_at)
        and next_due_at >= observed_at
    ):
        due_limit = int(next_due_at - observed_at) + grace
        effective_limit = min(max(limit, due_limit), limit + grace)
    if age <= effective_limit:
        return True, "ok", effective_limit
    return False, "refresh_delayed", effective_limit


def evaluate_controller_association_status(
    controller,
    snap,
    *,
    now,
    active_clients=None,
    conflicting_clients=None,
    storage_error=None,
    publication_state=None,
):
    """Determine one WLC's association freshness & status without exposing client MACs."""
    snap = snap or {}
    mode = snap.get("mode", "safe")
    connected = bool(snap.get("connected"))
    blocked = snap.get("blocked")
    paused = bool(snap.get("paused"))
    maintenance = bool(snap.get("maintenance"))
    generation = int(snap.get("generation") or 0)
    retry_after = snap.get("retry_after_seconds")
    disabled = set(snap.get("disabled") or ())

    cmd_status = snap.get("status") or "not_run"
    reason_code = snap.get("reason_code")
    attempt_at = snap.get("attempt_at")
    last_success_at = snap.get("last_success_at")
    last_success_gen = snap.get("last_success_generation")
    scheduled_interval = snap.get("scheduled_interval")
    next_due_at = snap.get("next_due_at")
    skip_reason = snap.get("protection_skip_reason")
    skip_at = snap.get("protection_skip_at")

    fresh_ok, fresh_reason, window_seconds = evaluate_association_freshness(
        last_success_at,
        now,
        scheduled_interval=scheduled_interval,
        mode=mode,
        next_due_at=next_due_at,
    )

    pub_status = (publication_state or {}).get("status", "ok")
    pub_reason = (publication_state or {}).get("reason", "ok")
    effective_storage_error = storage_error or (publication_state or {}).get("storage_error")

    if effective_storage_error or pub_status == "storage_failed":
        status = "storage_failed"
        reason = (
            "disk_protection"
            if effective_storage_error == "disk_protection"
            else ("pending_writes" if effective_storage_error == "pending_writes" else "storage_error")
        )
        fresh = False
    elif pub_status == "publication_delayed":
        status = "publication_delayed"
        reason = pub_reason
        fresh = False
    elif cmd_status in ("permission_denied", "unsupported") or ASSOCIATION_COMMAND in disabled:
        status = "permission_denied"
        reason = "unsupported" if cmd_status == "unsupported" else "permission_denied"
        fresh = False
    elif cmd_status in ("cpu_protection", "budget_deferred", "withheld"):
        status = "protection_withheld"
        reason = reason_code or cmd_status
        fresh = False
    elif (
        skip_reason
        and (last_success_at is None or (skip_at is not None and skip_at >= last_success_at))
        and (attempt_at is None or (skip_at is not None and skip_at >= attempt_at))
    ):
        status = "protection_withheld"
        reason = skip_reason
        fresh = False
    elif cmd_status in ("parse_error", "transport_error", "partial", "worker_error"):
        status = "failed"
        reason = reason_code or cmd_status
        fresh = False
    elif blocked:
        status = "failed"
        reason = "auth_blocked"
        fresh = False
    elif paused or maintenance:
        status = "delayed" if last_success_at is not None else "not_run"
        reason = "paused"
        fresh = False
    elif last_success_at is None:
        status = "not_run"
        reason = "awaiting_first_collection"
        fresh = False
    elif not connected:
        status = "delayed"
        reason = "reconnecting" if (retry_after is not None and retry_after > 0) else "disconnected"
        fresh = False
    elif last_success_gen is not None and generation and last_success_gen != generation:
        status = "delayed"
        reason = "session_reconnected"
        fresh = False
    elif not fresh_ok:
        status = "delayed"
        reason = fresh_reason
        fresh = False
    else:
        status = "observed"
        reason = "ok"
        fresh = True

    return {
        "controller": controller,
        "status": status,
        "reason": reason,
        "fresh": fresh,
        "active_clients": int(active_clients) if (fresh and active_clients is not None) else None,
        "conflicting_clients": int(conflicting_clients) if (fresh and conflicting_clients is not None) else None,
        "last_attempt_at": attempt_at,
        "last_success_at": last_success_at,
        "next_due_at": next_due_at if (connected and not paused and not maintenance and status != "permission_denied") else None,
        "scheduled_interval": scheduled_interval,
        "freshness_window_seconds": window_seconds,
        "generation": generation,
    }


def evaluate_client_count_view(
    raw_state,
    meta,
    now,
    *,
    pending_writes=False,
    controller="",
    band="",
    query="",
    freshness="",
    risk_status="",
    inventory_ip="",
    ap_group="",
):
    """Re-evaluate full / partial / last-full-success / filtered-scope client count at read time."""
    pub_state = evaluate_publication_status(meta, now, pending_writes=pending_writes)
    pub_ok = pub_state["status"] == "ok"

    unsupported_filters = [
        name
        for name, val in (
            ("q", query),
            ("band", band),
            ("freshness", freshness),
            ("risk_status", risk_status),
            ("inventory_ip", inventory_ip),
            ("ap_group", ap_group),
        )
        if val
    ]

    # Graceful fallback when legacy callers publish meta without Engine's client_count state.
    if not isinstance(raw_state, dict):
        expected = meta.get("expected_controllers")
        coverage = meta.get("association_coverage") if pub_ok else 0
        active = meta.get("active_clients") if pub_ok else None
        conflicts = meta.get("client_conflicts") if pub_ok else None
        if unsupported_filters:
            mode = "scope_unsupported"
            reason = "filter_not_supported_for_unique_clients"
        elif controller:
            mode = "scope_unsupported"
            reason = "single_controller_unavailable"
        elif not pub_ok:
            mode = "unavailable"
            reason = pub_state["reason"]
        elif expected and coverage == expected and active is not None:
            mode = "full"
            reason = "ok"
        elif coverage and active is not None and expected and coverage < expected:
            mode = "partial"
            reason = "partial_coverage"
        else:
            mode = "unavailable"
            reason = "no_current_coverage"
        return {
            "basis": "unique_active_client_macs_from_association",
            "bss_count_distinct": True,
            "mode": mode,
            "reason": reason,
            "full": {
                "active_clients": active if mode == "full" else None,
                "conflicting_clients": conflicts if mode == "full" else None,
                "coverage": coverage if (pub_ok and coverage is not None) else 0,
                "expected_controllers": expected if expected is not None else 0,
                "observed_at": meta.get("published_at") if mode == "full" else None,
                "newest_observed_at": meta.get("published_at") if mode == "full" else None,
            },
            "partial": {
                "active_clients": active if mode == "partial" else None,
                "conflicting_clients": conflicts if mode == "partial" else None,
                "coverage": coverage if (pub_ok and coverage is not None) else 0,
                "expected_controllers": expected if expected is not None else 0,
                "observed_controllers": [],
                "missing_controllers": [],
                "observed_at": meta.get("published_at") if mode == "partial" else None,
                "newest_observed_at": meta.get("published_at") if mode == "partial" else None,
            },
            "last_full_success": None,
            "scope": {
                "kind": "unsupported_filter" if unsupported_filters else ("single_controller" if controller else "all_registered"),
                "controller": controller or None,
                "unsupported_filters": unsupported_filters,
                "active_clients": None,
                "conflicting_clients": None,
                "observed_at": None,
                "reason": reason,
            },
            "controllers": [],
            "policy": {
                "display_grace_seconds": ASSOCIATION_DISPLAY_GRACE_SECONDS,
                "strict_rf_association_ttl_seconds": STRICT_RF_ASSOCIATION_TTL_SECONDS,
            },
        }

    expected = int(raw_state.get("expected_controllers") or 0)
    raw_controllers = raw_state.get("controllers") or {}
    evaluated_controllers = {}
    for cname in sorted(raw_controllers):
        entry = raw_controllers[cname]
        evaluated_controllers[cname] = evaluate_controller_association_status(
            cname,
            entry.get("snapshot"),
            now=now,
            active_clients=entry.get("active_clients"),
            conflicting_clients=entry.get("conflicting_clients"),
            storage_error=meta.get("storage_error") or ("pending_writes" if pending_writes else None),
            publication_state=pub_state,
        )

    observed_ctrls = [c for c, item in evaluated_controllers.items() if item["fresh"]]
    missing_ctrls = [
        {
            "controller": c,
            "status": item["status"],
            "reason": item["reason"],
            "last_success_at": item["last_success_at"],
            "next_due_at": item["next_due_at"],
        }
        for c, item in evaluated_controllers.items()
        if not item["fresh"]
    ]

    # Verify whether the pre-merged Engine cohort is still completely fresh at read time
    # (guards against wall-clock jumps or expiry occurring between Engine pulses).
    cohort_controllers = list(raw_state.get("cohort_controllers") or ())
    cohort_valid = (
        pub_ok
        and bool(cohort_controllers)
        and set(cohort_controllers) == set(observed_ctrls)
    )
    cohort_active = raw_state.get("cohort_active_clients") if cohort_valid else None
    cohort_conflicts = raw_state.get("cohort_conflicting_clients") if cohort_valid else None
    cohort_oldest = raw_state.get("cohort_observed_at") if cohort_valid else None
    cohort_newest = raw_state.get("cohort_newest_observed_at") if cohort_valid else None

    raw_last_full = raw_state.get("last_full_success")
    last_full = None
    if isinstance(raw_last_full, dict) and raw_last_full.get("active_clients") is not None:
        last_full = {
            "active_clients": int(raw_last_full["active_clients"]),
            "conflicting_clients": int(raw_last_full.get("conflicting_clients") or 0),
            "coverage": int(raw_last_full.get("coverage") or expected),
            "expected_controllers": int(raw_last_full.get("expected_controllers") or expected),
            "observed_at": raw_last_full.get("observed_at"),
            "newest_observed_at": raw_last_full.get("newest_observed_at"),
            "stale": True,
        }

    # Determine effective mode, full/partial separation, and scope handling.
    full_block = {
        "active_clients": None,
        "conflicting_clients": None,
        "coverage": len(observed_ctrls) if pub_ok else 0,
        "expected_controllers": expected,
        "observed_at": None,
        "newest_observed_at": None,
    }
    partial_block = {
        "active_clients": None,
        "conflicting_clients": None,
        "coverage": len(observed_ctrls) if pub_ok else 0,
        "expected_controllers": expected,
        "observed_controllers": observed_ctrls if pub_ok else [],
        "missing_controllers": missing_ctrls,
        "observed_at": None,
        "newest_observed_at": None,
    }
    scope_block = {
        "kind": "all_registered",
        "controller": controller or None,
        "unsupported_filters": unsupported_filters,
        "active_clients": None,
        "conflicting_clients": None,
        "observed_at": None,
        "reason": "ok",
    }

    if unsupported_filters:
        mode = "scope_unsupported"
        reason = "filter_not_supported_for_unique_clients"
        scope_block["kind"] = "unsupported_filter"
        scope_block["reason"] = reason
    elif controller:
        scope_block["kind"] = "single_controller"
        item = evaluated_controllers.get(controller)
        if item is not None and item["fresh"] and item["active_clients"] is not None:
            mode = "partial" if expected > 1 else "full"
            reason = "single_controller_observed"
            scope_block["active_clients"] = item["active_clients"]
            scope_block["conflicting_clients"] = item["conflicting_clients"]
            scope_block["observed_at"] = item["last_success_at"]
            scope_block["reason"] = reason
            if expected == 1:
                full_block.update(
                    active_clients=item["active_clients"],
                    conflicting_clients=item["conflicting_clients"],
                    coverage=1,
                    observed_at=item["last_success_at"],
                    newest_observed_at=item["last_success_at"],
                )
                if last_full is not None:
                    last_full["stale"] = False
        else:
            mode = "stale_last_full" if (expected == 1 and last_full is not None) else "unavailable"
            reason = item["reason"] if item is not None else "single_controller_unavailable"
            scope_block["reason"] = reason
    elif not pub_ok:
        mode = "stale_last_full" if last_full is not None else "unavailable"
        reason = pub_state["reason"]
        scope_block["reason"] = reason
    elif expected > 0 and cohort_valid and len(observed_ctrls) == expected and cohort_active is not None:
        mode = "full"
        reason = "ok"
        full_block.update(
            active_clients=int(cohort_active),
            conflicting_clients=int(cohort_conflicts or 0),
            coverage=expected,
            observed_at=cohort_oldest,
            newest_observed_at=cohort_newest,
        )
        if last_full is not None:
            last_full["stale"] = False
        scope_block["active_clients"] = int(cohort_active)
        scope_block["conflicting_clients"] = int(cohort_conflicts or 0)
        scope_block["observed_at"] = cohort_oldest
    elif cohort_valid and 0 < len(observed_ctrls) < expected and cohort_active is not None:
        mode = "partial"
        reason = "partial_coverage"
        partial_block.update(
            active_clients=int(cohort_active),
            conflicting_clients=int(cohort_conflicts or 0),
            coverage=len(observed_ctrls),
            observed_controllers=observed_ctrls,
            observed_at=cohort_oldest,
            newest_observed_at=cohort_newest,
        )
        scope_block["reason"] = reason
    elif len(observed_ctrls) > 0 and not cohort_valid:
        # One or more WLCs expired between Engine pulses; do not reuse stale cohort total.
        any_clock_skew = any(item["reason"] == "clock_skew" for item in evaluated_controllers.values())
        mode = "stale_last_full" if last_full is not None else "unavailable"
        reason = "clock_skew" if any_clock_skew else "refresh_delayed"
        scope_block["reason"] = reason
    else:
        any_clock_skew = any(item["reason"] == "clock_skew" for item in evaluated_controllers.values())
        mode = "stale_last_full" if last_full is not None else "unavailable"
        if any_clock_skew:
            reason = "clock_skew"
        elif missing_ctrls and all(m["reason"] == "awaiting_first_collection" for m in missing_ctrls):
            reason = "awaiting_first_collection"
        elif last_full is not None:
            reason = missing_ctrls[0]["reason"] if len(missing_ctrls) == 1 else "refresh_delayed"
        else:
            reason = missing_ctrls[0]["reason"] if len(missing_ctrls) == 1 else "no_current_coverage"
        scope_block["reason"] = reason

    visible_controllers = (
        [evaluated_controllers[controller]] if controller and controller in evaluated_controllers else
        [evaluated_controllers[c] for c in sorted(evaluated_controllers)]
    )

    return {
        "basis": "unique_active_client_macs_from_association",
        "bss_count_distinct": True,
        "mode": mode,
        "reason": reason,
        "full": full_block,
        "partial": partial_block,
        "last_full_success": last_full,
        "scope": scope_block,
        "controllers": visible_controllers,
        "policy": {
            "display_grace_seconds": ASSOCIATION_DISPLAY_GRACE_SECONDS,
            "strict_rf_association_ttl_seconds": STRICT_RF_ASSOCIATION_TTL_SECONDS,
        },
    }
