"""In-memory observations for the local user's native device window."""
from collections import Counter, defaultdict, deque
from concurrent.futures import Future
from dataclasses import dataclass, field, replace
from contextlib import contextmanager, nullcontext
from datetime import datetime, timedelta, timezone
import math
import secrets
from sqlite3 import Error as SqliteError
import logging
from collections import deque
from types import MappingProxyType
from threading import BoundedSemaphore, Condition, Event, Lock, Thread
import time

import paramiko

from .aos8 import merge_association_tables
from .ap_area_loss import APAreaLoss, prepare_area_loss_frame
from .ap_client_surge import APClientSurgeHistory, SurgeSource, compare_surge_sources, current_surge_scopes
from .ap_loss_impact import APPreLossCounts
from .daily_cpu_peak import DailyCPUPeak
from .daily_collection import DailyCollection
from .ap_owner_transition import OwnerFrame, OWNER_FRAME_BUSY
from .ap_stability import (
    APClientDropHistory, APDownDuration, APIdleDuration, APInventoryChanges, APStatusHistory,
    _verified_inventory_membership, comparable_client_counts,
)
from .cli_response import PARSE_REASON_LABELS, WARNING_REASON_LABELS, sanitize_diagnostics
from .collector import HostKeyUnapproved
from .controller_identity import lookup_hostname
from .mm_collection import MMCollection, TIMEOUT as MM_TIMEOUT
from .command_status import CommandProgress, TIMING_FIELDS, command_summary, policy_display_due
from .collection_owner import CollectionBusy, local_collection_lease
from .collection_policy import (
    CollectionPolicy,
    DEFAULT_POLICY,
    cadence_multiplier,
    is_kst_business_time,
    next_transition_at,
)
from .controller_maintenance import ControllerMaintenance
from .collection_success import (
    CollectionFailureWindow,
    CollectionSuccessWindow,
    CommandDelayTracker,
    ScheduledCollectionTracker,
)
from .device_profiles import DevicePromptUnavailable, DeviceShellDisconnected, DeviceShellUnavailable, HostKeyMismatch, open_session
from .controller_resources import MEMORY
from .diagnostic import COMMANDS, LOCAL_DETAIL, LOCAL_MEMORY_POLL, collect_readings
from .internal_diagnostics import record_suppressed_exception
from .storage_resume import ActiveCollector, StorageRejoinBarrier, StorageResumeAdmission
from .desktop_clients import AssociationIndex, lookup_disabled
from .local_capture import CaptureStore
from .operator_event_timeline import FirmwareChangeTracker, WLCCommandHistory
from .ssh_shell import SSH_ALGORITHM_INCOMPATIBLE, is_ssh_algorithm_incompatible
from .worker import BACKOFF
from .hang_roles import RoleHeld, UNKNOWN as ROLE_UNKNOWN, UNTRUSTED, confirmed_mm, registration_check


DEFAULT_MAX_CONCURRENT_LOGINS = 4
DEFAULT_MAX_CONCURRENT_POLLS = 4
DEFAULT_MAX_SESSIONS = 64
MIN_ROUND_COOLDOWN = 15
STORAGE_REJOIN_RECHECK = 1
MANUAL_REFRESH_COOLDOWN = 60
FOCUS_SECONDS = 15 * 60
MIN_FOCUS_ROUND = 30
_KST = timezone(timedelta(hours=9))
RECOVERY_DRAIN_RECHECKS = (1, 2, 4)


CPU, RADIO, ACTIVE, INVENTORY, ASSOCIATION, BSS = (entry[0] for entry in COMMANDS)
# Number of base intervals between monitoring polls.
MEMORY_INTERVAL = 180
PERIODS = {CPU: 1, RADIO: 1, ACTIVE: 2, INVENTORY: 10, ASSOCIATION: 5, BSS: 5}
_HEAVY_ORDER = (INVENTORY, ASSOCIATION, BSS)
_HEAVY_COMMANDS = frozenset(_HEAVY_ORDER)
MAX_HEAVY_PER_ROUND = 1
_PAGING_HINTS = {
    "denied": "페이지 끄기 권한 거부 · 대용량 조회 간격 2배 · 읽기 전용 AAA 권한 확인",
    "unsupported": "페이지 끄기 미지원 · 대용량 조회 간격 2배 · 읽기 전용 AAA 권한과 장비 지원 확인",
}
SOURCE_LABELS = {CPU: "CPU", RADIO: "Radio", ACTIVE: "활성 AP", INVENTORY: "AP 목록",
                 ASSOCIATION: "단말", BSS: "SSID / BSSID"}
def focus_deadline(regular_due, round_start, last_wire, base, focus_until):
    if focus_until is None or base <= MIN_FOCUS_ROUND:
        return regular_due
    candidate = max(round_start + max(MIN_FOCUS_ROUND, base / 2),
                    last_wire + MIN_ROUND_COOLDOWN)
    return min(regular_due, candidate) if candidate < focus_until else regular_due


def local_period_seconds(command, base):
    """Target interval shared by the desktop scheduler and settings read model."""
    return MEMORY_INTERVAL if command == MEMORY else PERIODS[command] * base


def local_period_plan(base):
    if type(base) is not int or not 60 <= base <= 600:
        raise ValueError("수집 주기는 60~600초 사이의 정수로 입력하세요.")
    order = (CPU, RADIO, ACTIVE, ASSOCIATION, BSS, INVENTORY, MEMORY)
    return [{"command": command,
             "label": SOURCE_LABELS.get(command, "WLC 메모리"),
             "seconds": local_period_seconds(command, base),
             "factor": PERIODS.get(command)}
            for command in order]


OUTCOMES = {
    "parsed": "조회 성공", "permission_denied": "권한 부족", "unsupported": "명령 미지원",
    "parse_error": "응답 형식 미확인", "budget_deferred": "시간 한도로 보류",
    "transport_error": "CLI 통신 실패", "cpu_protection": "CPU 보호로 보류",
    "disabled": "사용자 설정으로 미수집", "configuration_unavailable": "메모리 설정 확인 불가", "not_run": "미실행", "target_unverified": "대상 AP 확인 필요",
}
UNKNOWN = "미확인"
UNMEASURED = "미측정"


# Each primary table includes the observation time of the contributing command.
# Joined rows supplied solely by another command have no timestamp in this column.
_PROJECTIONS = {CPU: ("장비", None), INVENTORY: ("AP", 6), RADIO: ("Radio", 9), BSS: ("SSID / BSSID", 7)}


def projected_row_count(command, table, rows):
    if command not in _PROJECTIONS or _PROJECTIONS[command][0] != table:
        return None
    stamp = _PROJECTIONS[command][1]
    if stamp is None:
        return sum(bool(row) and row[0] == "CPU 이용률(%)" for row in rows)
    if any(len(row) <= stamp for row in rows):
        return None
    return sum(row[stamp] != "—" for row in rows)


def _display(value, missing=UNKNOWN):
    if value is None or value == "":
        return missing
    return format(value, "g") if isinstance(value, float) else str(value)


def _time_string(epoch):
    return datetime.fromtimestamp(epoch).strftime("%Y-%m-%d %H:%M:%S") if epoch is not None else "—"


def _association_counts(rows, *, resolved=None):
    # Retain only counts from this controller's complete association response.
    active, conflicts = resolved if resolved is not None else merge_association_tables([rows])
    groups = dict(Counter((r["ap_name"], r["bssid"], r["ssid"]) for r in active.values()))
    for claims in conflicts.values():
        for r in claims:
            groups[r["ap_name"], r["bssid"], r["ssid"]] = None
    return len(active) + len(conflicts), groups


def _ap_rows(values, dates, inventory_at_active):
    inventory = values.get(INVENTORY, ())
    active = values.get(ACTIVE, ())
    ap_rows = []
    active_keys = {(a["name"], a["ip"]) for a in active}
    known = set()
    for ap in inventory:
        key = ap["name"], ap["ip"]
        known.add(key)
        listed = "활성" if key in active_keys else ("목록에 없음" if key in inventory_at_active else UNKNOWN)
        active_date = dates[ACTIVE] if listed != UNKNOWN else "—"
        ap_rows.append((ap["name"], _display(ap["ip"]), _display(ap["group"]), _display(ap["model"]),
                        _display(ap["status"]), listed, dates[INVENTORY], active_date))
    for name, ip in sorted(active_keys - known):
        ap_rows.append((name, ip, UNKNOWN, UNKNOWN, UNKNOWN, "활성", "—", dates[ACTIVE]))
    return ap_rows


def _radio_rows(values, dates, partial):
    radio_clients = defaultdict(list)
    for ap in values.get(ACTIVE, ()):
        for radio in ap["radios"]:
            key = (ap["name"], ap["ip"], radio["band"], radio["channel"])
            radio_clients[key].append(radio)
    radios = values.get(RADIO, ())
    radio_keys = [(r["name"], r["ip"], r["band"], r["channel"]) for r in radios]
    key_counts = Counter(radio_keys)
    radio_rows, keys = [], []
    for radio, key in zip(radios, radio_keys):
        candidates = radio_clients.get(key, ())
        match = radio_clients.pop(key)[0] if key_counts[key] == len(candidates) == 1 and not partial.intersection((ACTIVE, RADIO)) else {}
        own_count = radio.get("clients_reported", radio.get("clients") is not None)
        clients = radio.get("clients") if own_count else match.get("clients")
        keys.append(MappingProxyType({"band": radio["band"], "ssid": None}))
        radio_rows.append((_display(radio["name"]), _display(radio["band"]), _display(radio["channel"]),
            _display(radio["mode"]), _display(radio["utilization"], UNMEASURED),
            _display(radio["interference"], UNMEASURED), _display(radio["noise"], UNMEASURED),
            _display(clients, UNMEASURED), _display(match.get("radio_id")),
            dates[RADIO], dates[RADIO] if own_count else dates[ACTIVE] if match else "—"))
    # Active details can supply radio identity, channel and count even when RF metrics fail.
    for (name, _, band, channel), radios in radio_clients.items():
        for radio in radios:
            keys.append(MappingProxyType({"band": band, "ssid": None}))
            radio_rows.append((name, _display(band), _display(channel), "활성 목록", UNMEASURED, UNMEASURED, UNMEASURED,
                               _display(radio["clients"], UNMEASURED), _display(radio["radio_id"]), "—", dates[ACTIVE]))
    return radio_rows, tuple(keys)


def _bss_rows(values, dates, bsses_at_association):
    associations, by_bss = values.get(ASSOCIATION, (None, {}))
    associated_bssids = {bssid for _, bssid, _ in by_bss}
    bss_rows, keys = [], []
    known_bsses = set()
    for b in values.get(BSS, ()):
        key = b["ap_name"], b["bssid"], b["ssid"]
        known_bsses.add(key)
        known_empty = key in bsses_at_association and b["bssid"] not in associated_bssids
        measured = associations is not None and (key in by_bss or known_empty)
        count = by_bss.get(key, 0) if measured else None
        keys.append(MappingProxyType({"band": b["band"], "ssid": b["ssid"]}))
        bss_rows.append((_display(b["ap_name"]), _display(b["ssid"]), _display(b["bssid"]), _display(b["band"]),
                         _display(b["channel"]), _display(b["clients"], UNMEASURED),
                         _display(count, UNMEASURED), dates[BSS], dates[ASSOCIATION] if measured else "—"))
    for name, bssid, ssid in sorted(by_bss.keys() - known_bsses, key=lambda k: (k[0], k[1], k[2] or "", k[2] is not None)):
        keys.append(MappingProxyType({"band": None, "ssid": ssid}))
        bss_rows.append((name, ssid, bssid, UNKNOWN, UNKNOWN, UNMEASURED,
                         _display(by_bss[name, bssid, ssid], UNMEASURED), "—", dates[ASSOCIATION]))
    return bss_rows, tuple(keys)


def _command_status_text(outcome, diag):
    kind = outcome.get("status", "not_run")
    code = outcome.get("reason_code")
    if code not in PARSE_REASON_LABELS:
        code = diag.get("reason_code") if isinstance(diag, dict) else None
    structure = (diag or {}).get("structure") or {}
    if kind == "partial":
        stage = structure.get("stage2") or {}
        return f"부분 조회 · 유효 {stage.get('parsed_record_count', 0)}건 · 제외 {stage.get('dropped_row_count', 0)}행"
    if kind in ("parse_error", "transport_error") and structure.get("reason_code"):
        dimensions = [f"{outcome[key]}{unit}" for key, unit in (("received_rows", "행"), ("header_columns", "열"))
                      if key in outcome]
        counts = " (" + " · ".join(dimensions) + ")" if dimensions else ""
        return f"{OUTCOMES[kind]} · {structure['reason_code']}{counts}"
    if kind == "parsed":
        repeated = diag.get("repeated_headers_accepted") if isinstance(diag, dict) else None
        if type(repeated) is int and repeated > 0:
            status = f"조회 성공 · 반복 머리글 처리 {repeated}회"
        else:
            status = "조회 성공"
        warnings = diag.get("warning_codes") if isinstance(diag, dict) else ()
        for warning in warnings or ():
            if warning in WARNING_REASON_LABELS:
                status += " · " + WARNING_REASON_LABELS[warning]
        return status
    if kind == "parse_error":
        if (
            code == "TABLE_ROW_COUNT_MISMATCH"
            and isinstance(diag, dict)
            and diag.get("received_row_count") is not None
            and diag.get("declared_row_count") is not None
        ):
            return f"응답 해석 실패 · 수신 {diag['received_row_count']}행 / 합계 {diag['declared_row_count']}행"
        reason = PARSE_REASON_LABELS.get(code)
        status = "응답 해석 실패" + (f" · {reason}" if reason else "")
        dimensions = [f"{outcome[key]}{unit}" for key, unit in (("received_rows", "행"), ("header_columns", "열"))
                      if key in outcome]
        if dimensions:
            status += " (" + " · ".join(dimensions) + ")"
        return status
    if kind == "transport_error":
        if code in ("CLI_BOUNDARY_UNCONFIRMED", "CLI_RESPONSE_MIXED"):
            return f"CLI 수신 실패 · {PARSE_REASON_LABELS[code]}"
        return OUTCOMES[kind]
    return OUTCOMES.get(kind, OUTCOMES["not_run"])


def _tables(profile, history, outcomes):
    values, times, partial = history.values, history.times, history.partial
    previous = {cmd for cmd in times if outcomes.get(cmd, {}).get("status") != "parsed"}
    dates = {cmd: _time_string(times.get(cmd)) + (" · 이전 값" if cmd in previous else "") for cmd in SOURCE_LABELS}
    associations, _ = values.get(ASSOCIATION, (None, {}))
    if ASSOCIATION in partial:
        associations = None
    command_rows = []
    for cmd in (*SOURCE_LABELS, MEMORY, *(cmd for cmd in LOCAL_DETAIL if cmd in outcomes)):
        outcome = outcomes.get(cmd, {})
        diag = history.diagnostics.get(cmd) or outcome.get("diagnostics")
        status = _command_status_text(outcome, diag)
        last_success = _time_string(history.complete_times.get(cmd))
        if cmd in previous and cmd in history.complete_times:
            last_success += " · 이전 값"
        command_rows.append((cmd, status,
                             _display(outcome["rows"]) if outcome.get("rows") is not None else "—",
                             last_success, _time_string(history.attempts.get(cmd))))
    radios, radio_keys = _radio_rows(values, dates, partial)
    bsses, bss_keys = _bss_rows(values, dates, history.bsses_at_association)
    return {
        "장비": (("항목", "관측값"), [("관리 IP", profile.host),
                ("CPU 이용률(%)", _display(values.get(CPU), UNMEASURED) + (" · 이전 값" if CPU in previous else "")),
                ("활성 연결 수", _display(associations, UNMEASURED) + (" · 이전 값" if ASSOCIATION in previous else ""))]),
        "AP": (("AP 이름", "관리 IP", "그룹", "모델", "장비 보고 상태", "활성 목록",
                "인벤토리 시각", "활성 목록 시각"), _ap_rows(values, dates, history.inventory_at_active)),
        "Radio": (("AP 이름", "대역", "채널", "모드", "이용률(%)", "간섭(%)", "노이즈(dBm)", "연결 수",
                   "Radio ID", "Radio 시각", "연결 수 시각"), radios),
        "SSID / BSSID": (("AP 이름", "SSID", "BSSID", "대역", "채널", "BSS 연결 수", "활성 연결 수",
                          "BSS 시각", "활성 연결 시각"), bsses),
        "명령 결과": (("명령", "조회 결과", "확인 행 수", "마지막 성공", "마지막 시도"), command_rows),
    }, {"Radio": radio_keys, "SSID / BSSID": bss_keys}


def _initial(profile=None):
    return dict(profile=profile, running=False, stale=False, observed_at=None,
                observation="첫 관측 대기", current_command=None, next_poll_at=None, sources=[],
                status="수집 대기", connection="미연결", cli="미실행", tables={}, row_filter_keys={},
                isolated=False, isolation_reason=None, error_code=None)


_COMMAND_BACKOFF = (300, 900, 1800)
_WIRE_ISOLATION = frozenset(("byte_limit", "pager_limit", "terminal_uncertain"))


@dataclass
class CommandIsolationTracker:
    """Per authenticated WLC history; only real attempts affect the streak."""
    _entries: dict = field(default_factory=dict)
    _wire_holds: set = field(default_factory=set)

    def reset_parser_only(self):
        self._entries = {key:value for key,value in self._entries.items() if key in self._wire_holds}

    def until(self, command):
        return self._entries.get(command, (0, 0, 0))[2]

    def record(self, command, outcome, now):
        """Return true only when this failure needs a clean replacement wire."""
        status = outcome["status"]
        if status == "parsed":
            self._entries.pop(command, None)
            self._wire_holds.discard(command)
            return False
        failures, stage, until = self._entries.get(command, (0, 0, 0))
        if status in ("budget_deferred", "cpu_protection", "not_run"):
            return False
        evidence = (outcome.get("diagnostics") or {}).get("structure") or {}
        wire_failed = status == "transport_error" and evidence.get("collection_status") in _WIRE_ISOLATION
        if wire_failed:
            self._wire_holds.add(command)
        if status == "parse_error":
            failures += 1
        else:
            failures = 0
        if wire_failed or (status == "parse_error" and (failures >= 2 or stage > 0)):
            until = now + _COMMAND_BACKOFF[min(stage, len(_COMMAND_BACKOFF) - 1)]
            stage = min(stage + 1, len(_COMMAND_BACKOFF))
            failures = 0
        self._entries[command] = (failures, stage, until)
        return wire_failed


_FIRMWARE_WARNING = "PARSER_AFTER_FIRMWARE_CHANGE"


_DELAY_WARNING = "CLI_DELAY_EARLY_WARNING"


@dataclass
class _ObservationHistory:
    mm: MMCollection = field(default_factory=MMCollection)
    values: dict = field(default_factory=dict)
    times: dict = field(default_factory=dict)
    complete_times: dict = field(default_factory=dict)
    attempts: dict = field(default_factory=dict)
    outcomes: dict = field(default_factory=dict)
    diagnostics: dict = field(default_factory=dict)
    isolation: CommandIsolationTracker = field(default_factory=CommandIsolationTracker)
    delays: CommandDelayTracker = field(default_factory=CommandDelayTracker)
    firmware: FirmwareChangeTracker = field(default_factory=FirmwareChangeTracker)
    command_timeline: WLCCommandHistory = field(default_factory=WLCCommandHistory)
    collection_success: CollectionSuccessWindow = field(default_factory=CollectionSuccessWindow)
    scheduled_collection: ScheduledCollectionTracker = field(default_factory=ScheduledCollectionTracker)
    collection_failures: CollectionFailureWindow = field(default_factory=CollectionFailureWindow)
    daily_cpu_peak: DailyCPUPeak = field(default_factory=DailyCPUPeak)
    daily_collection: DailyCollection = field(default_factory=lambda: DailyCollection((*PERIODS, MEMORY)))
    ap_status: APStatusHistory = field(default_factory=APStatusHistory)
    ap_inventory_changes: APInventoryChanges = field(default_factory=APInventoryChanges)
    ap_down_duration: APDownDuration = field(default_factory=APDownDuration)
    ap_idle_duration: APIdleDuration = field(default_factory=APIdleDuration)
    ap_idle_inventory_verified: bool = False
    ap_client_drop: APClientDropHistory = field(default_factory=APClientDropHistory)
    ap_client_surge: APClientSurgeHistory = field(default_factory=APClientSurgeHistory)
    ap_pre_loss: APPreLossCounts = field(default_factory=APPreLossCounts)
    # Each Desktop history is already bound to host/user/verified fingerprint.
    ap_loss_scope: object = field(default_factory=object)
    ap_surge_sources: dict = field(default_factory=dict)
    ap_surge_marker: tuple | None = None
    ap_surge_cutoff: float = float("-inf")
    ap_source_stamps: dict = field(default_factory=dict)
    ap_area_loss: APAreaLoss = field(default_factory=APAreaLoss)
    ap_area_sources: dict = field(default_factory=dict)
    ap_area_cutoff: float = float("-inf")
    last_regular_start: dict = field(default_factory=dict)
    last_heavy_attempt: dict = field(default_factory=dict)
    heavy_due: dict = field(default_factory=dict)
    # Independent of retained observations and load protection. These fields
    # describe only the current execution, not a previous run with the same key.
    display_due: dict = field(default_factory=dict)
    display_attempts: set = field(default_factory=set)
    display_successes: set = field(default_factory=set)
    display_clock_errors: set = field(default_factory=set)
    last_heavy_round: float | None = None
    partial: set = field(default_factory=set)
    inventory_at_active: set = field(default_factory=set)
    bsses_at_association: set = field(default_factory=set)


_PREFLIGHT_PAGING = frozenset(("completed_no_error", "denied", "unsupported", "not_attempted", "unknown"))
_PREFLIGHT_STATUS = frozenset(("parsed","partial","parse_error","permission_denied","unsupported",
                               "transport_error","cpu_protection","budget_deferred","not_run"))


def _preflight_checks(session, stopped, *, wireless=False):
    """On-demand CPU-gated core permission evidence, without storage or capture."""
    paging = getattr(session,"no_paging_status","unknown")
    values, _, outcomes = collect_readings(session, commands=COMMANDS[:3] if wireless else COMMANDS[:1], budget=25,
                                           continue_on_denied=True, stopped=stopped)
    found = {entry["command"]:entry["status"] for entry in outcomes}
    cpu = values.get(CPU)
    gated = (cpu is None or cpu >= 70) and "transport_error" not in found.values()
    checks = {}
    for label,cmd in (("cpu",CPU),("radio",RADIO),("active",ACTIVE)):
        status = found.get(cmd, "cpu_protection" if wireless and cmd != CPU and gated else "not_run")
        checks[label] = status if status in _PREFLIGHT_STATUS else "not_run"
    return {"paging":paging if isinstance(paging,str) and paging in _PREFLIGHT_PAGING else "unknown",**checks}


def _observation_status(outcomes, cpu, transport_failed, role="wlc"):
    if transport_failed:
        return "관측 중단 · CLI 통신 실패"
    if role == "unknown":
        return "역할 미확인 · 무선 관측 보류"
    if role == "mm":
        primary = outcomes.get(CPU, {}).get("status")
        if primary != "parsed" or cpu is None:
            return "부분 관측 · CPU " + OUTCOMES.get(primary, "미확인")
        if cpu >= 70:
            return "관측 보류 · CPU 보호"
        memory = outcomes.get(MEMORY, {}).get("status", "not_run")
        if memory not in ("disabled", "parsed"):
            return "부분 관측 · 메모리 " + OUTCOMES.get(memory, "미확인")
        return "정상 관측"
    if cpu is None or cpu >= 70:
        return "무선 관측 보류 · CPU 보호"
    wireless = [outcomes.get(cmd, {}).get("status") for cmd in SOURCE_LABELS if cmd != CPU]
    available = wireless.count("parsed")
    if "partial" in wireless:
        return f"부분 관측 · 무선 명령 {wireless.count('partial')}개에서 일부 행 제외"
    if available == len(wireless):
        return "정상 관측"
    summary = "부분 관측 · " + (f"무선 명령 {available}/{len(wireless)}개 확인" if available else "CPU만 갱신")
    failed = wireless.count("parse_error")
    if failed:
        summary += f" · 무선 명령 {failed}개 해석 실패"
    return summary


def _mm_observation(sources, cpu, role, now):
    """Keep registration status aligned with the card and tray for this publication."""
    outcomes = {s["command"]: s for s in sources}
    base = _observation_status(outcomes, cpu, False, role)
    if base != "정상 관측":
        return base
    items, _ = command_summary(sources, now)
    for state in ("failed", "clock", "held", "delayed", "scheduled", "unknown"):
        item = next((s for s in items if s["display_state"] == state), None)
        if item is None:
            continue
        label = item["label"]
        if state == "failed":
            reason = {"partial": "일부 항목 미확인", "timeout": "시간 초과"}.get(item["status"])
            return f"부분 관측 · {label} {reason or OUTCOMES.get(item['status'], '미확인')}"
        if state == "held":
            return f"관측 보류 · {label} {OUTCOMES.get(item['status'], '보류')}"
        if state == "scheduled":
            return f"관측 대기 · {label} 수집 예정"
        reason = {"clock": "시각 확인 필요", "delayed": "갱신 지연"}.get(state, "미확인")
        return f"부분 관측 · {label} {reason}"
    return base


def _login_failure(exc):
    if isinstance(exc, (HostKeyMismatch, paramiko.BadHostKeyException)):
        return "SSH 키 불일치", "키 불일치 · 비밀번호 전송 전 중단. 장비 교체 여부를 확인하세요.", "미실행"
    if isinstance(exc, HostKeyUnapproved):
        return "SSH 키 미확인", "신뢰한 장비 키 확인 필요", "미실행"
    if is_ssh_algorithm_incompatible(exc):
        return (
            "SSH 알고리즘 불일치",
            "SSH 알고리즘 불일치 · 장비의 SSH KEX/호스트키/암호화 정책(최신 SHA-2 알고리즘 지원 여부)을 확인하세요.",
            "미실행",
        )
    if isinstance(exc, paramiko.AuthenticationException):
        return "인증 실패", "SSH 인증 실패", "미실행"
    if isinstance(exc, DevicePromptUnavailable):
        return "CLI 열기 실패", "SSH 인증 성공 · 연결 종료", "CLI 프롬프트 대기 초과 · 장비 응답 지연 확인"
    if isinstance(exc, DeviceShellDisconnected):
        return "CLI 열기 실패", "SSH 인증 성공 · 연결 종료", "CLI 열기 중 연결 끊김"
    if isinstance(exc, DeviceShellUnavailable):
        return "CLI 열기 실패", "SSH 인증 성공 · 연결 종료", "CLI 열기 실패 · 장비 VTY 세션 한도 또는 셸 권한 확인"
    if isinstance(exc, ValueError):
        return "설정 확인 필요", "장비 또는 계정 설정 확인 필요", "미실행"
    if isinstance(exc, TimeoutError):
        return "SSH 연결 실패", "SSH 연결 실패 · 응답 시간 초과 (네트워크·방화벽·장비 지연 확인)", "미실행"
    if isinstance(exc, paramiko.SSHException) and str(exc).startswith("Error reading SSH protocol banner"):
        return "SSH 연결 실패", "SSH 연결 실패 · 배너 응답 지연 또는 조기 종료", "미실행"
    if isinstance(exc, ConnectionError) and "before authentication completed" in str(exc):
        return "SSH 연결 실패", "SSH 연결 실패 · AAA 인증 응답 시간 초과 또는 연결 종료", "미실행"
    return "SSH 연결 실패", "SSH 연결 실패 · 주소 및 통신 상태 확인", "미실행"


TRAY_PROGRESS_BUDGET = 90  # seconds; current read-only collector round budget


def _current_tray_round(started_wall, started_mono, values, outcomes, starts, finishes, sampled_mono):
    """The native views receive bounded status and timings, never the collector receipt."""
    if not started_mono <= sampled_mono <= started_mono + 90:
        return None
    rows=[]
    active=None
    for name,item in values.items():
        if name not in SOURCE_LABELS and name != MEMORY:
            continue
        start, finish = starts.get(name), finishes.get(name)
        state = outcomes.get(name)
        if state is None:
            state = item.display_state(item.scheduled_at, sampled_mono)
            if state is None:
                state = "delayed" if sampled_mono > item.expires_mono else "scheduled"
        if item.executing:
            active=name
        endpoint = finish if finish is not None else sampled_mono
        elapsed = endpoint-start if start is not None and start<=endpoint else None
        rows.append({"command":name, "state":state, "elapsed_seconds":elapsed})
    if not rows:
        return None
    return {"started_at":started_wall, "current_command":active,
            "elapsed_seconds":next((r["elapsed_seconds"] for r in rows if r["command"]==active),None),
            "complete":sum(r["command"] in outcomes for r in rows), "planned":len(rows), "commands":tuple(rows)}


class _LoginBlocked(Exception):
    """A different connection already rejected these shared credentials."""


def _temporary_connection_failure(exc):
    if isinstance(exc, (EOFError, OSError)):
        return True
    if isinstance(exc, paramiko.SSHException) and not isinstance(
        exc, (paramiko.AuthenticationException, paramiko.BadHostKeyException, paramiko.ssh_exception.IncompatiblePeer)
    ) and not is_ssh_algorithm_incompatible(exc):
        return True
    return False


@dataclass(frozen=True, slots=True, repr=False)
class _RegistrationWindow:
    protected_hosts: frozenset
    stop: Event
    reserved_sessions: int


@dataclass
class _Slot:
    pending: tuple | None = None
    reviewed: object = None
    active_host: str | None = None
    active_token: str | None = None
    stopped: Event = field(default_factory=Event)
    session: object = None
    client_index: AssociationIndex | None = field(default=None, repr=False)
    client_incomplete: bool = False
    retry_poll: bool = False
    poll_inflight: bool = False
    last_retry_poll: float | None = None
    routine: bool = False
    focus_until: float | None = None
    focus_reason: str | None = None
    poll_progress: float | None = None
    scheduled_until: float = 0
    waiting_for_capacity: bool = False
    tray_generation: int = 0
    recovery_due: float | None = None
    recovery_attempts: int = 0
    healthy_since: float | None = None
    healthy_rounds: int = 0

    def observe_recovery(self, healthy, now, interval):
        if not healthy or not self.recovery_attempts:
            self.healthy_since = None
            self.healthy_rounds = 0
            return
        if self.healthy_since is None:
            self.healthy_since = now
        self.healthy_rounds += 1
        if self.healthy_rounds >= 3 and now >= self.healthy_since + 3 * max(60, interval):
            self.recovery_attempts = 0
            self.healthy_since = None
            self.healthy_rounds = 0

    def cancel(self):
        self.poll_progress = self.recovery_due = None
        self.client_index = None
        self.client_incomplete = False
        self.stopped.set()
        if self.session is not None:
            cancel = getattr(self.session, "cancel", None)
            if cancel is not None:
                cancel()
        if self.pending is not None:
            if not self.pending[9].done():
                self.pending[9].set_result("cancelled")
            if self.reviewed is None:
                self.pending = None


class DeviceMonitor:
    """One persistent CLI per device, with 2-stage admission, bounded parallelism, and per-device fault isolation."""
    def __init__(
        self,
        session_factory=open_session,
        interval=60,
        *,
        owner_factory=None,
        captures=None,
        diagnostics=None,
        memory_policy=None,
        wan_policy=None,
        role_policy=None,
        role_gate=None,
        mm_root=None,
        mm_roster_sink=None,
        mm_roster_invalidate=None,
        collection_policy=None,
        max_concurrent_logins=DEFAULT_MAX_CONCURRENT_LOGINS,
        max_concurrent_polls=DEFAULT_MAX_CONCURRENT_POLLS,
        max_sessions=DEFAULT_MAX_SESSIONS,
    ):
        for name, value in (
            ("max_concurrent_logins", max_concurrent_logins),
            ("max_concurrent_polls", max_concurrent_polls),
            ("max_sessions", max_sessions),
        ):
            if type(value) is not int or value < 1:
                raise ValueError(f"{name} must be a positive integer")
        self._factory = session_factory
        self.diagnostics = diagnostics
        self._memory_policy = memory_policy
        self._wan_policy = wan_policy
        self._role_policy = role_policy
        self.role_gate = role_gate
        self.registration_gate = None
        self._mm_root = mm_root
        self._mm_roster_sink = mm_roster_sink
        self._mm_roster_invalidate = mm_roster_invalidate
        self._role_recheck_lock = Lock()
        self._role_rechecks = {}
        self._continuous_requests = set()
        # Injected sessions are fixtures; the shipped live factory always uses
        # the shared machine guard unless an explicit test lease is injected.
        self._owner_factory = owner_factory if owner_factory is not None else (
            local_collection_lease if session_factory is open_session else nullcontext)
        self._owner = None
        self._storage_resume = StorageResumeAdmission()
        self._storage_rejoin = None
        self._storage_rejoin_verify = None
        self._storage_optin_cohort = frozenset()
        self._storage_optin_identity = {}
        self._owner_failed = False
        self._storage_close_failed = False
        self._collection_policy = collection_policy
        if collection_policy is not None:
            self._interval = collection_policy.business_interval
            self._quiet_collection = collection_policy.differentiated
        else:
            self._interval = interval
            self._quiet_collection = False
        self.captures = captures if captures is not None else CaptureStore()
        self._lock = Lock()
        self._changed = Condition(self._lock)
        self._close_lock = Lock()
        self._max_concurrent_logins = max_concurrent_logins
        self._tray_generation = 0
        self._max_concurrent_polls = max_concurrent_polls
        self._max_sessions = max_sessions
        self._login_semaphore = BoundedSemaphore(max_concurrent_logins)
        self._poll_semaphore = BoundedSemaphore(max_concurrent_polls)
        self._login_busy = False
        self._registration_review = None
        self._login_inflight = 0
        self._login_verified_generation = None
        self._login_blocked = False
        self._login_generation = 0
        self.on_connection_result = None
        self._slots = {}
        self._isolated_slots = {}
        self._states = {}
        self._histories = {}
        self._planned_maintenance = {}
        self._closed = False
        self._watching = False
        self._recovery_events = deque(maxlen=64)
        self._recovery_sequence = 0

    @property
    def owner_failed(self):
        with self._lock:
            return self._owner_failed

    def isolated_devices(self):
        with self._lock:
            return {
                dev_id: {k: v for k, v in info.items() if k != "session"}
                for dev_id, info in self._isolated_slots.items()
            }

    def configure_interval(self, seconds):
        """Apply the new base interval on subsequent polls without interrupting SSH."""
        if type(seconds) is not int or not 60 <= seconds <= 600:
            raise ValueError("수집 주기는 60~600초 사이의 정수로 입력하세요.")
        with self._lock:
            self._interval = seconds
            if self._collection_policy is not None:
                ratio = self._collection_policy.offhours_ratio
                off = min(1200, max(seconds, int(round(seconds * ratio))))
                self._collection_policy = replace(
                    self._collection_policy, business_interval=seconds, offhours_interval=off
                )

    def configure_quiet_collection(self, enabled):
        if type(enabled) is not bool:
            raise ValueError("저빈도 수집 설정을 확인하세요.")
        with self._lock:
            self._quiet_collection = enabled
            if self._collection_policy is not None:
                self._collection_policy = replace(self._collection_policy, differentiated=enabled)

    def configure_collection_policy(self, policy):
        """Apply a unified KST CollectionPolicy without interrupting active SSH sessions."""
        if policy is not None and not isinstance(policy, CollectionPolicy):
            raise ValueError("수집 정책 형식을 확인하세요.")
        with self._lock:
            if policy!=self._collection_policy:
                self._revoke_storage_rejoin_locked()
            self._collection_policy = policy
            if policy is not None:
                self._interval = policy.business_interval
                self._quiet_collection = policy.differentiated

    def collection_runtime_snapshot(self):
        with self._lock:
            return self._collection_policy, self._interval, self._quiet_collection

    def restore_collection_runtime(self, snapshot):
        with self._lock:
            if snapshot!=(self._collection_policy,self._interval,self._quiet_collection):
                self._revoke_storage_rejoin_locked()
            self._collection_policy, self._interval, self._quiet_collection = snapshot

    def _collection_factor(self, enabled=None):
        policy = self._collection_policy
        active_flag = (policy.differentiated if policy is not None else self._quiet_collection) if enabled is None else enabled
        if not active_flag:
            return 1
        effective_policy = policy if policy is not None else DEFAULT_POLICY
        mult = cadence_multiplier(time.time(), replace(effective_policy, differentiated=True))
        return int(mult) if float(mult).is_integer() else mult

    def collection_cadence(self):
        # Diagnostic startup reads this while holding its store lock. A worker
        # can be starting under the monitor lock, so read only immutable scalars
        # and never acquire that lock here.
        policy = self._collection_policy
        enabled = policy.differentiated if policy is not None else self._quiet_collection
        base = self._interval
        factor = self._collection_factor(enabled)
        effective_policy = policy if policy is not None else DEFAULT_POLICY
        now_wall = time.time()
        return {
            "enabled": enabled,
            "active": factor > 1,
            "is_business_hours": is_kst_business_time(now_wall, effective_policy),
            "base_seconds": base,
            "offhours_seconds": effective_policy.offhours_interval if policy is not None else base * 2,
            "effective_seconds": int(round(base * factor)),
            "factor": factor,
            "business_start_hour": effective_policy.business_start_hour,
            "business_end_hour": effective_policy.business_end_hour,
            "holidays_count": len(effective_policy.holidays),
            "policy_version": effective_policy.policy_version,
            "next_transition_at": next_transition_at(now_wall, replace(effective_policy, differentiated=True)) if enabled else None,
        }

    def start(self, profile, password, *, once=False, probe=False, capture=None, detail=None, isolated_account=False, start_not_before=None, preflight=False, _registration_probe=False, _reviewed=None, startup=None):
        if _reviewed is not None and (once or probe or capture is not None or detail is not None
                or isolated_account or start_not_before is not None or preflight or _registration_probe or startup is not None):
            raise ValueError("검증된 연결은 일반 수집으로만 넘길 수 있습니다.")
        if _registration_probe and (not once or not probe or preflight or capture is not None or detail is not None or start_not_before is not None or startup is not None):
            raise ValueError("새 장비의 연결 확인은 수집과 함께 실행할 수 없습니다.")
        if ((detail is not None and (capture is None or getattr(capture, "passive", False)))
                or (capture is not None and (not once or probe or getattr(capture, "passive", False)))):
            raise ValueError("정밀 진단은 명시적인 단일 수집에서만 사용할 수 있습니다.")
        superseded_token = None
        stale_isolated = None
        with self._lock:
            if self._closed:
                raise RuntimeError("장비 모니터가 종료되었습니다.")
            other = [slot for key, slot in self._slots.items() if key != profile.id]
            if (any(slot.active_host == profile.host or
                    (slot.pending and slot.pending[0].host == profile.host) for slot in other)
                    or any(dev!=profile.id and state.get("host")==profile.host
                           for dev,state in self._isolated_slots.items())):
                raise ValueError("같은 관리 IP의 연결 작업이 진행 중입니다.")
            if self._owner_failed:
                raise CollectionBusy("previous SSH close was not confirmed", reason="close_unconfirmed")
            slot = self._slots.get(profile.id)
            review = self._registration_review
            if _reviewed is not None:
                from .registration_review_hold import _HeldSession
                expected = self._collection_role(profile)
                if (review is None or self._owner is None or slot is not None
                        or profile.host not in review.protected_hosts
                        or (self.role_gate is None and self.registration_gate is None)
                        or expected not in ("mm", "wlc")
                        or not isinstance(_reviewed, _HeldSession) or not _reviewed.taken
                        or _reviewed.binding != (profile.host, _reviewed.host_key_fingerprint, "verified_"+expected)
                        or profile.fingerprint and profile.fingerprint != _reviewed.host_key_fingerprint):
                    raise CollectionBusy("registration shell does not match this reserved collector")
            elif (review is not None and profile.host in review.protected_hosts
                    or slot is not None and slot.reviewed is not None):
                raise CollectionBusy("device registration review in progress")
            if _registration_probe and (slot is not None or profile.id in self._isolated_slots):
                raise CollectionBusy(reason="slot_busy")
            occupied = len(self._slots) + (review.reserved_sessions if review else 0)
            if slot is None and ((_reviewed is None and occupied >= self._max_sessions)
                    or (_reviewed is not None and len(self._slots) >= self._max_sessions)):
                raise CollectionBusy("maximum concurrent device sessions reached", reason="session_limit")
            if startup is not None:startup.check()
            collector_stop = Event()
            if _reviewed is not None and not _reviewed.signal.adopt(collector_stop, reservation_stop=review.stop):
                raise CollectionBusy("registration shell expired or already transferred")
            if self._owner is None:
                lease = self._owner_factory()
                lease.__enter__()
                self._owner = lease
            if startup is not None:
                def recheck():
                    startup.check()
                    if self._owner is None or self._owner_failed:raise CollectionBusy(reason="close_unconfirmed")
                    if self._owner_factory is local_collection_lease:
                        from .collection_owner import validate_local_service
                        validate_local_service()
                startup.recheck_owner=recheck
            if self.diagnostics is not None and not probe:
                try:
                    if startup is not None:startup.recheck_owner()
                    from .startup_recovery import CURRENT
                    marker=CURRENT.set(startup) if startup is not None else None
                    try:self.diagnostics.open_writer(profile)
                    finally:
                        if marker is not None:CURRENT.reset(marker)
                    if startup is not None:
                        startup.recheck_owner()
                        if startup.phase in ('database','ownership','preflight','recovering'):startup.check_preparation()
                    self._storage_close_failed = False
                except Exception:
                    self._release_idle_owner()
                    raise
            if startup is not None and startup.cancel.is_set():
                self._release_idle_owner();startup.check()
            # Any explicit new session or probe supersedes the old request.
            self._storage_resume.revoke(profile.id)
            if self._storage_rejoin is not None:
                # Never mix explicit new sessions with a staged recovery cohort.
                self._revoke_storage_rejoin_locked()
            isolated_entry = self._isolated_slots.get(profile.id)
            if isolated_entry is not None:
                stale_isolated = isolated_entry.get("session")
            previous = self._states.get(profile.id)
            initial = _initial(profile)
            before=(previous or {}).get("profile")
            same_target=before is not None and all(getattr(before,k)==getattr(profile,k)
                                                  for k in ("id","host","fingerprint","known_hosts"))
            if previous and same_target:
                initial["last_ssh_close"]=previous.get("last_ssh_close")
            if previous and same_target and previous.get("observed_at") is not None:
                initial.update(tables=previous["tables"], row_filter_keys=previous["row_filter_keys"],
                               observed_at=previous["observed_at"], stale=True,
                               observation="이전 관측 · 새 수집 대기")
            if startup is not None:
                startup.event("authentication")
                initial.update(_startup_id=startup.id,_startup_authenticated=False,_startup_first_at=None,_startup_round_result=None)
            self._states[profile.id] = dict(initial, running=True, status="연결 중", connection="연결 중",
                                            isolated=False, isolation_reason=None, error_code=None)
            if not once and not probe:
                self._continuous_requests.add((profile.id,profile.host))
            login = Future()
            request_token = secrets.token_hex(16)
            request = (profile, password, once, probe, self._login_generation, capture, detail, request_token, stale_isolated, login, isolated_account, start_not_before, preflight, _registration_probe, None, startup)
            if slot is not None:
                superseded_token = slot.active_token
                slot.cancel()
                slot.recovery_attempts = 0
                slot.pending = request
                self._changed.notify_all()
            else:
                slot = _Slot(pending=request, reviewed=_reviewed, stopped=collector_stop)
                self._slots[profile.id] = slot
                try:
                    Thread(target=self._serve, args=(profile.id, slot), daemon=True, name="AWQM-device").start()
                except BaseException:
                    collector_stop.set()
                    if _reviewed is not None:
                        self._continuous_requests.discard((profile.id, profile.host))
                    del self._slots[profile.id]
                    if isolated_entry is not None:
                        self._isolated_slots[profile.id] = isolated_entry
                    if previous is None:
                        self._states.pop(profile.id, None)
                    else:
                        self._states[profile.id] = previous
                    self._release_idle_owner()
                    raise
        if superseded_token is not None and self.captures is not None:
            self.captures.cancel_owner_runs(profile.id, superseded_token)
        return login

    def start_reviewed(self, profile, password, session):
        """Transfer a taken receipt transport; a failed start remains caller-owned."""
        return self.start(profile, password, _reviewed=session)

    def inspect_registration(self, profile, password, *, isolated_account=False):
        """Authenticate an isolated staged device; do not grant a collection role."""
        if self.role_gate is None and self.registration_gate is None:
            raise ValueError("등록 장비의 SSH 신뢰와 역할 확인을 사용할 수 없습니다.")
        return self.start(profile,password,once=True,probe=True,_registration_probe=True,
                          isolated_account=isolated_account)

    @contextmanager
    def registration_review_window(self, hosts, *, reserved_sessions=1):
        """Reserve bounded Desktop capacity and serialize common-account AAA.

        The default is the current serial probe. Callers opting into more
        slots must close or hand off all sessions before leaving this context.
        This operation does not grant any collection authority.
        """
        protected = frozenset(hosts)
        if type(reserved_sessions) is not int or not 1 <= reserved_sessions <= min(20, len(protected)):
            raise ValueError("검증할 장비를 다시 선택하세요.")
        with self._changed:
            if self._closed or self._owner_failed or self._isolated_slots:
                raise CollectionBusy(reason="close_unconfirmed")
            if (self._registration_review is not None or self._login_busy
                    or self._login_inflight or self._login_blocked):
                raise CollectionBusy("another login or an AAA hold is active")
            if len(self._slots) + reserved_sessions > self._max_sessions:
                raise CollectionBusy(reason="session_limit")
            if any(slot.active_host in protected or (slot.pending and slot.pending[0].host in protected)
                   for slot in self._slots.values()):
                raise CollectionBusy("a selected device already has a connection")
            if self._owner is None:
                lease = self._owner_factory()
                lease.__enter__()
                self._owner = lease
            stop = Event()
            self._registration_review = _RegistrationWindow(protected, stop, reserved_sessions)
            self._login_busy = True

        def report(state):
            with self._changed:
                if state == "auth_failed":
                    self._login_blocked = True
                    self._login_verified_generation = None
                if state == "close_failed":
                    self._owner_failed = True

        try:
            yield stop, report
        finally:
            with self._changed:
                self._registration_review = None
                self._login_busy = False
                self._release_idle_owner()
                self._changed.notify_all()

    @contextmanager
    def registration_session_hold(self, hosts, *, owner, seconds):
        """Bind held transports to reserved capacity and the machine owner.

        The caller must adopt any taken transports under this same owner
        before leaving. This helper does not admit profiles or open SSH.
        """
        from .registration_review_hold import ReviewSessionHold

        hosts = tuple(hosts)
        with self.registration_review_window(hosts, reserved_sessions=len(hosts)) as (stop, report):
            hold = ReviewSessionHold(owner, seconds=seconds, capacity=len(hosts),
                                     stop=stop, hosts=hosts,
                                     close_unconfirmed=lambda _: report("close_failed"))
            try:
                yield stop, report, hold
            finally:
                hold.close()

    def open_registration_session_hold(self, hosts, *, owner, seconds):
        """Explicit internal reservation spanning two Desktop HTTP requests."""
        from .registration_review_hold import DeferredReviewSessionHold

        hosts = tuple(hosts)
        scope = self.registration_review_window(hosts, reserved_sessions=len(hosts))
        stop, report = scope.__enter__()
        try:
            hold = DeferredReviewSessionHold(
                owner, seconds=seconds, capacity=len(hosts), hosts=hosts, stop=stop,
                close_unconfirmed=lambda _: report("close_failed"),
                release=lambda: scope.__exit__(None, None, None),
            )
        except BaseException:
            scope.__exit__(None, None, None)
            raise
        return stop, report, hold

    @contextmanager
    def configuration_lease(self):
        # Keep an existing desktop lease alive throughout a settings change.
        with self._lock:
            if self._closed or self._owner_failed:
                raise CollectionBusy(reason="close_unconfirmed")
            with self._owner_factory() if self._owner is None else nullcontext():
                yield

    def approve_role_key(self, profiles, profile, public_key, expected):
        from .hang_trust import approved_key
        approved_key(public_key, expected)
        with self._role_recheck_lock, self.configuration_lease():
            if self.role_gate is None:
                raise ValueError("로컬 수집 소유권을 확인하세요.")
            self.role_gate.invalidate(profile.id, profile.host)
            self._stop_locked(profile.id)
            if self.captures is not None:
                self.captures.invalidate_owner(profile.id)
            profiles.approve_role_key(profile, public_key, expected)
            return self.role_gate.status(profile.id, profile.host)

    def recheck_role(self, profile, password):
        if self.role_gate is None:
            raise ValueError("AP 통신 정지 의심 감시(Hang)가 꺼져 있습니다.")
        with self._role_recheck_lock:
            current = self._role_rechecks.get(profile.id)
            if current and current[0] == profile.host and not current[1].done():
                return current[1]
            self.role_gate.invalidate(profile.id, profile.host)
            if self.captures is not None:
                self.captures.invalidate_owner(profile.id)
            with self._lock:
                was_collecting = (profile.id,profile.host) in self._continuous_requests
            result = self.start(profile, password, once=not was_collecting, probe=not was_collecting)
            self._role_rechecks[profile.id] = (profile.host, result)
            return result

    def _release_idle_owner(self):
        # Called under _lock, only after all pending logins and session closes
        # have drained. An unconfirmed isolated slot or lease failure retains
        # the machine guard until cleared by operator retry or process exit.
        if not self._slots and self._registration_review is None and self._owner is not None:
            if self._owner_failed or self._isolated_slots:
                if self._closed and self.diagnostics is not None:
                    try:
                        self.diagnostics.close_writer()
                    except Exception as exc:
                        record_suppressed_exception("device_monitor.close_writer_isolated", exc)
                        self._storage_close_failed = True
                return
            if self.diagnostics is not None:
                try:
                    self.diagnostics.close_writer()
                except Exception as exc:
                    record_suppressed_exception("device_monitor.close_diagnostics_writer", exc)
                    self._storage_close_failed = True
            try:
                self._owner.__exit__(None, None, None)
                self._owner = None
                self._storage_resume.release()
                self._storage_rejoin_verify=None
                self._storage_optin_cohort=frozenset()
                self._storage_optin_identity.clear()
                self._revoke_storage_rejoin_locked()
            except Exception as exc:
                # Never report a safe handoff after a failed kernel close.
                record_suppressed_exception("device_monitor.release_idle_owner", exc)
                self._owner_failed = True

    def _ownership_state_locked(self):
        if self._owner_failed:
            return "close_unconfirmed"
        if self._owner is None:
            return "idle"
        if any(not slot.stopped.is_set() or slot.pending is not None
               for slot in self._slots.values()):
            return "active"
        if self._slots:
            return "draining"
        if self._isolated_slots:
            return "close_unconfirmed"
        return "draining"

    def ownership_state(self):
        """Local owner state only; idle is NOT proof that SCM is stopped."""
        with self._lock:
            return self._ownership_state_locked()

    def _tray_metadata_locked(self, ids, *, include_mm=False):
        items = []
        for dev_id in ids:
            state = self._states.get(dev_id)
            if state is None:
                items.append({
                    "id": dev_id,
                    "running": False,
                    "stale": False,
                    "status": "수집 대기",
                    "connection": "미연결",
                    "cli": "미실행",
                    "observation": "첫 관측 대기",
                    "observed_at": None,
                    "current_command": None,
                    "retry_at": None,
                    "next_poll_at": None,
                    "hostname": None,
                    "hostname_status": None,
                    "cpu": None,
                    "sources": (),
                })
                continue
            cached = self._histories.get(dev_id)
            profile = state.get("profile")
            rate = timeline = failure_summary = cpu_peak = schedule_summary = schedule_bins = None
            if cached is not None and profile is not None and "host_key_fingerprint" in state:
                identity = (profile.host, profile.username, state["host_key_fingerprint"])
                if cached[0] == identity:
                    now_mono = time.monotonic()
                    now_wall = time.time()
                    rate = cached[1].collection_success.snapshot(now_mono)
                    timeline = cached[1].collection_success.timeline(now_mono)
                    schedule_summary = cached[1].scheduled_collection.summary(now_wall)
                    schedule_bins = cached[1].scheduled_collection.bins(now_wall)
                    failure_summary = cached[1].collection_failures.snapshot(now_mono)
                    if identity[2]:
                        cpu_peak = cached[1].daily_cpu_peak.snapshot(int(now_wall))
            raw_sources = state.get("sources") or ()
            cpu_source = next((src for src in raw_sources if isinstance(src, dict) and
                               src.get("command") == CPU and src.get("status") == "parsed"), {})
            cpu_reply_ms = (cpu_source.get("diagnostics") or {}).get("elapsed_ms")
            cpu_reply_at = cpu_source.get("last_success_at")
            sources = tuple(
                {
                    "command": src.get("command"),
                    "label": src.get("label"),
                    "status": src.get("status", "not_run"),
                    "rows": src.get("rows"),
                    "reason_code": src.get("reason_code"),
                    "last_success_at": src.get("last_success_at"),
                    "last_attempt_at": src.get("last_attempt_at"),
                    "next_due_at": src.get("next_due_at"),
                    "run_id": src.get("run_id"),
                    **{k: src.get(k) for k in TIMING_FIELDS},
                }
                for src in raw_sources
                if isinstance(src, dict)
            )
            memory = state.get("memory")
            if memory is not None:
                memory=dict(memory)
                if memory.get("data") is not None:
                    memory["data"]=dict(memory["data"])
            items.append({
                "id": dev_id,
                "running": bool(state.get("running", False)),
                "stale": bool(state.get("stale", False)),
                "status": state.get("status", "수집 대기"),
                "connection": state.get("connection", "미연결"),
                "cli": state.get("cli", "미실행"),
                "observation": state.get("observation", "첫 관측 대기"),
                "collection_role": state.get("collection_role"),
                "observed_at": state.get("observed_at"),
                "current_command": state.get("current_command"),
                "retry_at": state.get("retry_at"),
                "next_poll_at": state.get("next_poll_at"),
                "isolated": bool(state.get("isolated", False)),
                "isolation_reason": state.get("isolation_reason"),
                "error_code": state.get("error_code"),
                "hostname": state.get("hostname"),
                "hostname_status": state.get("hostname_status"),
                "cpu": state.get("cpu"),
                "memory": memory,
                "collection_success": rate,
                "collection_timeline": timeline,
                "collection_schedule_summary": schedule_summary,
                "collection_schedule_bins": schedule_bins,
                "collection_failures": failure_summary,
                **({"daily_cpu_peak": cpu_peak,
                    "routine_cpu": state.get("_routine_cpu") if state.get("running") and not state.get("stale") else None}
                   if cpu_peak is not None else {}),
                "cpu_reply_ms": cpu_reply_ms,
                "cpu_reply_at": cpu_reply_at,
                **({"mm_details": state.get("mm_details", {}),
                    "mm_live_area_at": state.get("mm_live_area_at") if not state.get("stale") else None}
                   if include_mm and state.get("collection_role") == "mm" and state.get("running")
                   else {"mm_live_area_at": None} if include_mm else {}),
                "sources": sources,
            })
        return tuple(items)

    def tray_metadata(self, ids, *, blocking=True):
        """Copy scalar device and command status metadata without tables or credentials."""
        if not self._lock.acquire(blocking=blocking):
            return None
        try:
            return self._tray_metadata_locked(tuple(ids))
        finally:
            self._lock.release()

    def overview_metadata(self, ids):
        """Copy only bounded, typed MM member rows alongside this exact observation."""
        with self._lock:
            return self._tray_metadata_locked(tuple(ids), include_mm=True)

    def daily_collection_snapshot(self, device_id, *, expected_profile=None, days=1):
        """Copy only an exact, currently admitted profile/host-key rollup."""
        if not self._lock.acquire(blocking=False):
            return None
        try:
            state = self._states.get(device_id) or {}
            profile = state.get("profile")
            key = state.get("host_key_fingerprint")
            cached = self._histories.get(device_id)
            if not cached or profile is None or not key or cached[0] != (profile.host, profile.username, key):
                return None
            if expected_profile is not None and (expected_profile.id, expected_profile.host, expected_profile.username) != (
                    profile.id, profile.host, profile.username):
                return None
            rollup = cached[1].daily_collection
            return (rollup.weekly_snapshot if days==7 else rollup.snapshot)(int(time.time()))
        finally:
            self._lock.release()

    def command_timeline_source(self, device_id, *, expected_profile=None, expected_key=None, now=None):
        """Read only retained facts belonging to the exact registered device."""
        if not self._lock.acquire(blocking=False):
            return None
        try:
            state = self._states.get(device_id) or {}
            profile, key = state.get("profile"), state.get("host_key_fingerprint")
            cached = self._histories.get(device_id)
            if self._closed or not key or not cached or profile is None or cached[0] != (
                    profile.host, profile.username, key):
                return None
            if expected_profile is not None and (expected_profile.id, expected_profile.host, expected_profile.username) != (
                    profile.id, profile.host, profile.username):
                return None
            if expected_key is not None and key != expected_key:
                return None
            return cached[1].command_timeline.source(device_id, now=int(time.time()) if now is None else now)
        finally:
            self._lock.release()

    def tray_state(self, ids, *, blocking=True):
        """Copy lightweight device metadata and ownership under a single lock acquisition."""
        if not self._lock.acquire(blocking=blocking):
            return None
        try:
            devices = self._tray_metadata_locked(tuple(ids))
            now = time.time()
            for row in devices:
                if row.get("collection_role"):
                    for source in row["sources"]:
                        source.pop("run_id", None)
                    view = self._states[row["id"]].get("_tray_round_progress")
                    progress = None
                    mono = time.monotonic()
                    if view and row["running"] and not row["stale"] and not self._closed:
                        owner, session_identity, anchor_wall, anchor_mono, values, issues, starts, finishes = view
                        slot = self._slots.get(row["id"])
                        if (not owner.is_set() and (slot is None or
                                (slot.stopped is owner and id(slot.session) == session_identity))
                                and abs((now - anchor_wall) - (mono - anchor_mono)) < 1):
                            progress = values
                            row["current_round"] = _current_tray_round(
                                anchor_wall, anchor_mono, values, issues, starts, finishes, mono)
                            for source in row["sources"]:
                                failure = issues.get(source.get("command"))
                                if failure and failure != "parsed":
                                    source["status"] = failure
                                    source["success_in_run"] = False
                    slot = self._slots.get(row["id"])
                    if slot is not None and slot.session is not None and not slot.stopped.is_set():
                        row["collection_generation"] = slot.tray_generation
                    row["sources"], row["command_summary"] = command_summary(
                        row["sources"], now, progress=progress, sampled_mono=mono)
            return {
                "devices": devices,
                "ownership": self._ownership_state_locked(),
                "interval": self._interval,
                "closed": self._closed,
            }
        finally:
            self._lock.release()

    def startup_state(self,id):
        """Current startup markers only; never expose these in ordinary slot data."""
        with self._lock:
            row=self._states.get(id,{})
            command=row.get("current_command")
            allowed={item[0] for item in COMMANDS} | {MEMORY}
            slot=self._slots.get(id)
            drain="unconfirmed" if id in self._isolated_slots or self._owner_failed else "draining" if slot is not None and slot.stopped.is_set() else "released"
            return {**{k:row.get(k) for k in ("_startup_id","_startup_authenticated","_startup_first_at","_startup_round_result","running","retry_at")},
                    "current_command":command if command in allowed else None,"drain":drain}

    def state(self, id, *, _observation_cache=False):
        with self._lock:
            state = self._states.get(id, _initial()).copy()
            slot = self._slots.get(id)
            unconfirmed = id in self._isolated_slots
            state["ssh_session"]={"active":int(unconfirmed or slot is not None and slot.session is not None),
                                  "limit":1,"last_close":"unconfirmed" if unconfirmed else state.get("last_ssh_close")}
            state["manual_refresh"]=self._manual_refresh_state_locked(slot,state)
            state["collection_focus"]=self._focus_state_locked(id,slot,state)
            interval = self._interval * self._collection_factor()
        at = state["observed_at"]
        if at is not None and time.time() - at > 2 * interval + 30:
            state["stale"] = True
        for key in ("_startup_id","_startup_authenticated","_startup_first_at","_startup_round_result","_startup_request_token"):state.pop(key,None)
        state.pop("_tray_round_progress", None)
        state.pop("_ap_down_publication", None)
        state.pop("_down_inventory", None)
        state.pop("_ap_idle_publication", None)
        state.pop("_ap_area_loss_publication", None)
        state.pop("_routine_cpu", None)
        state.pop("_ap_client_surge_publication", None)
        state.pop("_ap_ssid_counts", None)
        state.pop("_wlc_backup_proof", None)
        models = state.pop("_ap_model_identity", None)
        if (_observation_cache and models and state.get("running") and not state.get("stale")
                and state.get("host_key_fingerprint") == models[1] and time.monotonic() <= models[0]):
            state["_ap_model_identity"] = models[2]
        inventory = state.pop("_ap_inventory_publication", None)
        state["ap_inventory_delta"] = (
            inventory[0] if inventory and state.get("running") and not state.get("stale")
            and time.monotonic() <= inventory[1] else None
        )
        return state

    def ap_ssid_counts(self, slot_id):
        """Cached counts derived from one completed current-owner association frame."""
        with self._lock:
            state=self._states.get(slot_id) or {}
            slot=self._slots.get(slot_id)
            result=state.get("_ap_ssid_counts")
            if not (slot and slot.session and state.get("running") and not state.get("stale")
                    and result and result[0] is slot.session and time.monotonic()<=result[1]):
                return {}
            return result[2]

    def observation_state(self, id):
        """Private desktop projection input; never returned by the device-state API."""
        return self.state(id, _observation_cache=True)

    def verified_wlc_backup_targets(self):
        """Internal Desktop backup capability; never issue commands or return it to a browser."""
        return frozenset(pair for pair, _ in self._wlc_backup_context())

    def _wlc_backup_context(self):
        # Snapshot session generations without holding the monitor lock during profile I/O.
        with self._lock:
            if self._closed or self._owner_failed:
                return ()
            now = time.monotonic()
            verified = []
            for device_id, slot in self._slots.items():
                if (not slot.routine or slot.pending is not None or slot.stopped.is_set()
                        or slot.session is None or device_id in self._isolated_slots):
                    continue
                state = self._states.get(device_id, {})
                profile, proof = state.get("profile"), state.get("_wlc_backup_proof")
                key = state.get("host_key_fingerprint")
                if (not profile or not key or not proof or not state.get("running") or state.get("stale")
                        or proof[:2] != (slot.active_token, key) or now > proof[2]
                        or profile.host != slot.active_host
                        or self._planned_maintenance_remaining_locked(profile, now)):
                    continue
                verified.append(((profile.host, key), proof[3]))
            return tuple(sorted(verified))

    def _refresh_maintenance_projection_locked(self, profile, now):
        cached = self._histories.get(profile.id)
        if cached and cached[0][0] == profile.host:
            cached[1].ap_area_cutoff = now
            cached[1].ap_area_loss.clear()
            cached[1].ap_surge_cutoff = now
            cached[1].ap_client_surge.reset()
            cached[1].ap_pre_loss.reset()
        state = self._states.get(profile.id)
        if state is not None:
            state.pop("_ap_area_loss_publication", None)
            state.pop("_ap_client_surge_publication", None)
            state.pop("_ap_ssid_counts", None)

    def _maintenance_plan_locked(self, profile):
        current = self._planned_maintenance.get(profile.id)
        if current and current[0] == profile.host:
            return current[1]
        store = getattr(self, "_maintenance_store", None)
        if store is not None:
            plan = ControllerMaintenance(persist_store=store, wlc_id=profile.id)
            self._planned_maintenance[profile.id] = (profile.host, plan)
            return plan
        return None

    def set_planned_maintenance(self, profile, choice, *, undo_owner=None):
        """Set an already authorized profile's notification/rate mute only."""
        identity = profile.host
        with self._lock:
            if self._closed:
                raise RuntimeError("Local monitor closed")
            plan = self._maintenance_plan_locked(profile)
            if plan is None:
                plan = ControllerMaintenance(
                    persist_store=getattr(self, "_maintenance_store", None),
                    wlc_id=profile.id,
                )
            now = time.monotonic()
            receipt = plan.set_with_undo(choice,now,undo_owner) if undo_owner else None
            if not undo_owner:
                plan.set(choice, now)
            self._refresh_maintenance_projection_locked(profile,now)
            if choice == "off" and not receipt:
                if getattr(self, "_maintenance_store", None) is None:
                    self._planned_maintenance.pop(profile.id, None)
                else:
                    self._planned_maintenance[profile.id] = identity, plan
            else:
                self._planned_maintenance[profile.id] = identity, plan
            remaining = plan.remaining_at(now)
            return (remaining,receipt) if undo_owner else remaining

    def undo_planned_maintenance(self, profile, receipt, undo_owner, before_restore):
        with self._lock:
            current = self._planned_maintenance.get(profile.id)
            if self._closed or not current or current[0]!=profile.host:
                return None
            plan=current[1]
            now=time.monotonic()
            if not plan.undo(receipt,now,undo_owner,before_restore=before_restore):
                return None
            self._refresh_maintenance_projection_locked(profile,now)
            remaining=plan.remaining_at(now)
            if not remaining and getattr(self, "_maintenance_store", None) is None:
                self._planned_maintenance.pop(profile.id,None)
            return remaining

    def _planned_maintenance_remaining_locked(self, profile, now):
        plan = self._maintenance_plan_locked(profile)
        return 0 if plan is None else plan.remaining_at(now)

    def planned_maintenance_remaining(self, profile):
        with self._lock:
            return 0 if self._closed else self._planned_maintenance_remaining_locked(profile, time.monotonic())

    def planned_maintenance_status(self, profile):
        with self._lock:
            if self._closed:
                return {"state": "unavailable", "label": "점검 상태 확인 불가", "remaining_seconds": None}
            plan = self._maintenance_plan_locked(profile)
            if plan is None:
                return ControllerMaintenance().status_at(time.monotonic())
            return plan.status_at(time.monotonic())

    def ap_down_reports(self, id):
        """Read the safe name/elapsed projection, bound to this live collector."""
        with self._lock:
            state = self._states.get(id)
            if not state or not state.get("running") or state.get("stale"):
                return ()
            publication = state.get("_ap_down_publication")
            observed = state.get("observed_at")
            if (not publication or observed is None or
                    not 0 <= time.time() - observed <= 2 * self._interval * self._collection_factor() + 30 or
                    time.monotonic() > publication[1]):
                return ()
            return publication[0]

    def down_inventory(self, id):
        """Only the server-side inventory query may use the transient identity keys."""
        with self._lock:
            state = self._states.get(id) or {}
            publication = state.get("_down_inventory")
            observed = state.get("observed_at")
            if (not publication or not state.get("running") or state.get("stale") or observed is None
                    or not 0 <= time.time() - observed <= 2 * self._interval * self._collection_factor() + 30
                    or time.monotonic() > publication[1] or publication[2] > time.time()):
                return None
            return publication[0], publication[2]

    def ap_idle_reports(self, id):
        """Read only the committed, current live AP reference projection."""
        with self._lock:
            state = self._states.get(id)
            if not state or not state.get("running") or state.get("stale"):
                return ()
            publication = state.get("_ap_idle_publication")
            at = state.get("observed_at")
            if (not publication or at is None or time.monotonic() > publication[1] or
                    not 0 <= time.time() - at <= 2 * self._interval * self._collection_factor() + 30):
                return ()
            return publication[0]

    def ap_area_loss_reports(self, id):
        """Bounded read-only reports, not raw Inventory or station rows."""
        with self._lock:
            state = self._states.get(id)
            cached = self._histories.get(id)
            if not state or not cached or not state.get("running") or state.get("stale"):
                return ()
            plan = self._planned_maintenance.get(id)
            now = time.monotonic()
            if plan and plan[0] == cached[0][0] and plan[1].remaining_at(now):
                return ()
            report = state.get("_ap_area_loss_publication")
            at = state.get("observed_at")
            if (not report or report[2] != cached[1].ap_area_cutoff or now > report[1] or at is None
                    or not 0 <= time.time() - at <= 2 * self._interval * self._collection_factor() + 30):
                return ()
            return tuple(row for row in report[0] if 0 <= time.time() - row[2] <= APAreaLoss.MAX_DISPLAY)

    def _ap_loss_reference(self, id, key, *, group=False, intermittent=False, warning_history=False):
        empty = () if key is None else None
        with self._lock:
            state, cached = self._states.get(id), self._histories.get(id)
            if not state or not cached or not state.get("running") or state.get("stale"):
                return empty
            profile = state.get("profile")
            if profile is None or cached[0] != (profile.host, profile.username, state.get("host_key_fingerprint")):
                return empty
            history, now = cached[1], time.monotonic()
            report, at = state.get("_ap_area_loss_publication"), state.get("observed_at")
            if (not report or len(report) != 4 or report[2] != history.ap_area_cutoff or now > report[1]
                    or at is None or not 0 <= time.time() - at <= 2 * self._interval * self._collection_factor() + 30
                    or self._planned_maintenance_remaining_locked(profile, now)):
                return empty
            if key is None and (intermittent or warning_history):
                lookup = history.ap_area_loss.recent_warning_events if warning_history else history.ap_area_loss.recent_intermittent
                return tuple((mac, name, (count, int(stamp + report[3])))
                             for mac, name, (count, stamp) in lookup(int(now)))
            if key is None:
                return tuple((mac, name, (*ref[:3], int(ref[3] + report[3]), ref[4]))
                             for mac, name, ref in history.ap_area_loss.recent_individual_impacts(int(now)))
            if intermittent:
                transition = history.ap_area_loss.intermittent_reference(key, int(now))
                return (transition[0], int(transition[1] + report[3])) if transition else None
            ref = (history.ap_area_loss.group_impact(key, int(now)) if group
                   else history.ap_area_loss.ap_impact(key, int(now)))
            return (*ref[:3], int(ref[3] + report[3]), ref[4]) if ref else None

    def ap_loss_reference(self, id, mac):
        return self._ap_loss_reference(id, mac, group=False)

    def ap_intermittent_reference(self, id, mac):
        return self._ap_loss_reference(id, mac, intermittent=True)

    def ap_intermittent_events(self, id):
        return self._ap_loss_reference(id, None, intermittent=True)

    def ap_flap_timeline_events(self, id):
        return self._ap_loss_reference(id, None, warning_history=True)

    def ap_loss_events(self, id):
        return self._ap_loss_reference(id, None, group=False)

    def ap_group_loss_reference(self, id, label):
        return self._ap_loss_reference(id, label, group=True)

    def _update_ap_area_loss(self, profile, history, stopped, auth_context, readings, outcomes,
                             started, now, wall, *, invalid=False, focused=False):
        with self._lock:
            cutoff = history.ap_area_cutoff
            muted = self._planned_maintenance_remaining_locked(profile, now)
        if invalid or stopped.is_set() or muted or not auth_context:
            history.ap_area_sources.clear()
            history.ap_area_loss.clear()
            return None
        updated = False
        for cmd in (INVENTORY, ACTIVE):
            if cmd not in started:
                continue
            outcome = outcomes.get(cmd, {})
            if focused or outcome.get("status") not in ("parsed", "budget_deferred"):
                history.ap_area_sources.pop(cmd, None)
                history.ap_area_loss.clear()
                continue
            if outcome.get("status") == "parsed" and started[cmd] > cutoff:
                pin = (history.ap_pre_loss.freeze(started[cmd], history.ap_loss_scope)
                       if cmd == INVENTORY else None)
                history.ap_area_sources[cmd] = (started[cmd], readings[cmd], outcome.get("diagnostics"), pin)
                updated = True
        inv, active = (history.ap_area_sources.get(cmd) for cmd in (INVENTORY, ACTIVE))
        if (not inv or not active or min(inv[0], active[0]) <= cutoff
                or not 0 <= now - inv[0] <= 660 or not 0 <= now - active[0] <= 150):
            history.ap_area_loss.clear()
            return None
        if active[0] < inv[0]:
            return None  # Pending the next scheduled Active, not an outage.
        if updated:
            frame = OwnerFrame(auth_context, int(inv[0]), int(active[0]), inv[1], active[1], inv[2], active[2])
            prepared = prepare_area_loss_frame(frame, int(now))
            if prepared is None:
                history.ap_area_loss.clear()
                return None
            if prepared is OWNER_FRAME_BUSY:
                return None
            rows, service, stamp = prepared
            history.ap_area_loss.observe(rows, inv[2], stamp,
                                         (profile.id, profile.host, auth_context), profile.host, service,
                                         pre_loss=inv[3])
        reports = history.ap_area_loss.reports(int(now))
        if (not reports and not history.ap_area_loss.has_individual_impacts()
                and not history.ap_area_loss.has_recent_intermittent(int(now))):
            return None
        offset = wall - int(now)
        return (tuple((area, count, int(offset + stamp)) for area, count, stamp in reports),
                min(inv[0] + 660, active[0] + 150), cutoff, offset)

    def ap_client_surge_reference(self, id, wired_mac):
        """Return counts and immutable observation times, only for the live owner."""
        with self._lock:
            state, cached = self._states.get(id), self._histories.get(id)
            if not state or not cached or not state.get("running") or state.get("stale"):
                return None
            profile, key = state.get("profile"), state.get("host_key_fingerprint")
            if not profile or not key or cached[0] != (profile.host, profile.username, key):
                return None
            now, wall = time.monotonic(), time.time()
            at, marker = state.get("observed_at"), state.get("_ap_client_surge_publication")
            if (not marker or marker[2] != cached[1].ap_surge_cutoff or now > marker[0] or at is None
                    or not 0 <= wall - at <= 2 * self._interval * self._collection_factor() + 30
                    or self._planned_maintenance_remaining_locked(profile, now)):
                return None
            alert = cached[1].ap_client_surge.alert(wired_mac, now)
            if alert is None or alert[3] != marker[3]:
                return None
            before, current, first, last = alert
            return before, current, int(first + marker[1]), int(last + marker[1])

    def ap_weekday_clients(self,id,wired_mac,*,expected_profile):
        return self._ap_client_history_read(id,wired_mac,expected_profile=expected_profile)

    def ap_floor_clients(self,id,label,members,*,expected_profile,expected_key):
        if not expected_key:
            return None
        return self._ap_client_history_read(id,label,expected_profile=expected_profile,
                                            expected_key=expected_key,members=members)

    def ap_floor_client_week(self,id,cohorts,*,expected_profile,expected_key):
        if not expected_key:
            return None
        return self._ap_client_history_read(id,cohorts,expected_profile=expected_profile,
                                            expected_key=expected_key,weekly=True)

    def ap_capacity_candidates(self,id,allowed,threshold,*,expected_profile,expected_key):
        if not expected_key:
            return None
        return self._ap_client_history_read(id,allowed,expected_profile=expected_profile,
                                            expected_key=expected_key,threshold=threshold)

    def ap_weekly_stability_sources(self,id,allowed,*,expected_profile,expected_key):
        if not expected_key:
            return None
        return self._ap_client_history_read(id,allowed,expected_profile=expected_profile,
                                            expected_key=expected_key,stability=True)

    def _ap_client_history_read(self,id,target,*,expected_profile,expected_key=None,members=None,
                                weekly=False,threshold=None,stability=False):
        if not self._lock.acquire(blocking=False):
            return None
        try:
            state,cached=self._states.get(id),self._histories.get(id)
            if not state or not cached or not state.get("running") or state.get("stale"):
                return None
            profile=state.get("profile")
            key=state.get("host_key_fingerprint")
            if (not key or expected_key is not None and key!=expected_key
                    or profile is None or (profile.id,profile.host,profile.username)!=(
                    expected_profile.id,expected_profile.host,expected_profile.username) or (
                    profile.host,profile.username,key)!=cached[0]):
                return None
            now,wall=time.monotonic(),time.time()
            marker=state.get("_ap_client_surge_publication")
            at=state.get("observed_at")
            if (not marker or marker[2]!=cached[1].ap_surge_cutoff or now>marker[0] or at is None
                    or not 0<=wall-at<=2*self._interval*self._collection_factor()+30
                    or self._planned_maintenance_remaining_locked(profile,now)):
                return None
            if stability:
                return cached[1].ap_client_surge.weekly_stability_sources(target,int(wall))
            if threshold is not None:
                return cached[1].ap_client_surge.capacity_candidates(target,int(wall),threshold)
            if weekly:
                return cached[1].ap_client_surge.floor_client_week(target,int(wall))
            if members is not None:
                return cached[1].ap_client_surge.floor_clients(target,int(wall),expected_members=members)
            return cached[1].ap_client_surge.weekday_clients(target,int(wall))
        finally:
            self._lock.release()

    def _update_ap_client_surge(self, profile, history, stopped, authenticated, readings, outcomes,
                                started, association, resolved, now, wall, *, invalid=False, focused=False):
        with self._lock:
            cutoff = history.ap_surge_cutoff
            muted = self._planned_maintenance_remaining_locked(profile, now)

        def withdraw():
            history.ap_client_surge.reset()
            history.ap_pre_loss.reset()
            history.ap_surge_sources.clear()
            history.ap_surge_marker = None

        if invalid or focused or stopped.is_set() or muted or not authenticated:
            withdraw()
            return None
        dirty = False
        for cmd in (INVENTORY, ACTIVE, ASSOCIATION):
            if cmd not in started:
                continue
            result = outcomes.get(cmd, {})
            if result.get("status") == "budget_deferred":
                continue
            if result.get("status") != "parsed" or started[cmd] <= cutoff:
                withdraw()
                return None
            if cmd != ASSOCIATION:
                history.ap_surge_sources[cmd] = SurgeSource(started[cmd], readings[cmd], result.get("diagnostics"))
                dirty = True
        inv, active = (history.ap_surge_sources.get(cmd) for cmd in (INVENTORY, ACTIVE))
        if not inv or not active or min(inv.at, active.at) <= cutoff or not 0 <= now-inv.at <= 660 or not 0 <= now-active.at <= 150:
            withdraw()
            return None
        if dirty:
            history.ap_client_surge.observe_weekly_status(inv,active,profile.host,now,wall)
        if association is not None and ASSOCIATION in started:
            assoc = SurgeSource(started[ASSOCIATION], association, outcomes[ASSOCIATION].get("diagnostics"))
            samples = compare_surge_sources(inv, active, assoc, profile.host, now, resolved=resolved)
            if samples is None:
                withdraw()
                return None
            history.ap_client_surge.record(samples, assoc.at, observed_at=int(wall-(now-assoc.at)),
                                           inventory=inv.rows, owner=profile.host)
            # Do not call the count pre-loss until the entire batch was accepted.
            with self._lock:
                if history.ap_surge_cutoff == cutoff and (
                    history.ap_surge_marker is None or history.ap_surge_marker[0] < assoc.at
                ):
                    history.ap_pre_loss.record({mac: sample[1] for mac, sample in samples.items()},
                                               now, history.ap_loss_scope)
            history.ap_surge_marker = (assoc.at, wall - now, cutoff)
        elif dirty and history.ap_surge_marker is not None:
            scopes = current_surge_scopes(inv, active, profile.host, now)
            if scopes is None:
                withdraw()
                return None
            history.ap_client_surge.retain_confirmable(scopes, inventory=inv.rows, owner=profile.host)
        marker = history.ap_surge_marker
        if marker and marker[2] == cutoff and marker[0] + 600 >= now:
            return min(inv.at + 660, active.at + 150, marker[0] + 600), marker[1], cutoff, marker[0]
        return None

    def ap_stability_evidence(self, id, wired_mac):
        """Return only threshold evidence, never inventory identifiers or rows."""
        with self._lock:
            state = self._states.get(id)
            cached = self._histories.get(id)
            if not state or not cached or not state.get("running") or state.get("stale"):
                return None
            profile = state.get("profile")
            if profile is None or cached[0] != (profile.host, profile.username, state.get("host_key_fingerprint")):
                return None
            now = time.monotonic()
            return (cached[1].ap_status.alert(wired_mac, now), cached[1].ap_client_drop.alert(wired_mac, now))

    def _stop_locked(self, id):
        self._storage_resume.revoke(id)
        if self._storage_rejoin is not None and id in self._storage_rejoin["members"]:
            self._revoke_storage_rejoin_locked()
        token = None
        slot = self._slots.get(id)
        recovering = slot is not None and slot.recovery_due is not None
        if slot is not None:
            token = slot.active_token
            slot.focus_until = None
            slot.focus_reason = "stopped"
            slot.cancel()
            self._changed.notify_all()
        state = self._states.get(id)
        if state and (state["running"] or recovering):
            self._states[id] = dict(state, status="중지됨", running=False,
                connection="연결 중단", retry_at=None, next_poll_at=None, current_command=None,
                stale=state["observed_at"] is not None)
        return token

    def _manual_refresh_state_locked(self, slot, state):
        if slot is None or slot.stopped.is_set() or not state.get("running"):
            return {"state":"unavailable","cooldown_seconds":0}
        after=slot.last_retry_poll
        left=max(0,math.ceil(after+MANUAL_REFRESH_COOLDOWN-time.monotonic())) if after is not None else 0
        if state.get("retry_at") is not None:
            mode="reconnecting"
        elif slot.retry_poll:
            mode="queued"
        elif slot.session is None or slot.poll_inflight or state.get("current_command") is not None:
            mode="collecting"
        else:
            mode="quiet_schedule" if self._collection_factor() > 1 else ("cooldown" if left else "ready")
        return {"state":mode,"cooldown_seconds":left}

    def request_poll(self, id):
        """Coalesce explicit retry for one local WLC without opening another wire."""
        with self._changed:
            slot = self._slots.get(id)
            state = self._states.get(id, {})
            mode=self._manual_refresh_state_locked(slot,state)["state"]
            if mode=="unavailable":
                return None
            if mode in ("queued","collecting"):
                return "collecting"
            if mode in ("cooldown","reconnecting","quiet_schedule"):
                return "scheduled"
            slot.retry_poll = True
            slot.last_retry_poll = time.monotonic()
            self._changed.notify_all()
            return "requested"

    def _focus_until_locked(self, slot):
        if slot is None or slot.stopped.is_set() or not slot.routine or slot.focus_until is None:
            return None
        if slot.focus_until <= time.monotonic() or self._collection_factor() != 1:
            slot.focus_reason = "quiet_schedule" if self._collection_factor() != 1 else "expired"
            slot.focus_until = None
        return slot.focus_until

    def _focus_state_locked(self, id, slot, state):
        until = self._focus_until_locked(slot)
        remaining = max(0, math.ceil(until - time.monotonic())) if until is not None else 0
        cpu = state.get("cpu")
        observed = next((src.get("last_success_at") for src in state.get("sources", ())
                         if src.get("command") == CPU and src.get("status") == "parsed"), None)
        fresh = type(observed) in (int,float) and 0 <= time.time()-observed <= self._interval + 30
        safe_cpu = type(cpu) in (int,float) and math.isfinite(cpu) and 0 <= cpu < 70
        admissible = bool(slot is not None and slot.routine and not slot.stopped.is_set() and
                          slot.session is not None and not slot.poll_inflight and state.get("running") and
                          not state.get("stale") and state.get("retry_at") is None and
                          id not in self._isolated_slots and self._interval > MIN_FOCUS_ROUND and
                          self._collection_factor() == 1 and safe_cpu and fresh)
        competing = admissible and any(self._focus_until_locked(peer) is not None
                                       for other,peer in self._slots.items() if other != id)
        return {"active":remaining > 0,"eligible":remaining > 0 or (admissible and not competing),
                "remaining_seconds":remaining,"reason":None if remaining > 0 or slot is None else slot.focus_reason}

    def set_collection_focus(self, id, enabled):
        if type(enabled) is not bool:
            raise ValueError("집중 관찰 요청을 확인하세요.")
        with self._changed:
            slot = self._slots.get(id)
            state = self._states.get(id,{})
            available = self._focus_state_locked(id,slot,state)
            if enabled:
                if not available["eligible"]:
                    raise ValueError("집중 관찰은 정상 수집 중이며 최근 CPU가 70% 미만인 WLC 한 대에서만 사용할 수 있습니다.")
                if not available["active"]:
                    slot.focus_reason = None
                    slot.focus_until = time.monotonic() + FOCUS_SECONDS
            elif slot is not None:
                slot.focus_until = None
                slot.focus_reason = None
            self._changed.notify_all()
            return self._focus_state_locked(id,slot,state)

    def _finish_focus_if_unsafe(self, id, stopped, cpu, *, terminal=False):
        if not terminal and type(cpu) in (int,float) and math.isfinite(cpu) and 0 <= cpu < 70:
            return
        with self._lock:
            slot = self._slots.get(id)
            if slot is not None and slot.stopped is stopped and slot.focus_until is not None:
                slot.focus_until = None
                slot.focus_reason = "collection_stopped" if terminal else "cpu_protection"

    def _poll_retry_pending(self, id, stopped):
        slot = self._slots.get(id)
        return slot is not None and slot.stopped is stopped and slot.retry_poll

    def _configure_storage_resume(self, owner, enabled, *, confirmed, verify=None, cohort=None, identity=None):
        """Private owner coordinator entry; not exposed to browser or Service."""
        with self._lock:
            if owner is None or owner is not self._owner or self._owner_failed or self._closed:
                raise CollectionBusy("collection owner changed")
            if confirmed is not True or type(enabled) is not bool:
                raise ValueError("explicit current-owner decision required")
            self._revoke_storage_rejoin_locked()
            self._storage_resume.configure(owner,enabled,approved=confirmed)
            self._storage_rejoin_verify=verify if enabled and callable(verify) else None
            self._storage_optin_cohort=(frozenset(cohort) if cohort is not None else self._storage_resume_cohort_locked()) \
                                      if self._storage_rejoin_verify is not None else frozenset()
            self._storage_optin_identity=dict(identity or {})

    def configure_desktop_storage_resume(self, enabled, *, confirmed, verify):
        with self._lock:
            owner=self._owner
            identity={}
            if enabled is True:
                if not callable(verify) or self._storage_rejoin is not None:
                    raise CollectionBusy("verified collector cohort required")
                for row in self._storage_resume_cohort_locked():
                    profile=self._states[row.slot].get("profile")
                    proof=verify(profile,row.fingerprint) if profile is not None else None
                    if (proof is not None and self._states[row.slot].get("collection_role")==proof[1]
                            and self._collection_role(profile)==proof[1]):
                        identity[row]=proof
                if not identity:
                    raise CollectionBusy("verified collector cohort required")
            elif owner is None and confirmed is True:
                self._storage_resume.release()
                self._storage_rejoin_verify=None
                self._storage_optin_identity.clear()
                return
        self._configure_storage_resume(owner,enabled,confirmed=confirmed,verify=verify,
                                       cohort=identity,identity=identity)

    def _revoke_storage_rejoin_locked(self):
        batch=self._storage_rejoin
        if batch is not None:
            batch["barrier"].revoke()
            batch["staged"].clear()
            self._storage_rejoin=None
            self.diagnostics._discard_disk_resume(batch["receipt"])
            self._storage_resume.release()
            self._changed.notify_all()

    def _capture_storage_rejoin_locked(self, receipt):
        if self._storage_rejoin is not None or receipt is None or self._storage_rejoin_verify is None:
            return
        cohort=(self._storage_resume_cohort_locked() & self._storage_optin_cohort
                & self._storage_optin_identity.keys())
        if not cohort or not self._storage_resume.counts(self._owner,cohort)["requested"]:
            return
        profiles={row.slot:self._states[row.slot].get("profile") for row in cohort}
        if any(p is None or p.host!=row.host or p.id!=row.slot for row in cohort for p in (profiles[row.slot],)):
            return
        if self.diagnostics._reserve_disk_resume(receipt) is not True:
            return
        self._storage_resume.protect(self._owner,cohort,storage_receipt=receipt)
        self._storage_rejoin={"owner":self._owner,"receipt":receipt,"cohort":cohort,"profiles":profiles,
            "members":{row.slot:row for row in cohort},"barrier":StorageRejoinBarrier(cohort),
            "identity":{row:self._storage_optin_identity[row] for row in cohort},
            "staged":{},"tokens":{},"claimed":set(),"startup_attempts":{}}
        # Quiesce the original workers without treating a disk stop as an
        # operator pause. Their own finally closes the transport before staging.
        for row in cohort:
            self._slots[row.slot].stopped.set()
            state=self._states[row.slot]
            self._states[row.slot]=dict(state,running=False,status="저장 공간 보호 · 재개 조건 확인 중",
                stale=True,current_command=None,next_poll_at=None,retry_at=None)
        self._changed.notify_all()

    @staticmethod
    def _storage_rejoin_startup_cancelled(batch):
        return any(attempt.cancel.is_set() for attempt in batch.get("startup_attempts",{}).values())

    def _rejoin_current_locked(self,batch,row):
        if self._storage_rejoin_startup_cancelled(batch):
            return False
        slot=self._slots.get(row.slot)
        token=batch["tokens"].get(row.slot,row.request)
        revision=self._collection_policy.policy_version if self._collection_policy else "default"
        if (self._storage_rejoin is not batch or self._owner is not batch["owner"] or self._closed
                or self._owner_failed or self._storage_close_failed or self._login_disallowed(row.login_generation)
                or self._storage_rejoin_verify is None
                or slot is None or (slot.pending[7] if slot.pending else slot.active_token)!=token
                or row.slot in self._isolated_slots or row.policy_revision!=revision
                or (row.slot,row.host) not in self._continuous_requests):
            return False
        try:
            profile=batch["profiles"][row.slot]
            proof=batch["identity"][row]
            return (self._collection_role(profile)==proof[1]
                    and self._storage_rejoin_verify(profile,row.fingerprint)==proof)
        except (OSError,RuntimeError,ValueError,SqliteError):
            return False

    def _claim_storage_rejoin(self,batch,row,password):
        with self._changed:
            if (self._storage_rejoin is not batch or self._storage_rejoin_startup_cancelled(batch)
                    or not self._storage_worker_credential_current(batch,row,password) or
                    not self.diagnostics._disk_resume_writer_current(batch["receipt"]) or
                    not batch["barrier"].claim(row,lambda item:self._rejoin_current_locked(batch,item))):
                if self._storage_rejoin is batch:
                    self._revoke_storage_rejoin_locked()
                return False
            batch["claimed"].add(row.slot)
            if len(batch["claimed"])==len(batch["members"]):
                self._storage_rejoin=None
                self._changed.notify_all()
            return True

    def _storage_rejoin_current(self,batch):
        with self._lock:
            return all(self._rejoin_current_locked(batch,row) for row in batch["cohort"])

    def _storage_worker_credential_current(self,batch,row,password):
        try:
            return (self._storage_rejoin_verify is not None
                    and self._storage_rejoin_verify(batch["profiles"][row.slot],row.fingerprint,
                                                    password=password)==batch["identity"][row])
        except (OSError,RuntimeError,ValueError,SqliteError):
            return False

    def _stage_storage_rejoin_locked(self,id,slot,request):
        batch=self._storage_rejoin
        row=None if batch is None else batch["members"].get(id)
        if row is None or row.request!=request[7]:
            return
        if len(request)>15 and request[15] is not None and request[15].cancel.is_set():
            self._revoke_storage_rejoin_locked()
            return
        state=self._states.get(id,{})
        if (slot.session is not None or slot.pending is not None or state.get("last_ssh_close")!="closed"
                or request[0]!=batch["profiles"][id] or request[2] or request[3] or request[10]
                or type(request[1]) is not str or not request[1]
                or not self._storage_worker_credential_current(batch,row,request[1])):
            self._revoke_storage_rejoin_locked()
            return
        batch["staged"][id]=request
        if len(request)>15 and request[15] is not None:
            batch.setdefault("startup_attempts",{})[id]=request[15]
        self._changed.notify_all()
        # The existing owner and only its closed workers hold this one shot
        # until recovery or revocation. App exit, manual cancel and changed
        # trusted identity wake/drain them; no transport stays open while held.
        while self._storage_rejoin is batch and not batch["tokens"]:
            if (self._storage_rejoin_startup_cancelled(batch)
                    or not all(self._rejoin_current_locked(batch,item) for item in batch["cohort"])):
                self._revoke_storage_rejoin_locked()
                break
            if batch["staged"].keys()==batch["members"].keys():
                readiness=self.diagnostics._take_disk_resume_readiness(batch["receipt"])
                if readiness is not None:
                    admitted=self._storage_resume.admit(self._owner,batch["cohort"],readiness,
                                                       storage_receipt=batch["receipt"])
                    if not batch["barrier"].open(admitted,lambda item:self._rejoin_current_locked(batch,item)):
                        self._revoke_storage_rejoin_locked()
                        break
                    self._storage_resume.release()  # Only one disk episode per opt-in.
                    # Enqueue the complete stage atomically. No old command or
                    # old login Future is replayed; no other account is read.
                    batch["tokens"]={key:secrets.token_hex(16) for key in batch["members"]}
                    for key,item in batch["members"].items():
                        target=self._slots[key]
                        old=batch["staged"][key]
                        target.pending=(*old[:7],batch["tokens"][key],None,Future(),False,None,False,False,
                                        (item.fingerprint,lambda password,b=batch,r=item:self._claim_storage_rejoin(b,r,password),
                                         lambda b=batch:self._storage_rejoin_current(b)))
                        self._states[key]=dict(self._states[key],running=True,status="저장소 복구 · 재연결 중")
                    batch["staged"].clear()
                    self._changed.notify_all()
                    break
            self._changed.wait(timeout=STORAGE_REJOIN_RECHECK)

    def storage_resume_status(self):
        """Counts only. No owner ID, credential, host or request token leaves the monitor."""
        with self._lock:
            return self._storage_resume.counts(self._owner,self._storage_resume_cohort_locked())

    def _storage_resume_cohort_locked(self):
        """Identity of actually collecting, current, ordinary owned workers."""
        if self._owner is None or self._owner_failed or self._closed or self._login_blocked:
            return frozenset()
        revision = self._collection_policy.policy_version if self._collection_policy else "default"
        cohort = set()
        for id, slot in self._slots.items():
            state = self._states.get(id,{})
            pin=state.get("host_key_fingerprint")
            if (slot.routine and type(slot.active_token) is str and bool(slot.active_token)
                    and not slot.stopped.is_set() and slot.pending is None
                    and slot.session is not None and (id,slot.active_host) in self._continuous_requests
                    and type(pin) is str and bool(pin) and getattr(slot.session,"host_key_fingerprint",None)==pin
                    and id not in self._isolated_slots and state.get("running") is True
                    and state.get("connection") == "SSH 인증 성공"
                    and state.get("observed_at") is not None and not state.get("stale")
                    and not state.get("collection_paused") and state.get("retry_at") is None):
                cohort.add(ActiveCollector(id,slot.active_host,slot.active_token,self._login_generation,revision,pin))
        return frozenset(cohort)

    def stop(self, id):
        with self._lock:
            self._continuous_requests = {v for v in self._continuous_requests if v[0] != id}
            self._storage_resume.revoke(id)
            token = self._stop_locked(id)
        if self.captures is not None:
            self.captures.cancel_owner_runs(id, token)

    def stop_all(self):
        """Cancel every current/pending local session under one monitor lock.

        This is a request, not a drain acknowledgment. Retain observations and
        the owner until the worker finally closes its transport.
        """
        cancelled = []
        with self._lock:
            self._continuous_requests.clear()
            if self._registration_review is not None:
                self._registration_review.stop.set()
            self._storage_resume.release()
            for id in tuple(self._slots):
                cancelled.append((id, self._stop_locked(id)))
        if self.captures is not None:
            for id, token in cancelled:
                self.captures.cancel_owner_runs(id, token)

    def forget(self, id):
        stale_isolated = None
        with self._lock:
            self._continuous_requests = {v for v in self._continuous_requests if v[0] != id}
            self._storage_resume.revoke(id)
            self._stop_locked(id)
            isolated_entry = self._isolated_slots.get(id)
            if isolated_entry is not None:
                stale_isolated = isolated_entry.get("session")
            self._states.pop(id, None)
            self._histories.pop(id, None)
            self._planned_maintenance.pop(id, None)
            if stale_isolated is None:
                self._release_idle_owner()
        if stale_isolated is not None:
            try:
                stale_isolated.close()
            except Exception as exc:
                record_suppressed_exception("device_monitor.forget_isolated_close", exc)
            else:
                with self._lock:
                    if self._isolated_slots.get(id) is isolated_entry:
                        self._isolated_slots.pop(id,None)
            with self._lock:
                self._release_idle_owner()
        if self.captures is not None:
            self.captures.invalidate_owner(id)

    def close(self):
        """Drain this owner. Preserve uncertain sessions until close is confirmed."""
        with self._close_lock:
            with self._changed:
                self._closed = True
                if self._registration_review is not None:
                    self._registration_review.stop.set()
                self._histories.clear()
                for id in tuple(self._slots):
                    self._stop_locked(id)
                self._changed.notify_all()
                self._changed.wait_for(lambda: not self._slots and self._registration_review is None)
                isolated = tuple(self._isolated_slots.items())
            for id, entry in isolated:
                sess = entry.get("session")
                if sess is None:
                    continue
                try:
                    sess.close()
                except Exception as exc:
                    record_suppressed_exception("device_monitor.close_isolated_on_exit", exc)
                else:
                    with self._lock:
                        if self._isolated_slots.get(id) is entry:
                            self._isolated_slots.pop(id)
            if self.captures is not None:
                self.captures.close()
            with self._lock:
                self._release_idle_owner()
                if self._owner_failed and self.diagnostics is not None:
                    raise RuntimeError("수집 또는 저장소 종료 확인 실패")
                if self._storage_close_failed and not self._isolated_slots and self._owner is None:
                    raise RuntimeError("수집 연결은 정리했지만 진단 저장 완료를 확인하지 못했습니다.")
                return not self._owner_failed and not self._isolated_slots and self._owner is None

    def client_indexes(self, profiles, slots, now, pins=None):
        result = {}
        with self._lock:
            for id in slots:
                slot = self._slots.get(id)
                registered = profiles.get(id)
                state = self._states.get(id, {})
                active = state.get("profile")
                if not slot:
                    continue
                key = state.get("host_key_fingerprint")
                if (not slot.routine or slot.stopped.is_set() or slot.pending or slot.session is None
                        or not active or active != registered or not state.get("running")
                        or state.get("collection_role") in ("unknown", "mm")
                        or getattr(slot.session, "host_key_fingerprint", key) != key
                        or (registered.fingerprint and key != registered.fingerprint)
                        or (pins is not None and (key or pins.get(id)) and key not in pins.get(id, ()))):
                    slot.client_index = None
                    slot.client_incomplete = False
                    continue
                if slot.client_index and slot.client_index.state(now) == "expired":
                    slot.client_index = None
                result[id] = slot.client_index, slot.client_incomplete
        return result

    def _update_clients(self, id, stopped, wireless, index, incomplete):
        with self._lock:
            slot = self._slots.get(id)
            if not slot or slot.stopped is not stopped or stopped.is_set() or not slot.routine:
                return
            if lookup_disabled():
                slot.client_index = None
                slot.client_incomplete = False
                return
            if not wireless or (slot.client_index and slot.client_index.state(int(time.time())) == "expired"):
                slot.client_index = None
            if wireless and index is not None:
                if slot.client_index and index.at < slot.client_index.at:
                    slot.client_incomplete = True
                    return
                slot.client_index = index
                slot.client_incomplete = False
            elif incomplete:
                slot.client_incomplete = True

    def _publish(self, id, stopped, **fields):
        with self._lock:
            if not stopped.is_set():
                if "_startup_marker_token" in fields:
                    previous=self._states[id]
                    token=fields.pop("_startup_marker_token")
                    if not previous.get("_startup_id") or token!=previous.get("_startup_request_token"):
                        fields.pop("_startup_first_at",None)
                        fields.pop("_startup_round_result",None)
                    elif previous.get("_startup_first_at") is not None:
                        fields.pop("_startup_first_at",None)
                self._states[id] = dict(self._states[id], **fields)
                slot = self._slots.get(id)
                if slot and slot.stopped is stopped and slot.poll_progress is not None:
                    slot.poll_progress = time.monotonic()

    def _watch_collection(self):
        """Cancel only an authenticated routine poll with no progress in three periods."""
        try:
            last_scan = time.monotonic()
            while True:
                with self._changed:
                    if self._closed or not self._slots:
                        return
                    self._changed.wait(timeout=5)
                    if self._closed:
                        return
                    now = time.monotonic()
                    if now - last_scan > 30:
                        # Time asleep is not evidence of a stalled collector.
                        for slot in self._slots.values():
                            if slot.poll_progress is not None:
                                slot.poll_progress = now
                    last_scan = now
                    self._expire_client_indexes_locked(int(time.time()))
                    cancellations = self._find_stalled_locked(now)
                for session in cancellations:
                    try:
                        cancel = getattr(session, "cancel", None)
                        if cancel is not None:
                            cancel()
                    except Exception as exc:
                        record_suppressed_exception("collection_watchdog.cancel", exc)
        finally:
            with self._lock:
                self._watching = False
                if not self._closed and any(s.poll_progress is not None for s in self._slots.values()):
                    self._ensure_watchdog_locked()

    def _expire_client_indexes_locked(self, now):
        for slot in self._slots.values():
            if slot.client_index is not None and slot.client_index.state(now) == "expired":
                slot.client_index = None

    def _ensure_watchdog_locked(self):
        if not self._watching:
            self._watching = True
            Thread(target=self._watch_collection, name="AWQM-collection-watchdog", daemon=True).start()

    def _record_recovery(self, code, slot):
        self._recovery_sequence += 1
        self._recovery_events.append(dict(seq=self._recovery_sequence, at=int(time.time()),
                                          code=code, attempt=slot.recovery_attempts))
        logging.getLogger(__name__).warning("%s attempt=%d", code, slot.recovery_attempts)

    def recovery_log(self, after=0):
        if not self._lock.acquire(blocking=False):
            return []
        try:
            return [event.copy() for event in self._recovery_events if event["seq"] > after]
        finally:
            self._lock.release()

    def _find_stalled_locked(self, now):
        cancellations = []
        for dev_id, slot in self._slots.items():
            if (slot.poll_progress is None or slot.stopped.is_set() or slot.pending is not None
                    or slot.waiting_for_capacity or now < slot.scheduled_until
                    or now < slot.poll_progress + 3 * max(60, self._interval)):
                continue
            slot.poll_progress = None
            slot.client_index = None
            slot.stopped.set()
            delays = (5, 15, 30)
            if slot.recovery_attempts < len(delays):
                slot.recovery_due = now + delays[slot.recovery_attempts]
                slot.recovery_attempts += 1
                status = "수집 정체 · 기존 작업 종료 대기"
            else:
                slot.recovery_due = None
                status = "수집 복구 한도 도달 · 수동 재개 필요"
            self._states[dev_id] = dict(self._states[dev_id], status=status,
                                        running=False, stale=True, next_poll_at=None)
            if slot.session is not None:
                cancellations.append(slot.session)
            self._record_recovery("COLLECTION_STALLED" if slot.recovery_due is not None else
                                  "COLLECTION_RECOVERY_LIMIT", slot)
            self._changed.notify_all()
        return cancellations

    def _resume_stalled_locked(self, dev_id, slot, request):
        """The previous call, including its synchronous SSH and writer cleanup, has returned."""
        startup=request[15] if len(request)>15 else None
        if startup is not None and startup.cancel.is_set():slot.recovery_due=None;return
        if slot.recovery_due is None:
            return
        # Storage recovery is a one-shot admission. A watchdog must not
        # construct an ordinary request by truncating its exact authority.
        if len(request)>14 and request[14] is not None:
            slot.recovery_due = None
            self._record_recovery("COLLECTION_RECOVERY_HELD", slot)
            self._states[dev_id] = dict(self._states[dev_id],running=False,
                                        status="저장소 복구 후 재시작 보류 · 수동 재개 필요")
            return
        self._changed.wait_for(lambda: slot.recovery_due is None or self._closed,
                               max(0, slot.recovery_due - time.monotonic()))
        if slot.recovery_due is None or self._closed:
            return
        def superseded():
            return slot.recovery_due is None or self._closed or slot.pending is not None or (startup is not None and startup.cancel.is_set())

        try:
            for delay in (*RECOVERY_DRAIN_RECHECKS, None):
                if superseded():
                    return
                if (self._owner_failed or dev_id in self._isolated_slots or slot.session is not None
                        or (self._login_disallowed(request[4]) and not request[10])):
                    raise RuntimeError("collection ownership unconfirmed")
                release = self.diagnostics.recovery_state(dev_id) if self.diagnostics is not None else "released"
                if release == "released":
                    break
                if release != "pending_writes" or delay is None:
                    raise RuntimeError("writer ownership unconfirmed")
                self._changed.wait_for(superseded, timeout=delay)
            slot.recovery_due = None
            if len(self._slots) == 1 and self._registration_review is None:
                # Release even the shared DB/file and machine lease when this worker was its last user.
                if self.diagnostics is not None:
                    self.diagnostics.close_writer()
                self._owner.__exit__(None, None, None)
                self._owner = None
                lease = self._owner_factory()
                lease.__enter__()
                self._owner = lease
                if self.diagnostics is not None:
                    self.diagnostics.open_writer(request[0])
        except Exception as exc:
            slot.recovery_due = None
            record_suppressed_exception("collection_watchdog.release_check", exc)
            self._record_recovery("COLLECTION_RECOVERY_HELD", slot)
            self._states[dev_id] = dict(self._states[dev_id], status="수집 복구 보류 · 소유권 확인 필요")
            return
        slot.pending = (*request[:7], secrets.token_hex(16), None, request[9], request[10], None, False, False, None, startup)
        self._states[dev_id] = dict(self._states[dev_id], running=True, status="수집 워커 재시작 중")
        self._record_recovery("COLLECTION_RECOVERY_STARTED", slot)

    def reset_login_block(self):
        """Re-enable new login requests after the operator explicitly retries."""
        with self._changed:
            self._revoke_storage_rejoin_locked()
            if self._login_blocked:
                self._login_blocked = False
                self._login_generation += 1
                self._login_verified_generation = None
                self._changed.notify_all()

    def begin_login_verification(self):
        """Require Stage 1 serial AAA verification before bounded parallel logins."""
        with self._changed:
            self._revoke_storage_rejoin_locked()
            if self._login_blocked:
                self._login_blocked = False
                self._login_generation += 1
            self._login_verified_generation = None
            self._changed.notify_all()

    @property
    def login_blocked(self):
        with self._lock:
            return self._login_blocked

    def begin_reviewed_login_verification(self):
        """Open the serial review stage without ever clearing a common AAA hold."""
        with self._changed:
            if (self._closed or self._owner_failed or self._isolated_slots
                    or self._login_blocked or self._login_busy or self._login_inflight
                    or self._registration_review is not None):
                return False
            self._login_verified_generation = None
            self._changed.notify_all()
            return True

    def _login_disallowed(self, generation):
        return self._login_blocked or generation != self._login_generation

    def _connect(self, profile, password, stopped, generation, isolated_account=False, *, role_keys=None,
                 rejoin_authority=None, startup=None):
        stage_serial = False
        with self._changed:
            while True:
                if stopped.is_set() or (startup is not None and startup.cancel.is_set()):
                    raise InterruptedError()
                if not isolated_account and self._login_disallowed(generation):
                    raise _LoginBlocked()
                verified = not isolated_account and self._login_verified_generation == generation
                if not verified:
                    if not self._login_busy and self._login_inflight == 0:
                        if self._login_semaphore.acquire(blocking=False):
                            self._login_busy = True
                            self._login_inflight += 1
                            stage_serial = True
                            break
                elif not self._login_busy and self._login_semaphore.acquire(blocking=False):
                    self._login_inflight += 1
                    stage_serial = False
                    break
                self._changed.wait()
        try:
            if startup is not None and startup.cancel.is_set():raise InterruptedError()
            if rejoin_authority is not None:
                session=self._factory(profile,password,stopped=stopped,role_keys=role_keys,
                                      rejoin_authority=rejoin_authority)
            elif role_keys is not None and self._factory is open_session:
                session = self._factory(profile, password, stopped=stopped, role_keys=role_keys)
            else:
                session = self._factory(profile, password, stopped=stopped)
            with self._changed:
                if not isolated_account and not stopped.is_set() and generation == self._login_generation and not self._login_blocked:
                    self._login_verified_generation = generation
            return session
        except paramiko.AuthenticationException as exc:
            # Paramiko also uses AuthenticationException when no AAA decision arrived.
            if str(exc) in ("Authentication timeout.", "Authentication failed: transport shut down or saw EOF"):
                raise ConnectionError("SSH connection lost before authentication completed") from None
            with self._changed:
                if not isolated_account and not stopped.is_set() and generation == self._login_generation:
                    self._login_blocked = True
                    self._login_verified_generation = None
            raise
        finally:
            with self._changed:
                if stage_serial:
                    self._login_busy = False
                self._login_inflight -= 1
                self._login_semaphore.release()
                self._changed.notify_all()

    def _acquire_poll_slot(self, stopped):
        with self._changed:
            while not stopped.is_set():
                if self._poll_semaphore.acquire(blocking=False):
                    return True
                self._changed.wait()
            return False

    def _release_poll_slot(self):
        with self._changed:
            self._poll_semaphore.release()
            self._changed.notify_all()

    def _close_session(self, id, slot, session):
        try:
            session.close()
        except Exception as exc:
            record_suppressed_exception("device_monitor.close_session", exc)
            with self._lock:
                self._isolated_slots[id] = {
                    "reason": "close_failed",
                    "host": slot.active_host,
                    "error_type": type(exc).__name__,
                    "at": time.time(),
                    "session": session,
                }
                slot.cancel()
                self._changed.notify_all()
                if id in self._states:
                    self._states[id] = dict(
                        self._states[id],
                        running=False,
                        isolated=True,
                        isolation_reason="close_failed",
                        error_code="close_failed",
                        last_ssh_close="unconfirmed",
                        status="SSH 종료 확인 실패",
                        connection="세션 격리 · 재시도 또는 AWQM 종료로 정리",
                        cli="장비 격리됨 · 다른 WLC 수집 유지",
                        retry_at=None,
                        next_poll_at=None,
                        current_command=None,
                        stale=self._states[id]["observed_at"] is not None,
                    )
        else:
            with self._lock:
                state=self._states.get(id)
                if state is not None and getattr(state.get("profile"),"host",None)==slot.active_host:
                    self._states[id]=dict(state,last_ssh_close="closed")
        finally:
            with self._lock:
                slot.session = None
                slot.client_index = None
                slot.client_incomplete = False
                slot.poll_inflight = False
                if slot.focus_until is not None:
                    slot.focus_until = None
                    slot.focus_reason = "collection_stopped"

    def _serve(self, id, slot):
        while True:
            with self._lock:
                if slot.pending is None:
                    del self._slots[id]
                    self._release_idle_owner()
                    self._changed.notify_all()
                    return
                request, slot.pending = slot.pending, None
                slot.active_host = request[0].host
                slot.client_index = None
                slot.client_incomplete = False
                slot.active_token = request[7]
                reviewed, slot.reviewed = slot.reviewed, None
                stopped = slot.stopped = slot.stopped if reviewed is not None else Event()
                if len(request)>15 and request[15] is not None:
                    request[15].register_stop(stopped)
                    self._states[id]["_startup_request_token"]=request[7]
                slot.retry_poll = False
                slot.poll_inflight = True
                slot.last_retry_poll = None
                slot.routine = not (request[2] or request[3])
                slot.focus_until = None
                slot.focus_reason = None
                slot.scheduled_until = 0
                slot.waiting_for_capacity = False
                slot.healthy_since = None
                slot.healthy_rounds = 0
            try:
                if reviewed is None:
                    self._monitor_request(slot, stopped, *request)
                else:
                    self._monitor_request(slot, stopped, *request, reviewed=reviewed)
            except Exception as exc:
                # Unexpected cleanup failure: the host must retain its guard until exit.
                record_suppressed_exception("device_monitor.worker_cleanup", exc)
                with self._changed:
                    self._owner_failed = True
                    slot.cancel()
                    if id in self._states:
                        self._states[id] = dict(self._states[id], running=False, status="수집 자원 종료 확인 실패")
                    if not request[9].done():
                        request[9].set_result("close_failed")
            with self._changed:
                self._stage_storage_rejoin_locked(id,slot,request)
                self._resume_stalled_locked(id, slot, request)
            del request, reviewed

    def _monitor_request(self, slot, stopped, profile, password, once, probe, generation, capture, detail, request_token, stale_isolated, login, isolated_account=False, start_not_before=None, preflight=False, registration_probe=False, rejoin=None, startup=None, *, reviewed=None):
        id = profile.id
        if (rejoin is not None and (registration_probe or reviewed is not None or startup is not None)
                or startup is not None and (registration_probe or reviewed is not None)):
            raise ValueError("incompatible collection admission")
        # Recheck on the owning worker: a previous attempt can enter isolation
        # after this request was enqueued. Never discard it until close succeeds.
        with self._lock:
            entry=self._isolated_slots.get(id)
            stale_isolated=entry.get("session") if entry is not None else None
        if entry is not None:
            if stale_isolated is not None:
                self._close_session(id,slot,stale_isolated)
            with self._lock:
                if stale_isolated is not None and self._isolated_slots.get(id) is entry:
                    self._isolated_slots.pop(id,None)
                held=id in self._isolated_slots
            if held:
                if reviewed is not None:
                    self._close_session(id, slot, reviewed)
                if not login.done():
                    login.set_result("close_failed")
                return
        failures = 0
        history = _ObservationHistory()
        verified_key = None

        def report(result):
            if not login.done():
                login.set_result("cancelled" if stopped.is_set() else result)
            elif self.on_connection_result is not None and not stopped.is_set():
                self.on_connection_result(id, result)

        while reviewed is not None or not stopped.is_set():
            prepared, reviewed = reviewed, None
            session, retry, ticket = prepared, False, None
            result, final = "failed", {}
            gate = self.role_gate or self.registration_gate
            registered = None if registration_probe else self._collection_role(profile)
            try:
                if startup is not None and startup.cancel.is_set():
                    stopped.set();break
                if stopped.is_set():
                    break
                if registration_probe and gate is None:
                    raise RoleHeld(UNTRUSTED,"trust_required")
                if rejoin is not None and not rejoin[2]():
                    raise InterruptedError("저장소 복구 자동 재개 자격이 변경되었습니다.")
                if self.diagnostics is not None and not probe:
                    self.diagnostics.check_ready()
                if gate is not None:
                    ticket = gate.prepare(id, profile.host, resource_only=registered != "wlc")
                proof = getattr(startup,"registration_proofs",{}).get(id)
                if proof is not None and (ticket is None or ticket.keys != (proof[1],) or registered != proof[0]):
                    raise RoleHeld(UNTRUSTED, "trust_required")
                target = profile
                if prepared is None and ticket is not None and len(ticket.keys) == 1:
                    # Pin the exact saved key before Paramiko can transmit the password.
                    target = replace(profile, fingerprint=ticket.keys[0])
                if startup is not None and startup.cancel.is_set():
                    stopped.set();break
                if prepared is not None:
                    if (rejoin is not None or ticket is None or registered not in ("wlc","mm")
                            or prepared.binding != (profile.host,prepared.host_key_fingerprint,"verified_"+registered)
                            or prepared.host_key_fingerprint not in ticket.keys):
                        raise RoleHeld(UNTRUSTED,"trust_required")
                elif rejoin is not None:
                    pin,authority,_=rejoin
                    if ticket is None or ticket.keys!=(pin,):
                        raise HostKeyMismatch("자동 재개에 필요한 기존 SSH 키를 확인할 수 없습니다.")
                    session=self._connect(replace(profile,fingerprint=pin),password,stopped,generation,
                                          role_keys=(pin,),rejoin_authority=lambda:authority(password))
                elif ticket is not None:
                    session = self._connect(target,password,stopped,generation,isolated_account,role_keys=ticket.keys,**({"startup":startup} if startup is not None else {}))
                elif isolated_account:
                    session = self._connect(target,password,stopped,generation,True,**({"startup":startup} if startup is not None else {}))
                else:
                    session = self._connect(target,password,stopped,generation,**({"startup":startup} if startup is not None else {}))
                if stopped.is_set():
                    break
                if startup is not None:self._publish(id, stopped, _startup_authenticated=True)
                if ticket is not None:
                    session = gate.admit(session, ticket)
                elif gate is not None:
                    session = gate.admit_after_tofu(session, id, profile.host, resource_only=registered != "wlc")
                if (prepared is not None or proof is not None) and getattr(session, "_passive_only", False):
                    raise RoleHeld(ROLE_UNKNOWN, "mapping_unavailable")
                if gate is not None:
                    status = gate.status(id, profile.host)
                    if getattr(session, "_passive_only", False):
                        status = {"reason": "mapping_unavailable"}
                    checked = registration_check(registered, status)
                    if proof is not None and checked["observed"] != registered:
                        raise RoleHeld(ROLE_UNKNOWN, "conflict")
                    self._publish(id, stopped, role_check=checked)
                with self._lock:
                    slot.session = session
                    self._tray_generation += 1
                    slot.tray_generation = self._tray_generation
                if stopped.is_set():
                    break
                key = getattr(session, "host_key_fingerprint", None)
                identity_changed = False
                if not probe:
                    identity = (profile.host, profile.username, key)
                    with self._lock:
                        if stopped.is_set():
                            break
                        cached = self._histories.get(id)
                        if cached is not None and cached[0] == identity:
                            # Keep only confirmed readings when a fresh run starts.
                            history = cached[1]
                            if not once:
                                history.ap_down_duration.reset()
                                history.ap_idle_duration.reset()
                                history.ap_idle_inventory_verified = False
                                history.ap_area_sources.clear()
                                history.ap_area_loss.clear()
                                history.ap_client_surge.reset()
                                history.ap_pre_loss.reset()
                                history.ap_surge_sources.clear()
                                history.ap_surge_marker = None
                            if verified_key is None:
                                history.mm = MMCollection()
                                history.outcomes.clear()
                                history.diagnostics.clear()
                                if not once:
                                    history.ap_status.reset()
                                    history.ap_inventory_changes.reset()
                                    history.ap_client_drop.reset()
                                    history.ap_source_stamps.clear()
                        else:
                            if cached is not None:
                                identity_changed = True
                            history = _ObservationHistory()
                            self._histories[id] = (identity, history)
                        history.display_attempts.clear()
                        history.display_successes.clear()
                        history.display_due.clear()
                        history.display_clock_errors.clear()
                if identity_changed and self.captures is not None:
                    self.captures.invalidate_owner(id)
                name_status = None
                if not registration_probe:
                    verified_key = key
                    hostname, name_status = lookup_hostname(session)
                    self._publish(id, stopped, hostname=hostname, hostname_status=name_status,
                                  hostname_checked_at=time.time() if hostname else None,
                                  host_key_fingerprint=key, _routine_cpu=None)
                if registration_probe:
                    result="success"
                    final=dict(status="장비 연결 확인",connection="SSH 인증 성공 · 연결 종료",
                               cli="수집 미실행",registration_authenticated=True,
                               registration_fingerprint=key,collection_role="unknown")
                elif name_status == "transport_error":
                    retry = True
                    final = dict(status="호스트네임 조회 중 CLI 연결 종료", connection="SSH 인증 성공 · 연결 종료",
                                 cli="CLI 열림 · 호스트네임 응답 미수신",last_transport_failure_at=time.time())
                elif name_status == "stream_error":
                    final = dict(status="호스트네임 응답 처리 실패", connection="SSH 인증 성공 · 연결 종료",
                                 cli="호스트네임 응답을 읽을 수 없어 CLI 종료")
                elif probe:
                    result = "success"
                    final = dict(status="연결 성공", connection="SSH 인증 성공 · 연결 종료", cli="수집 대기")
                    if preflight:
                        checks = _preflight_checks(session, stopped, wireless=self._wlc_commands_enabled(profile))
                        final["preflight"] = checks
                        if "transport_error" in (checks["cpu"],checks["radio"],checks["active"]):
                            result = "failed"
                            final.update(status="사전 점검 중 연결 종료", cli="CLI 응답 미수신")
                        else:
                            final["cli"] = "사전 점검 결과 확인 · 관제 대기"
                else:
                    result = "success"
                    self._publish(id, stopped, status="조회 중", connection="SSH 인증 성공", cli="조회 중",
                                  retry_at=None,last_transport_failure_at=None,**({"_startup_authenticated":True} if startup is not None else {}))
                    ready = getattr(startup,"selection_ready",{}).get(id)
                    report(result)
                    # Selected starts must finish the post-login desktop authority
                    # and profile checks before the first poll. A stop wins while
                    # waiting. Established collectors never consult browser state.
                    if ready is not None:
                        while not stopped.is_set() and not ready.wait(.1):
                            pass
                        if stopped.is_set():
                            break
                    # Stagger the first collection, not SSH authentication.
                    # Existing bounded login overlap remains available.
                    collection_target, start_not_before = start_not_before, None
                    if not once and collection_target is not None:
                        remaining = collection_target - time.monotonic()
                        if remaining > 0:
                            self._publish(id, stopped, status="순차 수집 대기", cli="수집 대기",
                                          next_poll_at=time.time() + remaining)
                            if stopped.wait(remaining):
                                break
                            self._publish(id, stopped, status="조회 중", cli="조회 중", next_poll_at=None)
                    started = time.monotonic()
                    prev_observed = max((at for cmd, at in history.times.items() if cmd != MEMORY), default=None)
                    identity_epoch = self.captures.identity_epoch(id) if self.captures is not None else 0
                    if not once:
                        with self._lock:
                            if not stopped.is_set():
                                slot.poll_progress = time.monotonic()
                                self._ensure_watchdog_locked()
                    final = self._poll(profile, session, stopped, once, history, capture=capture, detail=detail,
                                       identity_epoch=identity_epoch, request_token=request_token)
                    retry = final.pop("retryable_disconnect", False)
                    # A still-active authenticated peer can survive an operator reset.
                    # A settings change cancels this request before replacing its credentials.
                    with self._lock:
                        generation = self._login_generation
                    new_observed = max((at for cmd, at in history.times.items() if cmd != MEMORY), default=None)
                    if time.monotonic() - started >= self._interval or (new_observed is not None and new_observed != prev_observed):
                        failures = 0
            except RoleHeld as exc:
                result = "role_held"
                status = gate.status(id, profile.host) if gate is not None else {}
                status.update(role=exc.role, reason=exc.reason)
                final = dict(status="장비 역할 확인 필요", connection="수집 보류", cli="미실행",
                             observation="역할 미확인 · 무선 관측 보류", collection_role="unknown",
                             role_check=registration_check(registered, status),
                             device_role=exc.role, role_reason=exc.reason)
                if (registration_probe and session is not None and status.get("reason")=="verified"
                        and final["role_check"]["observed"]=="wlc"):
                    # The role gate has confirmed MD on the current socket
                    # while still refusing an MD collection shell.
                    result="success"
                    final.update(status="장비 연결 확인",connection="SSH 인증 성공 · 연결 종료",
                                 cli="수집 미실행",registration_authenticated=True,
                                 registration_fingerprint=getattr(session,"host_key_fingerprint",None))
            except _LoginBlocked:
                result = "auth_blocked"
                final = dict(status="공통 계정 확인 대기", connection="인증 보류", cli="미실행")
            except Exception as exc:
                failure = self.diagnostics.status()["storage_error"] if self.diagnostics is not None and not probe else None
                if failure:
                    if failure == "disk_protection" and rejoin is None:
                        receipt_reader=getattr(self.diagnostics,"_disk_resume_receipt",None)
                        receipt=receipt_reader() if callable(receipt_reader) else None
                        with self._lock:
                            self._capture_storage_rejoin_locked(receipt)
                    result = "storage_error"
                    final = dict(status="진단 저장 실패 · 수집 중지", cli="저장 공간과 접근 권한 확인",
                                 connection="연결 종료" if session is not None else "연결 대기")
                elif session is None:
                    status, connection, cli = _login_failure(exc)
                    error_code = SSH_ALGORITHM_INCOMPATIBLE if is_ssh_algorithm_incompatible(exc) else None
                    final = dict(status=status, connection=connection, cli=cli, error_code=error_code)
                    result = {
                        "인증 실패": "auth_failed",
                        "SSH 키 불일치": "key_changed",
                        "SSH 연결 실패": "unreachable",
                        "SSH 알고리즘 불일치": SSH_ALGORITHM_INCOMPATIBLE,
                    }.get(status, "failed")
                    # These typed exceptions are emitted only after the SSH
                    # transport authenticated and shell opening failed. Keep
                    # that fact in the current startup receipt, never a first
                    # collection/commit marker and never login-gate authority.
                    if startup is not None and isinstance(exc, DeviceShellUnavailable):
                        final["_startup_authenticated"] = True
                    retry = isinstance(
                        exc, (DeviceShellDisconnected, DevicePromptUnavailable, DeviceShellUnavailable)
                    ) or (result == "unreachable" and _temporary_connection_failure(exc))
                    final["last_transport_failure_at"] = time.time() if retry and result=="unreachable" else None
                else:
                    final = dict(status="조회 실패", connection="SSH 인증 성공 · 연결 종료", cli="조회 처리 실패")
            finally:
                with self._lock:
                    slot.poll_progress = None
                    slot.healthy_since = None
                    slot.healthy_rounds = 0
                if session is not None:
                    self._close_session(id, slot, session)
                    if self.diagnostics is not None and not registration_probe:
                        self.diagnostics.disconnect(id, session)

            if stopped.is_set():
                with self._lock:
                    isolated = id in self._isolated_slots
                if isolated and not login.done():
                    login.set_result("close_failed")
                break
            final.update(next_poll_at=None, current_command=None, retry_at=None, _ap_down_publication=None, _down_inventory=None, _ap_idle_publication=None,
                         _ap_area_loss_publication=None, _ap_client_surge_publication=None, _wlc_backup_proof=None)
            if result in ("key_changed", "auth_failed", "auth_blocked"):
                final.update(hostname=None, hostname_checked_at=None, host_key_fingerprint=None,
                             hostname_status="unavailable")
            if result == "key_changed":
                if gate is not None and rejoin is None:
                    gate.reject_key(id, profile.host, ticket.epoch if ticket else None)
                final.update(collection_role="unknown", role_check=registration_check(
                    registered, {"role":UNTRUSTED, "reason":"key_changed"}))
            if result in ("key_changed", "role_held"):
                with self._lock:
                    self._histories.pop(id, None)
                if self.captures is not None:
                    self.captures.invalidate_owner(id)
                reset_peaks = getattr(self.diagnostics,"reset_operator_daily_peaks",None)
                if not registration_probe and callable(reset_peaks):
                    reset_peaks()
                final = _initial(profile) | final
            elif self.state(id)["observed_at"] is not None and result != "success":
                final["stale"] = True
            if not retry or once or probe or rejoin is not None:
                self._publish(id, stopped, **(final | {"running": False}))
                if result != "success" or not login.done():
                    report(result)
                return
            delay = BACKOFF[min(failures, len(BACKOFF) - 1)]
            failures += 1
            self._publish(id, stopped, **(final | dict(status="재접속 대기", connection="연결 끊김",
                                                    retry_at=time.time() + delay)))
            if result != "success" or not login.done():
                report(result)
            with self._changed:
                self._changed.wait_for(lambda: stopped.is_set() or (not isolated_account and self._login_disallowed(generation)), timeout=delay)
            self._publish(id, stopped, status="재접속 중", connection="재접속 중", retry_at=None)
        if not login.done():
            login.set_result("cancelled")

    def _wlc_commands_enabled(self, profile):
        return self._collection_role(profile) == "wlc"

    def _mm_after_base(self, profile, session, stopped, history, sources, cpu, deadline, *, routine):
        """Never hold or queue for a regular slot. Publish base readings before extra I/O."""
        mm = history.mm
        previous_roster = mm.area_roster
        config = mm.configure(self._mm_root, session, time.time(),
                              cadence=self._interval * self._collection_factor())

        def publish(current=None):
            projected = [*sources, *(dict(src) for src in mm.records.values())]
            role = "unknown" if config == "unverified" or getattr(session, "_passive_only", False) is True else "mm"
            witness = mm.area_roster if config == "enabled" and role == "mm" else None
            self._publish(profile.id, stopped, current_command=current, sources=projected,
                          mm_config=config, mm_details=dict(mm.details), collection_role=role,
                          mm_live_area_at=witness["observed_at"] if witness else None,
                          observation=_mm_observation(projected, cpu, role, time.time()))

        now = time.monotonic()
        due = mm.due(now)
        lost = False
        if due is not None:
            reason = None
            if cpu is None or not 0 <= cpu < 70:
                reason = "cpu_protection"
            elif not routine or deadline - now < MM_TIMEOUT + MIN_ROUND_COOLDOWN:
                reason = "budget_deferred"
            elif not stopped.is_set():
                with self._changed:
                    competing = any(slot.waiting_for_capacity or slot.retry_poll or
                                    0 < slot.scheduled_until <= now + MM_TIMEOUT
                                    for slot in self._slots.values())
                    available = not competing and self._poll_semaphore.acquire(blocking=False)
                if not available:
                    reason = "budget_deferred"
                else:
                    try:
                        if (not stopped.is_set() and self._collection_role(profile) == "mm"
                                and time.time() < due.expires):
                            publish(due.command)
                            lost = mm.run(due, session)
                    finally:
                        self._release_poll_slot()
            if reason:
                mm.records[due.command]["status"] = reason
        if stopped.is_set():
            return False
        # A changed approval or closed capability cannot expose an in-flight reply.
        config = mm.configure(self._mm_root, session, time.time()) if due and not lost else config
        publish()
        roster = mm.area_roster
        if (previous_roster and (config != "enabled" or roster is None)
                and self._mm_roster_invalidate is not None):
            try:
                self._mm_roster_invalidate(profile, previous_roster, stopped)
            except (OSError, RuntimeError, SqliteError, ValueError) as exc:
                record_suppressed_exception("device_monitor.management_area_invalidate", exc)
        if (config == "enabled" and roster is not None and roster is not previous_roster
                and self._mm_roster_sink is not None and not stopped.is_set()):
            try:
                source = confirmed_mm(session)
                if source and source[0] == profile.host:
                    self._mm_roster_sink(profile, {**roster, "source_fingerprint": source[1]}, stopped)
            except (OSError, RuntimeError, SqliteError, ValueError) as exc:
                record_suppressed_exception("device_monitor.management_area", exc)
        return lost

    def _collection_role(self, profile):
        """Never infer a confirmed MM from a failed role lookup."""
        if self._role_policy is None:
            return "wlc"
        try:
            role = self._role_policy(profile)
            return role if role in ("wlc", "mm") else "unknown"
        except (OSError, RuntimeError, SqliteError, ValueError) as exc:
            record_suppressed_exception("device_monitor.role_policy", exc)
            return "unknown"

    def _poll(self, profile, session, stopped, once, history=None, *, capture=None, detail=None,
              identity_epoch=None, request_token=None):
        if history is None:
            history = _ObservationHistory()
        if identity_epoch is None and self.captures is not None:
            identity_epoch = self.captures.identity_epoch(profile.id)
        if request_token is None:
            request_token = secrets.token_hex(16)
        values, times, outcomes = history.values, history.times, history.outcomes
        due = {}
        started_mono = {}
        planned_attempts = set()
        was_memory_enabled = None
        wlc_backup_sources, wlc_backup_deadline = {}, None
        ssid_context={}
        wlc_backup_connection = secrets.token_hex(16) if not once else None
        paging_status = getattr(session, "no_paging_status", None)
        paging_hint = _PAGING_HINTS.get(paging_status)

        factor = 1
        interval = self._interval
        regular_due = 0.0
        focus_interval = 0.0
        tray_round = None
        tray_cutoff = None
        tray_issues = {}
        tray_finishes = {}

        def period(command):
            return factor * local_period_seconds(command, self._interval)

        def reported_period(command):
            return period(command) * (2 if paging_hint and command in _HEAVY_COMMANDS else 1)

        def command_due(command):
            degraded_until = 0
            if paging_hint and command in history.last_heavy_attempt:
                degraded_until = history.last_heavy_attempt[command] + 2 * period(command)
            heavy_until = 0
            if not once and command in _HEAVY_COMMANDS:
                heavy_until = history.heavy_due.get(command, 0)
                if history.last_heavy_round is not None:
                    heavy_until = max(heavy_until, history.last_heavy_round + interval)
            quiet_until = 0
            if factor > 1 and command in history.last_regular_start:
                quiet_until = history.last_regular_start[command] + period(command)
            return max(due.get(command, 0), history.isolation.until(command), degraded_until, heavy_until, quiet_until)

        def display_slots(first_poll):
            # Eligibility is decided once, before the CPU check. A minimum
            # interval ending mid-round cannot be serviced until the next poll.
            # Keep the real due times untouched, including oldest-heavy priority.
            slots = {CPU: first_poll}
            for name in (*PERIODS, MEMORY):
                if name != CPU:
                    due_at = command_due(name)
                    # Suppress only floating-point noise when the same due time
                    # is calculated from different monotonic clock origins.
                    tolerance = math.ulp(max(due_at, first_poll))
                    gap = max(0, due_at - first_poll - tolerance)
                    slots[name] = first_poll + math.ceil(gap / interval) * interval
            reserved = Counter()
            for name in sorted(_HEAVY_ORDER, key=history.heavy_due.__getitem__):
                if outcomes.get(name, {}).get("status") in ("permission_denied", "unsupported"):
                    continue
                while reserved[slots[name]] >= MAX_HEAVY_PER_ROUND:
                    slots[name] += interval
                reserved[slots[name]] += 1
            return slots

        def tray_progress(command=None):
            if tray_round is None:
                return None
            anchor_wall, anchor_mono, plan = tray_round
            values = {}
            for name, (scheduled, admission, expiry, timeout) in plan.items():
                if tray_issues.get(name) == "parsed":
                    # A completed wire reply awaiting persistence does not
                    # borrow the response clock of a different active command.
                    limit = tray_cutoff
                elif name == command:
                    limit = min(expiry, started_mono[name] + timeout,
                                anchor_mono + TRAY_PROGRESS_BUDGET)
                else:
                    limit = min(expiry, tray_cutoff)
                values[name] = CommandProgress(scheduled, anchor_mono, admission, limit, name == command)
            return (stopped, id(session), anchor_wall, anchor_mono, values,
                    dict(tray_issues), dict(started_mono), dict(tray_finishes))

        def command_started(command):
            wall = time.time()
            if wall < history.attempts.get(command, 0):
                history.display_clock_errors.add(command)
            else:
                history.display_clock_errors.discard(command)
            history.attempts[command] = wall
            history.display_attempts.add(command)
            with self._lock:
                started_mono[command] = time.monotonic()
                if not once and (command in PERIODS or command == MEMORY):
                    history.last_regular_start[command] = started_mono[command]
                    if self._planned_maintenance_remaining_locked(profile, started_mono[command]):
                        planned_attempts.add(command)
            self._publish(profile.id, stopped, current_command=command, next_poll_at=None,
                          _tray_round_progress=tray_progress(command))

        def command_result(command, outcome):
            # Semantic outcome only; no payload, arguments or session data
            # in the tray sources. Nothing here changes an observation write.
            if tray_round is None:
                return
            with self._lock:
                state = self._states.get(profile.id, {})
                view = state.get("_tray_round_progress")
                if not view or view[0] is not stopped or stopped.is_set():
                    return
                if command == "remaining":
                    tray_issues.update({name: outcome for name in tray_round[2] if name not in started_mono})
                else:
                    tray_issues[command] = outcome
                    tray_finishes[command] = time.monotonic()
                self._states[profile.id] = dict(state, _tray_round_progress=tray_progress())

        while not stopped.is_set():
            factor = 1 if once else self._collection_factor()
            interval = factor * self._interval
            with self._changed:
                slot=self._slots.get(profile.id)
                owns_slot = slot is not None and slot.stopped is stopped
                focused = not once and owns_slot and self._focus_until_locked(slot) is not None
                if owns_slot:
                    slot.poll_inflight=True
                retry_pending = self._poll_retry_pending(profile.id, stopped)
                if retry_pending:
                    self._slots[profile.id].retry_poll = False
                if retry_pending and factor == 1:
                    # An explicit retry only brings due ordinary commands forward.
                    # Permission-denied/unsupported, existing memory policy and CPU
                    # protection are enforced in the unchanged collection path.
                    for cmd in PERIODS:
                        due.pop(cmd, None)
            if self.diagnostics is not None:
                self.diagnostics.check_ready()
            now = time.monotonic()
            focus_interval = max(MIN_FOCUS_ROUND, self._interval / 2)
            extra_focus = bool(focused and not retry_pending and now < regular_due)
            if not once and not history.heavy_due:
                history.heavy_due.update(
                    (name, now + index*interval) for index,name in enumerate(_HEAVY_ORDER))
            role = self._collection_role(profile)
            wireless = role == "wlc"
            if not wireless:
                # MM(Mobility Master): run only connectivity/hostname/CPU(+memory) checks;
                # exclude WLC AP/Radio/client/cluster commands.
                commands = COMMANDS[:1]
            else:
                eligible = tuple(entry for entry in COMMANDS if entry[0] == CPU or (
                    now >= command_due(entry[0]) and
                    outcomes.get(entry[0], {}).get("status") not in ("permission_denied", "unsupported")))
                commands = eligible
                if extra_focus:
                    radio_ready = (now >= history.isolation.until(RADIO) and
                                   now >= history.last_regular_start.get(RADIO,float("-inf")) + focus_interval and
                                   outcomes.get(RADIO,{}).get("status") not in ("permission_denied","unsupported"))
                    commands = COMMANDS[:2] if radio_ready else COMMANDS[:1]
                elif not once:
                    # Keep oldest due rather than favoring a short-interval command
                    # over a long-waiting one after a busy or protected round.
                    heavy = sorted((e[0] for e in eligible if e[0] in _HEAVY_COMMANDS),
                                   key=history.heavy_due.__getitem__)
                    selected_heavy = set(heavy[:MAX_HEAVY_PER_ROUND])
                    commands = tuple(e for e in eligible if e[0] not in _HEAVY_COMMANDS or e[0] in selected_heavy)
            memory_policy_error = False
            try:
                memory_enabled = self._memory_policy is None or self._memory_policy(profile) is True
            except (OSError,RuntimeError,ValueError) as exc:
                record_suppressed_exception("device_monitor.memory_policy",exc)
                memory_enabled,memory_policy_error=False,True
            if memory_enabled and was_memory_enabled is False:
                due.pop(MEMORY,None)
                outcomes.pop(MEMORY,None)
                history.display_attempts.discard(MEMORY)
                history.display_successes.discard(MEMORY)
                history.display_due.pop(MEMORY, None)
            was_memory_enabled = memory_enabled
            try:
                slow_link = self._wan_policy is not None and self._wan_policy(profile) is True
            except (OSError, RuntimeError, ValueError) as exc:
                record_suppressed_exception("device_monitor.wan_policy", exc)
                slow_link = False
            memory_due = not extra_focus and memory_enabled and now >= command_due(MEMORY) and outcomes.get(MEMORY,{}).get(
                "status") not in ("permission_denied","unsupported")
            if memory_due:
                # Preserve the CPU gate and first Radio check. Put the short
                # resource query ahead of commands that can use the rest of the round.
                index = 2 if len(commands) > 1 and commands[1][0] == RADIO else 1
                commands = (*commands[:index], LOCAL_MEMORY_POLL, *commands[index:])
            # Pin first assignments before executing anything. A busy round or
            # an early refresh must not slide the deadline forward indefinitely.
            if not once:
                wall_start = time.time()
                for name in (*PERIODS, MEMORY):
                    if (wireless or name in (CPU, MEMORY)) and not (name == MEMORY and not memory_enabled):
                        history.display_due.setdefault(name, wall_start + max(0, command_due(name) - now))
            recent_run = None
            round_capture = capture
            if round_capture is None and self.captures is not None:
                try:
                    recent_run = self.captures.begin_recent(
                        profile.id, identity_epoch, request_token,
                        mode="once" if once else "routine",
                    )
                    round_capture = recent_run
                except Exception as exc:
                    record_suppressed_exception("device_monitor.begin_recent", exc)
                    recent_run = None
                    round_capture = None
            with self._changed:
                active_slot = self._slots.get(profile.id)
                if active_slot is not None and active_slot.stopped is stopped:
                    active_slot.waiting_for_capacity = True
            acquired = self._acquire_poll_slot(stopped)
            with self._changed:
                if active_slot is not None and active_slot.stopped is stopped:
                    active_slot.waiting_for_capacity = False
                    if active_slot.poll_progress is not None:
                        active_slot.poll_progress = time.monotonic()
            if not acquired:
                if recent_run is not None and self.captures is not None:
                    self.captures.cancel_run(recent_run)
                break
            started_mono.clear()
            planned_attempts.clear()
            # Coalesced inventory checks may use only a free heavy slot in an
            # already scheduled regular round, after the usual CPU poll.
            take_advance = getattr(self.diagnostics, "take_desktop_inventory_advance", None)
            advanced_inventory = False
            last_inventory = history.last_heavy_attempt.get(INVENTORY)
            with self._lock:
                accepted_slot = self._slots.get(profile.id)
                room_for_advance = (accepted_slot is not None and accepted_slot.stopped is stopped
                                    and not self._planned_maintenance_remaining_locked(profile, time.monotonic()))
            if (room_for_advance and wireless and not once and not extra_focus and not retry_pending and factor == 1
                    and not paging_hint and not slow_link and not stopped.is_set()
                    and callable(take_advance) and last_inventory is not None
                    and all(c[0] not in _HEAVY_COMMANDS for c in commands)
                    and outcomes.get(INVENTORY, {}).get("status") == "parsed"
                    and time.monotonic() >= history.isolation.until(INVENTORY)
                    and time.monotonic() >= (history.last_heavy_round or 0) + interval):
                wall, mono = time.time(), time.monotonic()
                if take_advance(profile.id, session, wall, wall + command_due(INVENTORY) - mono,
                                wall + last_inventory - mono, period(INVENTORY)) is True:
                    commands = (*commands, next(c for c in COMMANDS if c[0] == INVENTORY))
                    advanced_inventory = True
            # Freeze the tray-only plan from the same admitted command batch as
            # the real collector. This preserves all scheduler and transport
            # deadlines. A capacity wait or a new manual run cannot extend it.
            tray_round = None
            tray_cutoff = None
            tray_issues.clear()
            tray_finishes.clear()
            if not (once or extra_focus or retry_pending):
                anchor_wall, anchor_mono = time.time(), time.monotonic()
                scale = 1.5 if slow_link else 1
                plan = {}
                cumulative = 0.
                for name, _, limit in commands:
                    cumulative += limit * scale
                    scheduled = history.display_due.get(name)
                    if type(scheduled) in (float, int) and math.isfinite(scheduled):
                        expected = anchor_mono + (scheduled - anchor_wall)
                        plan[name] = (scheduled, expected + 1,
                                      expected + min(90, cumulative), limit * scale)
                if plan:
                    tray_round = (anchor_wall, anchor_mono, plan)
                    tray_cutoff = anchor_mono + 90
            try:
                readings, at, attempted = collect_readings(
                    session, commands=commands, continue_on_denied=True,
                    stopped=stopped, on_command_start=command_started,
                    capture=round_capture, detail=detail if wireless else None,
                    on_command_result=command_result,
                    **({"wan_slow_link": True} if slow_link else {}),
                )
            except BaseException:
                if recent_run is not None and self.captures is not None:
                    self.captures.cancel_run(recent_run)
                raise
            finally:
                self._release_poll_slot()
                record_advance = getattr(self.diagnostics, "record_desktop_inventory_advance", None)
                if advanced_inventory and callable(record_advance):
                    record_advance(profile.id, session, started=INVENTORY in started_mono)
            if stopped.is_set():
                if recent_run is not None and self.captures is not None:
                    self.captures.cancel_run(recent_run)
                break
            diagnostic_readings = readings.copy() if self.diagnostics is not None else None
            association_rows = readings.get(ASSOCIATION)
            client_index = None
            association_resolved = None
            if association_rows is not None:
                if (not once and wireless and not lookup_disabled() and ASSOCIATION in at and
                        any(r["command"] == ASSOCIATION and r["status"] == "parsed" for r in attempted)
                        and at[ASSOCIATION] >= history.complete_times.get(ASSOCIATION, 0)):
                    try:
                        # Do not infer a band from an unrelated or historical BSSID.
                        client_index = AssociationIndex.build(
                            association_rows, at[ASSOCIATION], max(1, period(ASSOCIATION)) * (2 if paging_hint else 1),
                            readings.get(BSS, ()) if any(r["command"] == BSS and r["status"] == "parsed"
                                                        for r in attempted) else ())
                    except (TypeError, KeyError, ValueError, OverflowError, MemoryError):
                        # A bad optional field cannot fail the mandatory collection.
                        client_index = None
                association_resolved = merge_association_tables((association_rows,))
                readings[ASSOCIATION] = _association_counts(association_rows, resolved=association_resolved)
            recover_isolated_wire = False
            for result in attempted:
                name = result["command"]
                if name == "remaining":
                    continue
                delayed = (name in PERIODS or name == MEMORY) and history.delays.record(name, result, slow_link=slow_link)
                attempted_on_trusted_wlc = (not once and name in started_mono and name not in planned_attempts
                                             and bool(getattr(session, "host_key_fingerprint", None)))
                if delayed and history.delays.entered and attempted_on_trusted_wlc:
                    diag = result.get("diagnostics") or {}
                    if (diag.get("source_kind") == "ssh" and diag.get("prompt_status") == "matched"
                            and diag.get("command_key") == name):
                        history.command_timeline.record("command_delay", int(history.attempts[name]), name)
                if not once and name in started_mono and (name in PERIODS or name == MEMORY):
                    history.collection_success.record(started_mono[name], result["status"],
                                                      planned_maintenance=name in planned_attempts, delayed=delayed)
                    history.collection_failures.record(started_mono[name], result["status"], result.get("error"))
                    if getattr(session, "host_key_fingerprint", None):
                        diag = result.get("diagnostics") or {}
                        elapsed = (diag.get("elapsed_ms") if diag.get("source_kind") == "ssh"
                                   and diag.get("prompt_status") == "matched" and diag.get("command_key") == name
                                   else None)
                        history.daily_collection.record(int(history.attempts[name]), name, result["status"], elapsed)
                # CPU remains prerequisite and keeps its existing fail-closed handling.
                if not once and name != CPU and (name in PERIODS or name == MEMORY):
                    attempted_at = time.monotonic()
                    previous_hold = history.isolation.until(name)
                    if history.isolation.record(name, result, attempted_at):
                        recover_isolated_wire = True
                    if (attempted_on_trusted_wlc and previous_hold <= attempted_at
                            and history.isolation.until(name) > attempted_at):
                        history.command_timeline.record("command_isolation", int(history.attempts[name]), name)
                if (not once and result["status"]=="parse_error" and isinstance(result.get("diagnostics"),dict)
                        and history.firmware.recent_change(history.attempts.get(name,float("-inf")))):
                    diag=result["diagnostics"]
                    diag["warning_codes"]=[*diag.get("warning_codes",()),_FIRMWARE_WARNING]
                if delayed:
                    diag = result["diagnostics"]
                    diag["warning_codes"] = [*diag.get("warning_codes", ()), _DELAY_WARNING]
                if not extra_focus and name in PERIODS and (once or name not in _HEAVY_COMMANDS):
                    due[name] = now + period(name)
                if name in _HEAVY_COMMANDS and result["status"] != "budget_deferred" and name in started_mono:
                    history.last_heavy_attempt[name] = started_mono[name]
                    if not once:
                        history.heavy_due[name] = now + period(name)
                        history.last_heavy_round = now
                if name == MEMORY and result["status"] != "budget_deferred" and name in started_mono:
                    due[name] = started_mono[name] + period(name)
                outcomes[name] = result
                if name in LOCAL_DETAIL:
                    # Detail observations exist only inside the in-memory local viewer.
                    if result["status"] == "parsed":
                        history.complete_times[name] = at[name]
                    continue
                if result["status"] == "parsed":
                    history.partial.discard(name)
                    if at[name] < history.complete_times.get(name, 0):
                        history.display_clock_errors.add(name)
                    history.display_successes.add(name)
                    history.complete_times[name] = at[name]
                    values[name] = readings[name]
                    times[name] = at[name]
                elif result["status"] == "partial" and name not in times:
                    history.partial.add(name)
            # An empty lookup is evidence only for a key known when this complete
            # response was collected. Newly discovered keys have no earlier count.
            if ACTIVE in readings and outcomes[ACTIVE]["status"] == "parsed":
                history.inventory_at_active = {(ap["name"], ap["ip"]) for ap in values.get(INVENTORY, ()) if ap["ip"]}
            if ASSOCIATION in readings and outcomes[ASSOCIATION]["status"] == "parsed":
                history.bsses_at_association = {(b["ap_name"], b["bssid"], b["ssid"]) for b in values.get(BSS, ())}
            for result in attempted:
                name = result["command"]
                if name == "remaining":
                    continue
                raw_diag = result.get("diagnostics")
                if isinstance(raw_diag, dict):
                    merged = dict(raw_diag)
                    merged["last_success_at"] = history.complete_times.get(name)
                    if name in history.attempts:
                        merged["attempt_at"] = int(history.attempts[name])
                    history.diagnostics[name] = sanitize_diagnostics(merged)
            cpu = readings.get(CPU)
            routine_cpu = None
            if (not once and not extra_focus and CPU in started_mono
                    and outcomes[CPU]["status"] == "parsed" and getattr(session, "host_key_fingerprint", None)
                    and history.daily_cpu_peak.record(cpu, at.get(CPU), int(time.time()))):
                routine_cpu = (cpu, at[CPU])
            gated = cpu is None or cpu >= 70
            if focused and gated:
                self._finish_focus_if_unsafe(profile.id,stopped,cpu)
            failed_transport = any(r["status"] == "transport_error" for r in attempted)
            inventory_outcome = next((r["status"] for r in attempted if r["command"] == INVENTORY), None)
            if not once:
                if gated or failed_transport or inventory_outcome not in (None, "parsed", "budget_deferred"):
                    history.ap_status.reset()
                    history.ap_inventory_changes.reset()
                    history.ap_down_duration.reset()
                elif inventory_outcome == "parsed" and INVENTORY in started_mono:
                    history.ap_status.record(readings[INVENTORY], started_mono[INVENTORY])
                source_results = {r["command"]: r["status"] for r in attempted
                                  if r["command"] in (INVENTORY, ACTIVE, ASSOCIATION)}
                idle_invalid = (gated or failed_transport or retry_pending or any(
                    status not in ("parsed", "budget_deferred") for status in source_results.values()
                ))
                if idle_invalid:
                    history.ap_idle_duration.reset()
                    if gated or failed_transport or retry_pending or source_results.get(INVENTORY) not in (
                            None, "parsed", "budget_deferred"):
                        history.ap_idle_inventory_verified = False
                elif inventory_outcome == "parsed" and not extra_focus:
                    history.ap_idle_inventory_verified = _verified_inventory_membership(
                        readings[INVENTORY], outcomes[INVENTORY].get("diagnostics"),
                    ) is not None
                    if not history.ap_idle_inventory_verified:
                        history.ap_idle_duration.reset()
                if (not idle_invalid and history.ap_idle_inventory_verified
                        and history.ap_idle_duration.has_candidates()
                        and any(source_results.get(command) == "parsed" for command in (INVENTORY, ACTIVE))):
                    # A later Active may show a client between Association runs.
                    # Empty Association here is a contradiction filter only;
                    # it never certifies a fresh zero or advances the duration.
                    history.ap_idle_duration.retain_confirmable(comparable_client_counts(
                        values.get(INVENTORY, ()), values.get(ACTIVE, ()), (), profile.host, resolved=({}, {}),
                    ))
                if gated or failed_transport:
                    history.ap_source_stamps.clear()
                    history.ap_client_drop.reset()
                else:
                    for command in (INVENTORY, ACTIVE):
                        result = source_results.get(command)
                        if result == "parsed" and command in started_mono:
                            history.ap_source_stamps[command] = started_mono[command]
                        elif result not in (None, "budget_deferred"):
                            history.ap_source_stamps.pop(command, None)
                            history.ap_client_drop.reset()
                    result = source_results.get(ASSOCIATION)
                    if result == "parsed" and ASSOCIATION in started_mono and association_rows is not None:
                        sample = time.monotonic()  # all corroborating commands in this round have finished
                        stamps = history.ap_source_stamps
                        eligible = all(0 <= sample-stamps.get(cmd, float("-inf")) <= age
                                       for cmd, age in ((INVENTORY, 660), (ACTIVE, 150)))
                        samples = comparable_client_counts(
                            values.get(INVENTORY, ()), values.get(ACTIVE, ()), association_rows, profile.host,
                            resolved=association_resolved,
                        ) if eligible else {}
                        history.ap_client_drop.record(samples, sample)
                        if not (idle_invalid or extra_focus) and history.ap_idle_inventory_verified:
                            history.ap_idle_duration.record(samples, sample)
                    elif result not in (None, "budget_deferred"):
                        history.ap_client_drop.reset()
            terminal = once or failed_transport or outcomes[CPU]["status"] in ("unsupported", "permission_denied")
            if failed_transport:
                cli = "CLI 통신 실패"
            elif gated:
                reason = "이용률 70% 이상" if cpu is not None else OUTCOMES[outcomes[CPU]["status"]]
                cli = f"CPU 보호 · {reason}"
            elif any(r["status"] != "parsed" for r in outcomes.values()):
                cli = "일부 조회 · 명령 결과 확인"
            elif not any(values.get(cmd) for cmd in (INVENTORY, ACTIVE, RADIO, BSS)) and (
                    ASSOCIATION in values and values[ASSOCIATION][0] == 0):
                cli = "조회 완료 · 관측 행 없음"
            else:
                cli = "조회 완료"
            visible_outcomes = outcomes.copy()
            if gated:
                for name, _, _ in COMMANDS[1:]:
                    visible_outcomes[name] = {"status": "not_run" if failed_transport else "cpu_protection"}
            elif failed_transport:
                attempted_names = {r["command"] for r in attempted}
                for name, _, _ in commands:
                    if name not in attempted_names:
                        visible_outcomes[name] = {"status": "not_run"}
            if not memory_enabled:
                visible_outcomes[MEMORY]={"status":"configuration_unavailable" if memory_policy_error else "disabled"}
            elif gated and memory_due and not failed_transport:
                visible_outcomes[MEMORY]={"status":"cpu_protection"}
            m_status=visible_outcomes.get(MEMORY,{}).get("status","not_run")
            memory_state=dict(status=m_status,data=values.get(MEMORY) if memory_enabled else None,
                              observed_at=history.complete_times.get(MEMORY) if memory_enabled else None,
                              interval_seconds=MEMORY_INTERVAL)
            observed_at = max((at for cmd,at in times.items() if cmd!=MEMORY), default=None)
            tables, row_filter_keys = _tables(profile, history, visible_outcomes)
            sources = []
            labels = {**SOURCE_LABELS, MEMORY: "메모리"} if wireless else {CPU: "CPU", MEMORY: "메모리"}
            if wireless and detail is not None:
                labels[detail[0]] = "단말 상세" if detail[0] == "show ap debug client-table" else "RF 이웃"
            for cmd, label in labels.items():
                outcome = visible_outcomes.get(cmd, {})
                status = outcome.get("status", "not_run")
                reason_code = outcome.get("reason_code")
                if reason_code not in PARSE_REASON_LABELS:
                    reason_code = None
                diag = None
                if status not in ("not_run", "disabled", "configuration_unavailable", "cpu_protection", "budget_deferred"):
                    diag = sanitize_diagnostics(history.diagnostics.get(cmd) or outcome.get("diagnostics"))
                if diag is not None:
                    trace = (diag.get("structure") or {}).get("trace")
                    if trace is not None and status == "parsed" and cmd not in LOCAL_DETAIL:
                        # counts describe this local in-memory projection, never a SQL write.
                        trace["storage_kind"] = "memory"
                        trace["stored_rows"] = 1 if cmd == CPU else outcome.get("rows")
                        if cmd in _PROJECTIONS:
                            table, _ = _PROJECTIONS[cmd]
                            trace["projected_rows"] = projected_row_count(cmd, table, tables[table][1])
                    if round_capture is not None and outcome.get("run_id") == round_capture.run_id:
                        if recent_run is not None:
                            try:
                                round_capture.finalize_diagnostics(cmd, diag)
                            except Exception as exc:
                                record_suppressed_exception("device_monitor.finalize_diagnostics", exc)
                        else:
                            round_capture.finalize_diagnostics(cmd, diag)
                omitted = (((diag or {}).get("structure") or {}).get("stage2") or {}).get("dropped_row_count")
                sources.append(dict(command=cmd, label=label, status=status, rows=outcome.get("rows"),
                                    attempted_in_run=cmd in history.display_attempts,
                                    success_in_run=cmd in history.display_successes,
                                    clock_regressed=cmd in history.display_clock_errors,
                                    blocked_by_transport=failed_transport and status == "not_run",
                                    omitted_rows=omitted if type(omitted) is int else None,
                                    period_seconds=reported_period(cmd) if cmd in PERIODS or cmd == MEMORY else None,
                                    run_id=outcome.get("run_id"),
                                    reason_code=reason_code, diagnostics=diag,
                                    last_success_at=history.complete_times.get(cmd), last_attempt_at=history.attempts.get(cmd),
                                    next_due_at=None))
            routine_receipt = None
            if recent_run is not None and self.captures is not None:
                if stopped.is_set():
                    self.captures.cancel_run(recent_run)
                    break
                try:
                    installed = self.captures.publish_recent(recent_run, is_cancelled=stopped.is_set)
                    if wireless and not (once or extra_focus or failed_transport or gated):
                        routine_receipt = (profile.host, recent_run, installed)
                except Exception as exc:
                    record_suppressed_exception("device_monitor.publish_recent", exc)
                    self.captures.cancel_run(recent_run)
            if self.captures is not None:
                for source in sources:
                    try:
                        source["capture"] = self.captures.source_sidecar(
                            profile.id,
                            source["command"],
                            source_run_id=source.get("run_id"),
                            source_status=source.get("status"),
                            current_command=None,
                        )
                    except Exception as exc:
                        record_suppressed_exception("device_monitor.source_sidecar", exc)
            # Anchor the next poll to round start (now + interval) while preserving a
            # bounded cooldown after the last wire reply so multi-command rounds keep
            # the configured 60s cadence without starving 120s/150s dependent commands.
            quiet_from = time.monotonic()
            pre_wall = time.time()
            # Internal callers can inject a shorter interval; a cooldown must
            # not override it. Public settings still enforce at least 60 s.
            interval = factor * self._interval
            round_baseline = regular_due if extra_focus else now + interval
            pre_deadline = max(quiet_from + min(MIN_ROUND_COOLDOWN, interval), round_baseline)
            # Pin the actual poll slot to each successful sample. In quiet hours
            # a minimum gap ending after the CPU probe costs a whole extra round.
            # Recomputing this on every heartbeat would keep old data alive.
            projected_slots = display_slots(pre_deadline) if wireless and not once else {}
            command_schedule = {}
            for cmd in (PERIODS if wireless else (CPU,)):
                if outcomes.get(cmd, {}).get("status") not in ("permission_denied", "unsupported"):
                    cmd_due = projected_slots.get(cmd, max(pre_deadline, command_due(cmd)))
                    next_at = int(pre_wall + max(0.0, cmd_due - quiet_from)) if not terminal else None
                else:
                    next_at = None
                command_schedule[cmd] = {"interval": reported_period(cmd),
                                         "next_due_at": next_at}
                if (cmd in projected_slots and next_at is not None and cmd not in history.display_clock_errors
                        and outcomes.get(cmd, {}).get("status") == "parsed"):
                    assigned = next_at if cmd in started_mono else history.display_due.get(cmd)
                    if assigned is not None:
                        command_schedule[cmd]["scheduled_at"] = int(assigned)
            storage_failed = lost = False
            if self.diagnostics is not None:
                try:
                    receipt_kw = ({"routine_receipt": routine_receipt}
                                  if getattr(self.diagnostics, "_receives_routine_receipts", False) is True else {})
                    lost, last_reply = self.diagnostics.accept(
                        profile.id, session, diagnostic_readings, at, attempted, sources, self.captures,
                        identity_epoch, started=now, stopped=stopped,
                        supplemental=wireless and not (once or extra_focus or failed_transport or gated),
                        schedule=command_schedule, attempts=dict(history.attempts), visible_outcomes=visible_outcomes,
                        **receipt_kw)
                    if last_reply is not None:
                        quiet_from = max(quiet_from, last_reply)
                    evidence=getattr(self.diagnostics,"desktop_observed_version",None)
                    if wireless and not (once or lost or gated or stopped.is_set()) and callable(evidence):
                        if history.firmware.observe(evidence(profile.id,session)):
                            history.isolation.reset_parser_only()
                            if getattr(session, "host_key_fingerprint", None):
                                history.command_timeline.record("firmware_change", history.firmware.changed_at)
                except RuntimeError:
                    if not self.diagnostics.status()["storage_error"]:
                        raise
                    # Retain the completed, memory-only command tables and source diagnostics.
                    # They cannot be published as durable Radio history or current quality.
                    storage_failed = True
                if storage_failed or lost:
                    if not once:
                        history.ap_status.reset()
                        history.ap_inventory_changes.reset()
                        history.ap_down_duration.reset()
                        history.ap_idle_duration.reset()
                        history.ap_idle_inventory_verified = False
                        history.ap_client_drop.reset()
                        history.ap_source_stamps.clear()
                    terminal = True
                    cli = "진단 저장 실패 · 수집 중지" if storage_failed else "기본 조회 완료 · 추가 진단 중 연결 종료"
            next_poll = None
            if not terminal:
                published_at, wall = time.monotonic(), time.time()
                interval = factor * self._interval
                if not extra_focus:
                    regular_due = now + interval
                wire_quiet = quiet_from + min(MIN_ROUND_COOLDOWN, interval)
                deadline = max(published_at, wire_quiet, regular_due)
                next_poll = wall + (deadline - published_at)
                slots = display_slots(deadline)
                for source in sources:
                    command = source["command"]
                    if visible_outcomes.get(command, {}).get("status") not in ("disabled","configuration_unavailable","permission_denied","unsupported"):
                        source["next_due_at"] = wall + (slots.get(command, deadline) - published_at)
            if not once:
                for source in sources:
                    name = source["command"]
                    if name in started_mono and source["status"] == "parsed":
                        history.display_due[name] = source["next_due_at"]
                    source["scheduled_at"] = history.display_due.get(name)
                if (wireless and not terminal and deadline > pre_deadline
                        and hasattr(self.diagnostics, "reschedule_desktop")):
                    self.diagnostics.reschedule_desktop(profile.id, session, sources)
                finish_wall = time.time()
                source_next = {s["command"]: s.get("next_due_at") for s in sources if isinstance(s, dict)}
                pol_ver = self._collection_policy.policy_version if self._collection_policy is not None else ""
                attempted_by_cmd = {r["command"]: r for r in attempted if r.get("command") != "remaining"}
                round_key = int(round(now))
                for entry in commands:
                    cmd = entry[0]
                    if cmd not in PERIODS and cmd != MEMORY:
                        continue
                    att_wall = history.attempts.get(cmd)
                    sched_wall = att_wall if att_wall is not None else finish_wall
                    res = attempted_by_cmd.get(cmd)
                    vis = visible_outcomes.get(cmd, {})
                    raw_status = res["status"] if res is not None else vis.get("status", "not_run")
                    if raw_status == "transport_error" and res is not None and res.get("error") in ("ShellPromptTimeout", "TimeoutError"):
                        raw_status = "timeout"
                    reason = (res.get("reason_code") or res.get("error") or "") if res is not None else (vis.get("reason_code") or raw_status)
                    pub_status = "failed" if (storage_failed and raw_status == "parsed") else ("published" if raw_status == "parsed" else "not_applicable")
                    history.scheduled_collection.record_outcome(
                        f"{profile.id}:{cmd}:{round_key}",
                        command=cmd,
                        scheduled_at=sched_wall,
                        started_at=att_wall if res is not None else None,
                        finished_at=finish_wall if res is not None else None,
                        last_success_at=history.complete_times.get(cmd),
                        next_due_at=source_next.get(cmd),
                        status=raw_status,
                        reason=str(reason or ""),
                        policy_version=pol_ver,
                        planned_maintenance=cmd in planned_attempts,
                        publish_status=pub_status,
                        publish_reason="storage_error" if storage_failed else "",
                    )
            display_role = "unknown" if role == "mm" and getattr(session, "_passive_only", False) is True else role
            observation = ("진단 저장 실패 · 메모리 관측" if storage_failed else
                           _observation_status(visible_outcomes, cpu, failed_transport, display_role))
            if role == "mm" and not terminal and self._mm_root and observation == "정상 관측":
                observation = "기본 관측 완료 · 선택 항목 확인 중"
            fields = dict(status=cli, cli=f"{cli} · {paging_hint}" if paging_hint else cli,
                          paging_status=paging_status if paging_hint else None, observed_at=observed_at,
                          cpu=cpu if (cpu is not None and not failed_transport) else None,
                          _routine_cpu=routine_cpu if not terminal else None,
                          memory=memory_state,
                          stale=(storage_failed or failed_transport or not at) and observed_at is not None,
                          observation=observation, collection_role=display_role,
                          current_command=None, next_poll_at=next_poll, sources=sources,
                          _tray_round_progress=None,
                          tables=tables, row_filter_keys=row_filter_keys)
            if not once:
                key = getattr(session, "host_key_fingerprint", None)
                if terminal or gated or failed_transport or not key:
                    fields["_ap_model_identity"] = None
                elif inventory_outcome not in (None, "budget_deferred"):
                    inventory_rows = readings.get(INVENTORY)
                    diagnostics = outcomes[INVENTORY].get("diagnostics")
                    models = (tuple((row["mac"], row.get("model")) for row in inventory_rows)
                              if inventory_outcome == "parsed" and INVENTORY in started_mono
                              and _verified_inventory_membership(inventory_rows, diagnostics) is not None else ())
                    fields["_ap_model_identity"] = (
                        (started_mono[INVENTORY] + 660, key, models) if models else None)
            if not once and not terminal and not gated and not failed_transport and not stopped.is_set():
                if inventory_outcome == "parsed" and INVENTORY in started_mono:
                    history.ap_inventory_changes.accept(
                        readings[INVENTORY], outcomes[INVENTORY].get("diagnostics"), started_mono[INVENTORY],
                    )
                    if retry_pending:
                        # Manual retests never extend a certified scheduled span.
                        history.ap_down_duration.reset()
                    elif not extra_focus:
                        history.ap_down_duration.accept(
                            readings[INVENTORY], outcomes[INVENTORY].get("diagnostics"), started_mono[INVENTORY],
                        )
                fields["_ap_idle_publication"] = history.ap_idle_duration.display_publication(time.monotonic())
                fields["_ap_down_publication"] = history.ap_down_duration.display_publication(time.monotonic())
                fields["_down_inventory"] = history.ap_down_duration.identified_publication(time.monotonic(), time.time())
                fields["_ap_inventory_publication"] = history.ap_inventory_changes.publication(time.monotonic())
            else:
                fields["_ap_inventory_publication"] = None
                fields["_ap_down_publication"] = None
                fields["_down_inventory"] = None
                fields["_ap_idle_publication"] = None
            fields["_ap_area_loss_publication"] = None
            fields["_ap_client_surge_publication"] = None
            if not once:
                verified_key = getattr(session, "host_key_fingerprint", None)
                fields["_ap_area_loss_publication"] = self._update_ap_area_loss(
                    profile, history, stopped,
                    f"{identity_epoch}:{request_token}" if verified_key else None,
                    readings, outcomes, started_mono, time.monotonic(), time.time(),
                    invalid=(terminal or gated or failed_transport or storage_failed or lost or retry_pending),
                    focused=extra_focus,
                )
                fields["_ap_client_surge_publication"] = self._update_ap_client_surge(
                    profile, history, stopped, bool(verified_key),
                    readings, outcomes, started_mono, association_rows, association_resolved,
                    time.monotonic(), time.time(),
                    invalid=(terminal or gated or failed_transport or storage_failed or lost or retry_pending),
                    focused=extra_focus,
                )
            if not (once or terminal or gated or failed_transport or storage_failed or lost or retry_pending or extra_focus):
                limits={INVENTORY:660,ACTIVE:150,BSS:300}
                if getattr(session,"host_key_fingerprint",None):
                    scope_changed=False
                    for cmd in limits:
                        if cmd in started_mono:
                            if cmd in readings and outcomes.get(cmd,{}).get("status")=="parsed":
                                records=readings[cmd]
                                keys=({"name","ip","mac"} if cmd==INVENTORY else
                                      {"name","ip","roles"} if cmd==ACTIVE else {"ap_name","ssid","bssid"})
                                signature={tuple((key,str(row.get(key))) for key in sorted(keys)) for row in records}
                                scope_changed |= cmd not in ssid_context or ssid_context[cmd][2]!=signature
                                ssid_context[cmd]=(at[cmd],records,signature)
                            else:
                                scope_changed |= ssid_context.pop(cmd,None) is not None
                    if scope_changed or ASSOCIATION in started_mono:
                        fields["_ap_ssid_counts"]=None
                    # No extra commands. Join only this connection's completed
                    # scopes and expire at the earliest actual proof deadline.
                    if (association_resolved is not None and outcomes.get(ASSOCIATION,{}).get("status")=="parsed"
                            and all(cmd in ssid_context and 0<=at[ASSOCIATION]-ssid_context[cmd][0]<max_age
                                    for cmd,max_age in limits.items())):
                        from .ap_client_usage import unique_ssid_counts
                        at_wall=time.time()
                        left=min(300,period(ASSOCIATION),*(ssid_context[cmd][0]+max_age-at_wall
                                                          for cmd,max_age in limits.items()))
                        if left>0:
                            fields["_ap_ssid_counts"]=(session,time.monotonic()+left,
                                unique_ssid_counts(*(ssid_context[cmd][1] for cmd in limits),
                                                   association_resolved,int(at[ASSOCIATION])))
            elif not extra_focus:
                fields["_ap_ssid_counts"]=None
            # Both counted reports must come from this SSH session, and
            # agree on a locally served AP. A peer's inventory or a slot
            # label is not sufficient for exporting this endpoint's settings.
            fields["_wlc_backup_proof"] = None
            key = getattr(session, "host_key_fingerprint", None)
            if once or terminal or gated or failed_transport or storage_failed or lost or retry_pending or extra_focus or not key:
                wlc_backup_sources.clear()
                wlc_backup_deadline = None
            else:
                changed = False
                for command in (INVENTORY, ACTIVE):
                    if command not in started_mono:
                        continue
                    changed = True
                    outcome = outcomes[command]
                    if outcome.get("status") == "parsed":
                        wlc_backup_sources[command] = (
                            started_mono[command], readings[command], outcome.get("diagnostics"))
                    else:
                        wlc_backup_sources.pop(command, None)
                if changed:
                    wlc_backup_deadline = None
                    inventory, active = (wlc_backup_sources.get(command) for command in (INVENTORY, ACTIVE))
                    if inventory and active:
                        frame = OwnerFrame(request_token, int(inventory[0]), int(active[0]),
                                           inventory[1], active[1], inventory[2], active[2])
                        evidence = prepare_area_loss_frame(frame, int(time.monotonic()))
                        if evidence is not None and evidence is not OWNER_FRAME_BUSY:
                            rows, service_aps, _ = evidence
                            if any(row.get("switch_ip") == profile.host and row["mac"] in service_aps
                                   for row in rows):
                                wlc_backup_deadline = min(inventory[0] + 660, active[0] + 150)
                if wlc_backup_deadline is not None:
                    fields["_wlc_backup_proof"] = (request_token, key, wlc_backup_deadline, wlc_backup_connection)
            # The first receipt comes only from the current round's accepted result,
            # even when a later command closes the transport. Not cached `times`.
            parsed_current={item["command"] for item in attempted if item.get("status")=="parsed"}
            current_result_at=max((stamp for command,stamp in at.items() if command!=MEMORY and command in parsed_current),default=None)
            if attempted:
                fields["_startup_marker_token"]=request_token
                fields["_startup_round_result"]="storage_error" if storage_failed else "accepted" if current_result_at is not None else "first_result_unconfirmed"
                if not storage_failed and current_result_at is not None:fields["_startup_first_at"]=current_result_at
            if terminal:
                if not once:
                    history.ap_inventory_changes.reset()
                    history.ap_down_duration.reset()
                self._finish_focus_if_unsafe(profile.id,stopped,cpu,terminal=True)
                fields["connection"] = "SSH 인증 성공 · 연결 종료"
                transport_lost = bool(lost) or any(r.get("retryable_disconnect", False) for r in attempted)
                fields["retryable_disconnect"] = not storage_failed and (recover_isolated_wire or transport_lost)
                fields["last_transport_failure_at"] = time.time() if transport_lost and not storage_failed and not once else None
                return fields
            self._update_clients(profile.id, stopped, wireless, client_index, any(
                r["command"] == ASSOCIATION and r["status"] != "budget_deferred" for r in attempted))
            self._publish(profile.id, stopped, **fields)
            if role == "mm" and not once:
                if self._mm_after_base(profile, session, stopped, history, sources, cpu, deadline,
                                       routine=not (extra_focus or retry_pending or slow_link)):
                    return {"retryable_disconnect": True, "status": "MM 선택 조회 후 재연결",
                            "connection": "연결 종료", "cli": "기본 조회 완료 · 선택 명령 통신 실패"}
                sources = [*sources, *(dict(src) for src in history.mm.records.values())]
            remaining = max(0, deadline - time.monotonic())
            with self._changed:
                slot = self._slots.get(profile.id)
                managed = slot is not None and slot.stopped is stopped
                if managed:
                    required = (CPU, RADIO) if wireless else (CPU,)
                    good_round = not gated and all(
                        cmd in at and outcomes[cmd]["status"] == "parsed" for cmd in required)
                    slot.observe_recovery(good_round, time.monotonic(), self._interval)
                    slot.poll_inflight=False
                    while not stopped.is_set() and not self._poll_retry_pending(profile.id, stopped):
                        focus_anchor = max(now, *(history.last_regular_start.get(command,now)
                                                  for command in (CPU,RADIO)))
                        planned = focus_deadline(deadline, focus_anchor, quiet_from, self._interval,
                                                 self._focus_until_locked(slot))
                        mono = time.monotonic()
                        remaining = planned - mono
                        if remaining <= 0:
                            break
                        current = self._states.get(profile.id)
                        if current is not None:
                            wall_deadline = time.time() + remaining
                            if abs(wall_deadline - (current.get("next_poll_at") or 0)) > .2:
                                self._states[profile.id] = dict(current, next_poll_at=wall_deadline)
                        slot.scheduled_until = planned
                        wall_before = time.time()
                        self._changed.wait(timeout=remaining)
                        wall_jump = (time.time() - wall_before) - max(remaining, 0.0)
                        if not stopped.is_set() and wall_jump >= 30.0:
                            slot.scheduled_until = 0
                            return {
                                "retryable_disconnect": True,
                                "status": "절전 복귀 재연결",
                                "connection": "세션 재초기화",
                                "cli": "PC 절전·잠금 복귀 감지 · SSH 재접속 중",
                            }
                    slot.scheduled_until = 0
                    if slot.poll_progress is not None:
                        slot.poll_progress = time.monotonic()
            if not managed:
                wall_before = time.time()
                stopped.wait(remaining)
                wall_jump = (time.time() - wall_before) - max(remaining, 0.0)
                if not stopped.is_set() and wall_jump >= 30.0:
                    return {
                        "retryable_disconnect": True,
                        "status": "절전 복귀 재연결",
                        "connection": "세션 재초기화",
                        "cli": "PC 절전·잠금 복귀 감지 · SSH 재접속 중",
                    }
            # A regular deadline can cross into KST quiet hours. Re-evaluate
            # before collecting so a queued manual refresh cannot undo it.
            if not once and (quiet_factor := self._collection_factor()) > 1:
                quiet_interval = quiet_factor * self._interval
                quiet_deadline = now + quiet_interval
                delay = quiet_deadline - time.monotonic()
                if delay > 0 and not stopped.is_set():
                    quiet_poll = time.time() + delay
                    # Reproject existing assignments at the new cadence.
                    factor, interval = quiet_factor, quiet_interval
                    slots = display_slots(quiet_deadline)
                    projected = []
                    for src in sources:
                        name = src["command"]
                        updated = dict(src)
                        projected.append(updated)
                        if src.get("next_due_at") is None:
                            continue
                        next_at = max(src["next_due_at"], quiet_poll)
                        if name in PERIODS or name == MEMORY:
                            updated["period_seconds"] = reported_period(name)
                            next_at = max(next_at, quiet_poll + (slots[name] - quiet_deadline))
                        scheduled = policy_display_due(src, next_poll, next_at)
                        updated.update(next_due_at=next_at, scheduled_at=scheduled)
                        if name in history.mm.records:
                            history.mm.records[name].update(next_due_at=next_at, scheduled_at=scheduled)
                        elif name in history.display_due:
                            history.display_due[name] = scheduled
                    if wireless and hasattr(self.diagnostics, "reschedule_desktop"):
                        self.diagnostics.reschedule_desktop(profile.id, session, projected)
                    self._publish(profile.id, stopped, next_poll_at=quiet_poll, sources=projected)
                    stopped.wait(delay)
        return {}
