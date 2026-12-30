"""Durable bounded SQLite store with staged multi-file writes.

One Store/Writer instance per data directory. Aggregate rebuilds use a stable
raw snapshot and publish through the revision manifest.
"""
import json
import sqlite3
import shutil
import sys
import time
from contextlib import closing, contextmanager
from dataclasses import asdict
from hashlib import sha256
from datetime import datetime, timezone, timedelta
from pathlib import Path
from threading import Lock, RLock
from time import monotonic, perf_counter
from uuid import uuid4
from weakref import WeakValueDictionary
import re
from .internal_diagnostics import record_suppressed_exception
from .model import Radio
from .storage_capacity import (
    COLLECTION_STOP_BYTES, COLLECTION_RESUME_BYTES, COLLECTION_WARNING_BYTES, stop_floor_bytes,
)
from .previous_rf_reference import MAX_BASELINE_ROWS
from .analysis import State
from .service_config import safe_path

_BUSY_TIMEOUT_MS = 15000
_READ_TIMEOUT_MS = 5000
APP_SCHEMA_VERSION = 1
WAL_TRUNCATE_BYTES = 128 * 1024 * 1024
_MAX_POOLED_PER_PATH = 4
_MAX_POOLED_TOTAL = 32
_AGGREGATE_CHUNK_ROWS = 256

KST=timezone(timedelta(hours=9))
DAY=re.compile(r"radio_(\d{8})\.db")
MONTH=re.compile(r"radio_(5m|1h)_(\d{6})\.db")
RAW_SCHEMA="""CREATE TABLE IF NOT EXISTS radio_raw(
    radio_id TEXT NOT NULL,observed_at INTEGER NOT NULL,payload TEXT NOT NULL,
    PRIMARY KEY(radio_id,observed_at))"""
# Keep pending, latest and raw v1 payloads byte-identical. The optional
# receipt lives and expires with the same raw partition. Its digest includes
# the Radio, physical AP, controller, observation time and count.
RAW_CLIENT_SCHEMA="""CREATE TABLE IF NOT EXISTS radio_client_basis_v1(
    payload_hash BLOB PRIMARY KEY, direct INTEGER NOT NULL CHECK(direct IN (0,1))) WITHOUT ROWID"""


def client_payload_hash(payload):
    return sha256(payload.encode("utf-8")).digest()


AGG_SCHEMA="""CREATE TABLE IF NOT EXISTS radio_aggregate(
    bucket INTEGER NOT NULL,radio_id TEXT NOT NULL,epoch TEXT NOT NULL,
    band TEXT NOT NULL,channel INTEGER NOT NULL,source TEXT NOT NULL,
    observed INTEGER NOT NULL,valid INTEGER NOT NULL,risky INTEGER NOT NULL,
    utilization_sum REAL,utilization_min REAL,utilization_max REAL,
    interference_sum REAL,interference_min REAL,interference_max REAL,
    noise_sum REAL,noise_min REAL,noise_max REAL,clients_max INTEGER,
    PRIMARY KEY(bucket,radio_id,epoch,band,channel,source))"""
AGG_COLUMNS=("bucket","radio_id","epoch","band","channel","source","observed","valid","risky",
             "utilization_sum","utilization_min","utilization_max",
             "interference_sum","interference_min","interference_max",
             "noise_sum","noise_min","noise_max","clients_max")

def day_for(timestamp):
    if not isinstance(timestamp,int) or isinstance(timestamp,bool) or timestamp<0:
        raise ValueError("invalid timestamp")
    return datetime.fromtimestamp(timestamp,KST).strftime("%Y%m%d")

def day_start(day):
    return int(datetime.strptime(day,"%Y%m%d").replace(tzinfo=KST).timestamp())

def disk_level(free,total,*,stop_percent=5):
    """Both absolute and relative thresholds; no silent retention reduction."""
    if type(total) is not int or type(free) is not int or not 0 <= free <= total < 2**63 or total == 0:
        return "critical"
    if free<=stop_floor_bytes(total,stop_percent):return "critical"
    if free<=10*10**9 or free*100<=total*10:return "limited"
    if free<=20*10**9 or free*100<=total*20:return "warning"
    return "normal"

def collection_disk_level(free, total):
    """Collection only. Backup, restore and relocation retain their separate reserve."""
    if type(total) is not int or type(free) is not int or not 0 <= free <= total < 2**63 or not total:
        return "unknown"
    if free <= COLLECTION_STOP_BYTES:
        return "critical"
    if free <= COLLECTION_RESUME_BYTES:
        return "limited"
    if free <= COLLECTION_WARNING_BYTES:
        return "warning"
    return "normal"


def disk_level_with_recovery(previous, free, total):
    """Fail closed and retain the collection stop until the recovery margin is exceeded."""
    level = collection_disk_level(free, total)
    return "critical" if level == "unknown" or (previous == "critical" and level == "limited") else level


def require_backup_space(source, destination, *, usage=None):
    """Refuse before creating a backup directory or running SQLite writes."""
    usage = usage or shutil.disk_usage
    for target in (Path(source), Path(destination).parent):
        mount = next(path for path in (target, *target.parents) if path.exists())
        space = usage(mount)
        if disk_level(space.free, space.total) == "critical":
            raise RuntimeError("disk_protection")



class ObservationDiskProtection(RuntimeError):
    """A new storage operation was refused before it could write."""

    code = "disk_protection"


class FutureDatabaseSchema(ValueError):
    """The on-disk database belongs to a newer application schema."""

    code = "future_database_schema"

    def __init__(self):
        super().__init__("더 최신 버전의 AWQM으로 생성된 데이터베이스입니다. 최신 AWQM.exe로 실행하세요.")


class DatabaseIntegrityFailure(ValueError):
    """Definite SQLite corruption requires recovery, not a silent reset."""

    code = "database_integrity_failed"

    def __init__(self):
        super().__init__("진단 DB 무결성 검사에 실패했습니다. 기존 DB를 보존하고 복구 절차를 확인하세요.")


class DatabaseCheckTimeout(sqlite3.OperationalError):
    """The read-only scan was inconclusive. Do not start or repair the DB."""


class PendingRecoveryError(ValueError):
    """An existing staged observation could not be safely replayed."""


def _quick_check(connection, timeout=5.0):
    # Bound work even if the core DB is unexpectedly large. An interrupted
    # check is inconclusive, not corruption; SQLite preserves its error code.
    from .startup_recovery import STORAGE_CURRENT
    startup=STORAGE_CURRENT.get()
    if startup:startup.check()
    deadline = min(monotonic() + timeout,startup.deadline()) if startup else monotonic()+timeout
    connection.set_progress_handler(lambda: int(monotonic() >= deadline or (startup is not None and startup.cancel.is_set())), 1000)
    try:
        return connection.execute("PRAGMA quick_check(1)").fetchall()
    except sqlite3.OperationalError as exc:
        if startup:startup.check()
        if getattr(exc, "sqlite_errorcode", None) == sqlite3.SQLITE_INTERRUPT and monotonic() >= deadline:
            raise DatabaseCheckTimeout("core database quick check timed out") from exc
        raise
    finally:
        connection.set_progress_handler(None, 0)


def require_supported_schema(connection):
    # Do this before any journal, schema, or data change. SQLite errors here
    # are not a future schema and must keep their original failure category.
    if connection.execute("PRAGMA user_version").fetchone()[0] > APP_SCHEMA_VERSION:
        raise FutureDatabaseSchema()


class AggregateRevisionChanged(RuntimeError):
    """A late observation invalidated the snapshot being aggregated."""


class AggregateCancelled(RuntimeError):
    """The caller stopped a rebuild before its result was published."""


def _check_cancelled(cancel):
    if cancel is not None and cancel.is_set():
        raise AggregateCancelled("daily aggregation cancelled")


class Store:
    _integrity_timeout = 5.0

    def __init__(self,root,mode="diagnostic",pending_limit=20000,recover=True,pooled=False):
        if mode!="diagnostic":
            raise ValueError("unsupported storage mode")
        self.root=Path(root)
        self.root.mkdir(parents=True,exist_ok=True)
        self.lock=RLock()
        # Shared across protected worker queues for the cluster-wide admission
        # cap. Idle queue reads need no database or backup lock.
        self.detail_job_lock=RLock()
        # A backup and another rebuild cannot straddle changes to monthly files.
        # Acquire this lock before the foreground lock and never in the opposite order.
        self._aggregate_lock = Lock()
        self._pool_lock = Lock()
        self._conn_pool = {}
        self._writer_leases = WeakValueDictionary()
        self._pool_order = []
        self._wal_initialized = set()
        # Keep startup handles scoped until the constructor completes. An
        # interrupted startup must not leave a reader in a failed store's
        # pool while the owner retries or another process opens the file.
        self._persistent_pool = False
        self._scope_depth = 0
        self.mode=mode
        self.pending_limit=pending_limit
        self._observation_disk_level = "unknown"
        self.last_aggregate_chunk_ms = 0.0
        self.on_radio_recovered = None
        self.restart_gap = None
        for suffix in ("", "-wal", "-shm", "-journal"):
            safe_path(self.root, "core.db" + suffix)
        core = self.root / "core.db"
        # Use a transient read-only handle; don't create or migrate a database
        # just to decide if an existing file is safe to open.
        try:
            core.stat()
        except FileNotFoundError:
            pass
        else:
            try:
                with self._read_db(core) as existing_core:
                    if _quick_check(existing_core, timeout=self._integrity_timeout) != [("ok",)]:
                        raise DatabaseIntegrityFailure()
            except sqlite3.DatabaseError as exc:
                code = getattr(exc, "sqlite_errorcode", 0)
                if (code & 0xff) in (sqlite3.SQLITE_CORRUPT, sqlite3.SQLITE_NOTADB):
                    raise DatabaseIntegrityFailure() from None
                raise
        with self._connection_scope():
            with self._db(core) as c:
                c.executescript("""
                CREATE TABLE IF NOT EXISTS metadata(key TEXT PRIMARY KEY,value TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS latest(radio_id TEXT PRIMARY KEY,observed_at INTEGER NOT NULL,payload TEXT NOT NULL,state TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS pending(radio_id TEXT,observed_at INTEGER,payload TEXT NOT NULL,
                    day TEXT NOT NULL,PRIMARY KEY(radio_id,observed_at));
                CREATE TABLE IF NOT EXISTS radio_client_provenance_v1(
                    radio_id TEXT NOT NULL, observed_at INTEGER NOT NULL,
                    payload_hash TEXT NOT NULL, PRIMARY KEY(radio_id,observed_at));
                CREATE TABLE IF NOT EXISTS aggregate_manifest(day TEXT PRIMARY KEY,revision INTEGER NOT NULL DEFAULT 0,
                    completed_revision INTEGER,raw_count INTEGER,retired INTEGER NOT NULL DEFAULT 0);
                """)
                existing=c.execute("SELECT value FROM metadata WHERE key='mode'").fetchone()
                if existing and existing[0]!=mode:
                    raise ValueError("diagnostic database required")
                if not existing and c.execute("SELECT 1 FROM latest UNION ALL SELECT 1 FROM pending LIMIT 1").fetchone():
                    raise ValueError("unclassified existing database; use a new directory")
                c.execute("INSERT OR IGNORE INTO metadata VALUES('mode',?)",(mode,))
                c.execute(f"PRAGMA user_version={APP_SCHEMA_VERSION}")
            if recover:
                self.recover()
            self._persistent_pool = bool(pooled)

    @property
    def stability(self):
        from .ap_stability_store import StabilityStore
        with self.lock:
            if not hasattr(self, "_stability_store"):
                self._stability_store = StabilityStore(self)
            return self._stability_store

    @property
    def hang(self):
        """The single AP-hang repository owned by this running writer."""
        from .hang_store import HangStore
        with self.lock:
            if not hasattr(self, "_hang_store"):
                self._hang_store = HangStore(self)
            return self._hang_store

    def _open_conn(self, resolved, *, read_only=False, read_timeout_ms=_READ_TIMEOUT_MS, write_timeout_ms=_BUSY_TIMEOUT_MS):
        from .startup_recovery import STORAGE_CURRENT, LOCK_WAIT_MS
        startup=STORAGE_CURRENT.get()
        if startup:
            startup.check()
            remaining=int((startup.deadline()-monotonic())*1000)
            if remaining<=0:raise DatabaseCheckTimeout("startup preparation deadline")
            read_timeout_ms=min(read_timeout_ms,LOCK_WAIT_MS,remaining)
            write_timeout_ms=min(write_timeout_ms,LOCK_WAIT_MS,remaining)
        if read_only:
            c = sqlite3.connect(resolved.as_uri() + "?mode=ro", uri=True,
                                timeout=read_timeout_ms / 1000.0, check_same_thread=False)
            try:
                c.execute(f"PRAGMA busy_timeout={read_timeout_ms}")
                c.execute("PRAGMA query_only=ON")
                require_supported_schema(c)
            except BaseException:
                c.close()
                raise
            return c
        c = sqlite3.connect(resolved, timeout=write_timeout_ms / 1000.0, check_same_thread=False)
        try:
            c.execute(f"PRAGMA busy_timeout={write_timeout_ms}")
            require_supported_schema(c)
            with self._pool_lock:
                needs_wal = resolved not in self._wal_initialized
            if needs_wal:
                c.execute("PRAGMA journal_mode=WAL")
                with self._pool_lock:
                    self._wal_initialized.add(resolved)
            c.execute("PRAGMA synchronous=NORMAL")
            c.execute("PRAGMA wal_autocheckpoint=0")
        except BaseException:
            c.close()
            raise
        return c

    def _safe_close_conn(self, conn):
        try:
            conn.close()
        except Exception as exc:
            record_suppressed_exception("storage.close_connection", exc)

    def _checkout_conn(self, key):
        with self._pool_lock:
            bucket = self._conn_pool.get(key)
            if bucket:
                conn = bucket.pop()
                if not bucket:
                    del self._conn_pool[key]
                for idx in range(len(self._pool_order) - 1, -1, -1):
                    if self._pool_order[idx][1] is conn:
                        self._pool_order.pop(idx)
                        break
                return conn
        return self._open_conn(key[0], read_only=key[1])

    def _checkin_conn(self, key, conn):
        if conn.in_transaction:
            try:
                conn.rollback()
            except sqlite3.Error:
                self._safe_close_conn(conn)
                return
        evicted = []
        with self._pool_lock:
            bucket = self._conn_pool.setdefault(key, [])
            if len(bucket) >= (_MAX_POOLED_PER_PATH if key[1] else 1):
                old = bucket.pop(0)
                evicted.append(old)
                for idx, (_, candidate) in enumerate(self._pool_order):
                    if candidate is old:
                        self._pool_order.pop(idx)
                        break
            bucket.append(conn)
            self._pool_order.append((key, conn))
            while len(self._pool_order) > _MAX_POOLED_TOTAL:
                old_path, old_conn = self._pool_order.pop(0)
                old_bucket = self._conn_pool.get(old_path)
                if old_bucket:
                    try:
                        old_bucket.remove(old_conn)
                    except ValueError:
                        pass
                    if not old_bucket:
                        self._conn_pool.pop(old_path, None)
                evicted.append(old_conn)
        for old_conn in evicted:
            self._safe_close_conn(old_conn)

    def _close_path(self, path):
        resolved = Path(path).resolve()
        pool_lock = getattr(self, "_pool_lock", None)
        if pool_lock is None:
            return
        to_close = []
        with pool_lock:
            self._wal_initialized.discard(resolved)
            for role in (True, False):
                to_close.extend(self._conn_pool.pop((resolved, role), ()))
            self._pool_order = [item for item in self._pool_order if item[0][0] != resolved]
        for conn in to_close:
            self._safe_close_conn(conn)

    def _drain_cached_connections(self):
        # With the pool lock held, detach readers before writers. SQLite
        # can checkpoint the WAL on final close only with a writable handle.
        drained = [conn for read_only in (True, False)
                   for (_, role), bucket in self._conn_pool.items()
                   if role == read_only for conn in bucket]
        self._conn_pool.clear()
        self._pool_order.clear()
        return drained

    def _optimize_connection(self, conn):
        """Best effort: bounded analysis, no wait for locks, no VACUUM."""
        if conn.in_transaction or conn.execute("PRAGMA query_only").fetchone()[0]:
            return False
        deadline = monotonic() + 0.1
        # Restore both settings even if SQLite hits contention or the budget.
        # SQLite >=3.46 bounds optimize internally; also cap older builds.
        busy_timeout = conn.execute("PRAGMA busy_timeout").fetchone()[0]
        analysis_limit = conn.execute("PRAGMA analysis_limit").fetchone()
        if not analysis_limit:
            return False
        try:
            conn.execute("PRAGMA busy_timeout=0")
            conn.execute("PRAGMA analysis_limit=200")
            conn.set_progress_handler(lambda: int(monotonic() >= deadline), 250)
            conn.execute("PRAGMA optimize").fetchall()
            return True
        finally:
            conn.set_progress_handler(None, 0)
            conn.execute(f"PRAGMA analysis_limit={int(analysis_limit[0])}")
            conn.execute(f"PRAGMA busy_timeout={int(busy_timeout)}")

    def optimize_idle(self, *, usage=None):
        """Optimize the existing core only while the foreground is idle."""
        core = self.root / "core.db"
        try:
            for suffix in ("", "-wal", "-shm", "-journal"):
                safe_path(self.root, "core.db" + suffix)
            space = (usage or shutil.disk_usage)(self.root)
            if disk_level(space.free, space.total) in ("limited", "critical"):
                return False
            if not core.is_file() or core.is_symlink() or not self.lock.acquire(blocking=False):
                return False
            try:
                lease = self._writer_lease(core.resolve())
                if not lease.acquire(blocking=False):
                    return False
                try:
                    if self.pending_count():
                        return False
                    # Use an existing-file URI; an optional statistic update must
                    # never create a fresh DB or run a journal/schema migration.
                    with self._connection_for_optimize(core) as connection:
                        return self._optimize_connection(connection)
                finally:
                    lease.release()
            finally:
                self.lock.release()
        except (OSError, ValueError, sqlite3.Error) as exc:
            record_suppressed_exception("storage.optimize_idle", exc)
            return False

    @contextmanager
    def _connection_for_optimize(self, core):
        connection = sqlite3.connect(core.resolve().as_uri() + "?mode=rw", uri=True, timeout=0)
        try:
            require_supported_schema(connection)
            yield connection
        finally:
            self._safe_close_conn(connection)

    def close(self, *, optimize=True):
        """Close cached handles; optionally optimize the one idle core writer."""
        pool_lock = getattr(self, "_pool_lock", None)
        if pool_lock is None:
            return
        with pool_lock:
            core_writers = self._conn_pool.get(((self.root / "core.db").resolve(), False), ())
            core_writer = core_writers[-1] if core_writers else None
            to_close = self._drain_cached_connections()
            self._wal_initialized.clear()
        for conn in to_close:
            try:
                if optimize and conn is core_writer:
                    space = shutil.disk_usage(self.root)
                    if (disk_level(space.free, space.total) not in ("limited", "critical")
                            and not conn.in_transaction
                            and not conn.execute("SELECT 1 FROM pending LIMIT 1").fetchone()):
                        self._optimize_connection(conn)
            except (OSError, sqlite3.Error) as exc:
                record_suppressed_exception("storage.optimize_close", exc)
            finally:
                self._safe_close_conn(conn)

    @contextmanager
    def _connection_scope(self):
        """Reuse SQLite connections across multi-transaction operations; drain on exit unless persistent."""
        pool_lock = getattr(self, "_pool_lock", None)
        if pool_lock is None:
            yield
            return
        with pool_lock:
            self._scope_depth += 1
        try:
            yield
        finally:
            to_close = []
            with pool_lock:
                self._scope_depth = max(0, self._scope_depth - 1)
                if self._scope_depth == 0 and not self._persistent_pool:
                    to_close = self._drain_cached_connections()
            for conn in to_close:
                self._safe_close_conn(conn)

    def __enter__(self):
        self._prev_persistent_pool = self._persistent_pool
        self._persistent_pool = True
        return self

    def __exit__(self, *exc):
        self._persistent_pool = getattr(self, "_prev_persistent_pool", False)
        self.close(optimize=not exc or exc[0] is None)

    def __del__(self):
        try:
            self.close(optimize=False)
        except Exception:
            pass

    def _writer_lease(self, resolved):
        with self._pool_lock:
            lease = self._writer_leases.get(resolved)
            if lease is None:
                lease = self._writer_leases[resolved] = RLock()
            return lease

    @contextmanager
    def _db(self, path, *, full_sync=False, pooled=True, deadline=None):
        resolved = Path(path).resolve()
        with self._writer_lease(resolved):
            with self._connection(resolved, full_sync=full_sync, pooled=pooled, deadline=deadline) as connection:
                yield connection

    @contextmanager
    def _read_db(self, path):
        """Independent URI read-only role; never creates or upgrades a partition."""
        with self._connection(Path(path).resolve(), read_only=True) as connection:
            yield connection

    @contextmanager
    def _connection(self, resolved, *, full_sync=False, pooled=True, read_only=False, deadline=None):
        def remaining():
            left = deadline - monotonic()
            if left <= 0:
                raise TimeoutError("SQLite shutdown recovery deadline exceeded")
            return min(_BUSY_TIMEOUT_MS, int(left * 1000))

        from .startup_recovery import STORAGE_CURRENT,LOCK_WAIT_MS
        startup=STORAGE_CURRENT.get()
        key = resolved, read_only
        if deadline is not None:
            pooled = False  # Never leave a short timeout in a pooled connection.
        use_pool = pooled and (self._persistent_pool or self._scope_depth > 0)
        conn = self._checkout_conn(key) if use_pool else self._open_conn(resolved, read_only=read_only,
                read_timeout_ms=min(_READ_TIMEOUT_MS, remaining()) if deadline is not None and read_only else _READ_TIMEOUT_MS,
                write_timeout_ms=remaining() if deadline is not None and not read_only else _BUSY_TIMEOUT_MS)
        keep = use_pool
        try:
            if full_sync:
                conn.execute("PRAGMA synchronous=FULL")
            with conn:
                if startup:
                    startup.check()
                    ms=int((startup.deadline()-monotonic())*1000)
                    if ms<=0:raise DatabaseCheckTimeout("startup preparation deadline")
                    conn.execute(f"PRAGMA busy_timeout={min(LOCK_WAIT_MS,ms)}")
                    startup_deadline=startup.deadline()
                    conn.set_progress_handler(lambda: int(startup.cancel.is_set() or monotonic()>=startup_deadline),1000)
                if deadline is not None:
                    conn.execute(f"PRAGMA busy_timeout={remaining()}")
                    conn.set_progress_handler(lambda: int(monotonic() >= deadline), 1000)
                yield conn
                if deadline is not None:
                    conn.execute(f"PRAGMA busy_timeout={remaining()}")
        except BaseException:
            if conn.in_transaction:
                try:
                    conn.rollback()
                except sqlite3.Error:
                    keep = False
            if isinstance(sys.exc_info()[1], sqlite3.Error):
                keep = False
            raise
        finally:
            try:
                conn.set_progress_handler(None, 0)
                conn.set_trace_callback(None)
                if startup:conn.execute(f"PRAGMA busy_timeout={_READ_TIMEOUT_MS if read_only else _BUSY_TIMEOUT_MS}")
            except sqlite3.Error:
                keep = False
            if full_sync and keep:
                try:
                    conn.execute("PRAGMA synchronous=NORMAL")
                except sqlite3.Error:
                    keep = False
            if keep:
                self._checkin_conn(key, conn)
            else:
                self._safe_close_conn(conn)

    def _encode(self,row):
        if not isinstance(row,Radio) or not row.radio_id or not row.ap_id:
            raise ValueError("invalid observation")
        if row.source!="aos8-cli-unvalidated":
            raise ValueError("diagnostic Radio provenance required")
        day=day_for(row.observed_at)
        payload = asdict(row)
        # v1 Radio payload is consumed by older AWQM readers. This optional
        # negative hint belongs to the separately versioned core sidecar.
        payload.pop("client_count_basis", None)
        return (row.radio_id,row.observed_at,json.dumps(payload,ensure_ascii=False,allow_nan=False,sort_keys=True),day)

    @staticmethod
    def _same(a,b):
        # Fast path for canonical sorted-key JSON; fallback preserves compatibility
        # with older records whose key order or whitespace differed.
        if a==b:
            return True
        return json.loads(a)==json.loads(b)

    def _raw_path(self,day):
        return self.root/f"radio_{day}.db"

    def _preflight(self,items):
        """Check existing raw payloads; return keys already present on disk."""
        by_day={}
        present=set()
        for rid,t,p,day in items:
            by_day.setdefault(day,[]).append((rid,t,p))
        for day,rows in by_day.items():
            path=self._raw_path(day)
            if not path.exists():continue
            with self._read_db(path) as c:
                for rid,t,p in rows:
                    old=c.execute("SELECT payload FROM radio_raw WHERE radio_id=? AND observed_at=?",(rid,t)).fetchone()
                    if old is not None:
                        if not self._same(old[0],p):
                            raise ValueError("conflicting sample")
                        present.add((rid,t))
        return present

    def save(self,row):
        return self.save_batch([row])>0

    def save_batch(self,rows):
        """Stage before committing raw partitions. Return latest states advanced."""
        return self._save_observations(rows,1000)

    def save_cycle(self,rows):
        """Durably stage one merged observation cycle before any raw write.

        The approved expanded validation scale is 6000 Radios. Preserve the
        existing pending queue capacity and 1000-row recovery transaction bound.
        A larger/invalid cycle fails before staging, not after a partial save.
        This is not protection for observations still only in worker memory.
        """
        return self._save_observations(rows,6000)

    def observation_writes_allowed(self):
        with self.lock:
            try:
                usage = shutil.disk_usage(self.root)
            except OSError as exc:
                # An unmeasurable collection volume is not safe to write.
                # Retain the same stop latch until a fresh measurement proves recovery.
                self._observation_disk_level = "critical"
                record_suppressed_exception("storage.observation_disk_probe", exc)
                return False
            self._observation_disk_level = disk_level_with_recovery(
                self._observation_disk_level,usage.free,usage.total)
            return self._observation_disk_level != "critical"

    def _save_observations(self,rows,max_items,*,on_commit=None,on_committed_payload=None):
        items={}
        client_basis={}
        for row in rows:
            x=self._encode(row)
            key=x[:2]
            # Unannotated Radio inputs originate in adapters which pass the
            # observed count directly. Never infer this for old raw payloads.
            basis = None if row.clients is None else row.client_count_basis in (None, "radio_summary")
            if key in items and (not self._same(items[key][2],x[2]) or client_basis[key] != basis):
                raise ValueError("conflicting batch sample")
            items[key]=x
            client_basis[key]=basis
            if len(items)>max_items:raise ValueError(f"maximum batch size {max_items}")
        if not items:return 0
        with self.lock, self._connection_scope():
            if not self.observation_writes_allowed():
                raise ObservationDiskProtection("disk_protection")
            ordered=sorted(items.values(),key=lambda x:(x[1],x[0]))
            present=self._preflight(ordered)
            with self._db(self.root/"core.db") as c:
                pending=c.execute("SELECT COUNT(*) FROM pending").fetchone()[0]
                staged=[]
                for rid,t,p,day in ordered:
                    if c.execute("SELECT retired FROM aggregate_manifest WHERE day=? AND retired=1",(day,)).fetchone():
                        raise ValueError("retired partition cannot be reopened")
                    old=c.execute("SELECT payload FROM pending WHERE radio_id=? AND observed_at=?",(rid,t)).fetchone()
                    if old is not None:
                        if not self._same(old[0],p):
                            raise ValueError("conflicting pending sample")
                        # The original staging transaction already invalidated
                        # the day. Leave the receipt for recovery, even if raw
                        # exists (a crash may have preceded the latest commit).
                        continue
                    if (rid,t) not in present:
                        staged.append((rid,t,p,day))
                # Identical committed or staged samples consume no new queue
                # capacity and must not invalidate a completed aggregate.
                if staged and pending+len(staged)>self.pending_limit:
                    raise RuntimeError("durable queue limit reached")
                c.executemany("INSERT INTO pending VALUES(?,?,?,?)",staged)
                # Negative hints keep their v1 representation. The positive
                # prefix is needed only until the raw transaction commits.
                c.executemany("""INSERT OR REPLACE INTO radio_client_provenance_v1 VALUES(?,?,?)""",
                              ((rid, t, ("direct:" if client_basis[(rid,t)] else "") + client_payload_hash(p).hex())
                               for rid,t,p,_ in staged if client_basis[(rid,t)] is not None))
                # Invalidate only newly staged days BEFORE any raw write.
                for day in {x[3] for x in staged}:
                    c.execute("""INSERT INTO aggregate_manifest(day,revision) VALUES(?,1)
                      ON CONFLICT(day) DO UPDATE SET revision=revision+1""",(day,))
            advanced = self.recover()
            if on_commit is not None:
                on_commit((rid,stamp) for rid,stamp,_,_ in staged)
            if on_committed_payload is not None:
                on_committed_payload(iter(staged))
            return advanced

    def recover(self, *, deadline=None):
        """Replay staged records; an attached RF hook receives a complete timestamp.

        Pending is the durable receipt for both raw and RF. Retain it until the
        hook has committed, then advance latest/delete in the original bounded
        transactions. Retrying a completed RF ingest uses its existing seen keys.
        """
        advanced=0
        with self.lock, self._connection_scope():
            while True:
                hook = self.on_radio_recovered
                with self._db(self.root/"core.db", deadline=deadline) as c:
                    staged = """SELECT radio_id,observed_at,payload,day,payload_hash FROM pending
                        LEFT JOIN radio_client_provenance_v1 USING(radio_id,observed_at)"""
                    items=c.execute(staged + " ORDER BY observed_at,radio_id LIMIT 1000").fetchall()
                    if not items:return advanced
                    if callable(hook):
                        # A raw I/O chunk is not an RF frame. The queue cap
                        # bounds in-memory assembly even after a crash.
                        items=c.execute(staged + " WHERE observed_at=? ORDER BY radio_id LIMIT ?",
                            (items[0][1], self.pending_limit+1)).fetchall()
                        if len(items)>self.pending_limit:
                            raise PendingRecoveryError("durable queue limit reached")
                all_samples=[]
                for offset in range(0,len(items),1000):
                    all_samples.extend(self._recover_raw_chunk(items[offset:offset+1000],deadline=deadline))
                if callable(hook):
                    # Do not acknowledge pending before the downstream
                    # transaction succeeds. Propagate failures to the caller.
                    hook(all_samples)
                for offset in range(0,len(items),1000):
                    chunk=items[offset:offset+1000]
                    samples=all_samples[offset:offset+1000]
                    advanced+=self._recover_latest_chunk(chunk,samples,deadline=deadline)
        return advanced

    def _recover_raw_chunk(self,items,*,deadline=None):
        by_day={}
        samples=[]
        for rid,t,p,day,hint in items:
            try:
                row=Radio(**json.loads(p))
            except (TypeError, ValueError, RecursionError) as exc:
                raise PendingRecoveryError("invalid staged observation") from exc
            if row.source!="aos8-cli-unvalidated":
                raise PendingRecoveryError("invalid staged Radio provenance")
            samples.append(row)
            by_day.setdefault(day,[]).append((rid,t,p,hint))
        for day,rows in by_day.items():
            with self._db(self._raw_path(day), deadline=deadline) as c:
                c.execute(RAW_SCHEMA)
                c.executemany("INSERT OR IGNORE INTO radio_raw VALUES(?,?,?)",(r[:3] for r in rows))
                receipts=[]
                for rid,t,p,hint in rows:
                    actual=c.execute("SELECT payload FROM radio_raw WHERE radio_id=? AND observed_at=?",(rid,t)).fetchone()[0]
                    if not self._same(actual,p):
                        # Fail closed; staged work is retained for explicit recovery.
                        raise PendingRecoveryError("conflicting staged sample")
                    # Pre-upgrade pending records without evidence stay unknown.
                    if hint is not None and actual == p:
                        digest = client_payload_hash(p)
                        if hint in (digest.hex(), "direct:"+digest.hex()):
                            receipts.append((digest, int(hint.startswith("direct:"))))
                if receipts:
                    c.execute(RAW_CLIENT_SCHEMA)
                    c.executemany("INSERT OR IGNORE INTO radio_client_basis_v1 VALUES(?,?)",receipts)
        return samples

    def _recover_latest_chunk(self,items,samples,*,deadline=None):
        advanced=0
        with self._db(self.root/"core.db", deadline=deadline) as c:
            for (rid,t,p,day,_),row in zip(items,samples):
                old=c.execute("SELECT observed_at FROM latest WHERE radio_id=?",(rid,)).fetchone()
                if not old or old[0]<t:
                    # A successful diagnostic parse is not a field-validated
                    # production measurement. Preserve observations but do not
                    # create operational incident conclusions.
                    state=State(status="UNKNOWN",last_at=t,epoch=row.epoch)
                    c.execute("""INSERT INTO latest VALUES(?,?,?,?) ON CONFLICT(radio_id) DO UPDATE SET
                      observed_at=excluded.observed_at,payload=excluded.payload,state=excluded.state""",
                      (rid,t,p,json.dumps(asdict(state))))
                    advanced+=1
                c.execute("DELETE FROM pending WHERE radio_id=? AND observed_at=?",(rid,t))
            # Keep only receipts still anchored to pending or current
            # rows. An older writer may have advanced latest without
            # knowing this optional table exists.
            c.execute("""DELETE FROM radio_client_provenance_v1 AS hint
                WHERE (hint.payload_hash LIKE 'direct:%' OR NOT EXISTS (SELECT 1 FROM latest
                    WHERE radio_id=hint.radio_id AND observed_at=hint.observed_at))
                AND NOT EXISTS (SELECT 1 FROM pending
                    WHERE radio_id=hint.radio_id AND observed_at=hint.observed_at)""")
            stamp=max(item[1] for item in items)
            c.execute("""INSERT INTO metadata(key,value) VALUES('last_saved_radio_at',?)
                ON CONFLICT(key) DO UPDATE SET value=excluded.value
                WHERE CAST(excluded.value AS INTEGER)>CAST(metadata.value AS INTEGER)""",(str(stamp),))
        # Only the current owner arms this after startup replay. Use the actual
        # durable measurement time, even when UI publication is delayed.
        gap = self.restart_gap
        if gap and gap["first_at"] is None:
            now = int(time.time())
            first = min((t for _, t, _, _, _ in items if gap["resumed_at"] <= t <= now
                         and t > (gap["replayed_last_at"] or gap["last_at"])), default=None)
            if first is not None:
                self.restart_gap = dict(gap, first_at=first)
        return advanced

    def mark_default_rf_start(self, version, stamp):
        """The first proven period using this build's defaults, independent of settings."""
        with self.lock, self._db(self.root/"core.db") as db:
            db.execute("INSERT OR IGNORE INTO metadata(key,value) VALUES(?,?)",
                       ("rf_default_start:"+version, str(stamp)))

    def default_rf_start(self, version):
        if not (self.root/"core.db").is_file():
            return None  # Desktop read before its first collection.
        with self.lock, self._read_db(self.root/"core.db") as db:
            row = db.execute("SELECT value FROM metadata WHERE key=?", ("rf_default_start:"+version,)).fetchone()
        if row and isinstance(row[0], str) and len(row[0]) <= 12 and row[0].isascii() and row[0].isdigit():
            return int(row[0])
        return None

    def last_saved_observation(self):
        """Cold-start watermark; older stores get one bounded compatibility lookup."""
        with self.lock,self._read_db(self.root/"core.db") as c:
            meta=c.execute("SELECT value FROM metadata WHERE key='last_saved_radio_at'").fetchone()
            if meta is not None:
                value=meta[0]
                if not isinstance(value,str) or len(value)>12 or not value.isascii() or not value.isdigit():
                    return None
                stamp=int(value)
            else:
                count,stamp=c.execute("""SELECT COUNT(*),MAX(CASE
                    WHEN json_valid(payload) AND json_extract(payload,'$.source')='aos8-cli-unvalidated'
                    THEN observed_at END)
                    FROM (SELECT observed_at,payload FROM latest LIMIT 20001)""").fetchone()
                if count>20000:
                    return None
            return stamp if type(stamp) is int and 0 <= stamp <= 253402300799 else None

    def pending_count(self, *, deadline=None):
        core = self.root / "core.db"
        # Preserve the read-only subclass's pool-free connection override for
        # ordinary reads. Only shutdown recovery needs a deadline-scoped handle.
        connection = self._read_db(core) if deadline is None else self._connection(
            core.resolve(), read_only=True, deadline=deadline)
        with self.lock, connection as c:
            return c.execute("SELECT COUNT(*) FROM pending").fetchone()[0]

    def snapshot(self, *, radio_hashes_for=None):
        with self.lock,self._read_db(self.root/"core.db") as c:
            if radio_hashes_for:
                c.execute("BEGIN")
            data=c.execute("""SELECT l.payload,l.state,h.payload_hash FROM latest AS l
                LEFT JOIN radio_client_provenance_v1 AS h
                ON h.radio_id=l.radio_id AND h.observed_at=l.observed_at
                ORDER BY l.radio_id""").fetchall()
            pending=c.execute("SELECT COUNT(*) FROM pending").fetchone()[0]
        rows=[]
        radio_hashes = {}
        for p,s,hint in data:
            row=Radio(**json.loads(p))
            if row.source=="aos8-cli-unvalidated":
                wanted = radio_hashes_for and row.radio_id in radio_hashes_for
                digest = sha256(p.encode("utf-8")).digest() if wanted or hint is not None else None
                if wanted:
                    radio_hashes[row.radio_id] = digest
                basis = None if hint is None else (
                    "active_fallback" if hint == digest.hex() else "provenance_unavailable"
                )
                # Each row is born from a fresh json.loads above; no object
                # or nested value is shared with the DB, another snapshot or
                # another caller. The unpack retains Radio defaults while
                # avoiding a recursive deepcopy of all 4,000 Radio rows.
                rows.append({**vars(row),"score":None,**json.loads(s),"client_count_basis":basis})
        # Diagnostic incident events are recorded by QualityLedger. Legacy
        # fixture transition tables have no diagnostic provenance.
        snapshot = {"mode":self.mode,"radios":rows,"events":[],"pending_writes":pending}
        if radio_hashes_for:
            snapshot["radio_hashes"] = radio_hashes
        return snapshot

    @contextmanager
    def _aggregate_slot(self, cancel):
        if cancel is None:
            self._aggregate_lock.acquire()
        else:
            while not self._aggregate_lock.acquire(timeout=0.25):
                _check_cancelled(cancel)
        try:
            _check_cancelled(cancel)
            yield
        except sqlite3.OperationalError as exc:
            if getattr(exc, "sqlite_errorcode", None) == sqlite3.SQLITE_INTERRUPT and cancel is not None and cancel.is_set():
                raise AggregateCancelled("daily aggregation cancelled") from exc
            raise
        finally:
            self._aggregate_lock.release()

    def aggregate_day(self, day, now, *, cancel=None):
        """Rebuild a closed KST day from one snapshot while collection continues."""
        start=day_start(day)
        if day_for(start)!=day or start+86400>now:
            raise ValueError("only closed days can be aggregated")
        with self._aggregate_slot(cancel), self._connection_scope():
            self.last_aggregate_chunk_ms = 0.0
            path = self._raw_path(day)
            with self.lock:
                if self.pending_count():raise RuntimeError("pending writes must be recovered first")
                if not path.is_file():raise FileNotFoundError("raw partition absent")
                with self._db(self.root/"core.db") as core:
                    core.execute("INSERT OR IGNORE INTO aggregate_manifest(day,revision) VALUES(?,0)",(day,))
                    rev, retired = core.execute(
                        "SELECT revision,retired FROM aggregate_manifest WHERE day=?", (day,)
                    ).fetchone()
                    if retired:
                        raise ValueError("retired partition cannot be rebuilt")
                    # Readers and pruning must exclude this day until both commits succeed.
                    core.execute("UPDATE aggregate_manifest SET completed_revision=NULL WHERE day=?",(day,))
            counts = {}
            with self._read_db(path) as raw:
                if cancel is not None:
                    raw.set_progress_handler(cancel.is_set, 10000)
                raw.execute("BEGIN")
                expected, outside_day = raw.execute(
                    """SELECT COUNT(*), COUNT(CASE WHEN observed_at < ? OR observed_at >= ? THEN 1 END)
                       FROM radio_raw""", (start, start + 86400)
                ).fetchone()
                if outside_day:
                    raise ValueError("raw partition contains out-of-day records")
                for step, label in ((300, "5m"), (3600, "1h")):
                    _check_cancelled(cancel)
                    destination = self.root / f"radio_{label}_{day[:6]}.db"
                    counts[label] = self._aggregate_resolution(
                        raw, destination, start, step, expected, cancel, day=day, revision=rev,
                    )
            if counts["5m"]!=counts["1h"]:raise RuntimeError("aggregate counts differ")
            with self.lock, self._db(self.root/"core.db") as c:
                _check_cancelled(cancel)
                published = c.execute(
                    """UPDATE aggregate_manifest SET completed_revision=revision,raw_count=?
                       WHERE day=? AND revision=? AND retired=0""", (counts["5m"], day, rev)
                )
                if published.rowcount != 1:
                    raise AggregateRevisionChanged("closed day changed during aggregation")
            return counts

    def _check_aggregate_revision(self, day, revision, cancel):
        _check_cancelled(cancel)
        with self._read_db(self.root / "core.db") as core:
            actual = core.execute(
                "SELECT revision, retired FROM aggregate_manifest WHERE day=?", (day,),
            ).fetchone()
        if actual != (revision, 0):
            raise AggregateRevisionChanged("closed day changed during aggregation")

    def _commit_aggregate_chunk(self, destination, sql, values, *, many=False):
        # Start the clock after the writer lease; SQLite busy time and commit
        # are still included so slow transactions are visible rather than hidden.
        with self._writer_lease(destination.resolve()):
            mark = perf_counter()
            try:
                with self._db(destination) as out:
                    return (out.executemany(sql, values) if many else out.execute(sql, values)).rowcount
            finally:
                self.last_aggregate_chunk_ms = max(
                    self.last_aggregate_chunk_ms, (perf_counter() - mark) * 1000.0,
                )

    def _aggregate_resolution(self, raw, destination, start, step, expected, cancel=None, *, day, revision):
        validate = lambda: self._check_aggregate_revision(day, revision, cancel)
        validate()
        with self._db(destination) as out:
            out.execute(AGG_SCHEMA)
            out.execute("CREATE INDEX IF NOT EXISTS idx_aggregate_radio_time ON radio_aggregate(radio_id,bucket)")
        delete = """DELETE FROM radio_aggregate WHERE rowid IN (
            SELECT rowid FROM radio_aggregate WHERE bucket>=? AND bucket<? ORDER BY bucket LIMIT ?
        )"""
        while True:
            validate()
            # Avoid an unnecessary write on the common first-build path.
            with self._read_db(destination) as out:
                exists = out.execute(
                    "SELECT 1 FROM radio_aggregate WHERE bucket>=? AND bucket<? LIMIT 1",
                    (start, start + 86400),
                ).fetchone()
            if not exists:
                break
            removed = self._commit_aggregate_chunk(
                destination, delete, (start, start + 86400, _AGGREGATE_CHUNK_ROWS),
            )
            if removed < _AGGREGATE_CHUNK_ROWS:
                break

        # Materialization evaluates the JSON fields and validity once per sample.
        # Raw row order preserves the accumulation order for late observations.
        query = """WITH samples AS MATERIALIZED (
          SELECT (observed_at / ?) * ? AS bucket,radio_id,
            json_extract(payload,'$.epoch') epoch,json_extract(payload,'$.band') band,
            json_extract(payload,'$.channel') channel,json_extract(payload,'$.source') source,
            json_extract(payload,'$.utilization') u,json_extract(payload,'$.interference') i,
            json_extract(payload,'$.noise') nf,json_extract(payload,'$.clients') clients,
            CASE WHEN json_extract(payload,'$.complete')=1
              AND json_type(payload,'$.utilization') IN ('integer','real')
              AND json_type(payload,'$.interference') IN ('integer','real')
              AND json_type(payload,'$.noise') IN ('integer','real')
              AND json_extract(payload,'$.utilization') BETWEEN 0 AND 100
              AND json_extract(payload,'$.interference') BETWEEN 0 AND 100
              AND json_extract(payload,'$.noise') BETWEEN -130 AND 0 THEN 1 ELSE 0 END ok
          FROM radio_raw WHERE radio_id=? ORDER BY rowid)
          SELECT bucket,radio_id,epoch,band,channel,source,COUNT(*),SUM(ok),
            SUM(CASE WHEN ok=1 AND (u>=75 OR i>=30 OR nf>-80) THEN 1 ELSE 0 END),
            SUM(CASE WHEN ok=1 THEN u END),MIN(CASE WHEN ok=1 THEN u END),MAX(CASE WHEN ok=1 THEN u END),
            SUM(CASE WHEN ok=1 THEN i END),MIN(CASE WHEN ok=1 THEN i END),MAX(CASE WHEN ok=1 THEN i END),
            SUM(CASE WHEN ok=1 THEN nf END),MIN(CASE WHEN ok=1 THEN nf END),MAX(CASE WHEN ok=1 THEN nf END),
            MAX(CASE WHEN ok=1 AND clients>=0 THEN clients END)
          FROM samples GROUP BY bucket,radio_id,epoch,band,channel,source"""
        total = 0
        insert = "INSERT INTO radio_aggregate VALUES(" + ",".join("?" for _ in AGG_COLUMNS) + ")"
        batch = []
        # Query raw data outside the destination writer. Stream at most one
        # radio at a time; cap the number of destination rows per transaction.
        for (radio_id,) in raw.execute("SELECT DISTINCT radio_id FROM radio_raw"):
            _check_cancelled(cancel)
            for row in raw.execute(query, (step, step, radio_id)):
                batch.append(row)
                total += row[6]
                if len(batch) == _AGGREGATE_CHUNK_ROWS:
                    validate()
                    self._commit_aggregate_chunk(destination, insert, batch, many=True)
                    batch.clear()
        if batch:
            validate()
            self._commit_aggregate_chunk(destination, insert, batch, many=True)
        if total != expected:
            raise RuntimeError("aggregate coverage mismatch")
        return total

    def _rf_reference_path(self, name):
        path = safe_path(self.root, name)
        for suffix in ("-wal", "-shm", "-journal"):
            safe_path(self.root, name+suffix)
        return path

    def rf_reference_pending(self, radio_id, intervals):
        """Check overlapping staged writes with a dedicated bounded reader."""
        path = self._rf_reference_path("core.db")
        with closing(self._open_conn(path, read_only=True, read_timeout_ms=150)) as connection:
            return any(connection.execute(
                "SELECT 1 FROM pending WHERE radio_id=? AND observed_at>=? AND observed_at<? LIMIT 1",
                (radio_id, lo, hi),
            ).fetchone() is not None for lo, hi in intervals)

    def rf_reference_rows(self, radio_id, controller, start, end):
        """Internal short RF range read; admission and pending-write checks belong to the caller.

        Count rows before filtering by controller so unrelated or inconsistent
        owners cannot turn a capped read into an unbounded index scan.
        """
        if (not isinstance(radio_id, str) or not 1 <= len(radio_id) <= 192
                or not isinstance(controller, str) or not 1 <= len(controller) <= 64
                or type(start) is not int or type(end) is not int
                or not 0 <= start < end or end-start > 1801):
            raise ValueError("invalid RF reference range")
        days = tuple(dict.fromkeys((day_for(start), day_for(end-1))))
        query = """SELECT observed_at, CASE WHEN length(CAST(payload AS BLOB))<=65536 THEN payload END
                   FROM radio_raw WHERE radio_id=? AND observed_at>=? AND observed_at<?
                   ORDER BY observed_at LIMIT ?"""
        rows, seen = [], 0
        for day in days:
            path = self._rf_reference_path(f"radio_{day}.db")
            if not path.is_file():
                continue
            # Dedicated, short-lived read-only connection: never alter busy
            # policy on a pooled or writer connection used by live polling.
            with closing(self._open_conn(path, read_only=True, read_timeout_ms=150)) as connection:
                for stamp, encoded in connection.execute(query, (radio_id, start, end, MAX_BASELINE_ROWS+1-seen)):
                    seen += 1
                    if seen > MAX_BASELINE_ROWS:
                        return [], True
                    row = None if encoded is None else json.loads(encoded)
                    if (not isinstance(row, dict) or row.get("source") != "aos8-cli-unvalidated"
                            or row.get("radio_id") != radio_id or type(row.get("observed_at")) is not int
                            or row["observed_at"] != stamp):
                        raise ValueError("invalid RF reference sample")
                    if row.get("controller") == controller:
                        rows.append(row)
        return rows, False

    def offline_raw_radio_rows(self, radio_ids, start, end, *, limit=2500):
        """Read an explicit bounded raw cohort; never borrow aggregate or pending values."""
        if (not isinstance(radio_ids, tuple) or not 1 <= len(radio_ids) <= 20 or
                any(type(value) is not str or not 1 <= len(value) <= 192 for value in radio_ids) or
                len(set(radio_ids)) != len(radio_ids) or type(start) is not int or type(end) is not int or
                not 0 <= start < end or end-start > 7*86400 or type(limit) is not int or not 1 <= limit <= 2500):
            raise ValueError("Invalid offline observation range")
        marks = ",".join("?" for _ in radio_ids)
        predicate = f"radio_id IN ({marks}) AND observed_at>=? AND observed_at<?"
        parameters = (*radio_ids, start, end)
        start_day = day_start(day_for(start))
        output=[]
        # Serialize only the brief read snapshot against this Store's writer.
        with self.lock:
            core = self._rf_reference_path("core.db")
            with closing(self._open_conn(core, read_only=True, read_timeout_ms=150)) as reader:
                if reader.execute("SELECT 1 FROM pending WHERE "+predicate+" LIMIT 1", parameters).fetchone():
                    raise RuntimeError("offline_raw_pending")
            for t in range(start_day, end, 86400):
                path = self._rf_reference_path(f"radio_{day_for(t)}.db")
                if not path.is_file():
                    continue
                with closing(self._open_conn(path, read_only=True, read_timeout_ms=150)) as reader:
                    for rid, stamp, payload in reader.execute(
                            "SELECT radio_id,observed_at,CASE WHEN length(CAST(payload AS BLOB))<=16384 "
                            "THEN payload END FROM radio_raw WHERE "+predicate
                            +" ORDER BY observed_at,radio_id LIMIT ?", (*parameters, limit+1-len(output))):
                        if len(output) >= limit:
                            raise ValueError("Narrow the offline observation selection")
                        row = json.loads(payload) if payload is not None else None
                        if (type(row) is not dict or row.get("radio_id") != rid or
                                type(row.get("observed_at")) is not int or row["observed_at"] != stamp):
                            raise ValueError("Invalid stored offline observation")
                        output.append(row)
            # A separate Desktop writer has a different process/Store lock.
            with closing(self._open_conn(core, read_only=True, read_timeout_ms=150)) as reader:
                if reader.execute("SELECT 1 FROM pending WHERE "+predicate+" LIMIT 1", parameters).fetchone():
                    raise RuntimeError("offline_raw_pending")
        return output

    def history(self,radio_id,start,end,resolution="raw",limit=1000,*,controller="",windows=None,
                include_client_basis=False):
        if not 1<=limit<=10000 or end<=start or end-start>366*86400:
            raise ValueError("invalid history bounds")
        rows=[]
        with self.lock, self._connection_scope():
            if resolution=="raw":
                query = "SELECT payload FROM radio_raw WHERE radio_id=? AND observed_at>=? AND observed_at<?"
                args = (radio_id, start, end)
                if controller:
                    query += " AND json_extract(payload, '$.controller')=?"
                    args += (controller,)
                if windows is not None:
                    query += """ AND EXISTS (SELECT 1 FROM json_each(?) w
                        WHERE json_extract(w.value,'$[0]')=json_extract(payload,'$.controller')
                        AND observed_at>=json_extract(w.value,'$[1]') AND observed_at<json_extract(w.value,'$[2]'))"""
                    args += (json.dumps(windows),)
                query += " ORDER BY observed_at LIMIT ?"
                for path in sorted(self.root.glob("radio_*.db")):
                    m=DAY.fullmatch(path.name)
                    if not m:continue
                    d=day_start(m[1])
                    if d>=end or d+86400<=start:continue
                    with self._read_db(path) as c:
                        scoped = query
                        if include_client_basis:
                            known = c.execute("SELECT 1 FROM sqlite_schema WHERE type='table' AND name='radio_client_basis_v1'").fetchone()
                            if known:
                                c.create_function("awqm_payload_hash", 1, client_payload_hash, deterministic=True)
                                scoped = query.replace("SELECT payload FROM radio_raw",
                                    "SELECT payload,direct FROM radio_raw LEFT JOIN radio_client_basis_v1 "
                                    "ON payload_hash=awqm_payload_hash(payload)")
                        for record in c.execute(scoped, (*args, limit-len(rows))):
                            sample=json.loads(record[0])
                            if include_client_basis:
                                direct = record[1] if len(record)>1 else None
                                sample["client_count_basis"] = {1:"radio_summary", 0:"active_fallback"}.get(
                                    direct, "provenance_unavailable")
                            rows.append(sample)
                    if len(rows)>=limit:break
            elif resolution in ("5m","1h"):
                # Do not serve half-written or invalidated aggregate days. A late
                # raw arrival requires rebuild before that day is visible again.
                # Limit the manifest index scan to the requested KST dates.
                # Keep the existing direct-call behavior for noninteger or
                # out-of-calendar bounds; the diagnostic API uses integers.
                manifest_query = ("SELECT day FROM aggregate_manifest WHERE "
                                  "completed_revision=revision AND raw_count IS NOT NULL")
                params = ()
                if type(start) is int and type(end) is int and start >= 0:
                    try:
                        params = (day_for(start), day_for(end - 1))
                    except (ValueError, OverflowError, OSError):
                        pass
                    if params:
                        manifest_query += " AND day>=? AND day<=?"
                with self._read_db(self.root/"core.db") as c:
                    days=[r[0] for r in c.execute(manifest_query+" ORDER BY day",params)]
                # Open a monthly partition only once for a contiguous run of
                # completed days. Never bridge invalidated/missing days.
                ranges={}
                for day in days:
                    d=day_start(day)
                    if d>=end or d+86400<=start:continue
                    lo=max(start,d);hi=min(end,d+86400)
                    group=ranges.setdefault(day[:6],[])
                    if group and group[-1][1]==lo:group[-1]=(group[-1][0],hi)
                    else:group.append((lo,hi))
                q="SELECT "+",".join(AGG_COLUMNS)+" FROM radio_aggregate WHERE radio_id=? AND bucket>=? AND bucket<? ORDER BY bucket,epoch,band,channel,source LIMIT ?"
                for month,intervals in ranges.items():
                    path=self.root/f"radio_{resolution}_{month}.db"
                    if not path.is_file():continue
                    with self._read_db(path) as c:
                        for lo,hi in intervals:
                            for r in c.execute(q,(radio_id,lo,hi,limit-len(rows))):
                                row=dict(zip(AGG_COLUMNS,r))
                                for key in ("utilization","interference","noise"):
                                    row[key+"_avg"]=row[key+"_sum"]/row["valid"] if row["valid"] else None
                                rows.append(row)
                            if len(rows)>=limit:break
                    if len(rows)>=limit:break
            else:raise ValueError("unsupported resolution")
        if any(row.get("source")!="aos8-cli-unvalidated" for row in rows):
            raise ValueError("invalid diagnostic history provenance")
        return rows

    def prune_raw(self,now,evidence_ready_days=(),days=7):
        """Explicit evidence approval required until full incident preservation is implemented.

        Never delete open days, incomplete aggregate partitions, pending work,
        or unapproved evidence. No automatic destructive cleanup in this build.
        """
        if days<7:raise ValueError("approved minimum raw retention is seven days")
        cutoff=day_start(day_for(now))-days*86400
        ready=set(evidence_ready_days)
        deleted=[]
        with self.lock, self._connection_scope():
            if self.pending_count():raise RuntimeError("pending writes must be recovered")
            for path in sorted(self.root.glob("radio_*.db")):
                m=DAY.fullmatch(path.name)
                if not m:continue
                day=m[1]
                if day not in ready or day_start(day)+86400>cutoff:continue
                with self._db(self.root/"core.db") as c:
                    state=c.execute("SELECT revision,completed_revision,raw_count FROM aggregate_manifest WHERE day=?",(day,)).fetchone()
                if not state or state[0]!=state[1] or state[2] is None:continue
                # Check both actual monthly files and aggregate counts before retiring raw.
                good=True
                for label in ("5m","1h"):
                    agg=self.root/f"radio_{label}_{day[:6]}.db"
                    if not agg.exists():good=False;break
                    with self._db(agg) as c:
                        n=c.execute("SELECT COALESCE(SUM(observed),0) FROM radio_aggregate WHERE bucket>=? AND bucket<?",(day_start(day),day_start(day)+86400)).fetchone()[0]
                    if n!=state[2]:good=False;break
                if not good:continue
                self._close_path(path)
                with self._db(path, full_sync=True, pooled=False) as c:
                    if c.execute("SELECT COUNT(*) FROM radio_raw").fetchone()[0]!=state[2]:continue
                    busy,_,_=c.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()
                if busy or Path(str(path)+"-wal").exists():continue
                # Mark first; interrupted deletion leaves a safe extra file rather
                # than a partition that can be recreated without its old evidence.
                with self._db(self.root/"core.db") as c:
                    c.execute("UPDATE aggregate_manifest SET retired=1 WHERE day=?",(day,))
                path.unlink()
                deleted.append(day)
        return deleted

    def checkpoint_wal(self, *, allow_truncate=False, max_files=16):
        """Incremental routine checkpoint; never wait for a busy writer or reader."""
        if not 1 <= max_files <= 128:
            raise ValueError("invalid WAL checkpoint limit")
        outcomes = {"passive": 0, "truncate": 0, "busy_or_deferred": 0}
        files = sorted(self.root.glob("*.db-wal"), key=lambda p: p.name)
        # Rotate the bounded work list from call to call, including when busy.
        offset = getattr(self, "_wal_checkpoint_offset", 0)
        if files:
            first = offset % len(files)
            files = files[first:] + files[:first]
            self._wal_checkpoint_offset = (first + min(max_files, len(files))) % len(files)
        for wal in files[:max_files]:
            path = wal.with_name(wal.name[:-4])
            try:
                if (not path.is_file() or path.is_symlink() or wal.is_symlink()
                        or path.with_name(path.name + "-shm").is_symlink()):
                    continue
                size = wal.stat().st_size
            except FileNotFoundError:
                continue
            resolved = path.resolve()
            lease = self._writer_lease(resolved)
            if not lease.acquire(blocking=False):
                outcomes["busy_or_deferred"] += 1
                continue
            try:
                try:
                    with self._db(path, pooled=False) as connection:
                        connection.execute("PRAGMA busy_timeout=0")
                        if not connection.execute("PRAGMA wal_checkpoint(PASSIVE)").fetchone()[0]:
                            outcomes["passive"] += 1
                        else:
                            outcomes["busy_or_deferred"] += 1
                        if allow_truncate and size >= WAL_TRUNCATE_BYTES:
                            # Try foreground lock only non-blocking to keep lock order.
                            if self.lock.acquire(blocking=False):
                                try:
                                    if self.pending_count():
                                        outcomes["busy_or_deferred"] += 1
                                    else:
                                        result = connection.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()
                                        outcomes["truncate" if not result[0] else "busy_or_deferred"] += 1
                                finally:
                                    self.lock.release()
                            else:
                                outcomes["busy_or_deferred"] += 1
                except sqlite3.OperationalError as error:
                    if getattr(error, "sqlite_errorcode", None) not in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED):
                        raise
                    outcomes["busy_or_deferred"] += 1
            finally:
                lease.release()
        return outcomes

    def backup(self,destination,include_raw=False,include_aggregates=True,*,usage=None):
        """Consistent, checked online SQLite backup to a new directory.

        No copying of a live main DB file. Serialized, explicit maintenance.
        A restored diagnostic DB must remain protected by the operator's ACLs.
        """
        dest=Path(destination).resolve()
        if dest.exists() or dest==self.root.resolve() or self.root.resolve() in dest.parents:
            raise ValueError("choose a new backup directory outside data root")
        require_backup_space(self.root, dest, usage=usage)
        dest.parent.mkdir(parents=True,exist_ok=True)
        temp=dest.parent/(dest.name+".partial-"+uuid4().hex)
        with self._aggregate_lock, self.lock, self._connection_scope():
            if self.pending_count():raise RuntimeError("pending writes must be recovered")
            require_backup_space(self.root, dest, usage=usage)
            temp.mkdir()
            try:
                paths=[self.root/"core.db"]+[p for p in self.root.glob("radio_*.db")
                    if (include_aggregates and MONTH.fullmatch(p.name)) or (include_raw and DAY.fullmatch(p.name))]
                for src in paths:
                    require_backup_space(self.root, dest, usage=usage)
                    with self._read_db(src) as a:
                        b=sqlite3.connect(temp/src.name)
                        try:
                            b.execute("PRAGMA synchronous=FULL")
                            a.backup(b, pages=100, sleep=0.05)
                            if b.execute("PRAGMA quick_check").fetchone()[0]!="ok":
                                raise RuntimeError("backup integrity failure")
                        finally:b.close()
                (temp/"manifest.json").write_text(json.dumps({"mode":self.mode,"include_raw":include_raw,"include_aggregates":include_aggregates,
                    "files":[p.name for p in paths],"created_at":datetime.now(timezone.utc).isoformat()},indent=2),encoding="utf-8")
                from .fs_safe import publish_new_directory
                publish_new_directory(temp,dest)
            except Exception:
                shutil.rmtree(temp,ignore_errors=True)
                raise
        return dest
