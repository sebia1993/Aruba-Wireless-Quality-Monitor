"""Capability-scoped current-user device settings and observations for the local browser."""
from collections import deque
from concurrent.futures import FIRST_COMPLETED, wait as wait_futures
from dataclasses import dataclass, field, replace
from hashlib import sha256
import hmac
import json
import re
import secrets
import sqlite3
from threading import Event, RLock, Thread
import time
from time import monotonic as _backup_clock

from .cli_response import PARSE_REASON_LABELS, sanitize_diagnostics
from . import __version__
from .collection_owner import CollectionBusy
from .device_monitor import DeviceMonitor, local_period_plan, projected_row_count, _PREFLIGHT_PAGING, _PREFLIGHT_STATUS
from .diagnostic_exports import ExportDenied
from .device_profiles import Profiles
from .diagnostic_exports import ExportDenied
from .internal_diagnostics import record_suppressed_exception
from .retention import RawHistoryChoice
from .registration_preview import (RegistrationPreviewReceipts, RegistrationPreviewSequence,
                                   inspect_unregistered_connection)
from .local_observation_filters import (all_filters, filter_capabilities, row_items, select_observation_rows,
                                        validate_observation_filters)
from .local_capture import CaptureStore, SNAPSHOT_ID, VIEW_KEY
from .portable_settings_backup import MAX_BACKUP_BYTES
from .service_config import ID, core_only_enabled
from .scheduler import stagger_offsets
from .tray_status import LocalTraySnapshot

PAGE_SIZE = 100
_START_STAGGER_STEP_SECONDS = 0.5
_START_STAGGER_WINDOW_SECONDS = 4
TABLES = ("장비", "AP", "Radio", "SSID / BSSID", "명령 결과")
SEARCH_FIELDS = {"AP": (0, 1, 2), "Radio": (0,), "SSID / BSSID": (0, 1, 2)}
MAC_QUERY = re.compile(r"(?:[0-9a-f]{12}|(?:[0-9a-f]{2}:){5}[0-9a-f]{2}|(?:[0-9a-f]{2}-){5}[0-9a-f]{2}|(?:[0-9a-f]{4}\.){2}[0-9a-f]{4})", re.I)


def _mac(value):
    return re.sub(r"[:.\-]", "", value).casefold() if MAC_QUERY.fullmatch(value) else None


def _search_rows(states, names, table, query):
    """Search only displayed identifiers from existing observations, not raw CLI or credentials.

    Preserve the individual WLC claims and their observation timestamps. This is
    not a reconciled physical inventory and never proves AP Down or recovery.
    """
    headers, matches, origins = (), [], {}
    folded, mac = query.casefold(), _mac(query)
    for slot, state in states.items():
        observed = state.get("profile")
        if observed is None:
            continue
        columns, rows = state.get("tables", {}).get(table, ((), ()))
        if columns:
            headers = columns
        host = observed.host
        source = names.get(slot) or slot
        source_match = any(folded in field.casefold() for field in (source, slot, host))
        freshness = ("갱신 지연 / 이전 관측" if state.get("stale") else
                     (state.get("observation") or "수집 중") if state.get("running") else "수집 중 아님")
        origins[slot] = (source, host, freshness)
        for item in row_items(slot, state, rows, table):
            row = item[1]
            identifiers = [str(row[i]) for i in SEARCH_FIELDS[table] if i < len(row)]
            bssid_match = (table == "SSID / BSSID" and len(row) > 2 and
                           mac is not None and _mac(str(row[2])) == mac)
            if source_match or bssid_match or any(folded in v.casefold() for v in identifiers):
                matches.append(item)
    return ("출처 WLC", "관측 WLC IP", "수집 상태", *headers), matches, origins
# Collection failure is not evidence of AP Down or a service outage.
FAILURES = frozenset(("SSH 키 불일치", "SSH 키 미확인", "SSH 알고리즘 불일치", "SSH 종료 확인 실패",
                      "인증 실패", "CLI 열기 실패", "설정 확인 필요", "SSH 연결 실패",
                      "조회 실패", "CLI 통신 실패",
                      "호스트네임 조회 중 CLI 연결 종료", "호스트네임 응답 처리 실패"))


@dataclass
class _LoginBatch:
    remaining: deque
    probe: bool
    current: str = ""
    verified: bool = False
    active: dict = field(default_factory=dict)
    exception_ids: set = field(default_factory=set)
    max_parallel: int = 4
    start_offsets: dict = field(default_factory=dict)
    epoch: float = 0.0
    preflight: bool = False
    retired: set = field(default_factory=set)
    registration: bool = False
    selected: bool = False
    review_guards: dict = field(default_factory=dict)
    review_revision: int | None = None
    registration_authorized: object = None
    collection_scope: dict | None = None
    startup: object = None
    identities: dict = field(default_factory=dict)


class DeviceWeb:
    """Share one profile store and monitor across all tabs of the desktop process."""
    def __init__(self, profiles=None, monitor=None, *, ap_detail=None, core_only=None):
        self.profiles = profiles if profiles is not None else Profiles()
        from .storage_locations import resolve_runtime_storage_locations
        self.storage_paths=resolve_runtime_storage_locations(self.profiles.root,owner="desktop")
        from .manual_history_raw_candidate import require_raw_candidate_startup_clear
        require_raw_candidate_startup_clear(self.storage_paths.state)
        self.core_only = core_only_enabled(self.profiles.root) if core_only is None else bool(core_only)
        from .desktop_operations import DesktopOperations
        from .local_diagnostics import LocalDiagnostics
        diagnostics = getattr(monitor, "diagnostics", None)
        if diagnostics is None:
            diagnostics = LocalDiagnostics(self.storage_paths.collection, profiles=self.profiles.list,
                                           core_only=self.core_only, startup_storage=self.storage_paths)
        elif isinstance(diagnostics, LocalDiagnostics):
            if diagnostics.storage_paths != self.storage_paths:
                raise ValueError("Desktop monitor storage selection changed; restart required")
            self.storage_paths=diagnostics.storage_paths
        if monitor is None:
            self.captures = CaptureStore()
            self.monitor = DeviceMonitor(captures=self.captures, diagnostics=diagnostics,
                                         mm_root=self.profiles.root,
                                         mm_roster_sink=getattr(self.profiles, "record_management_roster", None),
                                         mm_roster_invalidate=getattr(self.profiles, "invalidate_management_roster", None),
                                         memory_policy=getattr(self.profiles, "memory_enabled", None),
                                         wan_policy=getattr(self.profiles, "wan_slow_link", None),
                                         role_policy=getattr(self.profiles, "device_role", None))
            from .service_config import load_hang_policy
            self.monitor.registration_gate = self.make_role_gate()
            if load_hang_policy(self.profiles.root).enabled:
                self.monitor.role_gate = self.monitor.registration_gate
        else:
            self.monitor = monitor
            if isinstance(monitor, DeviceMonitor) and getattr(monitor, "_role_policy", None) is None:
                monitor._role_policy = getattr(self.profiles, "device_role", None)
            existing = getattr(monitor, "captures", None)
            self.captures = existing if isinstance(existing, CaptureStore) else CaptureStore()
        self._ap_detail = ap_detail
        if isinstance(diagnostics, LocalDiagnostics):
            diagnostics.focus_enabled = lambda slot: not (
                self.closed or self.handoff_pending or self._ap_detail or any(p.id == slot for p in self._paused_targets))
        self.operations = DesktopOperations(self, diagnostics, startup_storage=self.storage_paths)
        self._tray_disk_protection = getattr(diagnostics, "tray_disk_protection", lambda: False)
        self._tray_disk_warning=getattr(diagnostics,"tray_disk_warning",lambda:False)
        self._storage_warning_event=getattr(diagnostics,"storage_warning_event",lambda:None)
        self._last_storage_warning=None
        self._scheduled_backup_event=getattr(diagnostics,"scheduled_backup_event",lambda:None)
        self._last_scheduled_backup_event=self._scheduled_backup_event()
        self._history_storage = (diagnostics.history_storage
                                 if issubclass(type(diagnostics), LocalDiagnostics) else lambda: None)
        self.lock = RLock()
        self._registration_receipts = RegistrationPreviewReceipts()
        self._registration_precheck = RegistrationPreviewSequence(self._registration_receipts)
        from .startup_recovery import StartupRecovery
        self.startup = StartupRecovery(self)
        self._wlc_metadata_key = secrets.token_bytes(32)
        self.closed = False
        self.handoff_pending = False
        self.observation_scope_revision = 0
        sqlite_interval = self.profiles.poll_interval()
        self.interval = sqlite_interval
        from .collection_policy import CollectionPolicy, POLICY_FILE, load_collection_policy, save_collection_policy
        self._collection_policy_file = self.profiles.root / POLICY_FILE
        if self._collection_policy_file.exists():
            loaded = load_collection_policy(self.profiles.root)
            if sqlite_interval != loaded.business_interval:
                # Preserve poll_interval edits made by an older release during a rollback/re-upgrade.
                from dataclasses import replace as _replace
                ratio = loaded.offhours_ratio
                off = min(1200, max(sqlite_interval, int(round(sqlite_interval * ratio))))
                loaded = _replace(loaded, business_interval=sqlite_interval, offhours_interval=off, updated_at=int(time.time()))
                save_collection_policy(self.profiles.root, loaded)
            self.collection_policy = loaded
            self.interval = self.collection_policy.business_interval
        elif monitor is None:
            # New or upgraded Desktop runtime defaults to unified KST 08-17 60s/120s cadence,
            # preserving explicit user overrides in devices.sqlite3 if previously set.
            explicit_quiet = self.profiles.explicit_quiet_collection() if hasattr(self.profiles, "explicit_quiet_collection") else None
            diff = True if explicit_quiet is None else bool(explicit_quiet)
            self.collection_policy = CollectionPolicy(
                business_interval=self.interval,
                offhours_interval=min(1200, max(self.interval, self.interval * 2)),
                differentiated=diff,
            )
        else:
            self.collection_policy = CollectionPolicy(
                business_interval=self.interval,
                offhours_interval=min(1200, max(self.interval, self.interval * 2)),
                differentiated=bool(self.profiles.quiet_collection()),
            )
        if issubclass(type(self.monitor), DeviceMonitor):
            from .controller_maintenance import PersistentMaintenanceStore
            if getattr(self.monitor, "_maintenance_store", None) is None and monitor is None:
                self.monitor._maintenance_store = PersistentMaintenanceStore(self.profiles.root)
            if monitor is None or self._collection_policy_file.exists():
                self.monitor.configure_collection_policy(self.collection_policy)
            else:
                self.monitor.configure_quiet_collection(self.profiles.quiet_collection())
        if isinstance(diagnostics, LocalDiagnostics):
            from .collection_policy import active_base_interval
            # A quiet-hours round already scheduled before business starts
            # still has its original due time. Use one policy for both clocks.
            def restart_interval(previous_at, now):
                policy = self.collection_policy
                return max(active_base_interval(at, policy) for at in (previous_at, now))
            diagnostics._poll_interval = restart_interval
        self.raw_history_choice = RawHistoryChoice(self.profiles.root)
        try:
            self.raw_history_days = self.raw_history_choice.get()
        except (OSError, ValueError):
            self.raw_history_days = "unavailable"
        self.alerts_enabled = self.profiles.alerts_enabled()
        self.monitored = set()
        self.intervention_history_incomplete = False
        self._paused_targets = ()
        # A stopped collector can still have a published frame. An AP may
        # re-enter current review only on evidence collected after the stop.
        self._ap_review_stopped_at = {}
        self._pause_identities = {}
        self._collection_epoch = 0
        self._started_ids = set()
        self._selection_state = self._selection_token = None
        self.alert_conditions = {}
        self.alert_history = deque(maxlen=50)
        old_backup=self._backup_alert(self._last_scheduled_backup_event)
        if old_backup is not None:
            self.alert_history.appendleft(old_backup)
        self._hang_notices = deque(maxlen=32)
        if isinstance(diagnostics, LocalDiagnostics):
            diagnostics.hang_publish = self._accept_hang_notice
        self.batch = None
        self.checks = {}
        self._exception_probe = None
        self._exception_status = {}
        self.unsaved_names = set()
        self.invalid_names = set()
        self._registered_ids = tuple(p.id for p in self.profiles.list())
        self._oneshot_kinds = {}
        self.monitor.on_connection_result = self._reconnect_result
        self._ap_stop = Event()
        self._ap_thread = None
        if ap_detail is not None:
            self._ap_thread = Thread(target=self._poll_ap_background,daemon=True,name="AWQM-approved-AP-detail")
            self._ap_thread.start()
        if monitor is None:
            self.monitor.configure_interval(self.interval)

    def collection_cadence(self):
        if issubclass(type(self.monitor), DeviceMonitor):
            cadence = self.monitor.collection_cadence()
            return dict(cadence, base_seconds=self.interval)
        return {"enabled": False, "active": False, "base_seconds": self.interval,
                "effective_seconds": self.interval}

    def make_role_gate(self):
        from .hang_roles import RoleGate
        from .hang_role_scope import load_field_role_probe
        from .service_config import load_hang_policy, safe_path
        policy = load_hang_policy(self.profiles.root)
        return RoleGate(safe_path(self.profiles.root, "controller-roles.sqlite3"),
                        trusted_keys=self.profiles.trusted_role_keys,
                        probe=load_field_role_probe(self.profiles.root,allow_fallback=policy.role_probe_allow_switches_fallback),
                        allow_passive_unmapped=True,
                        allow_tofu=True)

    @property
    def ap_detail(self):
        return self._ap_detail or getattr(self.operations.diagnostics, "focus_host", None)

    @ap_detail.setter
    def ap_detail(self, host):
        self._ap_detail = host

    @property
    def has_registered_devices(self):
        # A tuple is published atomically whenever the roster changes. The UI
        # must not wait on SQLite just to choose a dashboard landing page.
        return bool(self._registered_ids)

    def request_shutdown(self):
        """Close login admission immediately, without waiting on a writer lock."""
        self._ap_stop.set()
        event = getattr(self.monitor, "shutdown_requested", None)
        if event is not None:
            event.set()

    def cancel_for_shutdown(self):
        """Run on the cleanup thread. An admitted save still owns its resources."""
        self.startup.cancel_current()
        stop = getattr(self.monitor, "stop_all", None)
        if stop is not None:
            stop()

    def close(self):
        self.startup.cancel_current()
        with self.lock:
            self.closed = True
            self.captures.close()
            self._cancel_batch()
            self._cancel_exception_probe()
            self._oneshot_kinds.clear()
        self._registration_receipts.invalidate()
        self._ap_stop.set()
        host = self.ap_detail
        if host is not None:
            host.close()
        # A reconnect callback can be waiting for this lock on the very slot
        # whose SSH transport and diagnostic writer the monitor must drain.
        try:
            return self.monitor.close()
        finally:
            try:
                self.operations.close()
            finally:
                self.profiles.forget_session()

    def _poll_ap_background(self):
        # Start independently of browser reads and leave Windows GUI responsive.
        while not self._ap_stop.wait(2):
            self.poll_ap_detail()

    def poll_ap_detail(self):
        """Run an opted-in, lease-bound local provider from a background collector."""
        with self.lock:
            host=None if self.closed or self.handoff_pending or self._paused_targets else self.ap_detail
        if host is not None:
            host.tick()

    def _accept_hang_notice(self, event):
        if not isinstance(event, dict) or event.get("kind") != "hang_suspect":
            return False
        if not self.lock.acquire(blocking=False):
            return False
        try:
            if (self.closed or self.handoff_pending or (self._paused_targets and not self.monitored) or not self.alerts_enabled
                    or len(self._hang_notices) >= self._hang_notices.maxlen):
                return False
            self._hang_notices.append(event)
            return True
        finally:
            self.lock.release()

    def _manual_backup_outcomes(self):
        from .backup_operation_events import BackupOperationEvents
        try:return BackupOperationEvents(self.profiles.root).read()
        except (OSError,ValueError,AttributeError):return ()

    @staticmethod
    def _manual_backup_text(event):
        from .backup_operation_events import backup_operation_text
        return backup_operation_text(event)

    @staticmethod
    def _backup_alert(receipt):
        from .backup_schedule import backup_event_text
        status=backup_event_text(receipt)
        if status is None:
            return None
        return {"kind":"scheduled_backup","id":"예약 백업","at":receipt["at"],"status":status,
                "receipt":dict(receipt)}

    def poll_alerts(self):
        """Called by the desktop timer independently of browser activity.
        
        An explicit one-shot connection test, manual stop and removal never
        trigger a monitoring alert. Do not infer AP/WLC availability.
        """
        with self.lock:
            storage_warning=self._storage_warning_event()
            fresh_warning=storage_warning is not None and storage_warning!=self._last_storage_warning
            self._last_storage_warning=storage_warning
            receipt=self._scheduled_backup_event()
            backup=(self._backup_alert(receipt) if receipt!=self._last_scheduled_backup_event else None)
            self._last_scheduled_backup_event=receipt
            if backup is not None and not self.closed:
                self.alert_history.appendleft(backup)
            if self.closed or not self.alerts_enabled:
                return []
            events = []
            if backup is not None and receipt["state"] in ("failed","recovered") and not self.handoff_pending:
                events.append(backup)
            if fresh_warning and self._tray_disk_warning() and not self.handoff_pending:
                stamp,free=storage_warning
                event={"kind":"storage_warning","id":"수집 저장소","at":int(stamp),
                       "status":f"수집 볼륨 여유 {free/1e9:.1f} GB · 저장 공간 주의"}
                self.alert_history.appendleft(event)
                events.append(event)
            if self._hang_notices:
                candidate = self._hang_notices.popleft()
                if (candidate.get("kind") == "hang_suspect" and
                    not self.handoff_pending and (not self._paused_targets or self.monitored)
                    and int(time.time()) <= candidate.get("expires_at", 0)
                ):
                    events.append(candidate)
            for id in sorted(self.monitored):
                state = self.monitor.state(id)
                status = state.get("status")
                if status in ("재접속 대기", "재접속 중"):
                    failure = "연결 끊김"
                elif status in FAILURES:
                    failure = status
                else:
                    failure = "관측 갱신 지연" if state.get("running") and state.get("stale") else None
                previous = self.alert_conditions.get(id)
                if failure == previous:
                    continue
                self.alert_conditions[id] = failure
                if failure is None:
                    # A new login or collection request is not proven recovery.
                    continue
                plan = getattr(self.monitor, "planned_maintenance_remaining", None)
                profile = state.get("profile")
                if profile is not None and callable(plan) and plan(profile):
                    # Consume the observed transition, but do not notify/replay it.
                    continue
                event = {"id": id, "status": failure, "at": int(time.time())}
                self.alert_history.appendleft(event)
                events.append(event)
            return events

    def _saved(self):
        saved = {p.id: p for p in self.profiles.list()}
        self._registered_ids = tuple(saved.keys())
        return saved

    def _paused_hosts(self):
        return getattr(self.profiles,"paused_hosts",lambda:())()

    def _ownership(self):
        owner_state = getattr(self.monitor, "ownership_state", None)
        return owner_state() if owner_state else "unknown"

    def storage_resume_request(self, fields, *, authorized):
        """Authenticated Desktop only. No passwords, destinations or policy supplied by HTTP."""
        if type(fields) is not dict or not callable(authorized) or authorized() is not True:
            raise ExportDenied("local session changed")
        action=fields.get("action")
        if action=="status" and fields.keys()=={"action"}:
            return self.monitor.storage_resume_status()
        if (action!="configure" or fields.keys()!={"action","enabled","confirmed"}
                or type(fields["enabled"]) is not bool or fields["confirmed"] is not True):
            raise ValueError("이번 실행의 저장소 자동 재개 설정을 확인하세요.")
        with self.lock:
            if self.closed or self.handoff_pending or authorized() is not True:
                raise ExportDenied("local session changed")
            epoch=self.profiles.storage_resume_epoch()
            if fields["enabled"] and (epoch is None or self._paused_targets or self.batch is not None or self._ap_detail):
                raise ValueError("현재 실행에서 메모리 전용 공통 계정의 정상 수집을 먼저 확인하세요.")

            def verify(profile,pin,*,password=None):
                if (self.closed or self.handoff_pending or self._paused_targets
                        or self.batch is not None or self._ap_detail or authorized() is not True):
                    return None
                return self.profiles.storage_resume_identity_current(profile,pin,epoch,password=password)

            self.monitor.configure_desktop_storage_resume(fields["enabled"],confirmed=True,verify=verify)
            return self.monitor.storage_resume_status()

    def _running_commands_for(self, ids):
        cmds = []
        for dev_id in ids:
            st = self.monitor.state(dev_id) or {}
            cur = st.get("current_command")
            if cur and cur not in cmds:
                cmds.append(cur)
        return cmds

    def _record_intervention(self, kind, *, target="ALL", targets=None, interrupted_commands=None, detail="", instant=False):
        try:
            store = getattr(self.operations, "interventions", None)
            if store is None:
                return
            store.record_intervention(
                kind=kind,
                target=target,
                targets=targets,
                interrupted_commands=interrupted_commands,
                detail=detail,
                instant=instant,
            )
        except (OSError, RuntimeError, ValueError, sqlite3.Error) as exc:
            self.intervention_history_incomplete = True
            record_suppressed_exception("device_web.record_intervention", exc)

    def _close_interventions(self, target, *, removed=False):
        try:
            store = getattr(self.operations, "interventions", None)
            if store is None:
                return
            if removed:
                store.close_open(target=target, note=f"{target} 등록 해제로 종료")
            else:
                store.close_open(target=target)
        except (OSError, RuntimeError, ValueError, sqlite3.Error) as exc:
            self.intervention_history_incomplete = True
            record_suppressed_exception("device_web.close_interventions", exc)

    def _collection_identities(self):
        read = getattr(self.profiles, "collection_identities", None)
        return read() if read else self._saved()

    def _selection_guard(self):
        # Opaque, process-local binding. Never serialize account revisions.
        state = (self.observation_scope_revision, self._collection_epoch, self._collection_identities(),
                 tuple(p.id for p in self._paused_targets), self._paused_hosts(),
                 getattr(self.profiles, "_shared_session_epoch", None),
                 getattr(self.profiles, "device_batch_reviews", lambda: {})(),
                 bool(getattr(self.monitor, "login_blocked", False)))
        if self._selection_state != state:
            self._selection_state = state
            self._selection_token = secrets.token_hex(16)
        return self._selection_token

    def _continuous_ids(self):
        ids = set(self.monitored)
        if self.batch is not None and not self.batch.probe:
            ids.update(p.id for p in self.batch.remaining)
        return ids

    def _drop_paused(self, ids):
        ids = set(ids)
        self._paused_targets = tuple(p for p in self._paused_targets if p.id not in ids)
        for slot in ids:
            self._pause_identities.pop(slot, None)

    def _resume_targets(self, *, password=None):
        owner = self._ownership()
        if (owner != "idle" and not (owner == "active" and self._continuous_ids())) or self.batch or self._exception_probe:
            raise ValueError("기존 수집 연결 종료 후 현황에서 다시 확인하세요.")
        saved = self._saved()
        paused = self._paused_targets
        ids = tuple(p.id for p in paused)
        current = self._collection_identities()
        if (not ids or set(ids) != self._pause_identities.keys()
                or any(saved.get(p.id) != p or current.get(p.id) != self._pause_identities[p.id] for p in paused)):
            raise ValueError("일시정지한 장비나 계정이 바뀌었습니다. 현황에서 수집 대상을 다시 확인하세요.")
        self._selected_targets(ids, resume=True)
        reviews = getattr(self.profiles, "device_batch_reviews", lambda: {})()
        if any(i in reviews for i in ids):
            raise ValueError("현황에서 신규 장비 확인 후 재개하세요.")
        exceptions = getattr(self.profiles, "exception_metadata", lambda: {})()
        shared = any(i not in exceptions for i in ids)
        if password is not None:
            self._selection_password({"password":password}, saved, shared=shared)
        if shared and not self.profiles.shared_credentials()[1]:
            raise ValueError("현황에서 재개 대상을 확인하고 비밀번호를 입력하세요.")
        return paused

    def toggle_collection_pause(self, *, expected=None, action=None):
        """Apply only the action and targets that the operator saw in the tray."""
        with self.lock:
            if self.closed or self.handoff_pending:
                raise ValueError("로컬 수집을 사용할 수 없습니다.")
            ids = self._continuous_ids()
            if expected is not None and (
                    expected.collection_epoch != self._collection_epoch
                    or expected.scope_revision != self.observation_scope_revision
                    or expected.paused != bool(self._paused_targets)
                    or expected.paused_ids != tuple(p.id for p in self._paused_targets)
                    or set(expected.monitored_ids + expected.pending_monitor_ids) != ids):
                raise ValueError("수집 상태가 바뀌었습니다. 현황에서 대상을 다시 확인하세요.")
            saved = self._saved()
            if action not in (None, "pause", "resume") or (action == "resume" and not self._paused_targets):
                raise ValueError("수집 상태가 바뀌었습니다. 현황에서 대상을 다시 확인하세요.")
            if self._paused_targets and action != "pause":
                targets = self._resume_targets()
                self._begin_sequence("resume", None, targets=targets)
                self._paused_targets = ()
                self._pause_identities.clear()
                return
            targets = tuple(p for p in saved.values() if p.id in ids)
            if not targets or len(targets) != len(ids):
                raise ValueError("현황에서 정기 수집 대상을 확인하세요.")
            identities = self._collection_identities()
            if any(p.id not in identities for p in targets):
                raise ValueError("장비 목록이 변경되었습니다. 현황에서 정기 수집 대상을 다시 확인하세요.")
            self._pause_identities.update({p.id: identities[p.id] for p in targets})
            self._collection_epoch += 1
            interrupted = self._running_commands_for(p.id for p in targets)
            self.startup.invalidate()
            self._paused_targets += targets
            self._ap_review_stopped_at.update(dict.fromkeys(ids, int(time.time())))
            # Do not replay queued Hang notices if collection resumes before
            # the tray timer runs.
            self._hang_notices.clear()
            self._cancel_batch()
            self._cancel_exception_probe()
            self.monitored.clear()
            self._oneshot_kinds.clear()
            self.alert_conditions.clear()
            self.monitor.stop_all()
            self._record_intervention(
                "pause_all",
                target="ALL",
                targets=[p.id for p in targets],
                interrupted_commands=interrupted,
                detail="트레이 전체 수집 일시정지",
            )

    def tray_snapshot(self, *, blocking=True):
        """Read lightweight in-memory monitoring intent and metadata without SQLite or SSH."""
        if not self.lock.acquire(blocking=blocking):
            return LocalTraySnapshot(available=False)
        try:
            monitored_ids = tuple(sorted(self.monitored))
            pending_monitor_ids = ()
            batch_oneshot = None
            if self.batch is not None:
                if self.batch.probe:
                    batch_oneshot = "probe"
                else:
                    pending_monitor_ids = tuple(
                        p.id for p in self.batch.remaining if p.id not in self.monitored
                    )
            oneshot_check_ids = tuple(
                dev_id for dev_id in self._oneshot_kinds if dev_id not in self.monitored
            )
            query_ids = tuple(dict.fromkeys((*monitored_ids, *oneshot_check_ids)))
            tray_state = getattr(self.monitor, "tray_state", None)
            if tray_state is not None:
                mstate = tray_state(query_ids, blocking=blocking)
                if mstate is None:
                    return LocalTraySnapshot(available=False)
                all_meta = {item["id"]: item for item in mstate["devices"]}
                ownership = mstate["ownership"]
                monitor_closed = bool(mstate["closed"])
            else:
                tray_meta = getattr(self.monitor, "tray_metadata", None)
                if tray_meta is not None:
                    raw = tray_meta(query_ids, blocking=blocking)
                    if raw is None:
                        return LocalTraySnapshot(available=False)
                    all_meta = {item["id"]: item for item in raw}
                else:
                    all_meta = {}
                    for dev_id in query_ids:
                        st = self.monitor.state(dev_id) or {}
                        raw_sources = st.get("sources") or ()
                        all_meta[dev_id] = {
                            "id": dev_id,
                            "running": bool(st.get("running", False)),
                            "stale": bool(st.get("stale", False)),
                            "status": st.get("status", "수집 대기"),
                            "connection": st.get("connection", "미연결"),
                            "cli": st.get("cli", "미실행"),
                            "observation": st.get("observation", "첫 관측 대기"),
                            "observed_at": st.get("observed_at"),
                            "current_command": st.get("current_command"),
                            "retry_at": st.get("retry_at"),
                            "next_poll_at": st.get("next_poll_at"),
                            "sources": tuple(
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
                            ),
                        }
                ownership = self._ownership()
                monitor_closed = False

            oneshot_activity = batch_oneshot
            if oneshot_activity is None:
                for dev_id in oneshot_check_ids:
                    meta = all_meta.get(dev_id)
                    if meta and meta.get("running"):
                        oneshot_activity = self._oneshot_kinds.get(dev_id)
                        break

            devices = tuple(all_meta[dev_id] for dev_id in monitored_ids if dev_id in all_meta)
            from .backup_schedule import backup_event_text
            backup=self._scheduled_backup_event()
            manual=tuple((event["at"],text) for event in self._manual_backup_outcomes()
                         if (text:=self._manual_backup_text(event)) is not None)
            return LocalTraySnapshot(
                available=True,
                closed=bool(self.closed or monitor_closed),
                handoff_pending=bool(self.handoff_pending),
                paused=bool(self._paused_targets),
                paused_ids=tuple(p.id for p in self._paused_targets),
                collection_epoch=self._collection_epoch,scope_revision=self.observation_scope_revision,
                previously_started=bool(self._started_ids),
                ownership=ownership,
                interval=self.interval,
                registered_count=len(self._registered_ids),
                registered_ids=self._registered_ids,
                monitored_ids=monitored_ids,
                pending_monitor_ids=pending_monitor_ids,
                oneshot_activity=oneshot_activity,
                devices=devices,
                disk_protection=self._tray_disk_protection(),
                disk_warning=self._tray_disk_warning(),
                backup_summary=backup_event_text(backup),backup_event_at=backup["at"] if backup else None,
                manual_backup_events=manual,
            )
        finally:
            self.lock.release()

    def _snapshot(self, id, table, page, *, query=None, filters=None):
        if filters is None:
            filters = all_filters()
        saved = self._saved()
        username, password, remember = self.profiles.shared_credentials()
        exception_map=getattr(self.profiles,"exception_metadata",lambda:{})()
        paused_hosts=self._paused_hosts()
        login_blocked = bool(getattr(self.monitor,"login_blocked",False))
        owner = self._ownership()
        resume_ids = {p.id for p in self._paused_targets if saved.get(p.id) == p}
        selection_available = (not self.handoff_pending and not self.batch and not self._exception_probe
                               and owner not in ("draining","close_unconfirmed"))
        pending = self._continuous_ids()
        review=getattr(self.profiles,"device_batch_reviews",lambda:{})()
        entries = []
        states = {}
        names = {}
        cached = self.profiles.hostnames()
        for slot, p in saved.items():
            state = self.monitor.state(slot)
            states[slot] = state
            observed = state.get("profile")
            hostname, checked_at = cached.get(slot, (None, None))
            name_status = state.get("hostname_status")
            if state.get("status") == "SSH 키 불일치" or p.host in self.invalid_names:
                hostname, checked_at, name_status = None, None, "key_changed"
            elif slot in self.unsaved_names:
                name_status = "save_failed"
            elif name_status == "confirmed" and (not hostname or hostname != state.get("hostname")
                    or self.checks.get(slot) != "success" or state.get("stale")
                    or state.get("status") == "중지됨" or state.get("status") in FAILURES):
                name_status = None
            names[slot] = hostname
            raw_sources = state.get("sources", [])
            safe_sources = []
            for src in raw_sources:
                if not isinstance(src, dict):
                    continue
                item = {k: src[k] for k in ("command", "label", "status", "rows", "reason_code",
                        "diagnostics", "stale", "last_success_at", "last_attempt_at", "next_due_at") if k in src}
                run_id = src.get("run_id")
                if isinstance(run_id, str) and re.fullmatch(r"[a-f0-9]{32}", run_id):
                    item["run_id"] = run_id
                if "diagnostics" in item:
                    item["diagnostics"] = sanitize_diagnostics(item["diagnostics"])
                if "reason_code" in item and item["reason_code"] not in PARSE_REASON_LABELS:
                    item["reason_code"] = None
                item["capture"] = self.captures.source_sidecar(
                    slot,
                    item.get("command"),
                    source_run_id=item.get("run_id"),
                    source_status=item.get("status"),
                    current_command=state.get("current_command"),
                )
                safe_sources.append(item)
            evidence=state.get("preflight")
            preflight=None
            if isinstance(evidence,dict) and self.checks.get(slot) in ("success","failed"):
                paging=evidence.get("paging")
                preflight={"paging":paging if isinstance(paging,str) and paging in _PREFLIGHT_PAGING else "unknown"}
                for name in ("cpu","radio","active"):
                    value=evidence.get(name)
                    preflight[name]=value if isinstance(value,str) and value in _PREFLIGHT_STATUS else "not_run"
            entries.append({
                "id": slot, "profile": {"id": p.id, "host": p.host, "username": p.username},
                "device_role":None if slot in review else getattr(self.profiles,"device_role",lambda _:"wlc")(p),
                "registration_review":review.get(slot),
                "role_check": state.get("role_check") if observed and observed.host == p.host else None,
                "mm_config": state.get("mm_config") if observed and observed.host == p.host and (
                    state.get("collection_role") == "mm" or state.get("mm_config") == "unverified") else None,
                "hostname": hostname, "hostname_checked_at": checked_at,
                "hostname_status": name_status or ("cached" if hostname else "unknown"),
                "test_status": self.checks.get(slot, "untested"),
                "preflight": preflight,
                "tray_paused": slot in resume_ids,
                "previously_started": slot in self._started_ids,
                "collection_pending": slot in pending and slot not in self.monitored,
                "can_start_selected": selection_available and (not self._paused_targets or slot in resume_ids)
                and slot not in pending and self._eligible_for_selection(
                    review.get(slot), state, p.host in paused_hosts, exception_map.get(slot), login_blocked),
                "can_start": slot not in review and p.host not in paused_hosts and not state.get("running") and
                    (exception_map[slot]["has_password"] if slot in exception_map else bool(password)),
                "collection_paused": p.host in paused_hosts,
                "ssh_session": state.get("ssh_session"),
                "manual_refresh": state.get("manual_refresh"),
                "collection_focus": state.get("collection_focus"),
                "account_exception": exception_map.get(slot),
                "exception_status": self._exception_status.get(slot),
                "can_set_exception": p.host not in paused_hosts and not state.get("running") and (
                    review[slot]["state"]=="auth_failed" if slot in review else
                    slot in exception_map or self.checks.get(slot)=="auth_failed"
                    or state.get("status")=="인증 실패"),
                "observed_host": observed.host if observed else None,
                "status": state.get("status", "대기"), "running": state.get("running", False),
                "stale": state.get("stale", False), "observed_at": state.get("observed_at"),
                "connection": state.get("connection", "미연결"), "cli": state.get("cli", "미실행"),
                "observation": state.get("observation") or "미측정",
                "paging_status": state["paging_status"] if state.get("paging_status") in ("denied", "unsupported") else None,
                "current_command": state.get("current_command"), "retry_at": state.get("retry_at"),
                "next_poll_at": state.get("next_poll_at"),
                "last_transport_failure_at": state.get("last_transport_failure_at"),
                "isolated": bool(state.get("isolated", False)),
                "isolation_reason": state.get("isolation_reason"),
                "error_code": state.get("error_code"),
                "sources": safe_sources,
                "cluster_sources": self.operations.cluster_sources(slot),
            })
        origins = {}
        if query is None:
            if id not in saved:
                id = next(iter(saved), None)
            headers, rows = states.get(id, {}).get("tables", {}).get(table, ((), ()))
            if table == "장비" and rows and names.get(id):
                rows = [("호스트네임", names[id]), *rows]
            items = row_items(id, states.get(id, {}), rows, table)
        else:
            headers, items, origins = _search_rows(states, names, table, query)
        selection = select_observation_rows(items, filters, table)
        total = selection["total"]
        page = min(page, max(0, (total - 1) // PAGE_SIZE))
        start = page * PAGE_SIZE
        page_rows, page_by_slot = [], {}
        for slot, row, _ in selection["items"][start:start + PAGE_SIZE]:
            page_by_slot.setdefault(slot, []).append(row)
            page_rows.append((*origins[slot], *row) if query is not None else row)
        for entry in entries:
            selected = query is not None or entry["id"] == id
            for source in entry["sources"]:
                diag = source.get("diagnostics") or {}
                structure = diag.get("structure")
                trace = structure.get("trace") if structure else None
                if trace is None:
                    continue
                trace["displayed_rows"] = None
                if (selected and source.get("status") == "parsed" and trace["storage_kind"] == "memory"
                        and diag["command_key"] == source.get("command")
                        and trace["run_id"] and trace["run_id"] == source.get("run_id")
                        and trace["projected_rows"] is not None):
                    trace["displayed_rows"] = projected_row_count(source.get("command"), table,
                                                                  page_by_slot.get(entry["id"], ()))
        host = self.ap_detail
        blocking_reboots = 0
        try:
            ops = getattr(self, "operations", None)
            if ops is not None and hasattr(ops, "v15"):
                blocking_reboots = len(ops.v15.control_ledger.blocking_actions())
        except Exception:
            blocking_reboots = 0
        running_count = sum(1 for e in entries if e.get("running"))
        paused_count = sum(1 for e in entries if e.get("collection_paused"))
        if self.handoff_pending:
            hstate = "handoff"
        elif not entries:
            hstate = "no_devices"
        elif running_count > 0 or self.batch is not None:
            hstate = "running"
        else:
            hstate = "stopped"
        header_control = {
            "state": hstate,
            "device_count": len(entries),
            "running_count": running_count,
            "paused_count": paused_count,
            "tray_paused": bool(self._paused_targets),
            "handoff_pending": self.handoff_pending,
            "has_username": bool(username),
            "username": username or "",
            "has_password": bool(password),
            "remember": bool(remember),
            "reboot_observation_active": blocking_reboots > 0,
            "blocking_reboot_count": blocking_reboots,
            "controllers": [
                {
                    "id": e["id"],
                    "host": (e.get("profile") or {}).get("host", ""),
                    "hostname": e.get("hostname") or e["id"],
                    "running": bool(e.get("running")),
                    "paused": bool(e.get("collection_paused")),
                }
                for e in entries
            ],
        }
        return {"local_ownership": owner, "collector_version": __version__,
                "selection_token": self._selection_guard(),
                "observation_scope_revision": self.observation_scope_revision,
                "handoff_pending": self.handoff_pending, "core_only": self.core_only,
                "header_control": header_control, "login_blocked": login_blocked,
                "slots": entries, "account": {"username":username, "has_password":bool(password), "remember":remember},
                "testing": self.batch is not None,
                "interval": self.interval, "alerts_enabled": self.alerts_enabled,
                "quiet_collection": self.collection_cadence(),
                "history_storage": self._history_storage(),
                "raw_history_days": self.raw_history_days,
                "command_periods": local_period_plan(self.interval),
                "supplemental_periods": (self.operations.diagnostics.supplemental_periods()
                                          if hasattr(self.operations.diagnostics,"supplemental_periods") else []),
                "focus_periods": (host.policy_view() if host is not None and not self.handoff_pending
                                  else {"active":0,"seconds":None}),
                "alerts": list(self.alert_history), "table": {"id": id, "name": table, "headers": headers,
                "rows": page_rows, "source_slots": [slot for slot, values in page_by_slot.items() if values],
                "filters": filters, "filter_capabilities": filter_capabilities(table),
                "ssid_options": selection["ssid_options"], "base_total": selection["base_total"],
                "total": total, "page": page,
                "page_size": PAGE_SIZE, "scope": "all" if query is not None else "slot"}}

    def _reconnect_result(self, id, result):
        with self.lock:
            if self.closed or self.handoff_pending or id not in self.monitored:
                return
            state = self.monitor.state(id)
            profile = self._saved().get(id)
            if profile is None or state.get("status") == "중지됨":
                return
            # The exception account is scoped to the current registered endpoint.
            # Match the same binding as the initial login without reading its password.
            override = getattr(self.profiles, "exception_metadata", lambda: {})().get(id)
            if override:
                profile = replace(profile, username=override["username"])
            if profile != state.get("profile"):
                return
            self.checks[id] = result
            self.unsaved_names.discard(id)
            self._save_identity(id, result)
            if result == "success":
                self._close_interventions(id)

    def _cancel_batch(self):
        batch, self.batch = self.batch, None
        if batch is not None:
            active_ids = tuple(batch.active) if batch.active else ((batch.current,) if batch.current else ())
            for dev_id in active_ids:
                self.monitor.stop(dev_id)
                self.checks.pop(dev_id, None)
                self._oneshot_kinds.pop(dev_id, None)
            batch.active.clear()
            for p in batch.remaining:
                self.checks[p.id] = "skipped"

    def _registration_available(self, *, selected=None):
        try:
            return not self._ap_stop.is_set() and not self.closed and not self.handoff_pending and (
                not self._paused_targets or selected is not None and all(p.id!=selected for p in self._paused_targets))
        except (OSError,RuntimeError):
            return False

    def cancel_registration_review(self, owner):
        self._registration_precheck.cancel(owner)

    def registration_review_request(self, data, *, owner, authorized):
        """Local authenticated endpoint; inspection precedes durable admission."""
        if not owner or not authorized():
            raise ExportDenied("local registration review owner changed")
        if data == {"action":"cancel_device_registration_review"}:
            self.cancel_registration_review(owner)
            return {"ok":True}
        if type(data) is not dict:
            raise ValueError("장비 연결 확인 입력을 다시 확인하세요.")
        confirm = data.get("action") == "commit_device_registration"
        mandatory = {"action","raw","revision"} | ({"receipt"} if confirm else set())
        optional = {"username","password","remember"}
        allowed = optional | ({"start_confirmed"} if confirm else set())
        start_confirmed = data.get("start_confirmed", False)
        if (not mandatory <= data.keys() <= mandatory | allowed
                or type(start_confirmed) is not bool
                or (not confirm and data.get("action") != "precheck_device_registration")
                or type(data.get("revision")) is not int):
            raise ValueError("장비 연결 확인 입력을 다시 확인하세요.")
        revision = data["revision"]
        registration = {k:data[k] for k in optional if k in data}

        def context_live():
            # No DeviceWeb lock inside the sequence or transport stop signal.
            return (authorized() and not self.closed and not self.handoff_pending and not self._paused_targets
                    and revision == self.observation_scope_revision
                    and self.batch is None and self._exception_probe is None)

        def available():
            # Recheck SCM between targets, not on every SSH read. The shared
            # monitor lease already prevents another local owner at this stage.
            return context_live() and self._registration_available()

        with self.lock:
            if not available():
                raise CollectionBusy("registration context changed")
            intent = self.profiles.registration_preview_input(data["raw"],**registration)
            if confirm:
                bindings = dict(owner=owner,receipt=data["receipt"],revision=revision,
                    account_revision=intent.account_revision,hosts=intent.hosts,username=intent.username,
                    password=intent.password,remember=intent.remember,roster_revision=intent.roster_revision)
                # Registration receipts never transfer live sessions to a collector,
                # including submissions from older clients requesting an implicit start.
                entries = self._registration_receipts.consume(**bindings)
                if entries is None:
                    raise ValueError("연결 확인이 만료됐거나 입력이 바뀌었습니다. 다시 확인하세요.")
                with self.monitor.configuration_lease():
                    added = self.profiles.commit_registration_review(intent,entries,authorized=available)
                    self.observation_scope_revision += 1
                outcome = {"registered":len(added),"added":added,"revision":self.observation_scope_revision}
                if start_confirmed:
                    outcome["scheduled"] = 0
                return outcome
            reserve = getattr(self.monitor,"registration_review_window",None)
            if not callable(reserve):
                raise ValueError("이 환경에서는 사전 연결 확인을 사용할 수 없습니다.")

        class ReviewStop:
            def __init__(self, request_stop, transport_stop):
                self.request_stop, self.transport_stop = request_stop, transport_stop

            def is_set(self):
                return self.request_stop.is_set() or self.transport_stop.is_set() or not context_live()

        def precheck(transport_stop, report, hold=None):
            def check(host, username, password, *, stop, timeout):
                options = {"retain": hold.retain_live} if hold is not None else {}
                try:
                    state,pin = inspect_unregistered_connection(
                        self.profiles,host,username,password,
                        stop=ReviewStop(stop,transport_stop),timeout=timeout,**options)
                except (ValueError,OSError,RuntimeError):
                    # No positive close acknowledgment. Keep the machine owner.
                    report("close_failed")
                    return "close_failed",None
                report(state)
                return state,pin

            return self._registration_precheck.review(owner, revision, intent, probe=check,
                available=lambda: not transport_stop.is_set() and available(), hold=hold)

        def response(result, transport_stop):
            with self.lock:
                if not authorized():
                    self.cancel_registration_review(owner)
                    raise ExportDenied("local registration review owner changed")
                if (not result or transport_stop.is_set() or not available()
                        or intent != self.profiles.registration_preview_input(data["raw"],**registration)):
                    self.cancel_registration_review(owner)
                    raise CollectionBusy("registration context changed")
                # Local owner sees only the ordered addresses and statuses.
                return {**result,"targets":list(intent.hosts)}

        deferred = getattr(self.monitor, "open_registration_session_hold", None)
        if not callable(deferred):
            with reserve(intent.hosts) as (transport_stop,report):
                result = precheck(transport_stop,report)
            return response(result, transport_stop)
        # A same-owner recheck supersedes its idle receipt, not an in-flight
        # probe and not another owner's reservation.
        self._registration_receipts.cancel(owner)
        transport_stop, report, hold = deferred(intent.hosts, owner=owner, seconds=120)
        keep = False
        try:
            result = precheck(transport_stop, report, hold)
            out = response(result, transport_stop)
            keep = self._registration_receipts.holds(owner, out["receipt"], hold)
            return out
        finally:
            hold.probe_finished()
            if not keep:
                hold.close()

    def _check_collection_scope(self, scope, ids):
        """Re-resolve the displayed group at admission, including unselected members."""
        if scope is None:
            return
        from .observation_scope import resolve_scope
        message = "선택 범위의 장비가 바뀌었거나 소속을 확인할 수 없습니다. 현황에서 범위를 다시 선택하세요."
        if type(scope) is not dict or set(scope) != {"primary", "controller", "members"}:
            raise ValueError(message)
        primary, controller, members = scope["primary"], scope["controller"], scope["members"]
        if (type(primary) is not str or type(controller) is not str or type(members) is not list
                or not members or any(type(i) is not str or not ID.fullmatch(i) for i in members)
                or len(members) != len(set(members)) or not set(ids) <= set(members)
                or (controller and set(ids) != {controller})):
            raise ValueError(message)
        kind, _, value = primary.partition(":")
        keys = {"rf": "rf_group", "group": "cluster_group", "management": "management_area"}
        if primary in ("standalone", "unconfirmed"):
            params = {"service_scope": primary}
        elif kind in keys and value:
            params = {keys[kind]: value}
        elif primary == "all" and controller:
            # Individual collection includes registered MMs, which do not
            # participate in the AP observation groups resolved below.
            if members != [controller] or controller not in self._saved():
                raise ValueError(message)
            return
        else:
            raise ValueError(message)
        current = resolve_scope(self.operations.diagnostics.view(), params, self.operations.rf_context)
        if current.problem or current.slots != set(members):
            raise ValueError(message)

    def _selection(self, data):
        ids = data.get("ids")
        start = data.get("action") == "start_selected"
        mode = data.get("mode", "selected")
        allowed = {"action","ids","revision","password"}
        if start:
            allowed.update(("selection_token","mode","collection_scope"))
        if (not {"action","ids","revision"} <= data.keys() <= allowed
                or type(data["revision"]) is not int or data["revision"] != self.observation_scope_revision
                or type(ids) is not list or not ids or mode not in ("selected","existing","resume")
                or any(type(i) is not str or not ID.fullmatch(i) for i in ids)
                or len(set(ids)) != len(ids)):
            raise ValueError("최신 장비 목록에서 확인할 장비를 선택하세요.")
        if ("selection_token" in data or "mode" in data) and data.get("selection_token") != self._selection_guard():
            raise ValueError("장비나 계정이 변경되었습니다. 현황에서 대상을 다시 선택하세요.")
        if (self.batch or self._exception_probe or self.startup.pending() or self.closed or self.handoff_pending
                or bool(self._paused_targets)!=(mode=="resume")
                or self._ownership() in ("draining","close_unconfirmed")):
            raise ValueError("수집 상태가 바뀌었습니다. 현황에서 대상을 다시 확인하세요.")
        if "collection_scope" in data:
            if not data["collection_scope"] or "selection_token" not in data:
                raise ValueError("조회 범위를 다시 확인하세요.")
            self._check_collection_scope(data["collection_scope"], ids)
        if mode=="existing":
            current = self._saved()
            reviews = self.profiles.device_batch_reviews()
            paused = self._paused_hosts()
            exceptions = self.profiles.exception_metadata()
            blocked = getattr(self.monitor,"login_blocked",False)
            pending = self._continuous_ids()
            defaults = {i for i,p in current.items() if i not in reviews and i not in pending
                        and self._eligible_for_selection(None,self.monitor.state(i),p.host in paused,
                                                         exceptions.get(i),blocked)}
            if scope := data.get("collection_scope"):
                defaults.intersection_update([scope["controller"]] if scope["controller"] else scope["members"])
            if set(ids) != defaults:
                raise ValueError("기존 일괄 대상이 바뀌었습니다. 현황에서 대상을 다시 확인하세요.")
        elif len(ids)>20 and not (mode=="resume" and set(ids)=={p.id for p in self._paused_targets}):
            raise ValueError("직접 선택은 한 번에 20대까지 가능합니다. 대상을 줄여 주세요.")
        return tuple(ids)

    def _selection_password(self, data, saved, *, shared=True):
        if "password" in data:
            username, password, _ = self.profiles.shared_credentials()
            if (not shared or password or type(data["password"]) is not str
                    or not 1 <= len(data["password"]) <= 1024
                    or not self.profiles.bind_session_password(username, data["password"], saved)):
                raise ValueError("공통 조회 계정과 비밀번호를 다시 확인하세요.")

    @staticmethod
    def _eligible_for_selection(review, state, paused, exception, blocked):
        return (not paused and not state.get("running") and not state.get("isolated")
                and (review is None or review["state"] in ("verified_mm","verified_wlc"))
                and (bool(exception["has_password"]) if exception is not None else not blocked))

    def _selected_targets(self, ids, *, resume=False):
        if (self.batch or self._exception_probe or self.closed or self.handoff_pending
                or resume != bool(self._paused_targets)
                or self._ownership() in ("draining","close_unconfirmed")):
            raise ValueError("진행 중인 연결 작업과 수집 상태를 확인하세요.")
        saved = self._saved()
        if resume:
            current = self._collection_identities()
            if not set(ids) <= {p.id for p in self._paused_targets if saved.get(p.id)==p
                               and p.id in current and current[p.id] == self._pause_identities.get(p.id)}:
                raise ValueError("장비나 계정이 바뀌었습니다. 일시정지한 장비를 다시 확인하세요.")
        if set(ids) & self._continuous_ids():
            raise ValueError("이미 수집을 요청한 장비입니다. 현황에서 다시 확인하세요.")
        reviews = getattr(self.profiles,"device_batch_reviews",lambda:{})()
        paused = self._paused_hosts()
        exceptions = getattr(self.profiles,"exception_metadata",lambda:{})()
        blocked = getattr(self.monitor,"login_blocked",False)
        if any(i not in saved or not self._eligible_for_selection(
                reviews.get(i), self.monitor.state(i), saved[i].host in paused, exceptions.get(i), blocked)
                for i in ids):
            raise ValueError("연결 확인이 완료된 장비와 공통 계정 보호 상태를 다시 확인하세요.")
        return tuple(saved[i] for i in ids)

    def _retry_ids(self, owner, previous):
        original = self.startup.retry_selection(owner, previous)
        saved = self._saved()
        identities = self._collection_identities()
        if any(i not in saved or identities.get(i) != identity for i,identity in original):
            raise ValueError("등록 장비가 바뀌었습니다. 현황에서 대상을 다시 선택하세요.")
        if (self.batch or self._exception_probe or self.closed or self.handoff_pending
                or self._ownership() in ("draining","close_unconfirmed")):
            return ()
        reviews = self.profiles.device_batch_reviews()
        paused = self._paused_hosts()
        exceptions = self.profiles.exception_metadata()
        blocked = getattr(self.monitor, "login_blocked", False)
        pending = self._continuous_ids()
        resume_ids = {p.id for p in self._paused_targets if saved.get(p.id) == p}
        return tuple(i for i,_ in original if i not in pending and (not self._paused_targets or i in resume_ids)
                     and self._eligible_for_selection(reviews.get(i), self.monitor.state(i),
                                                      saved[i].host in paused, exceptions.get(i), blocked))

    def _begin_registration(self, data, *, authorized=None, preserve_hold=False):
        ids = self._selection(data)
        saved = self._saved()
        pending = self.profiles.device_batch_reviews()
        paused = self._paused_hosts()
        if any(i not in pending or pending[i]["state"] in ("verified_mm","verified_wlc")
               or i not in saved or saved[i].host in paused or self.monitor.state(i).get("running")
               or self.monitor.state(i).get("isolated") for i in ids):
            raise ValueError("등록 확인이 필요한 활성 장비를 다시 선택하세요.")
        if not callable(getattr(self.monitor,"inspect_registration",None)):
            raise ValueError("장비 유형 확인을 사용할 수 없습니다.")
        if preserve_hold:
            begin = getattr(self.monitor,"begin_reviewed_login_verification",None)
            if getattr(self.monitor,"login_blocked",False) or (callable(begin) and not begin()):
                raise CollectionBusy("reviewed connection held")
        self._selection_password(data,saved)
        self.profiles.device_batch_credential(saved[ids[0]])
        if not preserve_hold:
            # Only an explicit retry of an unresolved device may open a fresh
            # common-account verification after the operator corrected it.
            begin=getattr(self.monitor,"begin_login_verification",None)
            (begin if callable(begin) else self.monitor.reset_login_block)()
        batch=_LoginBatch(deque(saved[i] for i in ids),True,max_parallel=1,
                          registration=True,
                          review_revision=data["revision"],registration_authorized=authorized)
        self._next_login(batch)
        self.batch=batch
        try:
            Thread(target=self._finish_sequence,args=(batch,),name="AWQM-registration-review",daemon=True).start()
        except RuntimeError:
            self._cancel_batch()
            raise
        return {"ok":True,"scheduled":len(ids)}

    def _record_registration_result(self, batch, slot, result):
        profile,guard=batch.review_guards.pop(slot)
        if (not self._registration_available() or batch.review_revision!=self.observation_scope_revision
                or (batch.registration_authorized is not None and not batch.registration_authorized())
                or self._saved().get(slot)!=profile or profile.host in self._paused_hosts()
                or result in ("cancelled","auth_blocked")):
            return False
        state=self.monitor.state(slot)
        role=state.get("role_check") or {}
        if result=="success" and state.get("registration_authenticated") and state.get("profile")==profile:
            observed=role.get("observed") if role.get("reason")=="verified" else None
            outcome={"mm":"verified_mm","wlc":"verified_wlc"}.get(observed,"role_unknown")
        elif result=="role_held" and role.get("reason") in ("key_changed","trust_required"):
            outcome="trust_required"
        else:
            outcome={"auth_failed":"auth_failed","key_changed":"trust_required",
                     "role_held":"role_blocked","unreachable":"unreachable",
                     "close_failed":"close_failed"}.get(result,"connection_failed")
        requested=self.profiles.device_batch_reviews().get(slot,{}).get("requested_role")
        if requested and outcome in ("verified_mm","verified_wlc") and outcome!="verified_"+requested:
            outcome="role_conflict"
        key = state.get("registration_fingerprint")
        extra = {}
        if outcome in ("role_unknown","verified_mm","verified_wlc"):
            if isinstance(key,str) and key in self.profiles.trusted_role_keys(profile.id,profile.host):
                extra["unknown_key"] = key
            elif outcome != "role_unknown":
                outcome = "trust_required"
        if not self.profiles.record_device_batch_review(profile,guard,outcome,**extra):
            return False
        self.checks[slot]=outcome
        return outcome not in ("auth_failed","close_failed")

    def _next_login(self, batch):
        if self._ap_stop.is_set():
            raise ValueError("AWQM 종료 중에는 장비에 연결할 수 없습니다.")
        if batch.startup is not None:batch.startup.check()
        profile = batch.remaining.popleft()
        batch.current = profile.id
        if batch.registration:
            if (not self._registration_available() or batch.review_revision!=self.observation_scope_revision
                    or (batch.registration_authorized is not None and not batch.registration_authorized())
                    or profile.host in self._paused_hosts()):
                raise ValueError("신규 장비 유형 확인이 중지되었습니다.")
            guard,password=self.profiles.device_batch_credential(profile)
            login=self.monitor.inspect_registration(profile,password)
            batch.review_guards[profile.id]=(profile,guard)
            batch.active[profile.id]=login
            self.checks[profile.id]="testing"
            return login
        if batch.identities and self._collection_identities().get(profile.id) != batch.identities.get(profile.id):
            raise ValueError("선택한 장비나 계정이 변경되었습니다. 현황에서 다시 선택하세요.")
        if batch.selected:
            self._check_collection_scope(batch.collection_scope, [profile.id])
            if (not self._registration_available(selected=profile.id) or batch.review_revision != self.observation_scope_revision
                    or (batch.registration_authorized is not None and not batch.registration_authorized())
                    or self._saved().get(profile.id) != profile or profile.host in self._paused_hosts()
                    or self.monitor.state(profile.id).get("running")):
                raise ValueError("선택한 장비의 수집 범위가 변경되었습니다.")
            batch.startup.selection_ready[profile.id] = Event()
            review = self.profiles.device_batch_reviews().get(profile.id)
            if review is not None:
                role = review["state"].removeprefix("verified_")
                guard, _ = self.profiles.device_batch_credential(profile)
                pin = self.profiles.verified_registration_key(profile, role)
                if not self.profiles.admit_device_batch(profile,guard,role,pin,keep_review=True):
                    raise ValueError("장비 유형과 SSH 신뢰 상태를 다시 확인하세요.")
                batch.review_guards[profile.id] = (profile,guard)
                batch.startup.registration_proofs[profile.id] = (role,pin)
        options = ({"start_not_before": batch.epoch + batch.start_offsets[profile.id]}
                   if profile.id in batch.start_offsets else {})
        if batch.preflight:
            options["preflight"]=True
        if batch.startup is not None:options["startup"]=batch.startup
        override=getattr(self.profiles,"account_override",lambda _:None)(profile)
        if override is not None:
            candidate,password,_=override
            if not password:
                raise ValueError("해당 WLC의 개별 계정을 다시 확인하세요.")
            login=self.monitor.start(candidate,password,probe=batch.probe,isolated_account=True,**options)
            batch.exception_ids.add(profile.id)
        else:
            username,password,_=self.profiles.shared_credentials()
            if not password or username!=profile.username:
                raise ValueError("공통 조회 계정과 비밀번호를 다시 입력하세요.")
            login=self.monitor.start(profile,password,probe=batch.probe,**options)
        batch.active[profile.id] = login
        self.checks[profile.id] = "testing"
        self.unsaved_names.discard(profile.id)
        self.alert_conditions.pop(profile.id, None)
        if batch.probe:
            self.monitored.discard(profile.id)
            self._oneshot_kinds[profile.id] = "probe"
        else:
            self.monitored.add(profile.id)
            self._started_ids.add(profile.id)
            self._oneshot_kinds.pop(profile.id, None)
        return login

    def _finish_selected_registration(self, batch, slot, result):
        """Release a pending device to normal starts only after fresh admission."""
        pending = batch.review_guards.pop(slot, None)
        try:
            if (not self._registration_available(selected=slot)
                    or (batch.registration_authorized is not None and not batch.registration_authorized())):
                # The desktop grant was revoked while SSH authenticated. Keep the
                # review and the already admitted peers intact, and stop this wire.
                self.monitored.discard(slot)
                self.monitor.stop(slot)
                return "role_held"
            if result == "success" and (batch.startup.cancel.is_set() or slot not in self.monitored):
                self.monitor.stop(slot)
                return "cancelled"
            if pending is None:
                return result
            profile, guard = pending
            role, pin = batch.startup.registration_proofs[slot]
            if result == "success":
                if self.profiles.admit_device_batch(profile, guard, role, pin):
                    self.observation_scope_revision += 1
                    return result
                result = "role_held"
            if result not in ("cancelled","auth_blocked"):
                failure = {"auth_failed":"auth_failed","role_held":"role_blocked","key_changed":"trust_required",
                           "unreachable":"unreachable","close_failed":"close_failed"}.get(result,"start_failed")
                if result=="role_held" and (self.monitor.state(slot).get("role_check") or {}).get("reason") in (
                        "key_changed","trust_required"):
                    failure = "trust_required"
                self.profiles.record_device_batch_review(profile,guard,failure)
        except (ValueError, OSError, RuntimeError, sqlite3.Error) as exc:
            record_suppressed_exception("device_web.admit_selected", exc)
            result = "failed"
        self.monitored.discard(slot)
        self.monitor.stop(slot)
        return result

    def _finish_sequence(self, batch, login=None):
        while True:
            with self.lock:
                if self.batch is not batch:
                    return
                inflight = list(batch.active.items())
                if not inflight:
                    self.batch = None
                    return
            futures = [fut for _, fut in inflight]
            done, _ = wait_futures(futures, return_when=FIRST_COMPLETED)
            with self.lock:
                if self.batch is not batch:
                    return
                abort = self._ap_stop.is_set() or (batch.startup is not None and batch.startup.cancel.is_set())
                for dev_id, fut in inflight:
                    if fut not in done:
                        continue
                    batch.active.pop(dev_id, None)
                    if dev_id in batch.retired:
                        continue
                    result = fut.result()
                    if batch.registration:
                        try:
                            proceed=self._record_registration_result(batch,dev_id,result)
                        except (ValueError,OSError,RuntimeError,sqlite3.Error) as exc:
                            record_suppressed_exception("device_web.save_registration_review",exc)
                            proceed=False
                        if not proceed or getattr(self.monitor,"owner_failed",False):
                            if self.checks.get(dev_id)=="testing":
                                self.checks.pop(dev_id,None)
                            abort=True
                        continue
                    if batch.selected:
                        result = self._finish_selected_registration(batch,dev_id,result)
                        ready = batch.startup.selection_ready.pop(dev_id)
                        if result == "success":
                            ready.set()
                    self._save_identity(dev_id, result)
                    if batch.selected:
                        batch.review_revision = self.observation_scope_revision
                    if not batch.probe and dev_id in batch.exception_ids:
                        self._exception_status[dev_id] = {
                            "success":"collect_started", "cancelled":"collect_waiting",
                            "auth_failed":"auth_failed", "key_changed":"key_changed",
                            "close_failed":"close_failed", "role_held":"role_held",
                        }.get(result,"collect_failed")
                    self.checks[dev_id] = result if result != "cancelled" else "untested"
                    if result == "success" and not batch.probe and dev_id in self.monitored:
                        self._close_interventions(dev_id)
                    if result == "success" and dev_id not in batch.exception_ids:
                        if not batch.verified and batch.start_offsets:
                            # A slow first authentication must not consume every
                            # remaining slot and then release the whole group at once.
                            batch.epoch=max(batch.epoch,time.monotonic()-batch.start_offsets[dev_id])
                        batch.verified = True
                    if ((result in ("auth_failed","auth_blocked") and dev_id not in batch.exception_ids)
                            or (batch.selected and result=="close_failed")
                            or getattr(self.monitor,"owner_failed",False)):
                        abort = True
                if abort:
                    for p in batch.remaining:
                        self.checks[p.id] = "skipped"
                    batch.remaining.clear()
                else:
                    limit = max(1, batch.max_parallel) if batch.verified else 1
                    while batch.remaining and len(batch.active) < limit:
                        next_id = batch.remaining[0].id
                        try:
                            self._next_login(batch)
                        except (ValueError, OSError, RuntimeError, sqlite3.Error, CollectionBusy):
                            self.checks[next_id] = "failed"
                            for p in batch.remaining:
                                self.checks[p.id] = "skipped"
                            batch.remaining.clear()
                            break
                batch.current = next(iter(batch.active), "")
                if not batch.active and not batch.remaining:
                    self.batch = None
                    return

    def _save_identity(self, id, result):
        if result in ("auth_failed", "auth_blocked", "key_changed", "role_held"):
            self.observation_scope_revision += 1
        state = self.monitor.state(id)
        profile = state.get("profile")
        if not profile:
            return
        if result == "key_changed":
            self.invalid_names.add(profile.host)
            self.captures.invalidate_owner(id)
        try:
            if profile.host in self.invalid_names:
                self.profiles.discard_hostname(profile)
                self.invalid_names.remove(profile.host)
            if result == "success" and state.get("hostname_status") == "confirmed":
                if not self.profiles.record_hostname(profile, state.get("host_key_fingerprint"),
                        state["hostname"], state["hostname_checked_at"]):
                    self.unsaved_names.add(id)
        except (ValueError, RuntimeError, OSError):
            self.unsaved_names.add(id)

    def _start_all_disposition(self, targets):
        """Return only no-op results; do not start or save credentials here."""
        if self.batch is not None:
            if self.batch.probe:
                raise ValueError("진행 중인 연결 작업을 기다려 주세요.")
            return {"ok": True, "start_state": "already_starting"}
        paused_hosts = self._paused_hosts()
        available = [p for p in targets if p.host not in paused_hosts]
        if targets and not available:
            return {"ok": True, "start_state": "all_paused"}
        if available and all(self.monitor.state(p.id).get("running") for p in available):
            return {"ok": True, "start_state": "already_running"}
        if self._ownership() in ("draining", "close_unconfirmed"):
            raise ValueError("기존 수집 연결 정리를 확인한 뒤 다시 시도하세요.")
        return None

    def _begin_sequence(self, action, id, *, targets=None, authorized=None, collection_scope=None):
        if self.batch is not None and action != "start_all":
            raise ValueError("진행 중인 연결 작업을 기다려 주세요.")
        saved = self._saved()
        single = action in ("test_one","start_one","preflight_one")
        if single and id not in saved:
            raise ValueError("등록된 WLC를 선택하세요.")
        if targets is None:
            targets = [saved[id]] if single else list(saved.values())
        review=getattr(self.profiles,"device_batch_reviews",lambda:{})()
        if single and id in review:
            raise ValueError("새 장비의 연결과 장비 유형을 먼저 확인하세요.")
        selected = action == "start_selected"
        if not selected:
            targets=[p for p in targets if p.id not in review]
        if action=="start_all" and not targets and review:
            return {"ok":True,"start_state":"registration_review_pending"}
        if action == "start_all":
            disposition = self._start_all_disposition(targets)
            if disposition is not None:
                return disposition
        paused_hosts=self._paused_hosts()
        if single and saved[id].host in paused_hosts:
            raise ValueError("일시정지한 WLC는 수집을 재개한 뒤 조회하세요.")
        paused_count=sum(p.host in paused_hosts for p in targets)
        targets=[p for p in targets if p.host not in paused_hosts]
        preflight = action in ("preflight_all","preflight_one")
        probe = preflight or action in ("test_all", "test_one")
        eligible = [p for p in targets if not self.monitor.state(p.id).get("running")]
        running_count=len(targets)-len(eligible)
        targets=eligible
        if not targets:
            if saved and action == "start_all":
                return {"ok": True}
            raise ValueError("연결할 장비를 등록하거나 진행 중인 점검을 중지하세요.")
        begin_verify = getattr(self.monitor, "begin_login_verification", None)
        only_exception=single and getattr(self.profiles,"account_override",lambda _:None)(targets[0]) is not None
        if selected or action in ("resume", "start_one"):
            exceptions = getattr(self.profiles,"exception_metadata",lambda:{})()
            if any(p.id not in exceptions for p in targets):
                begin = getattr(self.monitor, "begin_reviewed_login_verification", None)
                if getattr(self.monitor,"login_blocked",False) or (callable(begin) and not begin()):
                    raise CollectionBusy("reviewed collection start held")
        elif not only_exception:
            if callable(begin_verify):
                begin_verify()
            else:
                self.monitor.reset_login_block()
        max_parallel = getattr(self.monitor, "_max_concurrent_logins", 4)
        from .startup_recovery import CURRENT
        batch = _LoginBatch(deque(targets), probe, max_parallel=1 if selected else max_parallel,
                            preflight=preflight, startup=CURRENT.get(), selected=selected, collection_scope=collection_scope,
                            identities=self._collection_identities() if selected or action=="resume" else {},
                            review_revision=self.observation_scope_revision, registration_authorized=authorized)
        if not probe and not single and len(targets)>1 and isinstance(self.monitor, DeviceMonitor):
            window=min(_START_STAGGER_WINDOW_SECONDS, len(targets)*_START_STAGGER_STEP_SECONDS)
            batch.start_offsets=dict(zip((p.id for p in targets),stagger_offsets(len(targets),window)))
            batch.epoch=time.monotonic()
        login = self._next_login(batch)
        if not probe:
            self._collection_epoch += 1
        for p in batch.remaining:
            self.checks[p.id] = "pending"
        self.batch = batch
        try:
            Thread(target=self._finish_sequence, args=(batch, login), name="AWQM-login-sequence", daemon=True).start()
        except RuntimeError:
            self._cancel_batch()
            raise
        if action in ("test_all","preflight_all"):
            return {"ok":True,"check_scope":{"scheduled":len(targets),"paused":paused_count,"running":running_count}}
        return {"ok": True, "start_state": "starting"} if action == "start_all" else {"ok": True}

    def _cancel_exception_probe(self):
        if self._exception_probe is not None:
            token,self._exception_probe=self._exception_probe,None
            self._exception_status[token[0]]="cancelled"
            self.monitor.stop(token[0])

    def _verify_exception(self, data, profile, *, authorized=None):
        if self.batch is not None or self._exception_probe is not None or self.monitor.state(profile.id).get("running"):
            raise ValueError("해당 장비의 기존 연결 작업을 마친 뒤 확인하세요.")
        prior=self.profiles.exception_metadata().get(profile.id)
        staged=self.profiles.device_batch_reviews().get(profile.id)
        if staged is not None:
            if (staged["state"]!="auth_failed" or not self._registration_available()
                    or profile.host in self._paused_hosts()
                    or not self.profiles.trusted_role_keys(profile.id,profile.host)):
                raise ValueError("등록 장비의 인증 거부와 기존 SSH 신뢰를 먼저 확인하세요.")
        elif (prior is None and self.checks.get(profile.id)!="auth_failed"
                and self.monitor.state(profile.id).get("status")!="인증 실패"):
            raise ValueError("공통 계정 인증이 보류된 장비에만 개별 계정을 지정하세요.")
        if type(data["remember"]) is not bool:
            raise ValueError("저장 대상을 확인하세요.")
        candidate,revision=self.profiles.exception_candidate(profile,data["username"],data["password"])
        login=(self.monitor.inspect_registration(candidate,data["password"],isolated_account=True)
               if staged is not None else
               self.monitor.start(candidate,data["password"],probe=True,isolated_account=True))
        ticket=(profile.id,object())
        scope_revision=self.observation_scope_revision
        self._exception_probe=ticket
        self._exception_status[profile.id]="testing"
        self.checks[profile.id]="testing"
        def finish():
            result=login.result()
            with self.lock:
                if self._exception_probe is not ticket:
                    return
                self._exception_probe=None
                if self.closed or self.handoff_pending or (authorized is not None and not authorized()):
                    self._exception_status.pop(profile.id,None)
                    self.checks.pop(profile.id,None)
                    return
                if result=="success":
                    evidence=None
                    if staged is not None:
                        state=self.monitor.state(profile.id)
                        gate=state.get("role_check") or {}
                        role=gate.get("observed")
                        if (not self._registration_available() or profile.host in self._paused_hosts()
                                or scope_revision!=self.observation_scope_revision
                                or state.get("profile")!=candidate or not state.get("registration_authenticated")
                                or gate.get("reason")!="verified" or role not in ("mm","wlc")):
                            result="role_held"
                        else:
                            evidence=(role,state.get("registration_fingerprint"))
                    if result=="success":
                        try:
                            options={"registration_evidence":evidence} if evidence is not None else {}
                            self.profiles.save_verified_exception(profile,candidate,data["password"],
                                                                  data["remember"],revision,**options)
                            if staged is not None:
                                self.observation_scope_revision+=1
                        except (ValueError,RuntimeError,OSError,sqlite3.Error):
                            result="unsaved"
                self._save_identity(profile.id,result)
                self._exception_status[profile.id] = "collect_waiting" if result=="success" else result
                self.checks[profile.id] = result
        try:
            Thread(target=finish,name="AWQM-single-WLC-auth",daemon=True).start()
        except BaseException:
            self._cancel_exception_probe()
            raise
        return {"ok":True,"status":"testing"}

    def _configure(self, data):
        if set(data) - {"revision"} != {"action","username","password","remember","hosts"}:
            raise ValueError("공통 계정과 WLC 목록을 확인하세요.")
        if data["action"] == "configure_start" and not data["hosts"]:
            raise ValueError("점검할 WLC 관리 IP를 하나 이상 입력하세요.")
        before = self._saved()
        before_exceptions=getattr(self.profiles,"exception_metadata",lambda:{})()
        if "revision" in data and (type(data["revision"]) is not int
                                   or data["revision"] != self.observation_scope_revision):
            raise ValueError("장비 목록이나 공통 계정이 변경되었습니다. 최신 설정에서 다시 확인하세요.")
        account_changed = self.profiles.configure_shared(data["username"], data["password"], data["remember"], data["hosts"])
        after = self._saved()
        after_exceptions=getattr(self.profiles,"exception_metadata",lambda:{})()
        if account_changed or before != after:
            self.startup.retire_scope()
            self._cancel_exception_probe()
            self.observation_scope_revision += 1
            changed_ids = sorted({i for i in set(before) | set(after) if account_changed or before.get(i) != after.get(i)})
            self._record_intervention(
                "config_change",
                target="ALL" if account_changed or len(changed_ids) != 1 else changed_ids[0],
                targets=changed_ids,
                interrupted_commands=self._running_commands_for(changed_ids),
                detail="공통 계정 변경" if account_changed else "등록 장비 목록 변경",
                instant=True,
            )
        if account_changed:
            # A paused set belongs to the old account. A new identity always
            # needs an explicit selection, never an automatic resume.
            if self._paused_targets:
                self._paused_targets = ()
                self._pause_identities.clear()
                self._collection_epoch += 1
            self._cancel_batch()
            if not before_exceptions:
                self.captures.clear()
            else:
                for id in before:
                    if id not in before_exceptions or id not in after_exceptions:
                        self.captures.invalidate_owner(id)
        elif before != after:
            self._cancel_batch()
            for id in set(before) | set(after):
                if before.get(id) != after.get(id):
                    self.captures.invalidate_owner(id)
        for id, old in before.items():
            current = after.get(id)
            if current is None or current.host != old.host:
                self._close_interventions(id, removed=True)
                self._started_ids.discard(id)
                self._drop_paused((id,))
            if (current is not None and id in before_exceptions and id in after_exceptions and
                    all(getattr(current,k)==getattr(old,k) for k in ("host","fingerprint","known_hosts"))):
                continue
            if current != old or account_changed:
                self.checks.pop(id, None)
                self.unsaved_names.discard(id)
                self.monitored.discard(id)
                self._oneshot_kinds.pop(id, None)
                self.alert_conditions.pop(id, None)
                if current and (current.host, current.fingerprint, current.known_hosts) == (old.host, old.fingerprint, old.known_hosts):
                    self.monitor.stop(id)
                else:
                    self.monitor.forget(id)
                    forget_rf = getattr(self.operations.diagnostics, "forget_rf_slot", None)
                    if callable(forget_rf):
                        forget_rf(id)
        return {"ok": True}

    def capture_request(self, data):
        """Dedicated authenticated desktop POST; the snapshot never reads capture data."""
        if not isinstance(data, dict):
            raise ValueError("로컬 진단 요청을 확인하세요.")
        action, key, owner = data.get("action"), data.get("view"), data.get("id")
        with self.lock:
            if self.closed:
                raise RuntimeError("로컬 세션이 종료되었습니다.")
            valid_key = isinstance(key, str) and VIEW_KEY.fullmatch(key)
            if action == "close" and set(data) == {"action", "view"} and valid_key:
                self.captures.discard(key)
                return {"ok": True}
            if self.handoff_pending:
                raise CollectionBusy("local handoff", reason="handoff_pending")
            if not isinstance(owner, str) or owner not in self._saved():
                raise ValueError("등록된 WLC를 선택하세요.")
            if action == "open" and set(data) == {"action", "id", "snapshot_id", "view"} and valid_key:
                snapshot_id = data["snapshot_id"]
                if not isinstance(snapshot_id, str) or not SNAPSHOT_ID.fullmatch(snapshot_id):
                    raise ValueError("원문 식별자를 확인하세요.")
                view_meta = self.captures.open_recent(owner, key, snapshot_id)
                if view_meta is None:
                    return {
                        "granted": False,
                        "snapshot_id": None,
                        "reason": self.captures.unavailable_reason(owner, snapshot_id),
                    }
                return view_meta.to_dict()
            if action == "check" and valid_key:
                if (set(data) == {"action", "view", "id", "run_id", "snapshot_id"}
                        and isinstance(data["run_id"], str) and isinstance(data["snapshot_id"], str)):
                    return {"active": self.captures.active_recent(owner, key, data["snapshot_id"], data["run_id"])}
                raise ValueError("로컬 진단 요청을 확인하세요.")
            if action == "view" and valid_key:
                if set(data) == {"action", "view", "id", "command", "run_id", "snapshot_id"}:
                    if (not isinstance(data["run_id"], str) or not isinstance(data["command"], str)
                            or not isinstance(data["snapshot_id"], str)):
                        raise ValueError("실행과 명령을 확인하세요.")
                    return {"capture": self.captures.read_recent(
                        owner, key, data["snapshot_id"], data["run_id"], data["command"],
                    )}
                raise ValueError("로컬 진단 요청을 확인하세요.")
            raise ValueError("로컬 진단 요청을 확인하세요.")

    def _record_desktop_audit(self, event, target=None):
        try:
            self.operations.record(event, target)
            return True
        except (OSError, sqlite3.Error) as exc:
            record_suppressed_exception("device_web.desktop_audit", exc)
            return False

    def _saved_settings_result(self, event, changed):
        if changed and not self._record_desktop_audit(event):
            # The settings commit already succeeded. Never suggest retrying
            # a mutation just because its separate audit store failed.
            return {"ok": True, "audit_recorded": False}
        return {"ok": True}

    def _wlc_metadata_receipt(self, context, kind, raw, mode, revision, issued):
        bound = json.dumps([context, kind, sha256(raw).hexdigest(), mode, revision, issued],
                           ensure_ascii=True, separators=(",", ":")).encode("ascii")
        return revision + format(issued, "016x") + hmac.new(self._wlc_metadata_key, bound, sha256).hexdigest()

    def wlc_metadata_backup(self, data):
        """Desktop-only settings envelope. It never starts a collection."""
        error = "WLC 메타 백업 요청을 확인하세요."
        stale = "장비 또는 백업 선택이 변경되었습니다. 다시 미리보기를 확인하세요."
        if type(data) is not dict:
            raise ValueError(error)
        action, kind = data.get("action"), data.get("kind")
        if kind not in ("links", "groups", "sites") or action not in ("export", "preview", "apply"):
            raise ValueError(error)
        expected = {"action", "kind"}
        if action != "export":
            expected |= {"file", "mode"}
        if action == "apply":
            expected.add("receipt")
        if set(data) != expected:
            raise ValueError(error)
        raw, mode = None, data.get("mode")
        if action != "export":
            try:
                if type(data["file"]) is not str or not 0 < len(data["file"]) <= MAX_BACKUP_BYTES:
                    raise ValueError
                raw = data["file"].encode("utf-8")
                if len(raw) > MAX_BACKUP_BYTES or mode not in ("merge", "replace"):
                    raise ValueError
            except (UnicodeError, ValueError):
                raise ValueError(error) from None
        with self.lock:
            if self.closed:
                raise RuntimeError("로컬 세션이 종료되었습니다.")
            if self.handoff_pending:
                raise CollectionBusy(reason="handoff_pending")
            context = self.monitor._wlc_backup_context()
            if not context:
                raise ValueError("현재 수집에서 확인된 WLC가 없습니다. 장비 상태를 확인하세요.")
            verified = frozenset(pair for pair, _ in context)
            if action == "export":
                if kind == "links":
                    return {"file": self.profiles.export_wlc_links(verified).decode("ascii")}
                result = (self.profiles.export_wlc_sites(verified) if kind == "sites" else
                          self.profiles.export_wlc_groups(verified))
                return {"file": result["raw"].decode("utf-8"), "omitted": result["omitted"]}
            if action == "preview":
                previewer = {"links": self.profiles.preview_wlc_links, "groups": self.profiles.preview_wlc_groups,
                             "sites": self.profiles.preview_wlc_sites}[kind]
                preview = previewer(verified, raw, mode)
                revision = preview.pop("revision")
                return {**preview, "receipt": self._wlc_metadata_receipt(context, kind, raw, mode, revision, int(_backup_clock()))}
            receipt = data["receipt"]
            if type(receipt) is not str or not re.fullmatch(r"[0-9a-f]{144}", receipt):
                raise ValueError(stale)
            revision, issued = receipt[:64], int(receipt[64:80], 16)
            if (not 0 <= int(_backup_clock()) - issued <= 300 or not hmac.compare_digest(
                    self._wlc_metadata_receipt(context, kind, raw, mode, revision, issued), receipt)):
                raise ValueError(stale)
            if context != self.monitor._wlc_backup_context():
                raise ValueError(stale)
            restorer = {"links": self.profiles.restore_wlc_links, "groups": self.profiles.restore_wlc_groups,
                        "sites": self.profiles.restore_wlc_sites}[kind]
            changed = restorer(verified, raw, mode, revision)
            return {**self._saved_settings_result("desktop_wlc_metadata_restored", changed), "changed": changed}

    def dispatch(self, data, *, authorized=None, owner=None):
        if type(data) is not dict or not isinstance(data.get("action"), str):
            raise ValueError("요청 형식을 확인하세요.")
        action = data["action"]
        if action in ("start_selected", "selected_start_status", "selected_start_preview"):
            if any(type(data[k]) is not str or not re.fullmatch("[0-9a-f]{32}",data[k])
                   for k in ("request_id","retry_of") if k in data):
                raise ValueError("수집 요청 번호를 확인하세요.")
            if action == "selected_start_status":
                if set(data) != {"action","request_id"}:
                    raise ValueError("수집 요청 번호를 확인하세요.")
                if authorized is not None and not authorized():
                    raise ExportDenied("local session changed")
                return (self.startup.selected_receipt(owner, data["request_id"])
                        or {"ok":True,"start_state":"unknown"})
        if action=="startup_status" and set(data)=={"action"}:return self.startup.status()
        if action=="startup_recheck" and set(data)=={"action"}:return self.startup.recheck()
        if action=="startup_cancel" and set(data)=={"action","request_id"} and type(data["request_id"]) is str:
            return self.startup.cancel_request(data["request_id"])
        if action=="startup_begin":
            allowed={"action","header_revision"}
            if "password" in data:allowed|={"password","remember"}
            if (set(data)!=allowed or type(data.get("header_revision")) is not int
                    or ("password" in data and (type(data["password"]) is not str or not 1<=len(data["password"])<=1024 or type(data["remember"]) is not bool))):
                raise ValueError("정기 수집 시작 요청을 확인하세요.")
            # A second tab must be able to join an in-progress start without
            # waiting for the storage/ownership lock held by the first worker.
            return self.startup.begin({**data,"start_epoch":self._collection_epoch})
        from .startup_recovery import CURRENT
        if action in ("header_start","start_with_session_password","start_all","start_one","configure_start","resume_wlc") and CURRENT.get() is None and self.startup.pending():
            raise CollectionBusy(reason="owner_active")
        if action=="stop_all" and set(data)<={"action","confirm_reboot_observation"} and type(data.get("confirm_reboot_observation",False)) is bool:
            self.startup.cancel_preparation()
        with self.lock:
            if self.closed:
                raise RuntimeError("장비 모니터가 종료되었습니다.")
            if authorized is not None and not authorized():
                raise ExportDenied("local session changed")
            if action in ("stop_all","header_stop_one","pause_wlc","resume_wlc","test_one","retry_collection","collection_focus"):
                if "collection_scope" in data:
                    if action=="stop_all" or not data["collection_scope"] or type(data.get("id")) is not str:
                        raise ValueError("전체 중지는 전체 요약에서만 가능합니다.")
                    self._check_collection_scope(data["collection_scope"], [data["id"]])
                    data = {k:v for k,v in data.items() if k!="collection_scope"}
                if action in ("stop_all","header_stop_one") and "selection_token" in data:
                    if data["selection_token"] != self._selection_guard():
                        raise ValueError("수집 대상이 변경되었습니다. 현황에서 다시 확인하세요.")
                    data = {k:v for k,v in data.items() if k!="selection_token"}
            if action in ("pause_wlc", "resume_wlc"):
                if self._paused_targets and not (action=="pause_wlc" and type(data.get("id")) is str and data["id"] in self.monitored):
                    raise ValueError("현황에서 일시정지한 장비를 먼저 재개하세요.")
                if "selection_token" in data:
                    if data["selection_token"] != self._selection_guard():
                        raise ValueError("장비나 수집 상태가 바뀌었습니다. 현황에서 장비를 다시 확인하세요.")
                    data = {k:v for k,v in data.items() if k!="selection_token"}
            if "header_revision" in data and action in {
                    "header_start", "start_with_session_password", "pause_wlc", "resume_wlc",
                    "header_stop_one", "stop_all"}:
                revision = data["header_revision"]
                if type(revision) is not int or revision != self.observation_scope_revision or self.handoff_pending:
                    raise ValueError("장비 구성이 변경되었습니다. 새 목록에서 다시 선택하세요.")
                data = {k: v for k, v in data.items() if k != "header_revision"}
                if action == "header_stop_one":
                    profile = self._saved().get(data.get("id")) if type(data.get("id")) is str else None
                    if not profile or set(data) != {"action", "id", "confirm_reboot_observation"}:
                        raise ValueError("중지할 장비를 다시 선택하세요.")
                    if data["confirm_reboot_observation"] is not True and any(
                            not event.get("owner_wlc_id") or event["owner_wlc_id"] in (profile.id, profile.host)
                            for event in self.operations.v15.control_ledger.blocking_actions()):
                        return {"ok": False, "requires_reboot_confirmation": True}
                    action = "stop"
                    data = {"action": action, "id": profile.id}
            if self._paused_targets and action in ("configure_start", "start_all", "test_all", "test_one",
                                                   "test_wlc_exception", "retry_collection"):
                raise ValueError("트레이에서 수집을 재개한 뒤 다시 시도하세요.")
            if action == "read":
                if set(data) - {"filters"} != {"action", "id", "table", "page"}:
                    raise ValueError("조회 요청을 확인하세요.")
                id, table, page = data["id"], data["table"], data["page"]
                if ((id is not None and (not isinstance(id, str) or not ID.fullmatch(id)))
                        or table not in TABLES or type(page) is not int or page < 0):
                    raise ValueError("조회 범위를 확인하세요.")
                filters = validate_observation_filters(data.get("filters", all_filters()), table)
                return self._snapshot(id, table, page, filters=filters)
            if action == "search":
                if set(data) - {"filters"} != {"action", "table", "query", "page"}:
                    raise ValueError("검색 요청을 확인하세요.")
                table, query, page = data["table"], data["query"], data["page"]
                if (type(table) is not str or table not in SEARCH_FIELDS or type(page) is not int or page < 0
                        or type(query) is not str or len(query) > 128 or not query.strip()
                        or any(ord(ch) < 32 or ord(ch) == 127 for ch in query)):
                    raise ValueError("검색 범위를 확인하세요.")
                filters = validate_observation_filters(data.get("filters", all_filters()), table)
                return self._snapshot(None, table, page, query=query.strip(), filters=filters)
            if action == "display_groups" and set(data) == {"action"}:
                return self.profiles.display_groups()
            if action == "set_display_groups" and set(data) == {"action", "groups", "revision"}:
                if self.handoff_pending:
                    raise CollectionBusy(reason="handoff_pending")
                self.profiles.set_display_groups(data["groups"], data["revision"])
                self.observation_scope_revision += 1
                return {"ok": True}
            if action == "wlc_sites" and set(data) == {"action"}:
                return self.profiles.wlc_sites()
            if action == "set_wlc_sites" and set(data) == {"action", "group_names", "revision"}:
                if self.handoff_pending:
                    raise CollectionBusy(reason="handoff_pending")
                self.profiles.set_wlc_sites(data["group_names"], data["revision"])
                return {"ok": True}
            if action == "set_wlc_site_row" and set(data) == {"action", "id", "host", "group_name", "revision"}:
                if self.handoff_pending:
                    raise CollectionBusy(reason="handoff_pending")
                return {"ok":True,**self.profiles.set_wlc_site_row(
                    data["id"],data["host"],data["group_name"],data["revision"])}
            if action == "backup_observation_columns" and set(data) == {"action"}:
                return self.profiles.backup_observation_columns()
            if action == "restore_observation_columns" and set(data) == {"action", "columns", "revision"}:
                if self.handoff_pending:
                    raise CollectionBusy(reason="handoff_pending")
                return {"ok": True, "changed": self.profiles.restore_observation_columns(data["columns"], data["revision"])}
            if action == "display_preferences" and set(data) == {"action"}:
                return self.profiles.display_preferences()
            if action == "dashboard_release_notice" and set(data) == {"action"}:
                return self.profiles.dashboard_release_notice()
            if action == "set_display_preferences" and set(data) == {"action", "preferences"}:
                self.profiles.set_display_preferences(data["preferences"])
                return {"ok": True}
            if action == "read_raw_history_days":
                if set(data) != {"action"} or self.handoff_pending:
                    raise ValueError("로컬 수집 설정과 보관 기간을 확인하세요.")
                return {"days": self.raw_history_choice.get()}
            if action == "raw_history_days":
                if set(data) != {"action", "days"} or self.handoff_pending:
                    raise ValueError("로컬 수집 설정과 보관 기간을 확인하세요.")
                with self.raw_history_choice.lock:
                    self.raw_history_choice.set(data["days"])
                    self.raw_history_days = self.raw_history_choice.get()
                return {"ok": True, "days": self.raw_history_days}
            if action == "interval":
                if set(data) != {"action", "seconds"}:
                    raise ValueError("수집 주기를 확인하세요.")
                seconds = data["seconds"]
                changed=seconds!=self.interval
                self.profiles.set_poll_interval(seconds)
                self.monitor.configure_interval(seconds)
                self.interval = seconds
                if changed or self._collection_policy_file.exists():
                    from dataclasses import replace as _replace
                    from .collection_policy import save_collection_policy
                    ratio = self.collection_policy.offhours_ratio
                    off = min(1200, max(seconds, int(round(seconds * ratio))))
                    self.collection_policy = _replace(
                        self.collection_policy,
                        business_interval=seconds,
                        offhours_interval=off,
                        updated_at=int(time.time()),
                    )
                    save_collection_policy(self.profiles.root, self.collection_policy)
                return self._saved_settings_result("desktop_interval_changed",changed)
            if action == "quiet_collection":
                if set(data) != {"action", "enabled"} or type(data["enabled"]) is not bool:
                    raise ValueError("저빈도 수집 설정을 확인하세요.")
                changed=data["enabled"]!=self.profiles.quiet_collection()
                self.profiles.set_quiet_collection(data["enabled"])
                self.monitor.configure_quiet_collection(data["enabled"])
                from dataclasses import replace as _replace
                from .collection_policy import save_collection_policy
                self.collection_policy = _replace(
                    self.collection_policy,
                    differentiated=data["enabled"],
                    updated_at=int(time.time()),
                )
                save_collection_policy(self.profiles.root, self.collection_policy)
                return self._saved_settings_result("desktop_quiet_collection_changed",changed)
            if action == "collection_policy":
                from .collection_policy import CollectionPolicy, save_collection_policy
                if set(data) == {"action"}:
                    return {"ok": True, "policy": self.collection_policy.to_dict(), "cadence": self.collection_cadence()}
                if set(data) != {"action", "policy"} or not isinstance(data["policy"], dict):
                    raise ValueError("수집 정책 설정을 확인하세요.")
                payload = dict(data["policy"])
                payload["updated_at"] = int(time.time())
                updated = CollectionPolicy.from_dict(payload)
                changed = updated.policy_version != self.collection_policy.policy_version
                save_collection_policy(self.profiles.root, updated)
                self.collection_policy = updated
                self.interval = updated.business_interval
                self.profiles.set_poll_interval(updated.business_interval)
                self.profiles.set_quiet_collection(updated.differentiated)
                if issubclass(type(self.monitor), DeviceMonitor):
                    self.monitor.configure_collection_policy(updated)
                else:
                    self.monitor.configure_interval(updated.business_interval)
                res = self._saved_settings_result("desktop_quiet_collection_changed", changed)
                res["policy"] = updated.to_dict()
                res["cadence"] = self.collection_cadence()
                return res
            if action == "alerts":
                if set(data) != {"action", "enabled"} or type(data["enabled"]) is not bool:
                    raise ValueError("알림 설정을 확인하세요.")
                changed=data["enabled"]!=self.alerts_enabled
                if changed:
                    self.profiles.set_alerts_enabled(data["enabled"])
                    self.alerts_enabled = data["enabled"]
                    if not self.alerts_enabled:
                        self._hang_notices.clear()
                    self.alert_conditions.clear()
                return self._saved_settings_result("desktop_alerts_changed",changed)
            id = data.get("id")
            if action == "stop_all":
                if not set(data) <= {"action", "confirm_reboot_observation"}:
                    raise ValueError("전체 정기 수집 중지 요청을 확인하세요.")
                confirm_reboot = data.get("confirm_reboot_observation", False)
                if type(confirm_reboot) is not bool:
                    raise ValueError("전체 정기 수집 중지 요청을 확인하세요.")
                blocking = []
                try:
                    ops = getattr(self, "operations", None)
                    if ops is not None and hasattr(ops, "v15"):
                        blocking = ops.v15.control_ledger.blocking_actions()
                except Exception:
                    blocking = []
                if blocking and not confirm_reboot:
                    return {
                        "ok": False,
                        "requires_reboot_confirmation": True,
                        "blocking_reboot_count": len(blocking),
                        "warning": "현재 수동 재부팅 AP의 복구 관찰이 진행 중입니다. 지금 수집을 중지하면 자동 복구 확인이 결과 미확인(전역 재부팅 잠금 유지)으로 남을 수 있습니다.",
                    }
                self.startup.invalidate()
                active = set(self.monitored)
                active.update(p.id for p in self._paused_targets)
                if self.batch is not None and not self.batch.probe:
                    active.update(p.id for p in self.batch.remaining)
                active_ids = sorted(active)
                self._ap_review_stopped_at.update(dict.fromkeys(active_ids, int(time.time())))
                self._collection_epoch += 1
                interrupted = self._running_commands_for(active_ids)
                self._paused_targets = ()
                self._pause_identities.clear()
                self._cancel_batch()
                self._cancel_exception_probe()
                self.checks.clear()
                self.monitored.clear()
                self._oneshot_kinds.clear()
                self.alert_conditions.clear()
                self.monitor.stop_all()
                if active_ids:
                    self._record_intervention(
                        "stop_all",
                        target="ALL",
                        targets=active_ids,
                        interrupted_commands=interrupted,
                        detail="사용자 전체 정기 수집 중지",
                    )
                recorded = self._record_desktop_audit("desktop_collection_stopped", "all")
                return {"ok": True, "stopped": True} if recorded else {"ok": True, "stopped": True, "audit_recorded": False}
            if action in ("stop", "remove"):
                profile = self._saved().get(id) if type(id) is str else None
                if profile is None:
                    raise ValueError("장비 요청을 확인하세요.")
                if action == "remove" and set(data) == {"action", "id", "host", "revision"}:
                    if (type(data["revision"]) is not int or data["revision"] != self.observation_scope_revision
                            or data["host"] != profile.host or self.handoff_pending):
                        raise ValueError("등록 장비가 바뀌었습니다. 최신 목록에서 삭제할 장비를 다시 선택하세요.")
                elif set(data) != {"action", "id"}:
                    raise ValueError("장비 요청을 확인하세요.")
                if self._exception_probe is not None and self._exception_probe[0]==id:
                    self._cancel_exception_probe()
                if self.batch:
                    self.batch.remaining = deque(p for p in self.batch.remaining if p.id != id)
                    if self.checks.get(id) == "pending":
                        self.checks.pop(id, None)
                interrupted = self._running_commands_for((id,)) if action == "stop" else []
                if id in self._continuous_ids() or id in self._pause_identities:
                    self._collection_epoch += 1
                self.monitored.discard(id)
                self._drop_paused((id,))
                self._oneshot_kinds.pop(id, None)
                self.alert_conditions.pop(id, None)
                if action == "stop":
                    self._ap_review_stopped_at[id] = int(time.time())
                    self.captures.stop_device(id)
                    self.monitor.stop(id)
                    if not getattr(self, "_suppress_stop_intervention", False):
                        self._record_intervention(
                            "stop_wlc",
                            target=id,
                            targets=[id],
                            interrupted_commands=interrupted,
                            detail="사용자 개별 장비 정기 수집 중지",
                        )
                else:
                    self.captures.invalidate_owner(id)
                    self.checks.pop(id, None)
                    self.unsaved_names.discard(id)
                    self.monitor.forget(id)
                    forget_rf = getattr(self.operations.diagnostics, "forget_rf_slot", None)
                    if callable(forget_rf):
                        forget_rf(id)
                    self.profiles.remove(id)
                    self._ap_review_stopped_at.pop(id, None)
                    self._started_ids.discard(id)
                    self._close_interventions(id, removed=True)
                    self.observation_scope_revision += 1
                    self._registered_ids = tuple(item for item in self._registered_ids if item != id)
                self.startup.retire_target(id)
                return {"ok": True}
            if self.handoff_pending:
                # In particular, a stale tab must not change saved credentials
                # or restart a session while the operator is handing off.
                raise CollectionBusy("explicit local enable required", reason="handoff_pending")
            if action == "selected_start_preview":
                if set(data) != {"action","retry_of"}:
                    raise ValueError("복구할 수집 요청을 확인하세요.")
                ids = self._retry_ids(owner, data["retry_of"])
                mode = "resume" if self._paused_targets else "existing" if len(ids)>20 else "selected"
                return {"ok":True, "revision":self.observation_scope_revision,
                        "ids":list(ids), "mode":mode, "selection_token":self._selection_guard()}
            if action == "start_selected":
                data = dict(data)
                key = data.pop("request_id", None)
                previous = data.pop("retry_of", None)
                scope = None
                if key is not None:
                    # Check a replay before testing the current revision or binding
                    # credentials. The first admission can itself change the token.
                    allowed = {"action","ids","revision","password","mode","selection_token","collection_scope"}
                    if (not {"action","ids","revision"} <= data.keys() <= allowed
                            or type(data["ids"]) is not list or type(data["revision"]) is not int):
                        raise ValueError("수집 요청을 확인하세요.")
                    scope = (tuple(data["ids"]), data["revision"], previous,
                             data.get("mode", "selected"), data.get("selection_token"), data.get("collection_scope"))
                    receipt = self.startup.selected_receipt(owner, key, scope)
                    if receipt is not None:
                        return receipt
                ids = self._selection(data)
                if previous is not None and ids != self._retry_ids(owner, previous):
                    raise ValueError("복구 대상이 변경됐습니다. 시작 가능한 장비를 다시 확인하세요.")
                resume = data.get("mode") == "resume"
                targets = self._selected_targets(ids, resume=resume)
                identities = self._collection_identities()
                if any(p.id not in identities for p in targets):
                    raise ValueError("등록 장비가 바뀌었습니다. 현황에서 대상을 다시 선택하세요.")
                exceptions = self.profiles.exception_metadata()
                shared = any(i not in exceptions for i in ids)
                self._selection_password(data, self._saved(), shared=shared)
                if shared and not self.profiles.shared_credentials()[1]:
                    raise ValueError("공통 조회 계정의 비밀번호를 입력하세요.")
                return self.startup.begin({"action":action, "ids":ids, "header_revision":data["revision"],
                                           "selection_token":self._selection_guard(), "resume":resume,
                                           "collection_scope":data.get("collection_scope"),
                                           "authorized":authorized}, owner=owner, request_id=key,
                                          request_scope=scope, retry_of=previous,
                                          selected_identities=tuple(identities[p.id] for p in targets))
            if action == "start_with_session_password":
                if not set(data) <= {"action", "password", "remember"} or "password" not in data:
                    raise ValueError("세션 비밀번호 요청을 확인하세요.")
                pw = data.get("password")
                remember = data.get("remember", False)
                if type(pw) is not str or not pw or len(pw) > 1024 or type(remember) is not bool:
                    raise ValueError("공통 비밀번호를 입력하세요.")
                saved = self._saved()
                if not saved:
                    raise ValueError("등록된 WLC가 없습니다. 장비 및 계정에서 WLC를 먼저 등록하세요.")
                if self._paused_targets:
                    if remember:
                        raise ValueError("재개할 장비의 비밀번호는 이번 실행에만 사용하세요.")
                    self._resume_targets(password=pw)
                    self.toggle_collection_pause()
                    return {"ok":True,"resumed":True}
                disposition = self._start_all_disposition(list(saved.values()))
                if disposition is not None:
                    return disposition
                username, _, _ = self.profiles.shared_credentials()
                if not username:
                    raise ValueError("공통 조회 계정명이 등록되어 있지 않습니다.")
                if remember or not self.profiles.bind_session_password(username, pw, saved):
                    self.profiles.configure_shared(username, pw, remember, [p.host for p in saved.values()])
                self._paused_targets = ()
                result = self._begin_sequence("start_all", None)
                recorded = self._record_desktop_audit("desktop_collection_started", "session_password")
                return result if recorded else {**result, "audit_recorded": False}
            if action == "header_start":
                if set(data) != {"action"}:
                    raise ValueError("정기 수집 시작 요청을 확인하세요.")
                if self._paused_targets:
                    self.toggle_collection_pause()
                    recorded = self._record_desktop_audit("desktop_collection_started", "resume_tray")
                    return {"ok": True, "resumed": True} if recorded else {"ok": True, "resumed": True, "audit_recorded": False}
                result = self._begin_sequence("start_all", None)
                if result.get("start_state") in (None, "starting"):
                    recorded = self._record_desktop_audit("desktop_collection_started", "header")
                    if not recorded:
                        return {**result, "audit_recorded": False}
                return result
            if action == "collection_focus":
                profile = self._saved().get(id) if type(id) is str else None
                if (profile is None or set(data) != {"action","id","enabled"}
                        or type(data["enabled"]) is not bool):
                    raise ValueError("집중 관찰 요청을 확인하세요.")
                if data["enabled"] and (profile.host in self._paused_hosts() or self.batch is not None):
                    raise ValueError("정상 수집 중인 WLC만 집중 관찰할 수 있습니다.")
                return {"ok":True, **self.monitor.set_collection_focus(id,data["enabled"])}
            if action in ("pause_wlc","resume_wlc"):
                profile=self._saved().get(id) if type(id) is str else None
                allowed_keys={"action","id"} | ({"confirm_reboot_observation"} if action=="pause_wlc" else set())
                if profile is None or not ({"action","id"} <= set(data) <= allowed_keys):
                    raise ValueError("일시정지 또는 재개할 WLC를 선택하세요.")
                paused=profile.host in self._paused_hosts()
                if action=="pause_wlc":
                    confirm_reboot=data.get("confirm_reboot_observation",False)
                    if type(confirm_reboot) is not bool:
                        raise ValueError("일시정지 요청을 확인하세요.")
                    blocking=[]
                    try:
                        ops=getattr(self,"operations",None)
                        if ops is not None and hasattr(ops,"v15"):
                            blocking=[a for a in ops.v15.control_ledger.blocking_actions()
                                      if a.get("owner_wlc_id") in (id, profile.host) or not a.get("owner_wlc_id")]
                    except Exception:
                        blocking=[]
                    if blocking and not confirm_reboot:
                        return {
                            "ok": False,
                            "requires_reboot_confirmation": True,
                            "blocking_reboot_count": len(blocking),
                            "warning": "현재 수동 재부팅 AP의 복구 관찰이 진행 중입니다. 이 WLC의 수집을 중지하면 자동 복구 확인이 결과 미확인(전역 재부팅 잠금 유지)으로 남을 수 있습니다.",
                        }
                    interrupted = self._running_commands_for((id,))
                    recorded = True
                    if not paused:
                        self.profiles.set_collection_paused(profile,True)
                        recorded = self._record_desktop_audit("wlc_pause_requested",id)
                        self._record_intervention(
                            "pause_wlc",
                            target=id,
                            targets=[id],
                            interrupted_commands=interrupted,
                            detail="사용자 장비 수집 일시정지",
                        )
                    self._suppress_stop_intervention = True
                    try:
                        result = self.dispatch({"action":"stop","id":id})
                        return result if recorded else {**result, "audit_recorded": False}
                    finally:
                        self._suppress_stop_intervention = False
                if not paused:
                    return {"ok":True}
                if self.batch is not None:
                    raise ValueError("진행 중인 연결 확인이 끝난 뒤 재개하세요.")
                if (getattr(self.monitor,"login_blocked",False)
                        and id not in getattr(self.profiles, "exception_metadata", lambda:{})()):
                    raise ValueError("공통 계정 보호로 추가 로그인을 보류했습니다. 장비 및 계정에서 확인하세요.")
                self.profiles.set_collection_paused(profile,False)
                if id in getattr(self.profiles,"device_batch_reviews",lambda:{})():
                    # A pending device must remain eligible for review and explicit
                    # selection after unpausing, without an implicit login.
                    self._record_desktop_audit("wlc_resume_requested",id)
                    return {"ok":True,"start_state":"registration_review_pending"}
                try:
                    result = self._begin_sequence("start_one",id)
                except (ValueError,RuntimeError,OSError,CollectionBusy):
                    self.profiles.set_collection_paused(profile,True)
                    raise
                recorded = self._record_desktop_audit("wlc_resume_requested",id)
                return result if recorded else {**result, "audit_recorded": False}
            if action in ("test_wlc_exception","revert_wlc_exception"):
                profile=self._saved().get(id) if type(id) is str else None
                if profile is None:
                    raise ValueError("현재 등록된 WLC를 선택하세요.")
                fields={"action","id","username","password","remember"}
                binding={"host","revision"}
                if action=="test_wlc_exception" and set(data) in (fields,fields|binding):
                    staged=id in self.profiles.device_batch_reviews()
                    if (staged or binding<=set(data)) and (
                            data.get("host")!=profile.host or type(data.get("revision")) is not int
                            or data["revision"]!=self.observation_scope_revision):
                        raise ValueError("현재 연결 확인 결과에서 대상 장비를 다시 선택하세요.")
                    if profile.host in self._paused_hosts():
                        raise ValueError("일시정지한 WLC는 수집을 재개한 뒤 조회하세요.")
                    return self._verify_exception(data,profile,authorized=authorized)
                if action=="revert_wlc_exception" and set(data) in ({"action","id"},{"action","id"}|binding):
                    if binding<=set(data) and (data["host"]!=profile.host or type(data["revision"]) is not int
                            or data["revision"]!=self.observation_scope_revision):
                        raise ValueError("현재 등록 목록에서 공통 계정으로 복귀할 장비를 다시 선택하세요.")
                    if self._exception_probe or self.batch:
                        raise ValueError("진행 중인 연결 작업을 기다려 주세요.")
                    self.profiles.revert_exception(profile)
                    self.observation_scope_revision+=1
                    self._exception_status.pop(id,None)
                    self.monitor.stop(id)
                    self.monitored.discard(id)
                    self.checks.pop(id,None)
                    return {"ok":True,"status":"common"}
                raise ValueError("개별 계정 요청을 확인하세요.")
            if action == "wan_slow_link":
                if set(data) != {"action","id","enabled"} or type(data["enabled"]) is not bool or type(id) is not str:
                    raise ValueError("저속망 설정 요청을 확인하세요.")
                profile = self._saved().get(id)
                if profile is None:
                    raise ValueError("현재 등록된 WLC를 확인하세요.")
                self.profiles.set_wan_slow_link(profile, data["enabled"])
                return {"ok": True}
            if action == "device_role":
                role = data.get("role")
                if (set(data) - {"host"} != {"action", "id", "role"}
                        or type(id) is not str or role not in ("wlc", "mm")):
                    raise ValueError("장비 역할 설정 요청을 확인하세요.")
                profile = self._saved().get(id)
                if profile is None or data.get("host", profile.host) != profile.host:
                    raise ValueError("현재 등록된 장비를 확인하세요.")
                if id in getattr(self.profiles,"device_batch_reviews",lambda:{})():
                    raise ValueError("신규 장비의 연결 확인과 유형 선택을 먼저 마치세요.")
                if self.profiles.device_role(profile) == role:
                    return {"ok": True, "id": id, "role": role}
                if self._exception_probe is not None and self._exception_probe[0] == id:
                    self._cancel_exception_probe()
                if self.batch:
                    self.batch.remaining = deque(p for p in self.batch.remaining if p.id != id)
                    self.batch.retired.add(id)
                self._drop_paused((id,))
                self.monitored.discard(id)
                self.checks.pop(id, None)
                self.alert_conditions.pop(id, None)
                self._oneshot_kinds.pop(id, None)
                self._exception_status.pop(id, None)
                self.unsaved_names.discard(id)
                self.observation_scope_revision += 1
                self.monitor.forget(id)
                self.captures.invalidate_owner(id)
                gate = getattr(self.monitor, "role_gate", None) or getattr(self.monitor, "registration_gate", None)
                if gate:
                    gate.revoke_session(id)
                forget_rf = getattr(self.operations.diagnostics, "forget_rf_slot", None)
                if callable(forget_rf):
                    forget_rf(id)
                self.profiles.set_device_role(profile, role)
                self.startup.retire_target(id)
                result = self._saved_settings_result("desktop_device_role_changed", True)
                return {**result, "id": id, "role": role}
            if action == "memory_collection":
                if set(data)!={"action","id","enabled"} or type(data["enabled"]) is not bool:
                    raise ValueError("메모리 수집 요청을 확인하세요.")
                profile=self._saved().get(id)
                if profile is None:
                    raise ValueError("현재 등록된 WLC를 확인하세요.")
                self.profiles.set_memory_enabled(profile,data["enabled"])
                return {"ok":True}
            if action == "preview_roster_replacement":
                if (set(data) != {"action", "hosts", "username", "revision"}
                        or type(data["revision"]) is not int
                        or data["revision"] != self.observation_scope_revision or self.handoff_pending):
                    raise ValueError("등록 장비가 바뀌었습니다. 최신 목록에서 다시 확인하세요.")
                result = self.profiles.replacement_impact(data["hosts"], data["username"])
                counts = result["counts"]
                changed = counts["added"] > 0 or counts["removed"] > 0
                return {"counts": counts,
                        "removed_running": sum(bool((self.monitor.state(slot) or {}).get("running"))
                                               for slot in result["removed_slots"]),
                        "batch_cancelled_if_applied": changed and self.batch is not None,
                        "probe_cancelled_if_applied": changed and self._exception_probe is not None,
                        "ap_watch_impact": "unverified"}
            if action == "preview_device_batch":
                if (set(data) != {"action", "raw", "revision"} or type(data["revision"]) is not int
                        or data["revision"] != self.observation_scope_revision):
                    raise ValueError("장비 목록이 바뀌었습니다. 최신 목록에서 다시 확인하세요.")
                return self.profiles.preview_device_batch(data["raw"])
            if action == "choose_device_batch_role":
                profile=self._saved().get(id) if type(id) is str else None
                if (set(data)!={"action","id","host","revision","role"} or profile is None
                        or data["host"]!=profile.host or type(data["revision"]) is not int
                        or data["revision"]!=self.observation_scope_revision or data["role"] not in ("wlc","mm")
                        or self.batch is not None or self._exception_probe is not None
                        or not self._registration_available() or self.monitor.state(id).get("running")
                        or not self.profiles.record_device_batch_role_intent(profile,data["role"])):
                    raise ValueError("신뢰된 장비에서 유형을 확인하지 못한 경우에만 선택할 수 있습니다.")
                self.observation_scope_revision+=1
                return {"ok":True,"state":"role_unknown"}
            if action == "recheck_device_batch_role":
                profile=self._saved().get(id) if type(id) is str else None
                review=self.profiles.device_batch_reviews().get(id,{})
                if (set(data)!={"action","id","host","revision"} or profile is None
                        or data["host"]!=profile.host or not review.get("can_choose_role")
                        or review.get("requested_role") not in ("mm","wlc")):
                    raise ValueError("최신 장비 목록에서 수동 유형을 확인해 주세요.")
                return self._begin_registration(
                    {"action":"verify_device_batch","ids":[id],"revision":data["revision"]},
                    authorized=authorized, preserve_hold=True)
            if action in ("verify_device_batch","verify_start_device_batch"):
                return self._begin_registration(data,authorized=authorized,
                                                preserve_hold=action=="verify_start_device_batch")
            if action in ("stage_device_batch","stage_first_device_batch"):
                first=action=="stage_first_device_batch"
                fields={"action","raw","revision"}
                if first:
                    fields.update(("username","password","remember"))
                if (set(data)!=fields or type(data["revision"]) is not int
                        or data["revision"]!=self.observation_scope_revision):
                    raise ValueError("장비 목록이 바뀌었습니다. 최신 목록에서 다시 확인하세요.")
                if self.batch or self._exception_probe or not self._registration_available():
                    raise ValueError("진행 중인 연결 작업과 수집 소유권을 확인하세요.")
                added=(self.profiles.stage_first_device_batch(
                           data["raw"],data["username"],data["password"],data["remember"])
                       if first else self.profiles.stage_shared_devices(data["raw"]))
                self._saved()
                self.observation_scope_revision+=1
                return {"ok":True,"added":added,"revision":self.observation_scope_revision}
            if action == "append_devices":
                if (set(data)!={"action","hosts","revision"} or type(data["revision"]) is not int
                        or data["revision"]!=self.observation_scope_revision):
                    raise ValueError("등록 장비가 바뀌었습니다. 최신 목록을 확인한 뒤 다시 추가하세요.")
                added=self.profiles.append_shared_devices(data["hosts"])
                self._saved()
                self.observation_scope_revision += 1
                return {"ok":True,"added":added}
            if action in ("configure", "configure_start"):
                return self._configure(data)
            if action in ("test_all", "start_all", "preflight_all") and set(data) == {"action"}:
                return self._begin_sequence(action, None)
            if action == "retry_collection" and type(id) is str:
                # A manual refresh can only wake the same existing collector.
                # Only the original two-field retry explicitly authorizes a restart.
                running_only = set(data) != {"action","id"}
                if running_only and (set(data) != {"action","id","running_only","header_revision"}
                        or data["running_only"] is not True or type(data["header_revision"]) is not int
                        or data["header_revision"] != self.observation_scope_revision):
                    raise ValueError("장비 구성이 변경되었습니다. 새 목록에서 다시 선택하세요.")
                profile=self._saved().get(id)
                if profile is None:
                    raise ValueError("등록된 WLC를 선택하세요.")
                if id in getattr(self.profiles,"device_batch_reviews",lambda:{})():
                    raise ValueError("신규 장비의 연결 확인과 유형 선택을 먼저 마치세요.")
                if profile.host in self._paused_hosts():
                    raise ValueError("일시정지한 WLC는 수집을 재개한 뒤 조회하세요.")
                state = self.monitor.state(id)
                if state.get("running"):
                    status = self.monitor.request_poll(id)
                    if status is not None or not running_only:
                        return {"ok":True, "status":status or "existing_retry"}
                if running_only:
                    raise ValueError("현재 점검 중인 장비만 지금 수집할 수 있습니다.")
                self._begin_sequence("start_one", id)
                return {"ok":True, "status":"requested"}
            if action in ("test_one","preflight_one") and isinstance(id, str):
                # A slot ID can be reused when another tab replaces the roster.
                if set(data) != {"action","id","selection_token"} or data["selection_token"] != self._selection_guard():
                    raise ValueError("장비나 계정이 변경되었습니다. 현황에서 대상을 다시 선택하세요.")
                return self._begin_sequence(action, id)
            raise ValueError("장비 설정 요청을 확인하세요.")
