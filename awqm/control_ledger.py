"""Isolated control-plane ledger and cross-session mutual exclusion (FIX-02, V141-07).

Stored under <state_root>/control/ — strictly outside config/, secrets/, data/, and logs/ —
so neither UI-012 online DB restore nor data_rollback.py (which replaces data/ and logs/)
can roll back active reboot locks, transmission status, idempotency keys, or reboot audit
records, and without colliding with data_rollback._config_unchanged(config/, secrets/).
"""
from contextlib import closing, contextmanager
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import sys
import threading
import time
from uuid import uuid4

from .service_config import safe_path

CONTROL_DIR = "control"
LEDGER_DB = "control/control-ledger.db"
LOCK_FILE = "control/.control.lock"
CONTROL_SCHEMA_VERSION = 1

ACTIVE_ACTION_STATES = frozenset((
    "INTENT_RECORDED",
    "APPROVED",
    "SENDING",
    "SENT_OBSERVING",
    "OUTCOME_UNCONFIRMED",
))
BLOCKING_RESTORE_STATES = frozenset((
    "SENDING",
    "SENT_OBSERVING",
    "OUTCOME_UNCONFIRMED",
))
TERMINAL_ACTION_STATES = frozenset((
    "CANCELLED",
    "BLOCKED",
    "REJECTED",
    "OBSERVED_REBOOT_COMPLETE",
    "RESOLVED_OPERATOR_CONFIRMED",
    "EXPIRED",
))

_PROCESS_LOCK = threading.RLock()


class ControlLedgerError(RuntimeError):
    """Raised when the isolated control ledger is corrupted, fenced, or locked."""


class ControlRestoreBlocked(ControlLedgerError):
    """Raised when an in-flight or unconfirmed control action blocks DB restore/rollback."""


class ControlLockBusy(ControlLedgerError):
    """Raised when another control action holds the single global execution lock."""


def _canonical_json(obj) -> str:
    return json.dumps(obj, sort_keys=True, ensure_ascii=False, separators=(",", ":"), allow_nan=False)


def _record_hash(prev_hash: str, seq: int, kind: str, payload_json: str) -> str:
    raw = f"{prev_hash}|{seq}|{kind}|{payload_json}".encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


def _mutex_name(root: Path) -> str:
    digest = hashlib.sha256(str(root.resolve()).casefold().encode("utf-8")).hexdigest()[:24]
    return f"Global\\AWQM-Control-Ledger-{digest}"


@contextmanager
def cross_session_mutex(root: Path, *, timeout: float = 5.0, strict_global: bool = False):
    """Acquire cross-session mutual exclusion between Desktop user session and Service Session 0."""
    root = Path(root).resolve()
    control_dir = safe_path(root, CONTROL_DIR)
    if not (strict_global and sys.platform == "win32"):
        control_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
    with _PROCESS_LOCK:
        if sys.platform == "win32":
            options = {"strict_global": True} if strict_global else {}
            handle = _acquire_win32_global_mutex(_mutex_name(root), timeout=timeout, **options)
            try:
                yield
            finally:
                _release_win32_mutex(handle)
        else:
            import fcntl
            lock_path = safe_path(root, LOCK_FILE)
            fd = os.open(str(lock_path), os.O_CREAT | os.O_RDWR, 0o600)
            deadline = time.monotonic() + max(0.1, float(timeout))
            acquired = False
            try:
                while True:
                    try:
                        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                        acquired = True
                        break
                    except BlockingIOError:
                        if time.monotonic() >= deadline:
                            raise ControlLockBusy("control ledger cross-session lock timed out") from None
                        time.sleep(0.02)
                yield
            finally:
                if acquired:
                    try:
                        fcntl.flock(fd, fcntl.LOCK_UN)
                    except OSError:
                        pass
                os.close(fd)


def _reset_ledger_inventory(path: Path, sidecars):
    """Non-mutating identity check for a completely checkpointed ledger.

    Only under the existing global control mutex. Immutable SQLite reads
    intentionally cannot recover a pending WAL or rollback journal, so never
    use this connection when either contains bytes. No source sidecar is
    created/updated by this admission check.
    """
    import stat

    def identity(item):
        try:
            row = item.lstat()
        except FileNotFoundError:
            return None
        if (not stat.S_ISREG(row.st_mode) or row.st_nlink != 1
                or getattr(row, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT):
            raise ControlRestoreBlocked("settings_restore_control_recovery_required")
        return (row.st_dev, row.st_ino, row.st_size, row.st_mtime_ns, row.st_mode)

    snapshot = tuple(identity(item) for item in (path, *sidecars))
    if (snapshot[0] is None or any(snapshot[i] is not None and snapshot[i][2]
                                  for i in (1, 3))):
        raise ControlRestoreBlocked("settings_restore_control_recovery_required")
    return snapshot


@contextmanager
def settings_restore_guard(root: Path, *, strict_global: bool = False):
    """Hold the existing control mutex without changing ledger state or approvals."""
    options = {"strict_global": True} if strict_global else {}
    with cross_session_mutex(root, **options):
        path = safe_path(root, LEDGER_DB)
        if strict_global and not path.exists():
            # A missing ledger with surviving recovery sidecars cannot be
            # treated as an empty/never-initialized control ledger.
            for suffix in ("-wal", "-shm", "-journal"):
                if os.path.lexists(safe_path(root, LEDGER_DB + suffix)):
                    raise ControlRestoreBlocked("settings_restore_control_recovery_required")
        if path.exists():
            sidecars = tuple(safe_path(root, LEDGER_DB + suffix)
                             for suffix in ("-wal", "-shm", "-journal"))
            # A mode=ro SQLite open can create WAL/SHM even after the last
            # writer closes. That changes the exact native reset inventory
            # during admission, invalidating a user's newly reviewed plan.
            # Strict native maintenance only reads an already checkpointed
            # ledger. A nonempty recovery log must be resolved normally;
            # immutable mode must never silently hide its pending actions.
            snapshot = _reset_ledger_inventory(path, sidecars) if strict_global else None
            uri = path.as_uri() + ("?mode=ro&immutable=1" if strict_global else "?mode=ro")
            try:
                with closing(sqlite3.connect(uri, uri=True, timeout=5)) as db:
                    if (db.execute("SELECT 1 FROM control_locks LIMIT 1").fetchone()
                            or db.execute(
                                "SELECT 1 FROM control_actions WHERE state IN "
                                "('SENDING','SENT_OBSERVING','OUTCOME_UNCONFIRMED') LIMIT 1"
                            ).fetchone()
                            or db.execute(
                                "SELECT 1 FROM control_meta WHERE key='restore_pending' AND value='1'"
                            ).fetchone()):
                        raise ControlRestoreBlocked("settings_restore_control_busy")
            except (OSError, sqlite3.Error):
                if strict_global:
                    raise ControlRestoreBlocked("settings_restore_control_recovery_required") from None
                raise
            if strict_global and _reset_ledger_inventory(path, sidecars) != snapshot:
                raise ControlRestoreBlocked("settings_restore_control_recovery_required")
        yield


def _acquire_win32_global_mutex(name: str, *, timeout: float, strict_global: bool = False):
    import ctypes
    from ctypes import wintypes

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    advapi32 = ctypes.WinDLL("advapi32", use_last_error=True)
    # Explicit least-privilege DACL: SYSTEM + Builtin Administrators + Authenticated Users (SYNCHRONIZE|MUTEX_MODIFY_STATE).
    sddl = "D:(A;;GA;;;SY)(A;;GA;;;BA)(A;;0x00100001;;;AU)"

    class SECURITY_ATTRIBUTES(ctypes.Structure):
        _fields_ = [
            ("nLength", wintypes.DWORD),
            ("lpSecurityDescriptor", wintypes.LPVOID),
            ("bInheritHandle", wintypes.BOOL),
        ]

    sd = wintypes.LPVOID()
    sa_ptr = None
    convert = advapi32.ConvertStringSecurityDescriptorToSecurityDescriptorW
    convert.argtypes = (wintypes.LPCWSTR, wintypes.DWORD, ctypes.POINTER(wintypes.LPVOID), ctypes.POINTER(wintypes.ULONG))
    convert.restype = wintypes.BOOL
    if convert(sddl, 1, ctypes.byref(sd), None):
        sa = SECURITY_ATTRIBUTES(ctypes.sizeof(SECURITY_ATTRIBUTES), sd, False)
        sa_ptr = ctypes.byref(sa)
    elif strict_global:
        raise ControlLedgerError("unable to establish global control mutex permissions")

    create_mutex = kernel32.CreateMutexW
    create_mutex.argtypes = (ctypes.c_void_p, wintypes.BOOL, wintypes.LPCWSTR)
    create_mutex.restype = wintypes.HANDLE
    try:
        handle = create_mutex(sa_ptr, False, name)
        if not handle and ctypes.get_last_error() == 5:
            if strict_global:
                # CreateMutexW requests full access to an existing object.
                # Ask only for wait/release rights on the SAME mutex instead.
                open_mutex = kernel32.OpenMutexW
                open_mutex.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.LPCWSTR)
                open_mutex.restype = wintypes.HANDLE
                handle = open_mutex(0x00100001, False, name)
            else:
                local_name = name.replace("Global\\", "Local\\", 1)
                handle = create_mutex(None, False, local_name)
        if not handle:
            raise ControlLedgerError("unable to create control mutex")
    finally:
        if sd:
            kernel32.LocalFree(sd)

    wait = kernel32.WaitForSingleObject
    wait.argtypes = (wintypes.HANDLE, wintypes.DWORD)
    wait.restype = wintypes.DWORD
    rc = wait(handle, int(max(100, timeout * 1000)))
    if strict_global and rc == 0x00000080:  # An interrupted owner requires explicit recovery.
        _release_win32_mutex(handle)
        raise ControlLockBusy("global control mutex was abandoned")
    if rc not in (0x00000000, 0x00000080):  # WAIT_OBJECT_0 or WAIT_ABANDONED
        kernel32.CloseHandle(handle)
        raise ControlLockBusy("control mutex busy")
    return handle


def _release_win32_mutex(handle):
    import ctypes
    from ctypes import wintypes

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.ReleaseMutex.argtypes = (wintypes.HANDLE,)
    kernel32.CloseHandle.argtypes = (wintypes.HANDLE,)
    try:
        kernel32.ReleaseMutex(handle)
    finally:
        kernel32.CloseHandle(handle)


class ControlLedger:
    """Durable, hash-chained control-plane ledger isolated under <state_root>/control/."""

    def __init__(self, state_root, *, clock=time.time, service_owner=None):
        self.root = Path(state_root).resolve()
        self.clock = clock
        self._service_owner=service_owner
        self.control_dir = safe_path(self.root, CONTROL_DIR)
        self.db_path = safe_path(self.root, LEDGER_DB)
        self._init_schema()

    def _mutex(self):
        return cross_session_mutex(self.root,strict_global=True) if self._service_owner is not None else cross_session_mutex(self.root)

    def _connect(self):
        if self._service_owner is not None:
            from .service_storage_security import prepare_runtime_service_control_ledger
            prepare_runtime_service_control_ledger(self.root,self._service_owner)
        else:
            self.control_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
        db = sqlite3.connect(str(self.db_path), timeout=5.0, isolation_level=None)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA journal_mode=WAL")
        db.execute("PRAGMA synchronous=FULL")
        db.execute("PRAGMA foreign_keys=ON")
        return db

    @contextmanager
    def _exclusive(self, *, allow_during_restore=False):
        with self._mutex():
            with closing(self._connect()) as db:
                db.execute("BEGIN IMMEDIATE")
                try:
                    if not allow_during_restore:
                        pending = db.execute(
                            "SELECT value FROM control_meta WHERE key='restore_pending'"
                        ).fetchone()
                        if pending and pending[0] == "1":
                            raise ControlRestoreBlocked("restore_pending: new control entries blocked during DB restore")
                    yield db
                    db.execute("COMMIT")
                except BaseException:
                    try:
                        db.execute("ROLLBACK")
                    except sqlite3.Error:
                        pass
                    raise

    def _init_schema(self):
        with self._mutex():
            with closing(self._connect()) as db:
                db.execute("BEGIN IMMEDIATE")
                try:
                    for stmt in (
                        """CREATE TABLE IF NOT EXISTS control_meta (
                            key TEXT PRIMARY KEY,
                            value TEXT NOT NULL
                        )""",
                        """CREATE TABLE IF NOT EXISTS control_journal (
                            ledger_seq INTEGER PRIMARY KEY,
                            kind TEXT NOT NULL,
                            action_id TEXT NOT NULL,
                            created_at INTEGER NOT NULL,
                            payload_json TEXT NOT NULL,
                            prev_hash TEXT NOT NULL,
                            record_hash TEXT NOT NULL
                        )""",
                        """CREATE TABLE IF NOT EXISTS control_actions (
                            request_id TEXT PRIMARY KEY,
                            intent_id TEXT NOT NULL,
                            approval_id TEXT,
                            idempotency_key TEXT NOT NULL UNIQUE,
                            ap_mac TEXT NOT NULL,
                            ap_name TEXT NOT NULL,
                            owner_wlc_id TEXT NOT NULL,
                            owner_wlc_ip TEXT NOT NULL,
                            command_scope TEXT NOT NULL,
                            actor TEXT NOT NULL,
                            state TEXT NOT NULL,
                            created_at INTEGER NOT NULL,
                            approved_at INTEGER,
                            expires_at INTEGER,
                            sent_at INTEGER,
                            observation_deadline INTEGER,
                            early_completed_at INTEGER,
                            resolved_at INTEGER,
                            reason TEXT,
                            details_json TEXT NOT NULL,
                            ledger_seq INTEGER NOT NULL
                        )""",
                        """CREATE TABLE IF NOT EXISTS control_locks (
                            lock_name TEXT PRIMARY KEY,
                            request_id TEXT NOT NULL,
                            ap_mac TEXT NOT NULL,
                            owner_wlc_id TEXT NOT NULL,
                            acquired_at INTEGER NOT NULL,
                            state TEXT NOT NULL
                        )""",
                        """CREATE TABLE IF NOT EXISTS control_audit_mirror (
                            audit_id INTEGER PRIMARY KEY AUTOINCREMENT,
                            created_at INTEGER NOT NULL,
                            event TEXT NOT NULL,
                            actor TEXT NOT NULL,
                            request_id TEXT,
                            ap_mac TEXT,
                            owner_wlc_id TEXT,
                            outcome TEXT NOT NULL,
                            details_json TEXT NOT NULL,
                            ledger_seq INTEGER NOT NULL
                        )""",
                    ):
                        db.execute(stmt)
                    defaults = {
                        "schema_version": str(CONTROL_SCHEMA_VERSION),
                        "installation_id": uuid4().hex,
                        "restore_pending": "0",
                        "last_seq": "0",
                        "last_hash": "GENESIS",
                    }
                    for key, value in defaults.items():
                        db.execute("INSERT OR IGNORE INTO control_meta(key, value) VALUES(?, ?)", (key, value))
                    db.execute("COMMIT")
                except BaseException:
                    if db.in_transaction:
                        db.execute("ROLLBACK")
                    raise

    def _append_journal(self, db, *, kind: str, action_id: str, payload: dict, now: int) -> int:
        seq_row = db.execute("SELECT value FROM control_meta WHERE key='last_seq'").fetchone()
        hash_row = db.execute("SELECT value FROM control_meta WHERE key='last_hash'").fetchone()
        last_seq = int(seq_row[0]) if seq_row else 0
        prev_hash = hash_row[0] if hash_row else "GENESIS"
        next_seq = last_seq + 1
        encoded = _canonical_json(payload)
        rec_hash = _record_hash(prev_hash, next_seq, kind, encoded)
        db.execute(
            """INSERT INTO control_journal(ledger_seq, kind, action_id, created_at, payload_json, prev_hash, record_hash)
               VALUES(?, ?, ?, ?, ?, ?, ?)""",
            (next_seq, kind, action_id, now, encoded, prev_hash, rec_hash),
        )
        db.execute("UPDATE control_meta SET value=? WHERE key='last_seq'", (str(next_seq),))
        db.execute("UPDATE control_meta SET value=? WHERE key='last_hash'", (rec_hash,))
        return next_seq

    def continuity_info(self) -> dict:
        with self._mutex(), closing(self._connect()) as db:
            meta = {r["key"]: r["value"] for r in db.execute("SELECT key, value FROM control_meta")}
            return {
                "installation_id": meta.get("installation_id"),
                "schema_version": int(meta.get("schema_version", "0")),
                "restore_pending": meta.get("restore_pending") == "1",
                "last_seq": int(meta.get("last_seq", "0")),
                "last_hash": meta.get("last_hash"),
            }

    def verify_continuity(self) -> dict:
        """Verify installation_id, monotonic ledger_seq, SHA-256 hash chain, and lock consistency."""
        with self._mutex(), closing(self._connect()) as db:
            meta = {r["key"]: r["value"] for r in db.execute("SELECT key, value FROM control_meta")}
            installation_id = meta.get("installation_id")
            if not installation_id or len(installation_id) < 16:
                raise ControlLedgerError("missing or invalid installation_id")
            expected_seq = int(meta.get("last_seq", "-1"))
            expected_hash = meta.get("last_hash", "")
            rows = db.execute("SELECT * FROM control_journal ORDER BY ledger_seq ASC").fetchall()
            prev = "GENESIS"
            seq = 0
            for row in rows:
                seq += 1
                if row["ledger_seq"] != seq:
                    raise ControlLedgerError(f"ledger_seq discontinuity at {seq}")
                if row["prev_hash"] != prev:
                    raise ControlLedgerError(f"ledger prev_hash mismatch at seq {seq}")
                computed = _record_hash(prev, seq, row["kind"], row["payload_json"])
                if computed != row["record_hash"]:
                    raise ControlLedgerError(f"ledger record_hash tamper detected at seq {seq}")
                prev = computed
            if seq != expected_seq or prev != expected_hash:
                raise ControlLedgerError("ledger tail metadata mismatch")
            # Verify any active lock points to a real action record.
            locks = db.execute("SELECT * FROM control_locks").fetchall()
            for lock in locks:
                action = db.execute(
                    "SELECT state FROM control_actions WHERE request_id=?", (lock["request_id"],)
                ).fetchone()
                if action is None:
                    raise ControlLedgerError("orphaned control lock without action record")
            return {
                "ok": True,
                "installation_id": installation_id,
                "last_seq": seq,
                "last_hash": prev,
                "active_locks": len(locks),
                "restore_pending": meta.get("restore_pending") == "1",
            }

    def blocking_actions(self) -> list:
        with self._mutex(), closing(self._connect()) as db:
            rows = db.execute(
                "SELECT * FROM control_actions WHERE state IN ('SENDING','SENT_OBSERVING','OUTCOME_UNCONFIRMED') ORDER BY created_at DESC"
            ).fetchall()
            return [dict(r) for r in rows]

    def active_lock(self) -> dict | None:
        with self._mutex(), closing(self._connect()) as db:
            row = db.execute("SELECT * FROM control_locks WHERE lock_name='global_ap_reboot'").fetchone()
            return dict(row) if row else None

    def begin_restore_fence(self, *, actor: str = "system", reason: str = "db_restore") -> dict:
        """Block new control entries and verify no in-flight/unconfirmed reboot exists before DB swap."""
        info = self.verify_continuity()
        now = int(self.clock())
        with self._exclusive(allow_during_restore=True) as db:
            blocking = db.execute(
                "SELECT request_id, ap_mac, state FROM control_actions WHERE state IN ('SENDING','SENT_OBSERVING','OUTCOME_UNCONFIRMED')"
            ).fetchall()
            if blocking:
                summary = ", ".join(f"{r['request_id']}({r['state']})" for r in blocking)
                raise ControlRestoreBlocked(f"진행 중이거나 결과 미확인인 재부팅 조치가 있어 복원을 보류합니다: {summary}")
            # Invalidate any unconsumed approvals before swap (FIX-02).
            unconsumed = db.execute(
                "SELECT request_id FROM control_actions WHERE state IN ('INTENT_RECORDED','APPROVED')"
            ).fetchall()
            for row in unconsumed:
                seq = self._append_journal(
                    db,
                    kind="APPROVAL_INVALIDATED_FOR_RESTORE",
                    action_id=row["request_id"],
                    payload={"request_id": row["request_id"], "reason": reason},
                    now=now,
                )
                db.execute(
                    "UPDATE control_actions SET state='CANCELLED', resolved_at=?, reason=?, ledger_seq=? WHERE request_id=?",
                    (now, f"invalidated_by_{reason}", seq, row["request_id"]),
                )
            db.execute("UPDATE control_meta SET value='1' WHERE key='restore_pending'")
            self._append_journal(
                db,
                kind="RESTORE_FENCE_BEGIN",
                action_id="restore-fence",
                payload={"actor": actor, "reason": reason, "invalidated_approvals": len(unconsumed)},
                now=now,
            )
            return {"fenced": True, "invalidated_approvals": len(unconsumed), **info}

    def end_restore_fence(self, *, actor: str = "system", outcome: str = "completed") -> dict:
        now = int(self.clock())
        with self._exclusive(allow_during_restore=True) as db:
            db.execute("UPDATE control_meta SET value='0' WHERE key='restore_pending'")
            self._append_journal(
                db,
                kind="RESTORE_FENCE_END",
                action_id="restore-fence",
                payload={"actor": actor, "outcome": outcome},
                now=now,
            )
        return self.verify_continuity()

    def record_audit_mirror(self, *, event: str, actor: str, outcome: str, request_id: str | None = None,
                            ap_mac: str | None = None, owner_wlc_id: str | None = None, details: dict | None = None):
        now = int(self.clock())
        safe_details = dict(details or {})
        with self._exclusive() as db:
            seq = self._append_journal(
                db,
                kind=f"AUDIT:{event}",
                action_id=request_id or "audit",
                payload={"event": event, "actor": actor, "outcome": outcome, "ap_mac": ap_mac, "owner_wlc_id": owner_wlc_id},
                now=now,
            )
            db.execute(
                """INSERT INTO control_audit_mirror(created_at, event, actor, request_id, ap_mac, owner_wlc_id, outcome, details_json, ledger_seq)
                   VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (now, event, actor, request_id, ap_mac, owner_wlc_id, outcome, _canonical_json(safe_details), seq),
            )
            return seq

    def list_actions(self, *, limit: int = 100) -> list:
        with self._mutex(), closing(self._connect()) as db:
            rows = db.execute(
                "SELECT * FROM control_actions ORDER BY created_at DESC, ledger_seq DESC LIMIT ?",
                (max(1, min(500, int(limit))),),
            ).fetchall()
            out = []
            for r in rows:
                d = dict(r)
                d["details"] = json.loads(d.pop("details_json", "{}"))
                out.append(d)
            return out

    def list_audit_mirror(self, *, limit: int = 100) -> list:
        with self._mutex(), closing(self._connect()) as db:
            rows = db.execute(
                "SELECT * FROM control_audit_mirror ORDER BY audit_id DESC LIMIT ?",
                (max(1, min(500, int(limit))),),
            ).fetchall()
            out = []
            for r in rows:
                d = dict(r)
                d["details"] = json.loads(d.pop("details_json", "{}"))
                out.append(d)
            return out

    def get_action(self, request_id: str) -> dict | None:
        with self._mutex(), closing(self._connect()) as db:
            row = db.execute("SELECT * FROM control_actions WHERE request_id=?", (request_id,)).fetchone()
            if row is None:
                return None
            d = dict(row)
            d["details"] = json.loads(d.pop("details_json", "{}"))
            return d

    def get_action_by_idempotency(self, idempotency_key: str) -> dict | None:
        with self._mutex(), closing(self._connect()) as db:
            row = db.execute("SELECT * FROM control_actions WHERE idempotency_key=?", (idempotency_key,)).fetchone()
            if row is None:
                return None
            d = dict(row)
            d["details"] = json.loads(d.pop("details_json", "{}"))
            return d

    def record_action(
        self,
        *,
        request_id: str,
        intent_id: str,
        idempotency_key: str,
        ap_mac: str,
        ap_name: str,
        owner_wlc_id: str,
        owner_wlc_ip: str,
        command_scope: str,
        actor: str,
        state: str = "INTENT_RECORDED",
        approval_id: str | None = None,
        approved_at: int | None = None,
        expires_at: int | None = None,
        sent_at: int | None = None,
        observation_deadline: int | None = None,
        reason: str = "",
        details: dict | None = None,
        acquire_lock: bool = False,
        lock_name: str = "global_ap_reboot",
    ) -> dict:
        if state not in ACTIVE_ACTION_STATES and state not in TERMINAL_ACTION_STATES:
            raise ValueError(f"invalid control action state: {state!r}")
        now = int(self.clock())
        payload = {
            "request_id": request_id,
            "intent_id": intent_id,
            "idempotency_key": idempotency_key,
            "ap_mac": ap_mac,
            "ap_name": ap_name,
            "owner_wlc_id": owner_wlc_id,
            "owner_wlc_ip": owner_wlc_ip,
            "command_scope": command_scope,
            "actor": actor,
            "state": state,
            "reason": reason,
            "details": details or {},
        }
        with self._exclusive() as db:
            existing = db.execute(
                "SELECT request_id FROM control_actions WHERE idempotency_key=?",
                (idempotency_key,),
            ).fetchone()
            if existing is not None:
                row = db.execute("SELECT * FROM control_actions WHERE request_id=?", (existing[0],)).fetchone()
                d = dict(row)
                d["details"] = json.loads(d.pop("details_json", "{}"))
                d["idempotent_replay"] = True
                return d
            if acquire_lock:
                held = db.execute("SELECT * FROM control_locks WHERE lock_name=?", (lock_name,)).fetchone()
                if held is not None:
                    raise ControlLockBusy(f"control lock {lock_name} already held by {held['request_id']}")
            seq = self._append_journal(db, kind=f"ACTION_{state}", action_id=request_id, payload=payload, now=now)
            db.execute(
                """INSERT INTO control_actions(
                    request_id, intent_id, approval_id, idempotency_key, ap_mac, ap_name,
                    owner_wlc_id, owner_wlc_ip, command_scope, actor, state, created_at,
                    approved_at, expires_at, sent_at, observation_deadline,
                    early_completed_at, resolved_at, reason, details_json, ledger_seq
                ) VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, NULL, ?, ?, ?, ?)""",
                (
                    request_id, intent_id, approval_id, idempotency_key, ap_mac, ap_name,
                    owner_wlc_id, owner_wlc_ip, command_scope, actor, state, now,
                    approved_at, expires_at, sent_at, observation_deadline,
                    now if state in TERMINAL_ACTION_STATES else None,
                    reason, _canonical_json(details or {}), seq,
                ),
            )
            if acquire_lock and state not in TERMINAL_ACTION_STATES:
                db.execute(
                    """INSERT INTO control_locks(lock_name, request_id, ap_mac, owner_wlc_id, acquired_at, state)
                       VALUES(?, ?, ?, ?, ?, ?)""",
                    (lock_name, request_id, ap_mac, owner_wlc_id, now, state),
                )
            db.execute(
                """INSERT INTO control_audit_mirror(
                    created_at, event, actor, request_id, ap_mac, owner_wlc_id, outcome, details_json, ledger_seq
                ) VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (now, f"control_{state.lower()}", actor, request_id, ap_mac, owner_wlc_id,
                 state, _canonical_json({"reason": reason, **(details or {})}), seq),
            )
        return self.get_action(request_id)

    def transition_action(
        self,
        request_id: str,
        new_state: str,
        *,
        actor: str,
        reason: str = "",
        sent_at: int | None = None,
        observation_deadline: int | None = None,
        early_completed_at: int | None = None,
        details_update: dict | None = None,
        release_lock: bool = False,
        lock_name: str = "global_ap_reboot",
    ) -> dict:
        if new_state not in ACTIVE_ACTION_STATES and new_state not in TERMINAL_ACTION_STATES:
            raise ValueError(f"invalid control action state: {new_state!r}")
        now = int(self.clock())
        with self._exclusive() as db:
            row = db.execute("SELECT * FROM control_actions WHERE request_id=?", (request_id,)).fetchone()
            if row is None:
                raise KeyError(f"unknown control request_id: {request_id}")
            merged_details = json.loads(row["details_json"] or "{}")
            if details_update:
                merged_details.update(details_update)
            payload = {
                "request_id": request_id,
                "from_state": row["state"],
                "to_state": new_state,
                "actor": actor,
                "reason": reason,
                "sent_at": sent_at if sent_at is not None else row["sent_at"],
                "observation_deadline": observation_deadline if observation_deadline is not None else row["observation_deadline"],
                "early_completed_at": early_completed_at if early_completed_at is not None else row["early_completed_at"],
                "details": merged_details,
            }
            seq = self._append_journal(db, kind=f"ACTION_{new_state}", action_id=request_id, payload=payload, now=now)
            resolved_at = now if new_state in TERMINAL_ACTION_STATES else row["resolved_at"]
            db.execute(
                """UPDATE control_actions
                   SET state=?, sent_at=?, observation_deadline=?, early_completed_at=?,
                       resolved_at=?, reason=?, details_json=?, ledger_seq=?
                   WHERE request_id=?""",
                (
                    new_state,
                    payload["sent_at"],
                    payload["observation_deadline"],
                    payload["early_completed_at"],
                    resolved_at,
                    reason or row["reason"],
                    _canonical_json(merged_details),
                    seq,
                    request_id,
                ),
            )
            if release_lock or new_state in TERMINAL_ACTION_STATES:
                db.execute("DELETE FROM control_locks WHERE lock_name=? AND request_id=?", (lock_name, request_id))
            else:
                db.execute(
                    "UPDATE control_locks SET state=? WHERE lock_name=? AND request_id=?",
                    (new_state, lock_name, request_id),
                )
            db.execute(
                """INSERT INTO control_audit_mirror(
                    created_at, event, actor, request_id, ap_mac, owner_wlc_id, outcome, details_json, ledger_seq
                ) VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (now, f"control_{new_state.lower()}", actor, request_id, row["ap_mac"], row["owner_wlc_id"],
                 new_state, _canonical_json({"from": row["state"], "reason": reason, **(details_update or {})}), seq),
            )
        return self.get_action(request_id)

    def merge_with_historical_actions(self, historical_actions: list) -> list:
        """Merge restored historical observation actions with live isolated ledger, deduplicating by request_id/intent_id.

        Isolated live control ledger always takes precedence over historical observation DB records (FIX-02).
        """
        live = self.list_actions(limit=500)
        seen_req = {a["request_id"] for a in live if a.get("request_id")}
        seen_intent = {a["intent_id"] for a in live if a.get("intent_id")}
        merged = [{**a, "source": "control_ledger"} for a in live]
        for item in historical_actions or ():
            req_id = item.get("request_id")
            intent_id = item.get("intent_id")
            if (req_id and req_id in seen_req) or (intent_id and intent_id in seen_intent):
                continue
            merged.append({**item, "source": "historical_observation_db"})
        merged.sort(key=lambda x: (x.get("created_at") or 0), reverse=True)
        return merged

    def check_migration_state(self, *, restored_installation_id: str | None) -> dict:
        """Distinguish clean new-PC migration (empty ledger) from tampering/mismatch."""
        info = self.verify_continuity()
        if info["last_seq"] == 0 and restored_installation_id and restored_installation_id != info["installation_id"]:
            return {
                "status": "migration_initialization_required",
                "requires_admin_confirmation": True,
                "reason": "새 PC로 관측 DB를 이전해 분리 제어 원장이 비어 있습니다. 관리자 초기화 확인 및 장비 재확인 후 제어를 개시하세요.",
                **info,
            }
        return {"status": "ok", "requires_admin_confirmation": False, **info}

    def initialize_migrated_ledger(self, *, actor: str, confirmed: bool = False) -> dict:
        if confirmed is not True:
            raise ValueError("explicit administrator confirmation required")
        now = int(self.clock())
        with self._exclusive() as db:
            seq = self._append_journal(
                db,
                kind="MIGRATION_LEDGER_INITIALIZED",
                action_id="migration",
                payload={"actor": actor, "confirmed": True},
                now=now,
            )
            db.execute(
                """INSERT INTO control_audit_mirror(created_at, event, actor, request_id, ap_mac, owner_wlc_id, outcome, details_json, ledger_seq)
                   VALUES(?, 'control_ledger_migration_init', ?, NULL, NULL, NULL, 'initialized', ?, ?)""",
                (now, actor, _canonical_json({"actor": actor}), seq),
            )
        return self.verify_continuity()
