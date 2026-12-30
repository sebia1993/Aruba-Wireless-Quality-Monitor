"""User-owned diagnostic runtime fed by the existing desktop collection slots."""

from collections import Counter, defaultdict
from contextlib import ExitStack, closing, contextmanager
import errno
import json
from hashlib import sha256
import os
from pathlib import Path
from types import MappingProxyType
import secrets
import shutil
import sqlite3
import threading
import time

from .association_history import AssociationHistory
from .cli_response import receive_reply
from .collection_restart import restart_collection_gap
from .cluster import (
    CLUSTER_COMMANDS,
    MEMBERSHIP, AP_LOAD, CLIENT_LOAD,
    LOAD_COMMANDS,
    cluster_parsed_table,
    redact_cluster_output,
)
from .controller_resources import MEMORY
from .diagnostic_view import DiagnosticView
from .desktop_client_table import ClientTables
from .desktop_client_cohort import (ACTIVE, ASSOCIATION, DesktopScope, INVENTORY, desktop_inventory_identity,
                                    desktop_round_attempts, routine_parser_times_mismatch,
                                    verify_corroborated_batch)
from .dpapi import DPAPIError
from .field_validation import fingerprint
from .fs_safe import cleanup_stale_temp_files
from .health_metrics import CollectionGapHistory, HealthSampler, awake_monotonic
from .internal_diagnostics import record_suppressed_exception
from .observed_defaults import ObservedRadio
from .regular_connections import RegularConnections, ConnectionSnapshot
from .incidents import Incidents
from .local_capture import RECENT_MAX_SNAPSHOTS
from .manual_jobs import ManualReservations, ReservationRejected, load_manual_policy
from .selected_history import SelectedHistory
from .service_config import Config, Target, fixed_local, safe_path, core_only_enabled
from .diagnostic_runtime import ClusterAliasError, DashboardPublication, build_diagnostic_runtime
from .storage import (
    DatabaseCheckTimeout, DatabaseIntegrityFailure, FutureDatabaseSchema, ObservationDiskProtection,
    PendingRecoveryError, Store, collection_disk_level, disk_level_with_recovery, require_supported_schema,
)
from .storage_threshold import CollectionDiskStop
from .worker import DIAGNOSTIC_COMMANDS, CLUSTER_PERIOD_POLLS

RADIO = "show ap radio-summary"
CPU = "show cpuload"
SUPPLEMENTAL_ROUND_BUDGET = 60
_SHUTDOWN_DB_BUDGET_SECONDS = 15
_DISK_RESUME_DB_BUDGET_SECONDS = 0.35


class DesktopStorageUnavailable(RuntimeError):
    """Fixed, path-free desktop storage failure category for local HTTP responses."""

    def __init__(self, reason, message):
        super().__init__(message)
        self.reason = reason


def _storage_busy(exc):
    # Windows sharing violations are transient. Never retry access denied,
    # an invalid path, an integrity failure or a rejected schema.
    if isinstance(exc, OSError):
        return getattr(exc, "winerror", None) in (32, 33)
    if not isinstance(exc, sqlite3.Error):
        return False
    code = getattr(exc, "sqlite_errorcode", 0) & 0xFF
    if code:
        return code in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED)
    return str(exc).lower().startswith(("database is locked", "database table is locked", "database is busy"))


def _classify_open_writer_error(exc):
    """Map internal storage startup exceptions to fixed categorical codes without leaking paths."""
    if isinstance(exc, (FutureDatabaseSchema, DatabaseIntegrityFailure)):
        return exc.code, str(exc)
    if isinstance(exc, ClusterAliasError):
        return (
            "storage_cluster_aliases_invalid",
            "클러스터 별칭 설정을 적용할 수 없습니다. cluster-aliases.json의 장비 목록과 주소가 현재 등록 정보와 일치하는지 확인하세요.",
        )
    if isinstance(exc, DatabaseCheckTimeout):
        return (
            "storage_check_timeout",
            "기존 이력 DB 무결성 검사 시간이 초과되었습니다. 손상 여부는 확인되지 않았습니다. 디스크 작업이 끝난 후 다시 시도하세요.",
        )
    if isinstance(exc, PendingRecoveryError):
        return (
            "storage_recovery_conflict",
            "이전 수집에서 저장 대기 중인 관측을 복구하지 못했습니다. 이력 파일을 삭제하지 말고 원본을 보존한 뒤 복구를 요청하세요.",
        )
    if _storage_busy(exc):
        return (
            "storage_locked",
            "진단 DB가 잠겨 있습니다. 다른 저장 작업이 끝난 뒤 같은 앱에서 점검을 다시 시작하세요. 잠금을 강제로 풀거나 이력을 삭제하지 마세요.",
        )
    if isinstance(exc, DPAPIError):
        return (
            "dpapi_unavailable",
            "Windows DPAPI 보호 저장소 접근에 실패했습니다. Windows 사용자 세션 상태를 확인하세요.",
        )
    if isinstance(exc, PermissionError):
        return (
            "storage_permission_denied",
            "진단 저장소 접근 권한이 없습니다. 데이터 폴더 권한과 읽기 전용 속성을 확인하세요.",
        )
    if isinstance(exc, sqlite3.Error):
        code = getattr(exc, "sqlite_errorcode", 0) & 0xFF
        detail = str(exc).lower()
        if code == sqlite3.SQLITE_IOERR:
            return (
                "storage_io_error",
                "이력 DB를 읽거나 쓰는 중 입출력 오류가 발생했습니다. 저장 장치 상태를 확인하고 기존 파일을 보존하세요.",
            )
        if code == sqlite3.SQLITE_CANTOPEN:
            return (
                "storage_open_failed",
                "이력 DB 파일을 열 수 없습니다. 데이터 폴더와 파일에 현재 Windows 계정으로 접근할 수 있는지 확인하세요.",
            )
        if code == sqlite3.SQLITE_READONLY or "readonly" in detail:
            return (
                "storage_permission_denied",
                "진단 데이터베이스가 읽기 전용 상태입니다. 데이터 폴더 권한과 읽기 전용 속성을 확인하세요.",
            )
        if code == sqlite3.SQLITE_FULL or "disk is full" in detail:
            return (
                "disk_protection",
                "진단 저장 공간이 부족하여 데이터베이스를 열 수 없습니다. 디스크 여유 공간을 확보하세요.",
            )
        if code in (sqlite3.SQLITE_CORRUPT, sqlite3.SQLITE_NOTADB):
            return (
                "database_integrity_failed",
                "진단 DB 무결성 검사에 실패했습니다. 기존 DB를 보존하고 복구 절차를 확인하세요.",
            )
        return (
            "storage_sqlite_error",
            "진단 데이터베이스를 열 수 없습니다. 저장 공간과 접근 권한을 확인하세요.",
        )
    if isinstance(exc, ValueError):
        detail = str(exc).lower()
        if any(token in detail for token in ("reparse", "unsafe", "escapes", "fixed local", "local fixed", "unc paths", "separate from service")):
            return (
                "storage_path_rejected",
                "진단 저장소 경로 검사에 실패했습니다. 데이터 폴더에 바로가기·심볼릭 링크·정션 또는 허용되지 않는 파일이 있는지 확인하세요.",
            )
        return (
            "storage_config_invalid",
            "진단 저장소 설정 또는 정책 파일 형식을 확인하세요.",
        )
    if isinstance(exc, OSError):
        if exc.errno == errno.ENOSPC:
            return (
                "disk_protection",
                "진단 저장 공간이 부족하여 저장소를 열 수 없습니다. 디스크 여유 공간을 확보하세요.",
            )
        if exc.errno in (errno.EACCES, errno.EPERM, errno.EROFS):
            return (
                "storage_permission_denied",
                "진단 저장소 접근 권한이 없습니다. 데이터 폴더 권한과 읽기 전용 속성을 확인하세요.",
            )
        return (
            "storage_io_error",
            "진단 저장소 입출력 오류가 발생했습니다. 저장 공간과 접근 권한을 확인하세요.",
        )
    return (
        "storage_open_failed",
        "진단 저장소를 열 수 없습니다. 저장 공간과 접근 권한을 확인하세요.",
    )


def _safe_user_root(root):
    path = Path(root).absolute()
    if path.name != "data" or any(p.is_symlink() or getattr(p, "is_junction", lambda: False)()
                                  for p in (path, *path.parents)):
        raise ValueError("unsafe desktop data root")
    path = fixed_local(path)
    common = Path(os.environ.get("ProgramData", r"C:\ProgramData")).resolve()
    if path.is_relative_to(common):
        raise ValueError("desktop data must be separate from service storage")
    return path


class _LocalStore(Store):
    # A returning desktop may have years of RF rows in core.db. Keep the
    # read-only check mandatory, but give slower Windows disks time to scan.
    _integrity_timeout = 30.0

    def _save_observations(self, rows, max_items):
        active = getattr(self, "_active_round_stage", None)
        sink = self._round_payload_sink if active and active[2] == threading.get_ident() else None
        return super()._save_observations(rows,max_items,on_commit=self._commit_keys,
                                          on_committed_payload=sink)

    @contextmanager
    def capture_radio_stage(self, observed_at):
        """Hash canonical staged values admitted to this writer pulse only."""
        hashes = {}
        if type(observed_at) is not int or not 0 <= observed_at <= 253402300799:
            raise ValueError("invalid Radio observation timestamp")
        overflow = False
        def record(staged):
            nonlocal overflow
            if overflow:
                return
            for rid, stamp, raw, _ in staged:
                if stamp == observed_at:
                    if rid in hashes or len(hashes) >= 6000:
                        hashes.clear()
                        overflow = True
                        break
                    hashes[rid] = sha256(raw.encode("utf-8")).digest()
        with self.lock:
            if getattr(self, "_round_payload_sink", None) is not None:
                raise RuntimeError("nested Radio receipt scope")
            self._round_payload_sink = record
            receipt = MappingProxyType(hashes)
            self._active_round_stage = (observed_at, receipt, threading.get_ident())
            try:
                yield receipt
            finally:
                self._round_payload_sink = None
                self._active_round_stage = None
                hashes.clear()

    def corroborated_ap_round(self, ap_id, observed_at, staged_hashes):
        """Use the entire current AP set only if every value was staged here."""
        active = getattr(self, "_active_round_stage", None)
        if (not isinstance(ap_id, str) or active is None
                or active[0] != observed_at or active[1] is not staged_hashes
                or active[2] != threading.get_ident()):
            return None
        current = self.committed_ap_round(ap_id, observed_at)
        if current is None:
            return None
        prefix = ap_id + ":"
        staged = Counter(digest for rid, digest in staged_hashes.items() if rid.startswith(prefix))
        if len(staged_hashes) > 6000 or Counter(sha256(raw.encode("utf-8")).digest() for raw in current) != staged:
            return None
        return current

    def corroborated_site_round(self, site, observed_at, staged_hashes, *, payloads=None):
        """Check every available AP cohort in one bounded SQLite read snapshot."""
        active = getattr(self, "_active_round_stage", None)
        if (not isinstance(site, str) or not site or ":" in site or "\x00" in site or len(site) > 200
                or active is None or active[0] != observed_at or active[1] is not staged_hashes
                or active[2] != threading.get_ident() or not staged_hashes):
            return {}
        prefix = site + ":"
        stage = defaultdict(dict)
        for rid, digest in staged_hashes.items():
            if rid.startswith(prefix):
                stage[rid.rpartition(":")[0]][rid] = digest
        if not stage:
            return {}
        try:
            core = safe_path(self.root, "core.db")
            for suffix in ("-wal", "-shm", "-journal"):
                safe_path(self.root, core.name + suffix)
            with self.lock, self._read_db(core) as db:
                db.execute("BEGIN")
                if db.execute("SELECT 1 FROM pending LIMIT 1").fetchone():
                    return {}
                rows = db.execute(
                    "SELECT radio_id,observed_at,"
                    "CASE WHEN length(payload)<=8192 THEN payload END FROM latest "
                    "WHERE radio_id>=? AND radio_id<? ORDER BY radio_id LIMIT 6001",
                    (prefix, site+";"),
                ).fetchall()
        except (sqlite3.Error, OSError, ValueError):
            return {}
        if len(rows) > 6000:
            return {}
        actual = defaultdict(dict)
        disqualified = set()
        for rid, at, raw in rows:
            ap = rid.rpartition(":")[0]
            if ap not in stage or ap in disqualified:
                continue
            if rid not in stage[ap] or at != observed_at or raw is None or len(actual[ap]) >= 32:
                disqualified.add(ap)
                continue
            actual[ap][rid] = (sha256(raw.encode("utf-8")).digest(), raw)
        verified = {}
        for ap, expected in stage.items():
            rows = actual.get(ap)
            if (ap in disqualified or rows is None or rows.keys() != expected.keys()
                    or any(digest != rows[rid][0] for rid, digest in expected.items())):
                continue
            verified[ap] = tuple(sorted(expected.items()))
            if payloads is not None:
                payloads[ap] = tuple(raw for _, raw in rows.values())
        return verified

    def _commit_keys(self, keys):
        self.new_sample_keys = frozenset(keys)

    def committed_ap_round(self, ap_id, observed_at):
        """Return the entire committed AP Radio set, not proof of its owner or round."""
        if (not isinstance(ap_id, str) or not 0 < len(ap_id) <= 240 or "\x00" in ap_id
                or type(observed_at) is not int or not 0 <= observed_at <= 253402300799):
            return None
        try:
            core = safe_path(self.root, "core.db")
            for suffix in ("-wal", "-shm", "-journal"):
                safe_path(self.root, core.name + suffix)
            with self.lock, self._read_db(core) as db:
                db.execute("BEGIN")
                rows = db.execute(
                    "SELECT radio_id,observed_at,payload FROM latest "
                    "WHERE radio_id>=? AND radio_id<? ORDER BY radio_id LIMIT 33",
                    (ap_id+":", ap_id+";"),
                ).fetchall()
                pending = db.execute("SELECT 1 FROM pending LIMIT 1").fetchone()
        except (sqlite3.Error, OSError, ValueError):
            return None
        if (pending or not 0 < len(rows) <= 32
                or any(not isinstance(rid, str) or not rid.startswith(ap_id+":") or at != observed_at
                       or not isinstance(raw, str) or len(raw) > 8192 for rid, at, raw in rows)):
            return None
        return tuple(raw for _, _, raw in rows)

    @contextmanager
    def _db(self, path, **kwargs):
        path = safe_path(self.root, Path(path).name)
        for suffix in ("-wal", "-shm", "-journal"):
            safe_path(self.root, path.name + suffix)
        with super()._db(path, **kwargs) as db:
            yield db


class _ReadStore(Store):
    """No directory creation, migration, journal change, recovery or writer handle."""
    def __init__(self, root):
        self.root = root
        self.lock = threading.RLock()
        self.mode = "diagnostic"

    @contextmanager
    def _db(self, path, **kwargs):
        path = safe_path(self.root, Path(path).name)
        db = sqlite3.connect(path.as_uri()+"?mode=ro", uri=True, timeout=2)
        try:
            db.execute("PRAGMA query_only=ON")
            require_supported_schema(db)
            yield db
        finally:
            db.close()

    def _read_db(self, path):
        # Standalone UI owns no pool or writable SQLite handle.
        return self._db(path)

    def pending_raw(self, radio_id, start, end):
        """Only an overlapping staged key can change this raw Radio series."""
        with self.lock, self._db(self.root / "core.db") as db:
            return db.execute(
                "SELECT 1 FROM pending WHERE radio_id=? AND observed_at>=? AND observed_at<? LIMIT 1",
                (radio_id, start, end),
            ).fetchone() is not None

    def has_ledger(self):
        if not safe_path(self.root, "core.db").is_file():
            return False
        with self._db(self.root / "core.db") as db:
            if db.execute("SELECT value FROM metadata WHERE key='mode'").fetchone() != ("diagnostic",):
                raise ValueError("diagnostic database required")
            return bool(db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='rf_incidents'").fetchone())

    def snapshot(self, *, radio_hashes_for=None):
        if not safe_path(self.root, "core.db").is_file():
            return {"mode":"diagnostic", "radios":[], "events":[], "pending_writes":0}
        return super().snapshot(radio_hashes_for=radio_hashes_for)


class _BorrowedShell:
    """Only a running slot can lend its authenticated channel for scheduled read-only CLI."""
    def __init__(self, session):
        self.source = session
        self.deadline = 0
        self.last_reply_at = None
        self.focus_version_at = None
        self.confirmed_version = False
        self.stopped = None

    @property
    def transport(self):
        return self.source.transport

    def run_response(self, name, *, target=None, timeout=30, idle_timeout=10):
        remaining = min(timeout, self.deadline-time.monotonic())
        if self.stopped.is_set() or remaining < 1:
            raise TimeoutError("desktop collection budget exhausted")
        try:
            reply = receive_reply(self.source, name, target=target, timeout=remaining,
                                  idle_timeout=min(remaining,idle_timeout))
            if name == "show version":
                ev = reply.evidence
                self.confirmed_version = (ev.source == "ssh" and ev.command_key == name
                                          and ev.prompt_status == "matched" and ev.echo_status != "mismatch"
                                          and ev.sequence is not None)
            return reply
        finally:
            self.last_reply_at = time.monotonic()

    def run(self, name, target=None, timeout=30, idle_timeout=10):
        return self.run_response(name,target=target,timeout=timeout,idle_timeout=idle_timeout).text

    def close(self):
        # DeviceMonitor exclusively owns the real transport and its confirmed close.
        pass


def _no_connection(target):
    raise RuntimeError("a desktop diagnostic worker requires its existing device slot")


class LocalDiagnostics:
    _receives_routine_receipts = True

    def __init__(self, root, *, profiles, usage=shutil.disk_usage, core_only=None, startup_storage=None):
        from .storage_locations import resolve_runtime_storage_locations,require_desktop_startup_storage
        if startup_storage is None:
            self.root=_safe_user_root(root)
            startup_storage=resolve_runtime_storage_locations(self.root.parent,owner="desktop")
        else:
            require_desktop_startup_storage(startup_storage.state,startup_storage)
            self.root=Path(root).absolute()
        from .manual_history_raw_candidate import require_raw_candidate_startup_clear
        require_raw_candidate_startup_clear(startup_storage.state)
        if self.root!=startup_storage.collection:
            raise ValueError("desktop diagnostics do not match approved storage")
        self.storage_paths=startup_storage
        self.state_root=startup_storage.state
        self.core_only = core_only_enabled(self.state_root) if core_only is None else bool(core_only)
        self._profiles = profiles
        self._usage = usage
        self._lock = threading.RLock()
        self._key = secrets.token_bytes(32)
        self._runtime = self._resources = self._heartbeat = self._stop = None
        self._targets = {}
        self._manual = self._config = None
        self._client_tables = ClientTables(self)
        self._reader = _ReadStore(self.root)
        self._view = DiagnosticView(self._reader, time.time, key=self._key)
        self._view.regular_connections = ConnectionSnapshot()
        self._view.hang_storage_problem = lambda: bool(getattr(getattr(self._runtime, "engine", None), "hang_errors", ()))
        self._publication = DashboardPublication(self._view)
        self._error = None
        self._storage_failure = None
        self._level = "unknown"
        self._disk_stop = CollectionDiskStop(self.state_root, self.root)
        self._writer_stopped_low = False
        self._resume_state = None
        self._disk_resume_hold = None
        self._disk_resume_proven = None
        self._disk_resume_reservation = None
        from .storage_growth_ledger import StorageGrowthLedger
        self.storage_growth=StorageGrowthLedger(self.state_root)
        self._next_growth_sample=0.0
        self._disk_warning_event=None
        self._persisted_backup_event=self._read_scheduled_backup_event()
        self._last_status = {}
        self._health = HealthSampler("desktop")
        self._collection_gaps = CollectionGapHistory(self.root)
        self._poll_interval = lambda previous_at, now: 60
        self._bindings = {}
        self._desktop_inventory = {}
        self._desktop_current_radio = {}
        self._desktop_current_clients = {}
        self._captures = None
        self.focus_host = None
        self.focus_enabled = lambda slot: False
        try:
            self._restore_view()
            if self._disk_stop.held():
                self._fail("disk_protection")
        except (ValueError, OSError, sqlite3.Error) as exc:
            self._fail(getattr(exc, "code", type(exc).__name__), failure=_classify_open_writer_error(exc))

    def _restore_view(self):
        self._view.incidents = Incidents(self._reader, initialize=False) if self._reader.has_ledger() else None
        self._view.publish({}, current=())
        self._view.publish({"paused":True}, available=False)

    def view(self):
        return self._view

    def client_table(self, action, ap_token, *, owner, valid):
        """Authenticated Desktop actions never read a wire on the HTTP caller."""
        with self._lock:
            return self._client_tables.request(action, ap_token, owner=owner, valid=valid)

    def clear_client_tables(self, owner):
        with self._lock:
            self._client_tables.clear(owner=owner)

    def supplemental_periods(self):
        """Read current policy without waiting on SSH or creating a worker."""
        runtime=None
        if self._lock.acquire(blocking=False):
            try:
                runtime=self._runtime
            finally:
                self._lock.release()
        plans={}
        if runtime is not None:
            for slot,worker in runtime.engine.workers.items():
                plan=worker.collection_period_plan()
                if plan is not None:
                    rep=runtime.engine.cluster_monitor
                    plans[slot]={r["command"]:{
                        "effective_seconds":r["effective_seconds"],
                        "status":("representative_only" if r["representative"] and
                                  (rep is None or not rep.is_representative(slot)) else r["status"]),
                    } for r in plan["commands"]}
        return [{"command":p.name,"seconds":p.interval,"factor":None,
                 "label":{MEMBERSHIP:"클러스터 멤버십",AP_LOAD:"클러스터 AP 부하",CLIENT_LOAD:"클러스터 단말 부하"}[p.name],
                 "condition":"cluster_member" if p.name==MEMBERSHIP else "representative",
                 "controllers":[{"id":slot,**plan[p.name]} for slot,plan in sorted(plans.items()) if p.name in plan]}
                for p in CLUSTER_PERIOD_POLLS]

    def ap_watch_workers(self):
        """Do not wait for a writer or create a worker to describe AP watch readiness."""
        if not self._lock.acquire(blocking=False):
            return None
        try:
            return dict(self._runtime.engine.workers) if self._runtime is not None and not self._error else None
        finally:
            self._lock.release()

    def status(self):
        with self._lock:
            return self._storage_status(self._last_status, self._runtime, self._error, self._resume_state)

    def _storage_status(self, stats, runtime, error, resume_state):
        return {**stats, "root":str(self.root), "disk_level":self._level,
                "storage_error":error, "writer_active":runtime is not None,
                "resume_state":resume_state}

    def history_storage(self):
        """Public, path-free storage state for read-only operator surfaces."""
        # DeviceWeb reads this while holding its own lock. Never wait on
        # writer setup or on a publication that may need the monitor lock.
        return self._history_storage(self._error, self._storage_failure, self._runtime, self._resume_state)

    @staticmethod
    def _history_storage(error, failure, runtime, resume_state):
        disk_low = error == "disk_protection" or (failure and failure[0] == "disk_protection")
        state = {"suspended": error is not None,
                 "reason": "disk_low" if disk_low else "write_unavailable" if error is not None else None}
        if disk_low and resume_state == "checking_storage":
            state["resume_state"] = "checking_storage"
        if error and failure:
            state["failure"] = {"reason": failure[0], "error": failure[1]}
        elif not error and runtime:
            hold = runtime.maintenance.maintenance.hold_reason
            if hold:
                message = ("이력 관리 상태 파일(maintenance.json)을 저장할 수 없습니다. 쓰기 권한과 여유 공간을 확인하세요."
                           if hold == "maintenance_state_unwritable" else
                           "이력 관리 상태 파일(maintenance.json)의 형식이 잘못됐습니다. 원본을 보존한 채 파일 형식을 확인하세요.")
                state["warning"] = {"reason": hold, "error": message + " 자동 정리와 백업을 보류하고 점검은 계속합니다."}
        return state

    def collector_health(self):
        """Small cached DTO for the local status bar, without paths/DB reads."""
        return self.overview_snapshot()[1]

    def overview_snapshot(self):
        """Read a completed publication without waiting for disk work.

        Only for display. Writer/backup decisions still use locked status().
        Keep local references so a concurrent restart cannot invalidate them.
        """
        def count(value):
            return value if type(value) is int and 0 <= value < 2**53 else None
        stats, runtime = self._last_status, self._runtime
        error, failure, resume = self._error, self._storage_failure, self._resume_state
        storage = self._storage_status(stats, runtime, error, resume)
        health = stats.get("health") or {}
        gap = runtime.engine.store.restart_gap if runtime else None
        return storage, {"database_bytes":count(stats.get("database_bytes")),
                         "rss_bytes":count(health.get("rss_bytes")),
                         "rss_warning":health.get("rss_warning") is True,
                         "gap_history":self._collection_gaps.snapshot(),
                         "history_storage":self._history_storage(error, failure, runtime, resume),
                         **({"restart_gap":dict(gap)} if gap else {})}

    def tray_disk_protection(self):
        # Atomic reference read; do not block the Windows UI on storage locks.
        return self._error == "disk_protection"

    def tray_disk_warning(self):
        return self._error is None and self._level in ("warning","limited")

    def storage_warning_event(self):
        return self._disk_warning_event

    def _read_scheduled_backup_event(self):
        from .backup_schedule import backup_schedule_event
        try:
            path=safe_path(self.root,"maintenance.json")
            with path.open("rb") as file:
                raw=file.read(65537)
            data=json.loads(raw) if len(raw)<=65536 else None
            return backup_schedule_event(data.get("scheduled_backup_event")) if type(data) is dict else None
        except (OSError,ValueError,RecursionError):
            return None

    def scheduled_backup_event(self):
        from .backup_schedule import backup_schedule_event
        return backup_schedule_event(self._last_status.get("scheduled_backup_event") or self._persisted_backup_event)

    def disk_protection_latched(self):
        """A readiness check cannot release the hold or authorize a reconnect."""
        # A low measurement before the first writer opens blocks admission
        # at 5 GB but has no interrupted writes requiring the 10 GB margin.
        return self._disk_stop.held() or self._writer_stopped_low

    def _clear_disk_stop(self):
        self._disk_stop.clear()
        self._writer_stopped_low = False

    def _fail(self, reason, *, failure=None):
        if reason == "disk_protection":
            self._level = "critical"
            if self._runtime is not None:
                self._writer_stopped_low = True
                try:
                    self._disk_stop.mark()
                except (OSError, ValueError, RuntimeError) as exc:
                    # A genuinely full or unavailable state volume must never
                    # prevent the in-memory stop and normal writer teardown.
                    record_suppressed_exception("local_diagnostics.persist_stop", exc)
        if failure is not None or reason != self._error:
            self._storage_failure = failure
        self._error = reason
        self._desktop_inventory.clear()
        self._desktop_current_radio.clear()
        self._desktop_current_clients.clear()
        self._client_tables.clear()
        self._view.publish({"paused":True, "storage_error":reason}, available=False)

    def _measure_disk(self):
        mount = next(p for p in (self.root, *self.root.parents) if p.exists())
        usage = self._usage(mount)
        if collection_disk_level(getattr(usage,"free",None),getattr(usage,"total",None)) == "unknown":
            raise OSError("collection disk measurement unavailable")
        return usage

    def _disk_resume_receipt(self):
        """Private identity for this writer and this storage stop; not a grant to start."""
        with self._lock:
            hold=self._disk_resume_hold
            if (hold is None or self._error!="disk_protection" or self._runtime is not hold[1]
                    or self._stop is not hold[2] or self._stop.is_set()):
                return None
            return hold[0]

    def _reserve_disk_resume(self,receipt):
        with self._lock:
            hold=self._disk_resume_hold
            if (hold is None or hold[0] is not receipt or self._runtime is not hold[1]
                    or self._stop is not hold[2] or self._stop.is_set() or self._error!="disk_protection"
                    or self._disk_resume_reservation is not None):
                return False
            self._disk_resume_reservation=receipt
            return True

    def _discard_disk_resume(self,receipt):
        with self._lock:
            if self._disk_resume_reservation is receipt:
                self._disk_resume_reservation=None

    def _take_disk_resume_readiness(self, receipt):
        """Re-probe an existing stopped writer, without creating one or contacting a device."""
        from .storage_resume import StorageResumeReadiness

        with self._lock:
            hold=self._disk_resume_hold
            if (hold is None or hold[0] is not receipt or self._disk_resume_reservation is not receipt
                    or self._error!="disk_protection"
                    or self._runtime is not hold[1] or self._stop is not hold[2] or self._stop.is_set()):
                return None
            try:
                measured=self._measure_disk()
                readiness=StorageResumeReadiness(measured.free,measured.total,True,True,0)
                if not readiness.ready():
                    return None
                self._recover_after_disk()
                measured=self._measure_disk()
                readiness=StorageResumeReadiness(measured.free,measured.total,True,True,0)
                if self._stop.is_set() or not readiness.ready():
                    return None
                self._clear_disk_stop()
            except (OSError,RuntimeError,ValueError,sqlite3.Error) as exc:
                record_suppressed_exception("local_diagnostics.resume_admission",exc)
                return None
            self._disk_resume_hold=None
            self._disk_resume_proven=hold
            self._disk_resume_reservation=None
            self._level=disk_level_with_recovery(self._level,measured.free,measured.total)
            self._resume_state=self._error=self._storage_failure=None
            return readiness

    def _disk_resume_writer_current(self, receipt):
        """Fresh disk and writer check at reconnect, without issuing new writes."""
        from .storage_resume import StorageResumeReadiness

        with self._lock:
            proven=self._disk_resume_proven
            if (proven is None or proven[0] is not receipt or proven[1] is not self._runtime
                    or proven[2] is not self._stop or self._stop.is_set() or self._error is not None):
                return False
            try:
                measured=self._measure_disk()
                return StorageResumeReadiness(measured.free,measured.total,True,True,0).ready()
            except (OSError,RuntimeError,ValueError):
                return False

    def _check_disk(self):
        usage = self._measure_disk()
        # A different Desktop process may have held the lease since the last preview.
        held = self.disk_protection_latched() if self._runtime is None else self._writer_stopped_low
        previous = "critical" if held else "normal"
        self._level = disk_level_with_recovery(previous,usage.free,usage.total)
        if self._level == "critical":
            self._disk_resume_proven=None
            hold=self._disk_resume_hold
            if self._runtime is not None and self._stop is not None and not self._stop.is_set() and (
                    hold is None or hold[1] is not self._runtime or hold[2] is not self._stop):
                self._disk_resume_hold=(object(),self._runtime,self._stop)
            self._resume_state = None
            self._fail("disk_protection")
            raise ObservationDiskProtection("진단 저장 공간 부족 · 수집 중지")
        if self._error == "disk_protection":
            if self._disk_resume_reservation is not None:
                self._level="critical"
                self._resume_state="checking_storage"
                raise ObservationDiskProtection("여유 공간 확보 · 승인된 수집 집합 복구 확인 대기")
            if self._runtime is not None:
                self._resume_state = "checking_storage"
                try:
                    self._recover_after_disk()
                    measured = self._measure_disk()
                    self._level = disk_level_with_recovery("critical", measured.free, measured.total)
                    if self._level == "critical":
                        raise RuntimeError("collection space changed during recovery")
                    self._clear_disk_stop()
                except (OSError, RuntimeError, ValueError, sqlite3.Error) as exc:
                    self._level = "critical"  # Keep hysteresis latched until storage is ready.
                    record_suppressed_exception("local_diagnostics.disk_resume", exc)
                    raise ObservationDiskProtection("여유 공간 확보 · 저장소 복구 확인 대기") from None
            # Without an existing owner, open_writer still performs its full
            # schema/ownership checks before any SSH or publication is started.
            self._resume_state = None
            self._disk_resume_hold = None
            self._error = self._storage_failure = None

    def _recover_after_disk(self):
        """Re-check only the already-owned Desktop writer, not a new device."""
        if self._stop is None or self._stop.is_set():
            raise RuntimeError("collector owner stopping")
        self._validate_data_paths()
        self._verify_recovered_store(self._runtime.engine.store, replay=True)

    def _verify_recovered_store(self, store, *, replay):
        core = safe_path(self.root, "core.db")
        if not core.is_file():
            raise RuntimeError("owned core database unavailable")
        deadline = time.monotonic() + _DISK_RESUME_DB_BUDGET_SECONDS
        # The real write lock must be obtainable, even if the durable queue is
        # empty. Roll back the empty probe before the idempotent replay.
        with store._db(core, deadline=deadline) as db:
            require_supported_schema(db)
            db.execute("BEGIN IMMEDIATE")
            db.rollback()
        if replay:
            store.recover(deadline=deadline)
        if store.pending_count(deadline=deadline):
            raise RuntimeError("durable observations still pending")

    def check_ready(self):
        with self._lock:
            if self._runtime is None or self._error not in (None, "disk_protection"):
                if self._storage_failure:
                    raise DesktopStorageUnavailable(*self._storage_failure)
                raise DesktopStorageUnavailable("storage_open_failed", "진단 저장소 확인 필요")
            try:
                self._check_disk()
            except OSError as exc:
                self._fail(type(exc).__name__)
                record_suppressed_exception("local_diagnostics.check_ready", exc)
                raise DesktopStorageUnavailable("storage_io_error", "진단 저장소 접근 실패") from None

    def _current_backup_owner(self):
        from .storage_locations import resolve_runtime_storage_locations
        if self._stop is None or self._stop.is_set():
            return False
        try:
            selected=resolve_runtime_storage_locations(self.state_root,owner="desktop")
            return self.storage_paths.backup_available and selected==self.storage_paths
        except (OSError,ValueError):
            return False

    def _build_runtime(self, cfg, setup, proof):
        # Keep the collection lease while retrying only the storage setup.
        # The failed stack drains before the retry. No password is rewritten
        # and no SSH worker exists yet.
        from .startup_recovery import CURRENT, STORAGE_CURRENT, RETRIES, BACKOFF_SECONDS
        startup=CURRENT.get()
        for attempt in range(RETRIES+1 if startup else 2):
            if startup:
                startup.recheck_owner()
                # Recovery remains active during the actual bounded DB retry,
                # not just its short backoff. A polling UI can otherwise miss
                # both legitimate recovery attempts entirely.
                if attempt==0:startup.event('database')
            try:
                with ExitStack() as resources:
                    storage_context=STORAGE_CURRENT.set(startup)
                    try:
                        runtime = build_diagnostic_runtime(
                            cfg,resources,_no_connection,self._stop,store_factory=_LocalStore,
                            rf_proof_provider=proof, core_only=self.core_only,
                            desktop_poll_interval=self._poll_interval,
                            backup_owner_authorized=self._current_backup_owner,startup_storage=self.storage_paths,
                        )
                    finally:STORAGE_CURRENT.reset(storage_context)
                    setup.enter_context(resources.pop_all())
                    return runtime
            except (sqlite3.Error, OSError) as exc:
                if not _storage_busy(exc):raise
                if startup:
                    if attempt>=RETRIES:raise
                    with startup.lock:startup.retry=attempt+1
                    startup.event('recovering','storage_locked')
                    if startup.cancel.wait(BACKOFF_SECONDS):startup.check()
                elif attempt or self._stop.wait(0.25):raise
            self._check_disk()
            self._validate_data_paths()

    def _validate_data_paths(self):
        if self.root.exists():
            for entry in self.root.iterdir():
                safe_path(self.root, entry.name)

    def open_writer(self, profile):
        """DeviceMonitor calls this only after entering its machine-wide collection lease."""
        from .storage_locations import require_desktop_startup_storage
        with self._lock:
            require_desktop_startup_storage(self.state_root,self.storage_paths)
            wanted = {p.id:(p.host,p.username) for p in self._profiles()}
            if profile.id not in wanted or wanted[profile.id][0]!=profile.host:
                wanted[profile.id]=(profile.host,profile.username)
            if self._runtime and self._targets == wanted:
                self.check_ready()
                return
            if self._targets != wanted:
                self._view.reset_operator_daily_peaks()
            starting = self._runtime is None
            try:
                self._check_disk()
                # Rebuild grants for an actual registration change. Old identity frames are never reused.
                self._desktop_inventory.clear()
                self._desktop_current_radio.clear()
                self._desktop_current_clients.clear()
                self._client_tables.clear()
                if self.focus_host is not None:
                    self.focus_host.close()
                    self.focus_host = None
                if self._resources:
                    self._resources.close()
                    self._resources = self._runtime = None
                self._error = self._storage_failure = None
                self._targets = wanted
                self._manual = None
                root = self.state_root
                targets = tuple(Target(name, host, user)
                                for name, (host,user) in wanted.items())
                cfg = Config(root, "desktop", "desktop", targets)
                if self._stop is None:
                    self._stop = threading.Event()
                # Reject existing reparse points in every database and local maintenance state file.
                self._validate_data_paths()
                # Only scan the owned data directory under the collection lease.
                cleanup_stale_temp_files((self.root,))
                def _desktop_proof(slot, ip):
                    owner = getattr(self._profiles, "__self__", None)
                    if owner is not None and hasattr(owner, "host_key_fingerprints"):
                        fp = owner.host_key_fingerprints().get(ip)
                        if fp:
                            return fp
                    for item in self._profiles():
                        if item.id == slot and item.host == ip and getattr(item, "fingerprint", ""):
                            return item.fingerprint
                    return ""
                with ExitStack() as setup:
                    runtime = self._build_runtime(cfg, setup, _desktop_proof)
                    runtime.engine.regular_connections = RegularConnections(runtime.engine.store, cfg.site)
                    if runtime.engine.hang_detector is not None:
                        runtime.engine.hang_detector.alert_publish = getattr(self, "hang_publish", None)
                    for worker in runtime.engine.workers.values():
                        # DeviceMonitor owns the base polls and the per-WLC memory opt-out.
                        worker.schedule.polls = {k:p for k,p in worker.schedule.polls.items() if k not in DIAGNOSTIC_COMMANDS and k != MEMORY}
                    self._view.incidents = Incidents(self._reader, initialize=False)
                    self._view.selected_history = SelectedHistory(self._reader, initialize=False) if runtime.engine.selected_history else None
                    self._view.selected_controllers = frozenset(wanted)
                    self._view.selected_disclosure_days = runtime.disclosure_days
                    h = runtime.history
                    self._view.association_history = AssociationHistory(self._reader,h.site,h.key,h.approvals,initialize=False) if h else None
                    self._publication = DashboardPublication(self._view)
                    if not starting:
                        # Rebuilding grants after an edit is not a collector restart.
                        runtime.engine.store.restart_gap = None
                    from .desktop_ap_policy import load_policy
                    policy = None if self.core_only else load_policy(cfg)
                    if starting and self.disk_protection_latched():
                        # build_diagnostic_runtime has already replayed the pending
                        # queue with the RF hook. Recheck the writer before admission.
                        self._verify_recovered_store(runtime.engine.store, replay=False)
                        space = self._measure_disk()
                        self._level = disk_level_with_recovery("critical", space.free, space.total)
                        if self._level == "critical":
                            self._fail("disk_protection")
                            raise ObservationDiskProtection("저장소 복구 중 여유 공간 부족")
                        self._clear_disk_stop()
                    if policy is not None:
                        from .desktop_ap_focus import DesktopAPFocus
                        self.focus_host = DesktopAPFocus(
                            cfg, policy, runtime.engine, self._view, self._profiles, _desktop_proof,
                            lambda slot: self._runtime is runtime and not self._error and self.focus_enabled(slot))
                    self._resources = setup.pop_all()
                    self._runtime = runtime
                    self._config = cfg
                if self._heartbeat is None:
                    self._heartbeat = threading.Thread(target=self._refresh, args=(self._stop,), daemon=True,
                                                       name="AWQM-diagnostic-publication")
                    self._heartbeat.start()
            except ObservationDiskProtection as exc:
                record_suppressed_exception("local_diagnostics.open_writer", exc)
                raise
            except Exception as exc:
                from .startup_recovery import StartupCancelled,CURRENT
                from .collection_owner import CollectionBusy
                pending=CURRENT.get()
                if pending:
                    pending.check()
                    if _storage_busy(exc) or (isinstance(exc,sqlite3.Error) and getattr(exc,"sqlite_errorcode",None)==sqlite3.SQLITE_INTERRUPT):
                        try:pending.check_preparation()
                        except DatabaseCheckTimeout:exc=DatabaseCheckTimeout("startup preparation deadline")
                if isinstance(exc,(StartupCancelled,CollectionBusy)):raise
                failure = _classify_open_writer_error(exc)
                code = exc.code if isinstance(exc, (FutureDatabaseSchema, DatabaseIntegrityFailure)) else type(exc).__name__
                if failure[0] == "disk_protection":
                    code = "disk_protection"
                self._fail(code, failure=failure)
                record_suppressed_exception("local_diagnostics.open_writer", exc)
                raise DesktopStorageUnavailable(*failure) from exc

    def _refresh(self, stop):
        while not stop.wait(5):
            with self._lock:
                self._client_tables.prune()
                if stop.is_set() or self._runtime is None or self._error not in (None, "disk_protection"):
                    continue
                try:
                    self._check_disk()
                    self._sample_storage_growth(stop)
                    self._pulse({})
                except Exception as exc:
                    self._fail(self._error or type(exc).__name__)

    def _sample_storage_growth(self,stop):
        """Existing owned heartbeat only; report reads never create samples."""
        now=time.monotonic()
        if now<self._next_growth_sample or self._error is not None or self._level not in ("normal","warning","limited"):
            return
        self._next_growth_sample=now+60
        runtime=self._runtime
        owned=lambda:runtime is not None and self._runtime is runtime and self._stop is stop and not stop.is_set()
        try:
            space=self._usage(self.root)
        except (OSError,RuntimeError,ValueError):
            return
        level=collection_disk_level(space.free,space.total)
        if level in ("critical", "unknown"):
            return
        stamp=time.time()
        self.storage_growth.observe(self.root,self.storage_paths.revision,usage=lambda _:space,now=stamp,owned=owned)
        if self.storage_growth.warning_edge(self.root,self.storage_paths.revision,space.total,
                                            level in ("warning","limited"),owned=owned):
            self._disk_warning_event=(stamp,space.free)
        elif level=="normal":
            self._disk_warning_event=None

    def reschedule_desktop(self, slot_id, session, sources):
        """Apply a changed poll slot after slow supplemental work or a KST policy boundary."""
        with self._lock:
            if not self._runtime or self._error or self._stop.is_set():
                return
            worker = self._runtime.engine.workers.get(slot_id)
            if not worker or getattr(worker.session, "source", None) is not session:
                return
            schedule = dict(worker.desktop_schedule)
            for source in sources:
                cmd, deadline = source["command"], source.get("scheduled_at")
                last = worker.latest.get(cmd)
                if (cmd in schedule and source.get("status") == "parsed" and last is not None
                        and last.generation == worker.generation and last.observed_at == source.get("last_success_at")
                        and deadline is not None and schedule[cmd].get("scheduled_at") is not None):
                    schedule[cmd] = dict(schedule[cmd], scheduled_at=int(deadline))
            worker.sync_desktop_observation(schedule=schedule)

    def _pulse(self, frames, *, current_radio=None, history_sample=None):
        try:
            return self._publish_frames(frames, current_radio=current_radio, history_sample=history_sample)
        except Exception as exc:
            self._fail(self._error or type(exc).__name__)
            raise RuntimeError("진단 이력을 저장하거나 읽을 수 없습니다.") from exc

    def _publish_frames(self, frames, *, current_radio=None, history_sample=None):
        engine = self._runtime.engine
        engine.store.new_sample_keys = frozenset()
        if current_radio is None:
            result = engine.pulse(external_frames=frames, desktop_history=history_sample)
        else:
            scope, at, captures, run, installed, still_owned, identity, attempts, rejection = current_radio
            required=(RADIO,) if rejection else (RADIO,ACTIVE,ASSOCIATION)
            with engine.store.capture_radio_stage(at) as stage:
                result = engine.pulse(external_frames=frames, desktop_history=history_sample)
                if (not engine.error and still_owned()
                        and captures.matches_routine_receipt(run, installed, required)):
                    payloads = {}
                    proven = engine.store.corroborated_site_round(engine.site, at, stage, payloads=payloads)
                    published = set(engine.published_radios)
                    proven = {ap: rows for ap, rows in proven.items()
                              if all((rid, at) in published for rid, _ in rows)}
                    if (proven and still_owned()
                            and captures.matches_routine_receipt(run, installed, required)):
                        now = int(time.time())
                        inventory = identity.current_receipt(scope, now)
                        verified = ({ap:(rejection,None,None,at) for ap in proven}
                                    if rejection else verify_corroborated_batch(scope, inventory, attempts,
                                        {ap: payloads[ap] for ap in proven}, site=engine.site, now=now))
                        if still_owned() and captures.matches_routine_receipt(run, installed, required):
                            self._desktop_current_radio[scope.owner[0]] = (scope, at, MappingProxyType(proven))
                            if verified:
                                self._desktop_current_clients[scope.owner[0]] = (
                                    scope, at, MappingProxyType(verified))
                                self._captures = captures
        if engine.error:
            self._fail(engine.error)
            raise RuntimeError("진단 이력 저장 실패")
        self._publication.publish_if_due(engine,result,self._level,time.monotonic(),time.time,
                                         desktop_ap_clients=self._desktop_client_publication(engine, int(time.time())))
        maintenance = self._runtime.maintenance
        maintenance.tick()
        stats = dict(maintenance.web_status(self._runtime.retention_enabled,self._runtime.archive_days))
        stats["health"] = self._health.sample(self.root)
        if stats.get("scheduled_backup_event") is not None:
            self._persisted_backup_event=stats["scheduled_backup_event"]
        self._last_status = stats
        self._collection_gaps.observe(time.time(),awake_monotonic(),persist=self._level=="normal")
        return engine.store.new_sample_keys

    def _desktop_client_publication(self, engine, now):
        """Send sanitized private evidence only for the same live login and AP rows."""
        evidence = {}
        contested = set()
        for slot, (scope, at, clients) in tuple(self._desktop_current_clients.items()):
            radio = self._desktop_current_radio.get(slot)
            inventory = self._desktop_inventory.get(slot)
            worker = engine.workers.get(slot)
            borrowed = worker.session if worker else None
            session = borrowed.source if borrowed else None
            key = getattr(session, "host_key_fingerprint", None)
            if (worker is None or session is None or not key or fingerprint(session) != key
                    or not self._captures or self._captures.identity_epoch(slot) != scope.identity_epoch
                    or scope.owner != (slot, worker._ap_surge_host, worker.instance_id, worker.generation)
                    or worker.maintenance_requested or inventory is None
                    or inventory.current_receipt(scope, now) is None or not 0 <= now-at <= 150
                    or radio is None or radio[:2] != (scope, at)):
                self._desktop_current_clients.pop(slot, None)
                self._desktop_current_radio.pop(slot, None)
                continue
            for ap, summary in clients.items():
                rows = radio[2].get(ap)
                if not rows:
                    continue
                if ap in evidence:
                    contested.add(ap)
                evidence[ap] = (slot, summary, rows)
        return {ap: item for ap,item in evidence.items() if ap not in contested}

    def _remember_routine_inventory(self, worker, session, readings, at, attempted, captures,
                                    identity_epoch, routine_receipt):
        """Remember identity only after the collector's own verified publish."""
        slot = worker.controller
        host = worker._ap_surge_host
        current = self._desktop_inventory.get(slot)
        items = [item for item in attempted if item["command"] == INVENTORY]
        if current is None and not items:
            return
        key = getattr(session, "host_key_fingerprint", None)
        authenticated = bool(host and key and fingerprint(session) == key and captures is not None
                             and captures.identity_epoch(slot) == identity_epoch)
        owner = (slot, host, worker.instance_id, worker.generation)
        now = int(time.time())
        if current is not None and (not authenticated or current.owner != owner
                                    or current.identity_epoch != identity_epoch
                                    or not 0 <= now-current.source.at <= 660):
            self._desktop_inventory.pop(slot, None)
        if not items:
            return
        self._desktop_inventory.pop(slot, None)
        if not authenticated or routine_receipt is None or len(items) != 1:
            return
        source_host, run, installed = routine_receipt
        if source_host != host or run.identity_epoch != identity_epoch or items[0]["status"] != "parsed":
            return
        identity = desktop_inventory_identity(owner, owner, captures, run, installed,
                                              readings.get(INVENTORY), at.get(INVENTORY),
                                              items[0].get("diagnostics"), now=now)
        if identity is not None:
            self._desktop_inventory[slot] = identity

    def _current_radio_stage(self, worker, session, readings, at, attempted, captures,
                             identity_epoch, routine_receipt, stopped):
        """Attest source ownership without keeping any command rows beyond this pulse."""
        slot = worker.controller
        identity = self._desktop_inventory.get(slot)
        if identity is None or routine_receipt is None or type(at.get(RADIO)) is not int:
            return None
        host, run, installed = routine_receipt
        owner = (slot, host, worker.instance_id, worker.generation)
        stamp = at[RADIO]
        scope = DesktopScope(owner, identity_epoch, run.request_token, run.run_id, "")
        pin = getattr(session, "host_key_fingerprint", None)
        def still_owned():
            return (not stopped.is_set() and bool(pin) and pin == fingerprint(session)
                    and 0 <= int(time.time())-stamp <= 150
                    and self._desktop_inventory.get(slot) is identity
                    and self._runtime.engine.workers.get(slot) is worker
                    and not worker.maintenance_requested
                    and worker._ap_surge_host == host and worker.generation == owner[3]
                    and worker.session is not None and worker.session.source is session
                    and captures.identity_epoch(slot) == identity_epoch
                    and identity.current_receipt(scope, int(time.time())) is not None)
        if not 0 <= stamp <= 253402300799 or not still_owned():
            return None
        measurements = desktop_round_attempts(scope, scope, captures, run, installed, readings, at, attempted)
        rejection=("association_time_mismatch" if measurements
                   and routine_parser_times_mismatch(measurements) else None)
        if not measurements:
            if not captures.matches_routine_receipt(run,installed,(RADIO,)):
                return None
            rejection="association_unverified"
            if captures.matches_routine_receipt(run,installed,(RADIO,ACTIVE)):
                reason=captures.routine_receipt_reason(run,installed,(ASSOCIATION,))
                rejection={"foreign_owner":"association_different_owner",
                           "different_round":"association_different_round"}.get(reason,rejection)
        return scope, stamp, captures, run, installed, still_owned, identity, measurements, rejection

    def accept(self, slot_id, session, readings, at, attempted, sources, captures, identity_epoch,
               *, started, stopped, supplemental, schedule=None, attempts=None, visible_outcomes=None,
               routine_receipt=None, connection_round=False):
        """Return connection loss and the last supplemental SSH completion in this round."""
        with self._lock:
            self._desktop_current_radio.pop(slot_id, None)
            self._desktop_current_clients.pop(slot_id, None)
            self.check_ready()
            if stopped.is_set():
                self._desktop_inventory.pop(slot_id, None)
                return False, None
            engine = self._runtime.engine
            worker = engine.workers[slot_id]
            shell = worker.session
            focus = self.focus_host
            if shell is None or shell.source is not session:
                self._desktop_inventory.pop(slot_id, None)
                self._desktop_current_radio.pop(slot_id, None)
                self._desktop_current_clients.pop(slot_id, None)
                self._client_tables.clear(controller=slot_id)
                if focus is not None:
                    focus.disconnect(slot_id)
                worker.quiesce_collection(False)
                shell = worker.session = _BorrowedShell(session)
                worker.generation += 1
                worker.next_connect = worker.clock()
                # Do not expand a base-only slot without an authenticated pin.
                # quiesce_collection resets the schedule on the next connection.
                policy = worker.field_approval
                if isinstance(policy, ObservedRadio) and not policy.matches_key(fingerprint(shell)):
                    for cmd in worker.schedule.polls:
                        if cmd not in CLUSTER_COMMANDS:
                            worker.schedule.due[cmd] = float("inf")
            last = None
            source_runs = {source["command"]: source.get("run_id") for source in sources}
            for item in attempted:
                cmd = item["command"]
                if cmd not in DIAGNOSTIC_COMMANDS:
                    continue
                status = item["status"]
                last = worker._record(cmd, "success" if status == "parsed" else status,
                                      readings.get(cmd), reason=item.get("reason_code") or "",
                                      diagnostics=item.get("diagnostics"),
                                      run_id=source_runs.get(cmd),
                                      observed_at=at.get(cmd),
                                      sample_interval=((schedule or {}).get(cmd) or {}).get("interval"))
                if cmd == CPU:
                    worker.schedule.protection.cpu(readings.get(cmd) if status == "parsed" else None,worker.clock())
            self._remember_routine_inventory(worker, session, readings, at, attempted, captures,
                                             identity_epoch, routine_receipt)
            worker.sync_desktop_observation(schedule=schedule, attempts=attempts, visible_outcomes=visible_outcomes)
            worker.schedule.protection.account(started,worker.clock())
            next_round_due = None
            if isinstance(schedule, dict):
                cpu_sched = schedule.get(CPU) or {}
                if isinstance(cpu_sched, dict) and cpu_sched.get("next_due_at") is not None:
                    next_round_due = int(cpu_sched["next_due_at"])
            if next_round_due is None:
                next_round_due = int(time.time() + 60)
            cpu_val = readings.get(CPU) if CPU in readings else None
            cpu_ok = cpu_val is not None and 0 <= cpu_val < 70
            if connection_round and (not supplemental or not cpu_ok or
                                     any(item["command"] == INVENTORY for item in attempted)):
                receipt = self._desktop_inventory.get(slot_id) if supplemental and cpu_ok else None
                engine.regular_connections.accept(slot_id, receipt, getattr(session, "host_key_fingerprint", None),
                                                   ((schedule or {}).get(INVENTORY) or {}).get("interval"))
            prot_ok = worker.schedule.protection.effective(worker.clock()) == "normal"
            budget_ok = worker.schedule.protection.budget(worker.clock(), 300) < 150
            time_ok = time.monotonic() + 1 < started + SUPPLEMENTAL_ROUND_BUDGET
            if not cpu_ok or not prot_ok:
                worker.record_cluster_deferred(CLUSTER_COMMANDS, reason="cpu_protection", next_due_at=next_round_due)
            elif supplemental and (not budget_ok or not time_ok):
                worker.record_cluster_deferred(CLUSTER_COMMANDS, reason="budget_deferred", next_due_at=next_round_due)
            current_radio = (self._current_radio_stage(worker, session, readings, at, attempted, captures,
                                                      identity_epoch, routine_receipt, stopped)
                             if supplemental and cpu_ok and prot_ok and budget_ok and time_ok else None)
            frames = {slot_id:engine.observation_frame(worker,last)}
            history_sample = None
            if frames[slot_id][1] is None and RADIO in at and any(
                    item["command"] == RADIO and item["status"] == "parsed" for item in attempted):
                history_sample = worker.desktop_history_snapshot(at[RADIO])
            committed = self._pulse(frames, current_radio=current_radio, history_sample=history_sample)
            radio = next((s for s in sources if s["command"] == RADIO),None)
            if radio and RADIO in at and radio["status"] == "parsed":
                self._bind(engine,slot_id,radio,captures,identity_epoch,at[RADIO],committed)
            if not supplemental or stopped.is_set() or not prot_ok or not cpu_ok or not budget_ok or not time_ok:
                if stopped.is_set():
                    self._client_tables.clear(controller=slot_id)
                elif not cpu_ok or not prot_ok:
                    self._client_tables.defer(slot_id, "cpu_protection")
                elif not budget_ok or not time_ok:
                    self._client_tables.defer(slot_id, "budget_deferred")
                return False, None
            shell.deadline, shell.stopped, shell.last_reply_at = started + SUPPLEMENTAL_ROUND_BUDGET, stopped, None
            representative = (engine.cluster_monitor.is_representative(slot_id)
                              if engine.cluster_monitor is not None else False)

        def _capture_cluster(cmd, reply, *, status, parsed, diagnostics):
            if captures is None or reply is None or cmd not in CLUSTER_COMMANDS or stopped.is_set():
                return
            try:
                run = captures.begin_recent(
                    slot_id, identity_epoch, f"cluster-{slot_id}-{int(started * 1000)}", mode="routine",
                )
                redacted = redact_cluster_output(cmd, reply.text)
                ev = reply.evidence
                run.receive(
                    cmd,
                    raw=redacted.encode("utf-8", "replace"),
                    normalized=redacted,
                    status="complete",
                    page_transitions=len(getattr(ev, "pager_break_offsets", ())),
                    prompt_seen=(getattr(ev, "prompt_status", None) == "matched"),
                    truncated=bool(getattr(ev, "truncated", False)),
                )
                run.finish(
                    cmd,
                    redacted,
                    cluster_parsed_table(cmd, parsed),
                    diagnostics or {"command_key": cmd},
                    status=status,
                )
                published = captures.publish_recent(run, is_cancelled=stopped.is_set)
                # Return the attempted run, even when capacity retained a prior snapshot.
                return run.run_id if cmd in published else None
            except Exception:
                pass

        # Only the device's existing slot thread executes supplementary, protected commands.
        # Never hold the coordinator lock across network I/O.
        # Allow a version poll plus three serial polls (including the cluster
        # chain). Reserve a final detail opportunity so a busy poll schedule
        # cannot starve investigations at the desktop's 60-second cadence.
        lost = False
        max_ticks = 5
        for tick_idx in range(max_ticks):
            reading = worker.tick(
                cluster_load=representative,
                prefer_manual=True,
                detail_only=tick_idx == max_ticks-1,
                capture_cluster=_capture_cluster if captures is not None else None,
            )
            with self._lock:
                if self._runtime is None or self._runtime.engine is not engine or stopped.is_set():
                    return False, shell.last_reply_at
                self.check_ready()
                if reading is not None:
                    self._pulse({slot_id:engine.observation_frame(worker,reading)})
                    if radio and RADIO in at and radio["status"] == "parsed":
                        self._bind(engine,slot_id,radio,captures,identity_epoch,at[RADIO],committed)
                if reading is not None and reading.status == "transport_error":
                    lost = True
                    break
                if (reading is None or reading.command not in worker.schedule.polls
                        or (reading.command in CLUSTER_COMMANDS and reading.status != "success")
                        or worker.session is not shell or stopped.is_set() or tick_idx + 1 >= max_ticks):
                    break
                representative = (engine.cluster_monitor.is_representative(slot_id)
                                  if engine.cluster_monitor is not None else False)
                due_loads = worker.has_due_cluster_load() if representative else ()
                still_prot_ok = worker.schedule.protection.effective(worker.clock()) == "normal"
                still_budget_ok = worker.schedule.protection.budget(worker.clock(), 300) < 150
                still_time_ok = time.monotonic() + 2 < started + SUPPLEMENTAL_ROUND_BUDGET
                if not still_prot_ok or not still_budget_ok or not still_time_ok:
                    defer_reason = "cpu_protection" if not still_prot_ok else "budget_deferred"
                    if due_loads:
                        worker.record_cluster_deferred(due_loads, reason=defer_reason, next_due_at=next_round_due)
                    self._pulse({slot_id:engine.observation_frame(worker,None)})
                    break
        if not lost and worker.session is shell and not stopped.is_set():
            lost = self._client_tables.collect(worker, shell, readings, attempted)
        if not lost and focus is not None and worker.session is shell and not stopped.is_set():
            lost = focus.collect(worker, shell)
        return lost, shell.last_reply_at

    def desktop_observed_version(self, slot, session):
        """Re-use only an explicitly enabled, verified existing version reading."""
        with self._lock:
            runtime=self._runtime
            worker=runtime.engine.workers.get(slot) if runtime is not None else None
            shell=worker.session if worker is not None else None
            if shell is None or shell.source is not session or shell.confirmed_version is not True:
                return None
            reading=worker.outcomes.get("show version")
            if (reading is None or reading.status!="success" or reading.generation!=worker.generation
                    or not isinstance(reading.data,tuple) or len(reading.data)!=2):
                return None
            return reading.data[1],reading.observed_at

    def _bind(self, engine, slot, source, captures, epoch, at, committed):
        # A different run can share the same Radio ID, second and connection.
        # Bind only raw keys actually staged and committed by this cycle.
        if not committed:
            return
        side = source.get("capture") or {}
        run = source.get("run_id")
        meta = captures.recent_metadata(slot,RADIO) if captures else None
        diag = source.get("diagnostics") or {}
        if (not meta or not run or run != side.get("run_id") or side.get("relation") != "same_attempt"
                or side.get("availability") != "available" or not side.get("snapshot_id")
                or meta.snapshot_id != side["snapshot_id"] or meta.run_id != run or meta.truncated
                or meta.transport_status != "complete" or meta.parse_status != "parsed"
                or diag.get("source_kind") != "ssh" or diag.get("prompt_status") != "matched"
                or captures.identity_epoch(slot) != epoch):
            return
        self._captures = captures
        binding = dict(slot_id=slot,command=RADIO,run_id=run,snapshot_id=side["snapshot_id"],
                       identity_epoch=epoch,captured_at=side["captured_at"],observed_at=at,scope="radio",schema=1)
        # Only exact committed, attested observations may supply an Incident source.
        snapshot = engine.snapshots.get(slot)
        if not snapshot or not snapshot.field_tag or snapshot.observed_at != at:
            return
        prefix = snapshot.field_tag+"|"+snapshot.field_connection+"|"
        rows = {rid:context for rid,(context,q) in engine.quality_ledger.cache.items()
                if (rid,at) in committed and q["observed_at"] == at and context.startswith(prefix)}
        if rows:
            self._bindings[slot] = (binding,rows)
            if len(self._bindings) > RECENT_MAX_SNAPSHOTS:
                self._bindings.pop(next(iter(self._bindings)))

    def capture_evidence(self, physical_radio_id, observed_at):
        with self._lock:
            for slot,(binding,rows) in self._bindings.items():
                context = rows.get(physical_radio_id)
                if not context or binding["observed_at"] != observed_at or self._captures.identity_epoch(slot) != binding["identity_epoch"]:
                    continue
                current = self._captures.source_sidecar(slot,RADIO,source_run_id=binding["run_id"],source_status="parsed")
                if (current.get("availability") == "available" and current.get("relation") == "same_attempt"
                        and current.get("snapshot_id") == binding["snapshot_id"] and current.get("run_id") == binding["run_id"]):
                    return dict(binding, radio_id=physical_radio_id, epoch=context.rsplit("|",1)[-1],context=context)
            return None

    def manual_jobs(self, action, fields, audit_log, *, collecting):
        """Only the current owned engine may admit a desktop user's scoped reservation."""
        with self._lock:
            runtime = self._runtime
            enabled = bool(collecting and runtime and runtime.manual_enabled and not self._error
                           and not self._stop.is_set())
            if enabled:
                try:
                    enabled = load_manual_policy(self._config)
                except (OSError, ValueError, TypeError):
                    enabled = False
            if not enabled:
                if action == "list":
                    return {"enabled":False, "epoch":None, "rows":[], "total":0}
                raise ReservationRejected("manual_detail_disabled")
            self.check_ready()
            audit = audit_log()
            if self._manual is None:
                self._manual = ManualReservations(self._view,runtime.engine.workers,audit,self._stop)
            if action == "list":
                return self._manual.list("desktop-user")
            if action == "reserve":
                return self._manual.reserve("desktop-user",fields["epoch"],fields["request_id"],fields["id"])
            if action == "cancel":
                return self._manual.cancel("desktop-user",fields["epoch"],fields["receipt_id"])
            raise ValueError("invalid reservation action")

    def current_hang_packet_impact(self,slot,physical):
        """Bounded read of an existing exact optional packet cohort, never SSH."""
        with self._lock:
            if self._runtime is None or self._error or self._stop.is_set():
                return None
            engine=self._runtime.engine
            monitor=engine.hang_detector
            worker=engine.workers.get(slot)
            if not monitor or not monitor.optional or worker is None:
                return None
            return monitor.optional.current_packet_impact(worker,physical)

    def record_hang_action(self, fields, audit):
        from .collection_owner import local_collection_lease
        from .hang_web import record_action
        from .service_config import load_hang_policy
        with self._lock:
            self._check_disk()
            if not load_hang_policy(self.state_root).enabled and fields.get("action_type") == "REPORT":
                return 409, {"error": "hang_detection_disabled"}
            if self._runtime:
                return record_action(self._runtime.engine.store, self._view, fields, "desktop-user", audit)
            # The service can start between the GUI's status check and submission.
            # Keep the writer lease even while editing a historical incident offline.
            with local_collection_lease():
                store = _LocalStore(self.root, mode="diagnostic")
                try:
                    return record_action(store, self._view, fields, "desktop-user", audit)
                finally:
                    store.close()

    def review(self, ident, revision, request_id, actor, verdict, reason, candidate):
        with self._lock:
            self.check_ready()
            return self._runtime.quality.incidents.review(ident,revision,request_id,actor,verdict,reason,candidate)

    def forget_rf_slot(self, slot_id):
        """Retire a removed controller slot generation while the owned writer is active."""
        with self._lock:
            self._desktop_inventory.pop(slot_id, None)
            self._desktop_current_radio.pop(slot_id, None)
            self._desktop_current_clients.pop(slot_id, None)
            runtime = self._runtime
            if runtime is None or self._error:
                return None
            collector = getattr(runtime.engine, "rf_collector", None)
            if collector is None or not collector._active_initialized:
                return None
            try:
                return collector.rf.forget_slot(slot_id, now=int(time.time()))
            except (sqlite3.Error, OSError, ValueError):
                return None

    def reset_operator_daily_peaks(self):
        with self._lock:
            self._view.reset_operator_daily_peaks()

    def disconnect(self, slot_id, session):
        with self._lock:
            if not self._runtime:
                return
            engine = self._runtime.engine
            worker = engine.workers.get(slot_id)
            if worker and worker.session and worker.session.source is session:
                self._desktop_inventory.pop(slot_id, None)
                self._desktop_current_radio.pop(slot_id, None)
                self._desktop_current_clients.pop(slot_id, None)
                self._client_tables.clear(controller=slot_id)
                if self.focus_host is not None:
                    self.focus_host.disconnect(slot_id)
                try:
                    worker.quiesce_collection(False)
                    if not self._error:
                        self._pulse({slot_id:engine.observation_frame(worker,None)})
                except Exception as exc:
                    # The slot already closed the real transport. Preserve any journal error
                    # while allowing its writer/lease cleanup to complete.
                    self._fail(self._error or type(exc).__name__)

    def recovery_state(self, slot_id):
        """Only shared pending receipts can be retried after the target shell has detached."""
        with self._lock:
            if self._error:
                return "unconfirmed"
            if self._runtime is None:
                return "released"
            worker = self._runtime.engine.workers.get(slot_id)
            if worker is not None and worker.session is not None:
                return "unconfirmed"
            return "pending_writes" if self._runtime.engine.store.pending_count() else "released"

    def close_writer(self):
        """Stop publication, join maintenance, drain accepted receipts and close before lease release."""
        with self._lock:
            self._disk_resume_hold=self._disk_resume_proven=self._disk_resume_reservation=None
            self._disk_warning_event=None
            self._desktop_inventory.clear()
            self._desktop_current_radio.clear()
            self._desktop_current_clients.clear()
            self._client_tables.clear()
            if self.focus_host is not None:
                self.focus_host.close()
                self.focus_host = None
            if self._stop:
                self._stop.set()
            thread = self._heartbeat
        if thread and thread.is_alive():
            thread.join()
        with self._lock:
            try:
                if self._resources:
                    self._resources.close()
                if self._runtime:
                    store = self._runtime.engine.store
                    # Recovery may reopen the hourly RF store after the writer resources close.
                    with closing(self._runtime.v15_services):
                        deadline = time.monotonic() + _SHUTDOWN_DB_BUDGET_SECONDS
                        if not self._error:
                            try:
                                self._check_disk()
                            except ObservationDiskProtection:
                                # A read-only pending check is still safe below.
                                pass
                        if not self._error:
                            # One attempt, with a deadline shared by every recovery transaction.
                            store.recover(deadline=deadline)
                        if store.pending_count(deadline=deadline):
                            raise RuntimeError("shutdown_pending_writes")
                        if not self._error:
                            with store._db(self.root / "core.db", full_sync=True, deadline=deadline) as db:
                                db.execute("PRAGMA wal_checkpoint(PASSIVE)")
            except Exception as exc:
                self._fail(exc.code if isinstance(exc, ObservationDiskProtection) else type(exc).__name__)
                raise
            finally:
                if self._runtime is not None:
                    self._runtime.engine.store.close(optimize=False)
                self._runtime = self._resources = self._stop = self._heartbeat = None
                self._collection_gaps.reset_anchor()
                self._config = self._manual = None
                self._view.publish({"paused":True, "storage_error":self._error}, available=False)
