"""In-memory observations for the local user's native device window."""
from collections import Counter, defaultdict
from concurrent.futures import Future
from dataclasses import dataclass, field, replace
from contextlib import contextmanager, nullcontext
from datetime import datetime
import secrets
import logging
from collections import deque
from types import MappingProxyType
from threading import BoundedSemaphore, Condition, Event, Lock, Thread
import time

import paramiko

from .aos8 import merge_association_tables
from .cli_response import PARSE_REASON_LABELS, WARNING_REASON_LABELS, sanitize_diagnostics
from .collector import HostKeyUnapproved
from .controller_identity import lookup_hostname
from .collection_owner import CollectionBusy, local_collection_lease
from .device_profiles import DevicePromptUnavailable, DeviceShellDisconnected, DeviceShellUnavailable, HostKeyMismatch, open_session
from .controller_resources import MEMORY
from .diagnostic import COMMANDS, LOCAL_DETAIL, LOCAL_MEMORY_POLL, collect_readings
from .internal_diagnostics import record_suppressed_exception
from .local_capture import CaptureStore
from .ssh_shell import SSH_ALGORITHM_INCOMPATIBLE, is_ssh_algorithm_incompatible
from .worker import BACKOFF
from .hang_roles import RoleHeld


DEFAULT_MAX_CONCURRENT_LOGINS = 4
DEFAULT_MAX_CONCURRENT_POLLS = 4
DEFAULT_MAX_SESSIONS = 64
MIN_ROUND_COOLDOWN = 15
RECOVERY_DRAIN_RECHECKS = (1, 2, 4)


CPU, RADIO, ACTIVE, INVENTORY, ASSOCIATION, BSS = (entry[0] for entry in COMMANDS)
# Number of base intervals between monitoring polls.
MEMORY_INTERVAL = 180
PERIODS = {CPU: 1, RADIO: 1, ACTIVE: 2, INVENTORY: 10, ASSOCIATION: 5, BSS: 5}
SOURCE_LABELS = {CPU: "CPU", RADIO: "Radio", ACTIVE: "활성 AP", INVENTORY: "AP 목록",
                 ASSOCIATION: "단말", BSS: "SSID / BSSID"}
def local_period_seconds(command, base):
    """Target interval shared by the desktop scheduler and settings read model."""
    return MEMORY_INTERVAL if command == MEMORY else PERIODS[command] * base


def local_period_plan(base, *, core_only=False):
    if type(base) is not int or not 60 <= base <= 600:
        raise ValueError("수집 주기는 60~600초 사이의 정수로 입력하세요.")
    order = (CPU, RADIO, ACTIVE, ASSOCIATION, BSS, INVENTORY)
    if not core_only:
        order += (MEMORY,)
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


def _association_counts(rows):
    # Retain only counts from this controller's complete association response.
    active, conflicts = merge_association_tables([rows])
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


@dataclass
class _ObservationHistory:
    values: dict = field(default_factory=dict)
    times: dict = field(default_factory=dict)
    complete_times: dict = field(default_factory=dict)
    attempts: dict = field(default_factory=dict)
    outcomes: dict = field(default_factory=dict)
    diagnostics: dict = field(default_factory=dict)
    partial: set = field(default_factory=set)
    inventory_at_active: set = field(default_factory=set)
    bsses_at_association: set = field(default_factory=set)


def _observation_status(outcomes, cpu, transport_failed):
    if transport_failed:
        return "관측 중단 · CLI 통신 실패"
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


@dataclass
class _Slot:
    pending: tuple | None = None
    active_host: str | None = None
    active_token: str | None = None
    stopped: Event = field(default_factory=Event)
    session: object = None
    retry_poll: bool = False
    last_retry_poll: float | None = None
    poll_progress: float | None = None
    scheduled_until: float = 0
    waiting_for_capacity: bool = False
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
        self.stopped.set()
        if self.session is not None:
            cancel = getattr(self.session, "cancel", None)
            if cancel is not None:
                cancel()
        if self.pending is not None:
            if not self.pending[9].done():
                self.pending[9].set_result("cancelled")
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
        role_gate=None,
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
        self.role_gate = role_gate
        self._role_recheck_lock = Lock()
        self._role_rechecks = {}
        self._continuous_requests = set()
        # Injected sessions are fixtures; the shipped live factory always uses
        # the shared machine guard unless an explicit test lease is injected.
        self._owner_factory = owner_factory if owner_factory is not None else (
            local_collection_lease if session_factory is open_session else nullcontext)
        self._owner = None
        self._owner_failed = False
        self._interval = interval
        self.captures = captures if captures is not None else CaptureStore()
        self._lock = Lock()
        self._changed = Condition(self._lock)
        self._max_concurrent_logins = max_concurrent_logins
        self._max_concurrent_polls = max_concurrent_polls
        self._max_sessions = max_sessions
        self._login_semaphore = BoundedSemaphore(max_concurrent_logins)
        self._poll_semaphore = BoundedSemaphore(max_concurrent_polls)
        self._login_busy = False
        self._login_inflight = 0
        self._login_verified_generation = None
        self._login_blocked = False
        self._login_generation = 0
        self.on_connection_result = None
        self._slots = {}
        self._isolated_slots = {}
        self._states = {}
        self._histories = {}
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

    def start(self, profile, password, *, once=False, probe=False, capture=None, detail=None, isolated_account=False):
        if ((detail is not None and (capture is None or getattr(capture, "passive", False)))
                or (capture is not None and (not once or probe or getattr(capture, "passive", False)))):
            raise ValueError("정밀 진단은 명시적인 단일 수집에서만 사용할 수 있습니다.")
        superseded_token = None
        stale_isolated = None
        with self._lock:
            if self._closed:
                raise RuntimeError("장비 모니터가 종료되었습니다.")
            other = [slot for key, slot in self._slots.items() if key != profile.id]
            if any(slot.active_host == profile.host or
                    (slot.pending and slot.pending[0].host == profile.host) for slot in other):
                raise ValueError("같은 관리 IP의 연결 작업이 진행 중입니다.")
            if self._owner_failed:
                raise CollectionBusy("previous SSH close was not confirmed", reason="close_unconfirmed")
            slot = self._slots.get(profile.id)
            if slot is None and len(self._slots) >= self._max_sessions:
                raise CollectionBusy("maximum concurrent device sessions reached", reason="session_limit")
            if self._owner is None:
                lease = self._owner_factory()
                lease.__enter__()
                self._owner = lease
            if self.diagnostics is not None and not probe:
                try:
                    self.diagnostics.open_writer(profile)
                except Exception:
                    self._release_idle_owner()
                    raise
            isolated_entry = self._isolated_slots.pop(profile.id, None)
            if isolated_entry is not None:
                stale_isolated = isolated_entry.get("session")
            previous = self._states.get(profile.id)
            initial = _initial(profile)
            before=(previous or {}).get("profile")
            same_target=before is not None and all(getattr(before,k)==getattr(profile,k)
                                                  for k in ("id","host","fingerprint","known_hosts"))
            if previous and same_target and previous.get("observed_at") is not None:
                initial.update(tables=previous["tables"], row_filter_keys=previous["row_filter_keys"],
                               observed_at=previous["observed_at"], stale=True,
                               observation="이전 관측 · 새 수집 대기")
            self._states[profile.id] = dict(initial, running=True, status="연결 중", connection="연결 중",
                                            isolated=False, isolation_reason=None, error_code=None)
            if not once and not probe:
                self._continuous_requests.add((profile.id,profile.host))
            login = Future()
            request_token = secrets.token_hex(16)
            request = (profile, password, once, probe, self._login_generation, capture, detail, request_token, stale_isolated, login, isolated_account)
            if slot is not None:
                superseded_token = slot.active_token
                slot.cancel()
                slot.recovery_attempts = 0
                slot.pending = request
                self._changed.notify_all()
            else:
                slot = _Slot(pending=request)
                self._slots[profile.id] = slot
                try:
                    Thread(target=self._serve, args=(profile.id, slot), daemon=True, name="AWQM-device").start()
                except BaseException:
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
            raise ValueError("AP 행 탐지 파일럿이 꺼져 있습니다.")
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
        if not self._slots and self._owner is not None:
            if self._owner_failed or self._isolated_slots:
                if self._closed and self.diagnostics is not None:
                    try:
                        self.diagnostics.close_writer()
                    except Exception as exc:
                        record_suppressed_exception("device_monitor.close_writer_isolated", exc)
                        self._owner_failed = True
                return
            try:
                if self.diagnostics is not None:
                    self.diagnostics.close_writer()
                self._owner.__exit__(None, None, None)
                self._owner = None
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

    def _tray_metadata_locked(self, ids):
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
            raw_sources = state.get("sources") or ()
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

    def tray_state(self, ids, *, blocking=True):
        """Copy lightweight device metadata and ownership under a single lock acquisition."""
        if not self._lock.acquire(blocking=blocking):
            return None
        try:
            return {
                "devices": self._tray_metadata_locked(tuple(ids)),
                "ownership": self._ownership_state_locked(),
                "interval": self._interval,
                "closed": self._closed,
            }
        finally:
            self._lock.release()

    def state(self, id):
        with self._lock:
            state = self._states.get(id, _initial()).copy()
        at = state["observed_at"]
        if at is not None and time.time() - at > 2 * self._interval + 30:
            state["stale"] = True
        return state

    def _stop_locked(self, id):
        token = None
        slot = self._slots.get(id)
        recovering = slot is not None and slot.recovery_due is not None
        if slot is not None:
            token = slot.active_token
            slot.cancel()
            self._changed.notify_all()
        state = self._states.get(id)
        if state and (state["running"] or recovering):
            self._states[id] = dict(state, status="중지됨", running=False,
                connection="연결 중단", retry_at=None, next_poll_at=None, current_command=None,
                stale=state["observed_at"] is not None)
        return token

    def request_poll(self, id):
        """Coalesce explicit retry for one already connected local WLC."""
        with self._changed:
            slot = self._slots.get(id)
            state = self._states.get(id, {})
            if (slot is None or slot.session is None or slot.stopped.is_set() or
                    state.get("retry_at") is not None or not state.get("running")):
                return None
            if state.get("current_command") is not None or slot.retry_poll:
                return "collecting"  # observe the existing command/queued retry
            now = time.monotonic()
            if slot.last_retry_poll is not None and now-slot.last_retry_poll < 60:
                return "scheduled"  # do not accelerate repeatedly
            slot.retry_poll = True
            slot.last_retry_poll = now
            self._changed.notify_all()
            return "requested"

    def _poll_retry_pending(self, id, stopped):
        slot = self._slots.get(id)
        return slot is not None and slot.stopped is stopped and slot.retry_poll

    def stop(self, id):
        with self._lock:
            self._continuous_requests = {v for v in self._continuous_requests if v[0] != id}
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
            for id in tuple(self._slots):
                cancelled.append((id, self._stop_locked(id)))
        if self.captures is not None:
            for id, token in cancelled:
                self.captures.cancel_owner_runs(id, token)

    def forget(self, id):
        stale_isolated = None
        with self._lock:
            self._stop_locked(id)
            isolated_entry = self._isolated_slots.pop(id, None)
            if isolated_entry is not None:
                stale_isolated = isolated_entry.get("session")
            self._states.pop(id, None)
            self._histories.pop(id, None)
            if stale_isolated is None:
                self._release_idle_owner()
        if stale_isolated is not None:
            try:
                stale_isolated.close()
            except Exception as exc:
                record_suppressed_exception("device_monitor.forget_isolated_close", exc)
            with self._lock:
                self._release_idle_owner()
        if self.captures is not None:
            self.captures.invalidate_owner(id)

    def close(self):
        isolated_sessions = []
        with self._lock:
            self._closed = True
            self._histories.clear()
            for id in tuple(self._slots):
                self._stop_locked(id)
            for entry in self._isolated_slots.values():
                sess = entry.get("session")
                if sess is not None:
                    isolated_sessions.append(sess)
                    entry["session"] = None
            self._changed.notify_all()
        for sess in isolated_sessions:
            try:
                sess.close()
            except Exception as exc:
                record_suppressed_exception("device_monitor.close_isolated_on_exit", exc)
        if self.captures is not None:
            self.captures.close()
        if self.diagnostics is not None:
            with self._changed:
                self._changed.wait_for(lambda: not self._slots)
                if self._isolated_slots and not self._owner_failed:
                    try:
                        self.diagnostics.close_writer()
                    except Exception as exc:
                        record_suppressed_exception("device_monitor.close_writer_on_exit", exc)
                        self._owner_failed = True
                if self._owner_failed:
                    raise RuntimeError("수집 또는 저장소 종료 확인 실패")

    def _publish(self, id, stopped, **fields):
        with self._lock:
            if not stopped.is_set():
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
        if slot.recovery_due is None:
            return
        self._changed.wait_for(lambda: slot.recovery_due is None or self._closed,
                               max(0, slot.recovery_due - time.monotonic()))
        if slot.recovery_due is None or self._closed:
            return
        def superseded():
            return slot.recovery_due is None or self._closed or slot.pending is not None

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
            if len(self._slots) == 1:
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
        slot.pending = (*request[:7], secrets.token_hex(16), None, request[9], request[10])
        self._states[dev_id] = dict(self._states[dev_id], running=True, status="수집 워커 재시작 중")
        self._record_recovery("COLLECTION_RECOVERY_STARTED", slot)

    def reset_login_block(self):
        """Re-enable new login requests after the operator explicitly retries."""
        with self._changed:
            if self._login_blocked:
                self._login_blocked = False
                self._login_generation += 1
                self._login_verified_generation = None
                self._changed.notify_all()

    def begin_login_verification(self):
        """Require Stage 1 serial AAA verification before bounded parallel logins."""
        with self._changed:
            if self._login_blocked:
                self._login_blocked = False
                self._login_generation += 1
            self._login_verified_generation = None
            self._changed.notify_all()

    def _login_disallowed(self, generation):
        return self._login_blocked or generation != self._login_generation

    def _connect(self, profile, password, stopped, generation, isolated_account=False, *, role_keys=None):
        stage_serial = False
        with self._changed:
            while True:
                if stopped.is_set():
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
            if role_keys is not None and self._factory is open_session:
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
                        status="SSH 종료 확인 실패",
                        connection="세션 격리 · 재시도 또는 AWQM 종료로 정리",
                        cli="장비 격리됨 · 다른 WLC 수집 유지",
                        retry_at=None,
                        next_poll_at=None,
                        current_command=None,
                        stale=self._states[id]["observed_at"] is not None,
                    )
        finally:
            with self._lock:
                slot.session = None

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
                slot.active_token = request[7]
                stopped = slot.stopped = Event()
                slot.retry_poll = False
                slot.last_retry_poll = None
                slot.scheduled_until = 0
                slot.waiting_for_capacity = False
                slot.healthy_since = None
                slot.healthy_rounds = 0
            try:
                self._monitor_request(slot, stopped, *request)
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
                self._resume_stalled_locked(id, slot, request)
            del request

    def _monitor_request(self, slot, stopped, profile, password, once, probe, generation, capture, detail, request_token, stale_isolated, login, isolated_account=False):
        id = profile.id
        if stale_isolated is not None:
            try:
                stale_isolated.close()
            except Exception as exc:
                record_suppressed_exception("device_monitor.isolated_retry_close", exc)
        failures = 0
        history = _ObservationHistory()
        verified_key = None

        def report(result):
            if not login.done():
                login.set_result("cancelled" if stopped.is_set() else result)
            elif self.on_connection_result is not None and not stopped.is_set():
                self.on_connection_result(id, result)

        while not stopped.is_set():
            session, retry, ticket = None, False, None
            result, final = "failed", {}
            try:
                if self.diagnostics is not None and not probe:
                    self.diagnostics.check_ready()
                ticket = self.role_gate.prepare(id, profile.host) if self.role_gate is not None else None
                target = profile
                if ticket is not None and len(ticket.keys) == 1:
                    # Pin the exact saved key before Paramiko can transmit the password.
                    target = replace(profile, fingerprint=ticket.keys[0])
                if ticket is not None:
                    session = self._connect(target,password,stopped,generation,isolated_account,role_keys=ticket.keys)
                elif isolated_account:
                    session = self._connect(target,password,stopped,generation,True)
                else:
                    session = self._connect(target,password,stopped,generation)
                if ticket is not None:
                    session = self.role_gate.admit(session, ticket)
                with self._lock:
                    slot.session = session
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
                            if verified_key is None:
                                history.outcomes.clear()
                                history.diagnostics.clear()
                        else:
                            if cached is not None:
                                identity_changed = True
                            history = _ObservationHistory()
                            self._histories[id] = (identity, history)
                if identity_changed and self.captures is not None:
                    self.captures.invalidate_owner(id)
                verified_key = key
                hostname, name_status = lookup_hostname(session)
                self._publish(id, stopped, hostname=hostname, hostname_status=name_status,
                              hostname_checked_at=time.time() if hostname else None,
                              host_key_fingerprint=key)
                if name_status == "transport_error":
                    retry = True
                    final = dict(status="호스트네임 조회 중 CLI 연결 종료", connection="SSH 인증 성공 · 연결 종료",
                                 cli="CLI 열림 · 호스트네임 응답 미수신")
                elif name_status == "stream_error":
                    final = dict(status="호스트네임 응답 처리 실패", connection="SSH 인증 성공 · 연결 종료",
                                 cli="호스트네임 응답을 읽을 수 없어 CLI 종료")
                elif probe:
                    result = "success"
                    final = dict(status="연결 성공", connection="SSH 인증 성공 · 연결 종료", cli="수집 대기")
                else:
                    result = "success"
                    self._publish(id, stopped, status="조회 중", connection="SSH 인증 성공", cli="조회 중", retry_at=None)
                    report(result)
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
                final = dict(status="장비 역할 확인 필요", connection="수집 보류", cli="미실행",
                             device_role=exc.role, role_reason=exc.reason)
            except _LoginBlocked:
                result = "auth_blocked"
                final = dict(status="공통 계정 확인 대기", connection="인증 보류", cli="미실행")
            except Exception as exc:
                if self.diagnostics is not None and not probe and self.diagnostics.status()["storage_error"]:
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
                    retry = isinstance(
                        exc, (DeviceShellDisconnected, DevicePromptUnavailable, DeviceShellUnavailable)
                    ) or (result == "unreachable" and _temporary_connection_failure(exc))
                else:
                    final = dict(status="조회 실패", connection="SSH 인증 성공 · 연결 종료", cli="조회 처리 실패")
            finally:
                with self._lock:
                    slot.poll_progress = None
                    slot.healthy_since = None
                    slot.healthy_rounds = 0
                if session is not None:
                    self._close_session(id, slot, session)
                    if self.diagnostics is not None:
                        self.diagnostics.disconnect(id, session)

            if stopped.is_set():
                with self._lock:
                    isolated = id in self._isolated_slots
                if isolated and not login.done():
                    login.set_result("close_failed")
                break
            final.update(next_poll_at=None, current_command=None, retry_at=None)
            if result in ("key_changed", "auth_failed", "auth_blocked"):
                final.update(hostname=None, hostname_checked_at=None, host_key_fingerprint=None,
                             hostname_status="unavailable")
            if result == "key_changed":
                if self.role_gate is not None:
                    self.role_gate.reject_key(id, profile.host, ticket.epoch if ticket else None)
                with self._lock:
                    self._histories.pop(id, None)
                if self.captures is not None:
                    self.captures.invalidate_owner(id)
                final = _initial(profile) | final
            elif self.state(id)["observed_at"] is not None and result != "success":
                final["stale"] = True
            if not retry or once or probe:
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
        was_memory_enabled = None

        def command_started(command):
            history.attempts[command] = time.time()
            started_mono[command] = time.monotonic()
            self._publish(profile.id, stopped, current_command=command, next_poll_at=None)

        while not stopped.is_set():
            if self.diagnostics is not None:
                self.diagnostics.check_ready()
            with self._changed:
                if self._poll_retry_pending(profile.id, stopped):
                    self._slots[profile.id].retry_poll = False
                    # An explicit retry only brings due ordinary commands forward.
                    # Permission-denied/unsupported, existing memory policy and CPU
                    # protection are enforced in the unchanged collection path.
                    for cmd in PERIODS:
                        due.pop(cmd, None)
            now = time.monotonic()
            commands = tuple(entry for entry in COMMANDS if entry[0] == CPU or (
                now >= due.get(entry[0], 0) and
                outcomes.get(entry[0], {}).get("status") not in ("permission_denied", "unsupported")))
            memory_policy_error = False
            try:
                memory_enabled = self._memory_policy is None or self._memory_policy(profile) is True
            except (OSError,RuntimeError,ValueError) as exc:
                record_suppressed_exception("device_monitor.memory_policy",exc)
                memory_enabled,memory_policy_error=False,True
            if memory_enabled and was_memory_enabled is False:
                due.pop(MEMORY,None)
                outcomes.pop(MEMORY,None)
            was_memory_enabled = memory_enabled
            memory_due = memory_enabled and now >= due.get(MEMORY,0) and outcomes.get(MEMORY,{}).get(
                "status") not in ("permission_denied","unsupported")
            if memory_due:
                # Reserve legacy AP/Radio capacity first; a deferred memory
                # command stays due and can use the next eligible round.
                commands = (*commands,LOCAL_MEMORY_POLL)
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
            try:
                readings, at, attempted = collect_readings(
                    session, commands=commands, continue_on_denied=True,
                    stopped=stopped, on_command_start=command_started,
                    capture=round_capture, detail=detail,
                )
            except BaseException:
                if recent_run is not None and self.captures is not None:
                    self.captures.cancel_run(recent_run)
                raise
            finally:
                self._release_poll_slot()
            if stopped.is_set():
                if recent_run is not None and self.captures is not None:
                    self.captures.cancel_run(recent_run)
                break
            diagnostic_readings = readings.copy() if self.diagnostics is not None else None
            if ASSOCIATION in readings:
                readings[ASSOCIATION] = _association_counts(readings[ASSOCIATION])
            for result in attempted:
                name = result["command"]
                if name == "remaining":
                    continue
                if name in PERIODS:
                    due[name] = now + local_period_seconds(name, self._interval)
                if name == MEMORY and result["status"] != "budget_deferred" and name in started_mono:
                    due[name] = started_mono[name] + local_period_seconds(name, self._interval)
                outcomes[name] = result
                if name in LOCAL_DETAIL:
                    # Detail observations exist only inside the in-memory local viewer.
                    if result["status"] == "parsed":
                        history.complete_times[name] = at[name]
                    continue
                if result["status"] == "parsed":
                    history.partial.discard(name)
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
            gated = cpu is None or cpu >= 70
            failed_transport = any(r["status"] == "transport_error" for r in attempted)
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
            labels = {**SOURCE_LABELS,MEMORY:"메모리"}
            if detail is not None:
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
                sources.append(dict(command=cmd, label=label, status=status, rows=outcome.get("rows"),
                                    run_id=outcome.get("run_id"),
                                    reason_code=reason_code, diagnostics=diag,
                                    last_success_at=history.complete_times.get(cmd), last_attempt_at=history.attempts.get(cmd),
                                    next_due_at=None))
            if recent_run is not None and self.captures is not None:
                if stopped.is_set():
                    self.captures.cancel_run(recent_run)
                    break
                try:
                    self.captures.publish_recent(recent_run, is_cancelled=stopped.is_set)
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
            interval = self._interval
            pre_deadline = max(quiet_from + min(MIN_ROUND_COOLDOWN, interval), now + interval)
            command_schedule = {}
            for cmd in PERIODS:
                if outcomes.get(cmd, {}).get("status") not in ("permission_denied", "unsupported"):
                    cmd_due = max(pre_deadline, due.get(cmd, pre_deadline))
                    next_at = int(pre_wall + max(0.0, cmd_due - quiet_from)) if not terminal else None
                else:
                    next_at = None
                command_schedule[cmd] = {"interval": local_period_seconds(cmd, self._interval), "next_due_at": next_at}
            storage_failed = lost = False
            if self.diagnostics is not None:
                try:
                    lost, last_reply = self.diagnostics.accept(
                        profile.id, session, diagnostic_readings, at, attempted, sources, self.captures,
                        identity_epoch, started=now, stopped=stopped, supplemental=not (once or failed_transport or gated),
                        schedule=command_schedule, attempts=dict(history.attempts), visible_outcomes=visible_outcomes)
                    if last_reply is not None:
                        quiet_from = max(quiet_from, last_reply)
                except RuntimeError:
                    if not self.diagnostics.status()["storage_error"]:
                        raise
                    # Retain the completed, memory-only command tables and source diagnostics.
                    # They cannot be published as durable Radio history or current quality.
                    storage_failed = True
                if storage_failed or lost:
                    terminal = True
                    cli = "진단 저장 실패 · 수집 중지" if storage_failed else "기본 조회 완료 · 추가 진단 중 연결 종료"
            next_poll = None
            if not terminal:
                published_at, wall = time.monotonic(), time.time()
                interval = self._interval
                deadline = max(published_at, quiet_from + min(MIN_ROUND_COOLDOWN, interval),
                               now + interval)
                next_poll = wall + (deadline - published_at)
                for source in sources:
                    command = source["command"]
                    if visible_outcomes.get(command, {}).get("status") not in ("disabled","configuration_unavailable","permission_denied","unsupported"):
                        source["next_due_at"] = wall + (max(deadline, due.get(command, deadline)) - published_at)
            observation = ("진단 저장 실패 · 메모리 관측" if storage_failed else
                           _observation_status(visible_outcomes, cpu, failed_transport))
            fields = dict(status=cli, cli=cli, observed_at=observed_at,
                          cpu=cpu if (cpu is not None and not failed_transport) else None,
                          memory=memory_state,
                          stale=(storage_failed or failed_transport or not at) and observed_at is not None,
                          observation=observation, current_command=None, next_poll_at=next_poll, sources=sources,
                          tables=tables, row_filter_keys=row_filter_keys)
            if terminal:
                fields["connection"] = "SSH 인증 성공 · 연결 종료"
                fields["retryable_disconnect"] = not storage_failed and (
                    bool(lost) or any(r.get("retryable_disconnect", False) for r in attempted))
                return fields
            self._publish(profile.id, stopped, **fields)
            remaining = max(0, deadline - time.monotonic())
            with self._changed:
                slot = self._slots.get(profile.id)
                managed = slot is not None and slot.stopped is stopped
                if managed:
                    good_round = (not gated and CPU in at and RADIO in at and
                                  all(outcomes[command]["status"] == "parsed" for command in (CPU, RADIO)))
                    slot.observe_recovery(good_round, time.monotonic(), self._interval)
                    slot.scheduled_until = deadline
                    self._changed.wait_for(lambda: stopped.is_set() or self._poll_retry_pending(profile.id, stopped),
                                           timeout=remaining)
                    slot.scheduled_until = 0
                    if slot.poll_progress is not None:
                        slot.poll_progress = time.monotonic()
            if not managed:
                stopped.wait(remaining)
        return {}
