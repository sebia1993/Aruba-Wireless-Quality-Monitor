"""Pure status evaluation for the Windows desktop tray icon.

This module must remain free of Windows API, network, SSH, SQLite, and
DeviceWeb/DeviceMonitor imports so every status boundary can be tested
deterministically on any platform.
"""
from dataclasses import dataclass,replace
from datetime import datetime
import math
from typing import Any


CPU = "show cpuload"
RADIO = "show ap radio-summary"
ACTIVE = "show ap active details"
INVENTORY = "show ap database long"
ASSOCIATION = "show ap association"
BSS = "show ap bss-table"

BASIC_COMMANDS = (CPU, RADIO, ACTIVE, INVENTORY, ASSOCIATION, BSS)
COMMAND_PERIODS = {
    CPU: 1,
    RADIO: 1,
    ACTIVE: 2,
    INVENTORY: 10,
    ASSOCIATION: 5,
    BSS: 5,
}
COMMAND_LABELS = {
    CPU: "CPU",
    RADIO: "Radio",
    ACTIVE: "활성 AP",
    INVENTORY: "AP 목록",
    ASSOCIATION: "단말",
    BSS: "SSID / BSSID",
}

TOOLTIP_MAX_UTF16 = 63
FRESHNESS_GRACE_SECONDS = 30.0
MAX_SCHEDULE_INTERVAL_SECONDS = 600.0
SCHEDULE_BUFFER_SECONDS = 300.0

_EXPLICIT_FAILURE_STATUSES = {
    "SSH 종료 확인 실패": ("close_unconfirmed", "SSH 종료 실패"),
    "SSH 알고리즘 불일치": ("ssh_algorithm_incompatible", "SSH 알고리즘 불일치"),
    "인증 실패": ("auth_failed", "인증 실패"),
    "공통 계정 확인 대기": ("auth_blocked", "인증 보류"),
    "SSH 키 불일치": ("host_key_mismatch", "SSH 키 불일치"),
    "SSH 키 미확인": ("host_key_unapproved", "SSH 키 미확인"),
    "CLI 열기 실패": ("cli_open_failed", "CLI 열기 실패"),
    "설정 확인 필요": ("config_invalid", "설정 확인 필요"),
    "SSH 연결 실패": ("ssh_connect_failed", "SSH 연결 실패"),
    "조회 실패": ("poll_failed", "조회 실패"),
    "CLI 통신 실패": ("transport_error", "CLI 통신 실패"),
    "호스트네임 조회 중 CLI 연결 종료": ("hostname_transport_error", "연결 끊김"),
    "호스트네임 응답 처리 실패": ("hostname_stream_error", "호스트네임 실패"),
    "재접속 대기": ("reconnecting", "재접속 대기"),
    "재접속 중": ("reconnecting", "재접속 중"),
}

_COMMAND_ISSUE_LABELS = {
    "partial": "일부 실패",
    "parse_error": "해석 실패",
    "permission_denied": "권한 부족",
    "unsupported": "미지원",
    "budget_deferred": "시간 보류",
    "transport_error": "통신 실패",
    "not_run": "미수집",
}

_HARD_COMMAND_FAILURES = frozenset(("parse_error", "permission_denied", "unsupported", "transport_error"))


@dataclass(frozen=True)
class LocalTraySnapshot:
    """Lightweight immutable snapshot of local desktop collection memory state."""

    available: bool = True
    closed: bool = False
    handoff_pending: bool = False
    ownership: str = "idle"
    interval: int = 60
    registered_count: int = 0
    monitored_ids: tuple[str, ...] = ()
    pending_monitor_ids: tuple[str, ...] = ()
    oneshot_activity: str | None = None
    devices: tuple[dict[str, Any], ...] = ()
    disk_protection: bool = False
    paused: bool = False
    registered_ids: tuple[str, ...] = ()
    disk_warning: bool = False
    backup_summary: str | None = None
    backup_event_at: int | None = None
    manual_backup_events: tuple[tuple[int,str], ...] = ()


@dataclass(frozen=True)
class TrayInput:
    """Immutable inputs for pure tray presentation derivation."""

    mode: str = "local"  # "local" | "windows_service" | "remote_dashboard"
    app_stopping: bool = False
    local_web_ready: bool = True
    local_web_error: str | None = None
    local: LocalTraySnapshot | None = None
    snapshot_stale: bool = False
    service_status: str = "unknown"
    approved_url_present: bool = False
    now: float | None = None


@dataclass(frozen=True)
class TrayPresentation:
    """Derived tray icon, tooltip, menu summary, and structured status metadata."""

    phase: str  # "STOPPING" | "ERROR" | "STARTING" | "OK" | "WARNING" | "INFORMATION" | "IDLE"
    icon_key: str  # "idle" | "ok" | "warning" | "error"
    tooltip: str
    summary: str
    healthy_count: int
    target_count: int
    reason_code: str
    checked_at: float | None = None
    all_healthy_at: float | None = None
    issue_count: int | None = None


def utf16_length(text: str) -> int:
    return len(text.encode("utf-16-le")) // 2


def _sanitize_text(text: str) -> str:
    cleaned = "".join(" " if ord(ch) < 32 or ord(ch) == 127 else ch for ch in text)
    return " ".join(cleaned.split())


def truncate_utf16(text: str, max_units: int = TOOLTIP_MAX_UTF16) -> str:
    cleaned = _sanitize_text(text)
    if utf16_length(cleaned) <= max_units:
        return cleaned
    if max_units <= 0:
        return ""
    ellipsis = "…"
    budget = max_units - utf16_length(ellipsis)
    out = []
    used = 0
    for ch in cleaned:
        units = utf16_length(ch)
        if used + units > budget:
            break
        out.append(ch)
        used += units
    return "".join(out).rstrip() + ellipsis


def _valid_timestamp(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    if not math.isfinite(value) or value <= 0:
        return None
    return float(value)


def _valid_interval(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    if not math.isfinite(value) or value <= 0:
        return None
    return float(value)


def _format_hhmmss(epoch: float | None) -> str | None:
    if epoch is None:
        return None
    try:
        return datetime.fromtimestamp(epoch).strftime("%H:%M:%S")
    except (OSError, OverflowError, ValueError):
        return None


def _evaluate_device(
    dev: dict[str, Any] | None,
    *,
    now: float | None,
    interval: float | None,
    pending: bool,
) -> tuple[str, str, str, float | None]:
    """Evaluate one continuous monitoring target.

    Returns (verdict, reason_code, short_label, healthy_at) where verdict is one of:
    "ok", "starting", "warning", "error". ``healthy_at`` is non-None only when
    verdict == "ok" (every basic command is parsed and fresh).
    """
    if pending:
        return ("starting", "login_pending", "첫 관측 대기", None)
    if not isinstance(dev, dict):
        return ("warning", "metadata_incomplete", "상태 미확인", None)

    status = dev.get("status")
    running = dev.get("running")
    if not isinstance(status, str) or not isinstance(running, bool):
        return ("warning", "metadata_incomplete", "상태 미확인", None)

    if status in _EXPLICIT_FAILURE_STATUSES:
        reason, label = _EXPLICIT_FAILURE_STATUSES[status]
        return ("error", reason, label, None)
    if dev.get("retry_at") is not None:
        return ("error", "reconnecting", "재접속 대기", None)

    if not running:
        if "권한" in status:
            return ("error", "permission_denied", "권한 부족", None)
        if "미지원" in status:
            return ("error", "unsupported", "명령 미지원", None)
        return ("error", "collection_stopped", "수집 중단", None)

    sources = dev.get("sources")
    if not isinstance(sources, (list, tuple)):
        return ("warning", "metadata_incomplete", "상태 미확인", None)

    if not sources:
        return ("starting", "awaiting_first_observation", "첫 관측 대기", None)

    if dev.get("collection_role") == "unknown":
        return ("warning", "role_unknown", "역할 미확인", None)
    counts = dev.get("command_summary")
    if dev.get("collection_role") in ("wlc", "mm") and now is not None and counts:
        required = (CPU,) if dev["collection_role"] == "mm" else BASIC_COMMANDS
        base = [src for src in sources if isinstance(src, dict) and src.get("command") in (*required, "show memory")]
        if not set(required).issubset(src["command"] for src in base):
            return ("warning", "metadata_incomplete", "상태 미확인", None)
        if counts["failed"]:
            failure = next(s for s in sources if s["display_state"] == "failed")
            return ("warning", failure["status"], "일부 수집 실패", None)
        if counts["clock"]:
            return ("warning", "clock_unverified", "시각 확인 필요", None)
        # A successful CPU sample can activate protection even when the MM
        # has no other enabled command to mark as held.
        if status.startswith("CPU 보호"):
            return ("warning", "cpu_protection", "CPU 보호", None)
        if counts["held"]:
            return ("warning", "collection_held", "수집 보류", None)
        if counts["delayed"] or dev.get("stale"):
            return ("warning", "command_stale", "갱신 지연", None)
        if counts.get("collecting") or counts.get("waiting_in_round"):
            return ("starting", "collection_in_progress", "수집 중", None)
        if counts["scheduled"] or counts["unknown"]:
            return ("starting", "awaiting_first_observation", "첫 관측 대기", None)
        latest = max((s["last_success_at"] for s in base if s["display_state"] == "ok"), default=None)
        if latest is not None:
            return ("ok", "healthy", "수집 정상", latest)
    source_by_cmd: dict[str, dict[str, Any]] = {}
    for item in sources:
        if isinstance(item, dict):
            cmd = item.get("command")
            if cmd in COMMAND_PERIODS:
                source_by_cmd[cmd] = item

    if len(source_by_cmd) != len(BASIC_COMMANDS):
        return ("warning", "metadata_incomplete", "상태 미확인", None)

    statuses = {cmd: source_by_cmd[cmd].get("status") for cmd in BASIC_COMMANDS}
    if all(st == "not_run" for st in statuses.values()):
        return ("starting", "awaiting_first_observation", "첫 관측 대기", None)

    if now is None or interval is None:
        return ("warning", "clock_unverified", "상태 미확인", None)

    observed_at = dev.get("observed_at")
    if observed_at is not None:
        valid_obs = _valid_timestamp(observed_at)
        if valid_obs is None:
            return ("warning", "metadata_incomplete", "상태 미확인", None)
        if valid_obs > now:
            return ("warning", "clock_unverified", "상태 미확인", None)

    # Check CPU protection explicitly when CPU succeeded or triggered protection.
    non_cpu_statuses = [statuses[cmd] for cmd in BASIC_COMMANDS if cmd != CPU]
    if any(st == "cpu_protection" for st in non_cpu_statuses):
        if statuses[CPU] == "parsed":
            return ("warning", "cpu_protection", "CPU 보호", None)
        if statuses[CPU] in _HARD_COMMAND_FAILURES:
            issue = _COMMAND_ISSUE_LABELS.get(statuses[CPU], "오류")
            return ("warning", f"cpu_{statuses[CPU]}", f"CPU {issue}", None)
        return ("warning", "cpu_protection", "CPU 보호", None)

    if all(st in _HARD_COMMAND_FAILURES for st in statuses.values()):
        first_status = statuses[CPU] if statuses[CPU] in _HARD_COMMAND_FAILURES else "all_commands_failed"
        return ("error", first_status, "전체 명령 실패", None)

    first_warning: tuple[str, str] | None = None
    latest_basic_ok: float | None = None
    for cmd in BASIC_COMMANDS:
        src = source_by_cmd[cmd]
        st = src.get("status")
        label = COMMAND_LABELS[cmd]
        if st != "parsed":
            if isinstance(st, str) and st in _COMMAND_ISSUE_LABELS:
                issue = _COMMAND_ISSUE_LABELS[st]
                if first_warning is None:
                    first_warning = (st, f"{label} {issue}")
            else:
                if first_warning is None:
                    first_warning = ("status_unverified", "상태 미확인")
            continue

        last_ok = _valid_timestamp(src.get("last_success_at"))
        if last_ok is None:
            if first_warning is None:
                first_warning = ("metadata_incomplete", "상태 미확인")
            continue
        if last_ok > now:
            return ("warning", "clock_unverified", "상태 미확인", None)
        if latest_basic_ok is None or last_ok > latest_basic_ok:
            latest_basic_ok = last_ok

        period = COMMAND_PERIODS[cmd]
        base_deadline = last_ok + (2.0 * interval * period) + FRESHNESS_GRACE_SECONDS
        deadline = base_deadline
        next_due = _valid_timestamp(src.get("next_due_at"))
        if next_due is not None:
            max_valid_due = (
                last_ok
                + max(interval, MAX_SCHEDULE_INTERVAL_SECONDS) * period
                + SCHEDULE_BUFFER_SECONDS
            )
            if last_ok <= next_due <= max_valid_due:
                deadline = max(base_deadline, next_due + FRESHNESS_GRACE_SECONDS)
        if now > deadline:
            if first_warning is None:
                first_warning = ("command_stale", f"{label} 갱신 지연")

    if first_warning is not None:
        return ("warning", first_warning[0], first_warning[1], None)

    if dev.get("stale") is True:
        return ("warning", "stale_observation", "갱신 지연", None)

    return ("ok", "healthy", "수집 정상", latest_basic_ok)


def _append_remote_note(summary: str, approved_url_present: bool) -> str:
    if approved_url_present:
        return f"{summary} · 운영 대시보드 구성됨"
    return summary


def _make_presentation(
    *,
    phase: str,
    icon_key: str,
    tooltip: str,
    summary: str,
    healthy_count: int = 0,
    target_count: int = 0,
    reason_code: str,
    checked_at: float | None = None,
    all_healthy_at: float | None = None,
    issue_count: int | None = None,
) -> TrayPresentation:
    return TrayPresentation(
        phase=phase,
        icon_key=icon_key,
        tooltip=truncate_utf16(tooltip, TOOLTIP_MAX_UTF16),
        summary=_sanitize_text(summary),
        healthy_count=healthy_count,
        target_count=target_count,
        reason_code=reason_code,
        checked_at=checked_at,
        all_healthy_at=all_healthy_at,
        issue_count=issue_count,
    )


def derive_tray_presentation(value: TrayInput) -> TrayPresentation:
    result=_derive_tray_presentation(value)
    if value.mode=="local" and not value.app_stopping and value.local is not None and not value.snapshot_stale:
        note=value.local.backup_summary
        notes=([note] if note else [])+[text for _,text in value.local.manual_backup_events]
        if notes:
            result=replace(result,summary=result.summary+" · "+" · ".join(notes))
    return result


def _derive_tray_presentation(value: TrayInput) -> TrayPresentation:
    """Derive the tray icon, tooltip, and menu summary purely from TrayInput."""
    now = _valid_timestamp(value.now)
    hhmmss = _format_hhmmss(now)
    local = value.local

    # 1. Explicit app shutdown takes highest priority.
    if value.app_stopping:
        return _make_presentation(
            phase="STOPPING",
            icon_key="idle",
            tooltip="AWQM · 종료 중",
            summary="AWQM 종료 처리 중",
            reason_code="app_stopping",
            checked_at=now,
        )

    # 2. Confirmed local desktop errors (close_unconfirmed or local web failure).
    if local is not None and local.available and local.ownership == "close_unconfirmed":
        return _make_presentation(
            phase="ERROR",
            icon_key="error",
            tooltip="AWQM · 수집 차단 · AWQM 종료 필요",
            summary=_append_remote_note("SSH 종료 확인 실패 · AWQM 종료 필요", value.approved_url_present),
            reason_code="close_unconfirmed",
            checked_at=now,
        )

    if not value.local_web_ready or value.local_web_error:
        reason = value.local_web_error or "local_web_unavailable"
        return _make_presentation(
            phase="ERROR",
            icon_key="error",
            tooltip="AWQM · 로컬 웹 오류 · 상세 상태 확인",
            summary=_append_remote_note("로컬 웹 서버 오류 · 상세 상태 확인", value.approved_url_present),
            reason_code=reason,
            checked_at=now,
        )

    if local is not None and local.disk_protection:
        return _make_presentation(
            phase="WARNING", icon_key="warning",
            tooltip="AWQM · 저장 공간 부족 · 수집 중지",
            summary=_append_remote_note("저장 공간 부족으로 새 저장을 중지했습니다.", value.approved_url_present),
            reason_code="disk_protection", checked_at=now,
        )

    if local is not None and local.disk_warning and not local.paused and local.ownership=="active":
        return _make_presentation(
            phase="WARNING", icon_key="warning", tooltip="AWQM · 수집 저장 공간 주의",
            summary=_append_remote_note("수집은 계속 중입니다. 저장 공간을 확인하세요.",value.approved_url_present),
            reason_code="disk_warning",checked_at=now,
        )

    # 3. Sustained inability to read local state (>5s lock contention / unavailable snapshot).
    if value.snapshot_stale or (local is not None and not local.available):
        return _make_presentation(
            phase="WARNING",
            icon_key="warning",
            tooltip="AWQM · 상태 미확인 · 잠시 후 재시도",
            summary=_append_remote_note("로컬 수집 상태 미확인 · 재시도 중", value.approved_url_present),
            reason_code="snapshot_unavailable",
            checked_at=now,
        )

    if local is not None and local.paused:
        return _make_presentation(
            phase="PAUSED", icon_key="idle", tooltip="AWQM · 수집 일시정지",
            summary="수집 일시정지 · 트레이에서 재개", reason_code="operator_pause", checked_at=now,
        )

    # 4. Active local continuous monitoring takes priority even when an approved URL exists.
    if local is not None and not local.closed and (local.monitored_ids or local.pending_monitor_ids):
        monitored_set = set(local.monitored_ids)
        targets = tuple(dict.fromkeys((*local.monitored_ids, *local.pending_monitor_ids)))
        device_map = {
            item["id"]: item
            for item in local.devices
            if isinstance(item, dict) and isinstance(item.get("id"), str)
        }
        interval = _valid_interval(local.interval)

        verdicts: list[tuple[str, str, str, float | None]] = []
        for dev_id in targets:
            is_pending = dev_id not in monitored_set
            verdicts.append(
                _evaluate_device(
                    device_map.get(dev_id),
                    now=now,
                    interval=interval,
                    pending=is_pending,
                )
            )

        target_count = len(targets)
        healthy_count = sum(1 for v, _, _, _ in verdicts if v == "ok")
        starting_count = sum(1 for v, _, _, _ in verdicts if v == "starting")
        error_count = sum(1 for v, _, _, _ in verdicts if v == "error")
        reg_note = (
            f" (등록 {local.registered_count}대)"
            if local.registered_count > target_count
            else ""
        )

        if healthy_count == target_count:
            healthy_times = [ts for _, _, _, ts in verdicts if ts is not None]
            all_healthy_at = min(healthy_times) if healthy_times else now
            healthy_hhmmss = _format_hhmmss(all_healthy_at)
            tip_suffix = f" · 정상 {healthy_hhmmss}" if healthy_hhmmss else ""
            check_suffix = f" · 확인 {hhmmss}" if hhmmss else ""
            tooltip = f"AWQM · 수집 정상 {healthy_count}/{target_count}{tip_suffix}"
            summary = _append_remote_note(
                f"수집 정상 {healthy_count}/{target_count}{reg_note}{tip_suffix}{check_suffix}",
                value.approved_url_present,
            )
            return _make_presentation(
                phase="OK",
                icon_key="ok",
                tooltip=tooltip,
                summary=summary,
                healthy_count=healthy_count,
                target_count=target_count,
                reason_code="healthy",
                checked_at=now,
                all_healthy_at=all_healthy_at,
                issue_count=0,
            )

        collecting_count = sum(1 for _, reason, _, _ in verdicts if reason == "collection_in_progress")
        if collecting_count and healthy_count + starting_count == target_count:
            summary = f"수집 중 {collecting_count}/{target_count} · 완료 {healthy_count}대"
            return _make_presentation(
                phase="STARTING", icon_key="idle", tooltip=f"AWQM · {summary}",
                summary=_append_remote_note(summary + reg_note, value.approved_url_present),
                healthy_count=healthy_count, target_count=target_count,
                reason_code="collection_in_progress", checked_at=now, issue_count=0,
            )

        if starting_count == target_count:
            tooltip = f"AWQM · 첫 관측 대기 ({target_count}대)" if target_count > 1 else "AWQM · 첫 관측 대기"
            summary = _append_remote_note(
                f"첫 관측 대기 ({target_count}대){reg_note}",
                value.approved_url_present,
            )
            return _make_presentation(
                phase="STARTING",
                icon_key="idle",
                tooltip=tooltip,
                summary=summary,
                healthy_count=0,
                target_count=target_count,
                reason_code="awaiting_first_observation",
                checked_at=now,
            )

        if error_count == target_count:
            first_error_reason = next(r for v, r, _, _ in verdicts if v == "error")
            first_error_label = next(lbl for v, _, lbl, _ in verdicts if v == "error")
            tooltip = "AWQM · 수집 실패 · 상세 상태 확인"
            summary = _append_remote_note(
                f"수집 실패 {error_count}/{target_count} · {first_error_label}{reg_note}",
                value.approved_url_present,
            )
            return _make_presentation(
                phase="ERROR",
                icon_key="error",
                tooltip=tooltip,
                summary=summary,
                healthy_count=0,
                target_count=target_count,
                reason_code=first_error_reason,
                issue_count=error_count,
                checked_at=now,
            )

        # Partial failure, warning, delay, CPU protection, clock/metadata unverified, or partial starting.
        issue_count = target_count - healthy_count
        # Prioritize explicit error, then warning, then starting for the summary reason.
        chosen = (
            next(((r, lbl) for v, r, lbl, _ in verdicts if v == "error"), None)
            or next(((r, lbl) for v, r, lbl, _ in verdicts if v == "warning"), None)
            or next(((r, lbl) for v, r, lbl, _ in verdicts if v == "starting"), ("status_unverified", "상태 미확인"))
        )
        reason_code, issue_label = chosen
        tooltip = f"AWQM · 확인 필요 {issue_count}/{target_count} · {issue_label}"
        summary = _append_remote_note(
            f"확인 필요 {issue_count}/{target_count} · {issue_label}{reg_note}",
            value.approved_url_present,
        )
        return _make_presentation(
            phase="WARNING",
            icon_key="warning",
            tooltip=tooltip,
            summary=summary,
            healthy_count=healthy_count,
            target_count=target_count,
            reason_code=reason_code,
            issue_count=sum(1 for verdict, *_ in verdicts if verdict in ("error", "warning")),
            checked_at=now,
        )

    # 5. No continuous targets, but one-shot test/diagnostic or handoff drain is active.
    if local is not None and not local.closed:
        if local.handoff_pending and local.ownership in ("active", "draining"):
            return _make_presentation(
                phase="STOPPING",
                icon_key="idle",
                tooltip="AWQM · 운영 전환 준비 중",
                summary=_append_remote_note("운영 서비스 전환 준비 중 (로컬 정리)", value.approved_url_present),
                reason_code="handoff_draining",
                checked_at=now,
            )
        if local.ownership == "draining":
            return _make_presentation(
                phase="STOPPING",
                icon_key="idle",
                tooltip="AWQM · 로컬 수집 정리 중",
                summary=_append_remote_note("로컬 수집 연결 정리 중", value.approved_url_present),
                reason_code="local_draining",
                checked_at=now,
            )
        if local.oneshot_activity == "probe":
            return _make_presentation(
                phase="STARTING",
                icon_key="idle",
                tooltip="AWQM · 연결 시험 진행 중",
                summary=_append_remote_note("WLC 연결 시험 진행 중", value.approved_url_present),
                reason_code="connection_probe",
                checked_at=now,
            )
        if local.oneshot_activity == "observe_once":
            return _make_presentation(
                phase="STARTING",
                icon_key="idle",
                tooltip="AWQM · 1회 진단 수집 중",
                summary=_append_remote_note("1회 정밀 진단 수집 중", value.approved_url_present),
                reason_code="observe_once",
                checked_at=now,
            )

    # 6. Operational dashboard or Windows service mode only (never green without observed evidence).
    if value.mode == "windows_service" or (value.mode == "remote_dashboard" and value.service_status == "running"):
        svc_labels = {
            "running": ("서비스 실행", "service_running"),
            "stopped": ("서비스 중지", "service_stopped"),
            "starting": ("서비스 시작 중", "service_starting"),
            "stopping": ("서비스 중지 중", "service_stopping"),
            "other": ("서비스 전환 중", "service_other"),
            "missing": ("서비스 미등록", "service_missing"),
            "unknown": ("서비스 확인 불가", "service_unknown"),
        }
        svc_text, svc_reason = svc_labels.get(value.service_status, ("서비스 확인 불가", "service_unknown"))
        return _make_presentation(
            phase="INFORMATION",
            icon_key="idle",
            tooltip=f"AWQM · {svc_text} · 수집 상태 미확인",
            summary=f"{svc_text} · 수집 상태 미확인",
            reason_code=svc_reason,
            checked_at=now,
        )

    if value.mode == "remote_dashboard" or value.approved_url_present:
        return _make_presentation(
            phase="INFORMATION",
            icon_key="idle",
            tooltip="AWQM · 운영 대시보드 · 수집 상태 미확인",
            summary="운영 대시보드 모드 · 수집 상태 미확인",
            reason_code="remote_dashboard_unverified",
            checked_at=now,
        )

    # 7. Idle: running locally with no active continuous monitoring.
    if local is not None and local.handoff_pending:
        return _make_presentation(
            phase="IDLE",
            icon_key="idle",
            tooltip="AWQM · 실행 중 · 운영 전환 대기",
            summary="실행 중 · 운영 서비스 전환 대기",
            reason_code="handoff_idle",
            checked_at=now,
        )
    if local is not None and local.registered_count == 0:
        return _make_presentation(
            phase="IDLE",
            icon_key="idle",
            tooltip="AWQM · 실행 중 · 장비 미등록",
            summary="실행 중 · 등록된 WLC 없음",
            reason_code="no_devices",
            checked_at=now,
        )
    reg_suffix = f" (등록 {local.registered_count}대)" if local is not None and local.registered_count > 0 else ""
    return _make_presentation(
        phase="IDLE",
        icon_key="idle",
        tooltip="AWQM · 실행 중 · 점검 중지",
        summary=f"실행 중 · 점검 중지{reg_suffix}",
        reason_code="monitoring_stopped",
        checked_at=now,
    )
