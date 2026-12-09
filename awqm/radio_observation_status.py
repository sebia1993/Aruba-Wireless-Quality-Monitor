"""Separated Radio observation status, display freshness, and reference-only projection.

Keeps strict analysis/storage/attestation contracts unchanged while exposing
independent collection, physical AP/Radio identification, DB commit, publication,
display freshness, and field quality attestation states.
"""
from collections import Counter
from math import isfinite

from .cli_response import PARSE_REASON_LABELS

RADIO_COMMAND = "show ap radio-summary"
ACTIVE_COMMAND = "show ap active details"
INVENTORY_COMMAND = "show ap database long"
CPU_COMMAND = "show cpuload"
RADIO_PIPELINE_COMMANDS = (CPU_COMMAND, RADIO_COMMAND, ACTIVE_COMMAND, INVENTORY_COMMAND)

# Baseline strict analysis limits (unchanged; kept here as single documentation/reference point).
STRICT_RADIO_TTL = {"safe": 360, "standard": 90}
STRICT_ACTIVE_TTL = 150
STRICT_INVENTORY_TTL = 660
PUBLICATION_TTL_SECONDS = 20

# Display freshness grace above scheduled Radio interval (accounts for 30s command timeout/round duration).
DISPLAY_GRACE_SECONDS = 30
MAX_UNIDENTIFIED_REFERENCES = 200

OBSERVATION_STATUSES = (
    "observed",
    "delayed",
    "failed",
    "protection_withheld",
    "permission_denied",
    "not_run",
    "unidentified",
    "storage_failed",
    "publication_delayed",
)

OBSERVATION_STATUS_LABELS = {
    "observed": "관측 성공",
    "delayed": "갱신 지연",
    "failed": "수집 실패",
    "protection_withheld": "보호 보류",
    "permission_denied": "권한 부족",
    "not_run": "미실행",
    "unidentified": "식별 불가",
    "storage_failed": "저장 실패",
    "publication_delayed": "게시 지연",
}

ATTESTATION_STATUSES = ("attested", "aos8_observed", "unattested", "not_evaluated")

ATTESTATION_STATUS_LABELS = {
    "attested": "현장 승인 평가",
    "aos8_observed": "AOS 8 관측 평가",
    "unattested": "현재 품질 평가 없음",
    "not_evaluated": "평가 보류",
}

IDENTIFICATION_REASON_MAP = {
    "inventory identity ambiguous": "inventory_identity_ambiguous",
    "AAC unknown or conflicting": "aac_unknown_or_conflicting",
    "local AP identity missing": "local_ap_identity_missing",
    "local AP identity ambiguous or missing": "local_ap_identity_ambiguous",
    "cross-controller inventory identity conflict": "cross_controller_identity_conflict",
    "physical radio identity ambiguous": "physical_radio_identity_ambiguous",
    "duplicate physical radio": "duplicate_physical_radio",
}

OBSERVATION_REASON_LABELS = {
    "ok": "정상 수집·식별·저장",
    "within_scheduled_interval": "예정 수집 주기 이내 (엄격 분석 창 경과)",
    "awaiting_first_collection": "첫 Radio 수집 대기",
    "connecting": "장비 연결 대기",
    "paused": "수집 일시 중지",
    "disconnected": "장비 연결 종료",
    "reconnecting": "장비 재접속 대기",
    "session_reconnected": "재접속 후 새 Radio 관측 대기",
    "refresh_delayed": "예정 수집 주기 초과",
    "clock_skew": "시스템 시각 역전 또는 미래 시각 감지",
    "not_in_latest_cycle": "최근 수집 회차에서 미관측",
    "newer_unidentified_observation_pending": "최신 원본 Radio는 식별 불가 (이전 저장값 유지)",
    "parse_error": "Radio 응답 해석 실패",
    "partial": "일부 Radio 행 제외로 미확정",
    "transport_error": "CLI 통신 실패",
    "worker_error": "수집 워커 처리 오류",
    "auth_blocked": "인증 또는 호스트 키 확인 필요",
    "cpu_protection": "CPU 보호 정책으로 보류",
    "budget_deferred": "CLI 시간 예산으로 보류",
    "withheld": "보호 정책 또는 권한 조건으로 보류",
    "permission_denied": "Radio 명령 권한 부족",
    "unsupported": "Radio 명령 미지원",
    "active_ap_missing": "활성 AP 목록 미수집",
    "active_ap_failed": "활성 AP 조회 실패",
    "active_ap_stale": "활성 AP 기준 시각 만료",
    "active_ap_permission_denied": "활성 AP 명령 권한 부족/미지원",
    "inventory_missing": "AP DB(Wired MAC) 미수집",
    "inventory_failed": "AP DB 조회 실패",
    "inventory_stale": "AP DB 기준 시각 만료",
    "inventory_permission_denied": "AP DB 명령 권한 부족/미지원",
    "radio_strict_window_exceeded": "엄격 분석 시간창 초과 (참고 관측만 표시)",
    "inventory_identity_ambiguous": "AP DB Wired MAC 누락 또는 중복",
    "aac_unknown_or_conflicting": "활성 AAC 소유권 미확인 또는 충돌",
    "local_ap_identity_missing": "로컬 AP 이름/IP 누락",
    "local_ap_identity_ambiguous": "중복 AP 이름/IP 또는 로컬 식별 불일치",
    "cross_controller_identity_conflict": "WLC 간 AP 물리 식별 충돌",
    "physical_radio_identity_ambiguous": "물리 Radio 슬롯 식별 불가",
    "duplicate_physical_radio": "동일 물리 Radio 중복 보고",
    "partial_unidentified": "일부 Radio 물리 식별 불가",
    "storage_error": "진단 DB 저장 실패",
    "pending_writes": "진단 DB 쓰기 미완료",
    "disk_protection": "디스크 공간 부족으로 저장 중지",
    "db_commit_failed": "진단 DB 커밋 실패",
    "publication_expired": "대시보드 게시 주기(20초) 초과",
    "never_published": "초기 게시 대기",
    "stale_or_unconfirmed": "이전 저장 관측 (현재 갱신 미확인)",
    "field_approval_missing": "현재 연결에서 품질 평가 조건 미충족",
    "field_approval_expired": "품질 평가 유효 기간 경과",
    "strict_window_elapsed": "엄격 분석 시간창 경과",
    "approved": "현장 승인 유효",
    "aos8_observed": "현재 AOS 8 연결에서 수집한 관측값으로 평가",
    **PARSE_REASON_LABELS,
}


def normalize_identification_reason(reason):
    if not isinstance(reason, str) or not reason:
        return "physical_radio_identity_ambiguous"
    return IDENTIFICATION_REASON_MAP.get(reason, reason)


def scheduled_radio_window(scheduled_interval, mode="safe", *, grace=DISPLAY_GRACE_SECONDS):
    """Single source of truth for display-freshness duration in seconds."""
    if isinstance(scheduled_interval, (int, float)) and isfinite(scheduled_interval) and 1 <= scheduled_interval <= 3600:
        base = float(scheduled_interval)
    else:
        base = 180.0 if mode == "safe" else 60.0
    return int(base + grace)


def evaluate_display_freshness(
    observed_at,
    now,
    *,
    scheduled_interval=None,
    mode="safe",
    next_due_at=None,
    grace=DISPLAY_GRACE_SECONDS,
):
    """Evaluate display-level freshness against scheduled poll interval + bounded grace."""
    if observed_at is None:
        return False, "awaiting_first_collection", None
    age = int(now) - int(observed_at)
    limit = scheduled_radio_window(scheduled_interval, mode, grace=grace)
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


def evaluate_publication_status(meta, now, *, pending_writes=False):
    """Separate storage failure from publication expiry/pause at read time."""
    published_at = meta.get("published_at")
    available = bool(meta.get("available"))
    paused = bool(meta.get("paused"))
    storage_error = meta.get("storage_error")
    if pending_writes:
        return {
            "status": "storage_failed",
            "reason": "pending_writes",
            "published_at": published_at,
            "age_seconds": (int(now) - int(published_at)) if published_at is not None else None,
            "ttl_seconds": PUBLICATION_TTL_SECONDS,
            "available": False,
            "storage_error": "pending_writes",
        }
    if storage_error:
        reason = "disk_protection" if storage_error == "disk_protection" else "storage_error"
        return {
            "status": "storage_failed",
            "reason": reason,
            "published_at": published_at,
            "age_seconds": (int(now) - int(published_at)) if published_at is not None else None,
            "ttl_seconds": PUBLICATION_TTL_SECONDS,
            "available": False,
            "storage_error": str(storage_error),
        }
    if published_at is None:
        return {
            "status": "publication_delayed",
            "reason": "never_published",
            "published_at": None,
            "age_seconds": None,
            "ttl_seconds": PUBLICATION_TTL_SECONDS,
            "available": False,
            "storage_error": None,
        }
    age = int(now) - int(published_at)
    if age < 0:
        return {
            "status": "publication_delayed",
            "reason": "clock_skew",
            "published_at": int(published_at),
            "age_seconds": age,
            "ttl_seconds": PUBLICATION_TTL_SECONDS,
            "available": False,
            "storage_error": None,
        }
    if paused:
        return {
            "status": "publication_delayed",
            "reason": "paused",
            "published_at": int(published_at),
            "age_seconds": age,
            "ttl_seconds": PUBLICATION_TTL_SECONDS,
            "available": False,
            "storage_error": None,
        }
    if not available or age > PUBLICATION_TTL_SECONDS:
        return {
            "status": "publication_delayed",
            "reason": "publication_expired" if age > PUBLICATION_TTL_SECONDS else "never_published",
            "published_at": int(published_at),
            "age_seconds": age,
            "ttl_seconds": PUBLICATION_TTL_SECONDS,
            "available": False,
            "storage_error": None,
        }
    return {
        "status": "ok",
        "reason": "ok",
        "published_at": int(published_at),
        "age_seconds": age,
        "ttl_seconds": PUBLICATION_TTL_SECONDS,
        "available": True,
        "storage_error": None,
    }


def _dependency_reason(cmd_info, *, prefix, strict_limit, now, generation, radio_at):
    if not cmd_info:
        return f"{prefix}_missing"
    status = cmd_info.get("status") or "not_run"
    if status in ("permission_denied", "unsupported"):
        return f"{prefix}_permission_denied"
    if status in ("parse_error", "transport_error", "partial"):
        return f"{prefix}_failed"
    last_at = cmd_info.get("last_success_at")
    last_gen = cmd_info.get("last_success_generation")
    if last_at is None or last_gen != generation:
        return f"{prefix}_missing"
    if now - last_at < 0 or now - last_at > strict_limit or (radio_at is not None and abs(last_at - radio_at) > strict_limit):
        return f"{prefix}_stale"
    return None


def diagnose_strict_gap(pipeline, *, now):
    """Explain why a fresh raw Radio reading did not satisfy strict physical merge."""
    commands = pipeline.get("commands") or {}
    generation = pipeline.get("generation", 0)
    radio_cmd = commands.get(RADIO_COMMAND) or {}
    radio_at = radio_cmd.get("last_success_at")
    active_reason = _dependency_reason(
        commands.get(ACTIVE_COMMAND),
        prefix="active_ap",
        strict_limit=STRICT_ACTIVE_TTL,
        now=now,
        generation=generation,
        radio_at=radio_at,
    )
    if active_reason:
        return active_reason
    inv_reason = _dependency_reason(
        commands.get(INVENTORY_COMMAND),
        prefix="inventory",
        strict_limit=STRICT_INVENTORY_TTL,
        now=now,
        generation=generation,
        radio_at=radio_at,
    )
    if inv_reason:
        return inv_reason
    mode = pipeline.get("mode", "safe")
    strict_radio = STRICT_RADIO_TTL.get(mode, 360)
    if radio_at is not None and (now - radio_at < 0 or now - radio_at > strict_radio):
        return "radio_strict_window_exceeded"
    return "physical_radio_identity_ambiguous"


def sanitize_unidentified_row(entry):
    """Strip any private MAC/IP/radio_id before exposing a reference-only Radio row."""
    return {
        "controller": str(entry.get("controller") or ""),
        "ap_name": str(entry.get("ap_name") or entry.get("name") or ""),
        "band": entry.get("band"),
        "channel": entry.get("channel"),
        "mode": entry.get("mode"),
        "utilization": entry.get("utilization"),
        "interference": entry.get("interference"),
        "noise": entry.get("noise"),
        "clients": entry.get("clients"),
        "observed_at": entry.get("observed_at"),
        "identification_reason": normalize_identification_reason(
            entry.get("identification_reason") or entry.get("reason")
        ),
        "source": "raw_radio_summary_unidentified",
        "reference_only": True,
        "physical_identified": False,
    }


def build_unidentified_references(entries, *, max_items=MAX_UNIDENTIFIED_REFERENCES):
    cleaned = [sanitize_unidentified_row(item) for item in entries]
    cleaned.sort(
        key=lambda r: (
            str(r["controller"]).casefold(),
            str(r["ap_name"]).casefold(),
            str(r["band"] or ""),
            str(r["channel"] if r["channel"] is not None else ""),
            -(r["observed_at"] or 0),
        )
    )
    total = len(cleaned)
    return {
        "count": total,
        "basis": "raw_radio_summary_not_physically_identified",
        "truncated": total > max_items,
        "rows": cleaned[:max_items],
    }


def evaluate_controller_radio_status(
    controller,
    pipeline,
    *,
    now,
    strict_fresh=False,
    identified_count=0,
    unidentified_count=0,
    raw_service_count=0,
    identification_reason=None,
    db_status="not_applicable",
    last_db_commit_at=None,
    storage_error=None,
    publication_state=None,
):
    """Determine one controller's exact 9-state Radio observation status at read time."""
    pipeline = pipeline or {}
    commands = pipeline.get("commands") or {}
    radio_cmd = commands.get(RADIO_COMMAND) or {}
    mode = pipeline.get("mode", "safe")
    connected = bool(pipeline.get("connected"))
    blocked = pipeline.get("blocked")
    paused = bool(pipeline.get("paused"))
    maintenance = bool(pipeline.get("maintenance"))
    generation = int(pipeline.get("generation") or 0)
    retry_after = pipeline.get("retry_after_seconds")

    radio_status = radio_cmd.get("status") or "not_run"
    radio_reason = radio_cmd.get("reason_code")
    attempt_at = radio_cmd.get("attempt_at")
    last_success_at = radio_cmd.get("last_success_at")
    last_success_gen = radio_cmd.get("last_success_generation")
    scheduled_interval = radio_cmd.get("scheduled_interval")
    next_due_at = radio_cmd.get("next_due_at")
    disabled = set(pipeline.get("disabled") or ())
    protection_skip = radio_cmd.get("protection_skip_reason")
    protection_skip_at = radio_cmd.get("protection_skip_at")

    display_fresh, fresh_reason, window_seconds = evaluate_display_freshness(
        last_success_at,
        now,
        scheduled_interval=scheduled_interval,
        mode=mode,
        next_due_at=next_due_at,
    )

    pub_status = (publication_state or {}).get("status", "ok")
    pub_reason = (publication_state or {}).get("reason", "ok")

    # Classify identification status independently for diagnostics.
    if identified_count > 0 and unidentified_count == 0:
        id_status = "identified"
    elif identified_count > 0 and unidentified_count > 0:
        id_status = "partial_unidentified"
    elif unidentified_count > 0 or (raw_service_count > 0 and identified_count == 0):
        id_status = "unidentified"
    elif strict_fresh and raw_service_count == 0:
        id_status = "identified"
    else:
        id_status = "not_applicable"

    # Determine canonical 9-state observation_status.
    effective_storage_error = storage_error or (publication_state or {}).get("storage_error")
    if effective_storage_error or db_status == "commit_failed" or pub_status == "storage_failed":
        obs_status = "storage_failed"
        obs_reason = (
            "disk_protection"
            if effective_storage_error == "disk_protection"
            else ("pending_writes" if effective_storage_error == "pending_writes" else "storage_error")
        )
    elif pub_status == "publication_delayed":
        obs_status = "publication_delayed"
        obs_reason = pub_reason
    elif radio_status in ("permission_denied", "unsupported") or RADIO_COMMAND in disabled:
        obs_status = "permission_denied"
        obs_reason = "unsupported" if radio_status == "unsupported" else "permission_denied"
    elif radio_status in ("cpu_protection", "budget_deferred", "withheld"):
        obs_status = "protection_withheld"
        obs_reason = radio_reason or radio_status
    elif (
        protection_skip
        and (last_success_at is None or (protection_skip_at is not None and protection_skip_at >= last_success_at))
        and (attempt_at is None or (protection_skip_at is not None and protection_skip_at >= attempt_at))
    ):
        obs_status = "protection_withheld"
        obs_reason = protection_skip
    elif radio_status in ("parse_error", "transport_error", "partial", "worker_error"):
        obs_status = "failed"
        obs_reason = radio_reason or radio_status
    elif blocked:
        obs_status = "failed"
        obs_reason = "auth_blocked"
    elif last_success_at is None:
        if paused or maintenance:
            obs_status = "not_run"
            obs_reason = "paused"
        elif not connected and attempt_at is not None:
            obs_status = "failed" if pipeline.get("connection_error") else "not_run"
            obs_reason = pipeline.get("connection_error") or "connecting"
        else:
            obs_status = "not_run"
            obs_reason = "awaiting_first_collection"
    elif not connected:
        obs_status = "delayed"
        obs_reason = "reconnecting" if (retry_after is not None and retry_after > 0) else "disconnected"
    elif last_success_gen is not None and generation and last_success_gen != generation:
        obs_status = "delayed"
        obs_reason = "session_reconnected"
    elif not display_fresh:
        obs_status = "delayed"
        obs_reason = fresh_reason
    elif strict_fresh and identified_count > 0 and unidentified_count == 0:
        obs_status = "observed"
        obs_reason = "ok"
    elif strict_fresh and identified_count > 0 and unidentified_count > 0:
        obs_status = "observed"
        obs_reason = "partial_unidentified"
    elif strict_fresh and raw_service_count == 0:
        obs_status = "observed"
        obs_reason = "ok"
    elif (
        last_db_commit_at is not None
        and last_db_commit_at == last_success_at
        and unidentified_count == 0
    ):
        # Confirmed physical Radio was already committed on this session and is still
        # inside the scheduled display freshness window; only strict TTL elapsed.
        obs_status = "observed"
        obs_reason = "within_scheduled_interval"
    elif unidentified_count > 0 or raw_service_count > 0:
        obs_status = "unidentified"
        obs_reason = normalize_identification_reason(
            identification_reason or diagnose_strict_gap(pipeline, now=now)
        )
    else:
        obs_status = "delayed"
        obs_reason = "stale_or_unconfirmed"

    return {
        "controller": controller,
        "observation_status": obs_status,
        "reason": obs_reason,
        "connected": connected,
        "generation": generation,
        "strict_fresh": bool(strict_fresh and pub_status == "ok" and not effective_storage_error),
        "display_fresh": obs_status == "observed",
        "last_radio_attempt_at": attempt_at,
        "last_radio_success_at": last_success_at,
        "next_radio_due_at": next_due_at if (connected and not paused and not maintenance and obs_status != "permission_denied") else None,
        "scheduled_radio_interval": scheduled_interval,
        "sample_radio_interval": radio_cmd.get("sample_interval"),
        "display_freshness_window_seconds": window_seconds,
        "identification_status": id_status,
        "identification_reason": normalize_identification_reason(identification_reason) if identification_reason else None,
        "identified_radios": int(identified_count),
        "unidentified_radios": int(unidentified_count),
        "db_status": "commit_failed" if effective_storage_error else db_status,
        "last_db_commit_at": last_db_commit_at,
        "storage_error": str(effective_storage_error) if effective_storage_error else None,
        "commands": {
            cmd: {
                "status": (commands.get(cmd) or {}).get("status", "not_run"),
                "reason_code": (commands.get(cmd) or {}).get("reason_code"),
                "attempt_at": (commands.get(cmd) or {}).get("attempt_at"),
                "last_success_at": (commands.get(cmd) or {}).get("last_success_at"),
                "next_due_at": (commands.get(cmd) or {}).get("next_due_at"),
                "scheduled_interval": (commands.get(cmd) or {}).get("scheduled_interval"),
                "generation": (commands.get(cmd) or {}).get("last_success_generation"),
            }
            for cmd in RADIO_PIPELINE_COMMANDS
        },
    }


def classify_radio_row(row, *, now, strict_fresh, publication_state, controller_state, attested):
    """Compute independent observation_status and attestation_status for one stored Radio row."""
    pub_status = publication_state["status"]
    pub_reason = publication_state["reason"]
    if pub_status == "storage_failed":
        obs_status, obs_reason, display_fresh = "storage_failed", pub_reason, False
    elif pub_status == "publication_delayed":
        obs_status, obs_reason, display_fresh = "publication_delayed", pub_reason, False
    elif controller_state is not None and controller_state["observation_status"] in (
        "storage_failed",
        "failed",
        "protection_withheld",
        "permission_denied",
    ):
        obs_status = controller_state["observation_status"]
        obs_reason = controller_state["reason"]
        display_fresh = False
    elif strict_fresh:
        obs_status, obs_reason, display_fresh = "observed", "ok", True
    elif controller_state is not None:
        c_status = controller_state["observation_status"]
        c_reason = controller_state["reason"]
        if (
            c_status == "observed"
            and controller_state.get("last_db_commit_at") == row.get("observed_at")
            and controller_state.get("last_radio_success_at") == row.get("observed_at")
        ):
            obs_status, obs_reason, display_fresh = "observed", c_reason, True
        elif c_status in ("failed", "protection_withheld", "permission_denied", "storage_failed", "delayed"):
            obs_status, obs_reason, display_fresh = c_status, c_reason, False
        elif c_status == "unidentified":
            obs_status, obs_reason, display_fresh = "unidentified", c_reason, False
        elif c_status == "not_run":
            obs_status, obs_reason, display_fresh = "delayed", "awaiting_first_collection", False
        else:
            obs_status, obs_reason, display_fresh = "delayed", "not_in_latest_cycle", False
    else:
        obs_status, obs_reason, display_fresh = "delayed", "stale_or_unconfirmed", False

    if attested and row.get("quality") == "aos8_observed":
        att_status, att_reason = "aos8_observed", "aos8_observed"
    elif attested:
        att_status, att_reason = "attested", "approved"
    elif obs_status == "observed":
        att_status = "unattested"
        if row.get("approval_until") is not None and int(now) >= int(row["approval_until"]):
            att_reason = "field_approval_expired"
        elif not strict_fresh:
            att_reason = "strict_window_elapsed"
        else:
            att_reason = "field_approval_missing"
    else:
        att_status, att_reason = "not_evaluated", obs_reason

    return {
        "observation_status": obs_status,
        "observation_reason": obs_reason,
        "strict_fresh": bool(strict_fresh and pub_status == "ok"),
        "display_fresh": bool(display_fresh),
        "attestation_status": att_status,
        "attestation_reason": att_reason,
    }


def _zero_status_counts():
    return {status: 0 for status in OBSERVATION_STATUSES}


def _zero_attestation_counts():
    return {status: 0 for status in ATTESTATION_STATUSES}


def build_radio_observation_summary(
    *,
    publication_state,
    controller_items,
    row_classifications,
    unidentified_reference,
    controller_basis="registered_controllers",
    radio_basis="stored_confirmed_physical_radios_in_scope",
):
    """Build orthogonal, explicit-denominator Radio observation vs attestation summary."""
    ctrl_counts = _zero_status_counts()
    for item in controller_items:
        status = item.get("observation_status", "not_run")
        ctrl_counts[status if status in ctrl_counts else "delayed"] += 1

    radio_obs_counts = _zero_status_counts()
    radio_att_counts = _zero_attestation_counts()
    strict_fresh_count = 0
    display_fresh_count = 0
    for item in row_classifications:
        o_status = item.get("observation_status", "delayed")
        a_status = item.get("attestation_status", "not_evaluated")
        radio_obs_counts[o_status if o_status in radio_obs_counts else "delayed"] += 1
        radio_att_counts[a_status if a_status in radio_att_counts else "not_evaluated"] += 1
        if item.get("strict_fresh"):
            strict_fresh_count += 1
        if item.get("display_fresh"):
            display_fresh_count += 1

    success_times = [c["last_radio_success_at"] for c in controller_items if c.get("last_radio_success_at") is not None]
    attempt_times = [c["last_radio_attempt_at"] for c in controller_items if c.get("last_radio_attempt_at") is not None]
    commit_times = [c["last_db_commit_at"] for c in controller_items if c.get("last_db_commit_at") is not None]

    return {
        "policy": {
            "display_grace_seconds": DISPLAY_GRACE_SECONDS,
            "publication_ttl_seconds": PUBLICATION_TTL_SECONDS,
            "strict_radio_ttl_seconds": dict(STRICT_RADIO_TTL),
            "strict_active_ap_ttl_seconds": STRICT_ACTIVE_TTL,
            "strict_inventory_ttl_seconds": STRICT_INVENTORY_TTL,
        },
        "publication": dict(publication_state),
        "controllers": {
            "denominator": len(controller_items),
            "basis": controller_basis,
            "by_observation_status": ctrl_counts,
            "items": list(controller_items),
        },
        "radios": {
            "observation": {
                "denominator": len(row_classifications),
                "basis": radio_basis,
                "by_status": radio_obs_counts,
                "strict_fresh": strict_fresh_count,
                "display_fresh": display_fresh_count,
            },
            "attestation": {
                "denominator": len(row_classifications),
                "basis": radio_basis,
                "by_status": radio_att_counts,
            },
            "unidentified_reference": dict(unidentified_reference),
        },
        "last_success_at": max(success_times, default=None),
        "last_attempt_at": max(attempt_times, default=None),
        "last_db_commit_at": max(commit_times, default=None),
        "display_error_not_outage": True,
    }
