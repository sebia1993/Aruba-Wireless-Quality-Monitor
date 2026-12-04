"""User-owned diagnostic runtime fed by the existing desktop collection slots."""

from contextlib import ExitStack, contextmanager
import os
from pathlib import Path
import secrets
import shutil
import sqlite3
import threading
import time

from .association_history import AssociationHistory
from .cli_response import receive_reply
from .diagnostic_view import DiagnosticView
from .field_validation import approval_status, load_approvals
from .incidents import Incidents
from .local_capture import RECENT_MAX_SNAPSHOTS
from .manual_jobs import ManualReservations, ReservationRejected, load_manual_policy
from .selected_history import SelectedHistory
from .service_config import Config, Target, fixed_local, safe_path
from .service_runtime import DashboardPublication, build_diagnostic_runtime
from .storage import Store, disk_level
from .worker import DIAGNOSTIC_COMMANDS

RADIO = "show ap radio-summary"
CPU = "show cpuload"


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
    def _save_observations(self, rows, max_items):
        observations = {}
        def track_observations():
            for row in rows:
                observations[row.radio_id, row.observed_at] = row
                yield row
        def committed(keys):
            self.new_samples = {key: observations[key] for key in keys}
        return super()._save_observations(track_observations(), max_items, on_commit=committed)

    @contextmanager
    def _db(self, path):
        path = safe_path(self.root, Path(path).name)
        for suffix in ("-wal", "-shm", "-journal"):
            safe_path(self.root, path.name + suffix)
        with super()._db(path) as db:
            yield db


class _ReadStore(Store):
    """No directory creation, migration, journal change, recovery or writer handle."""
    def __init__(self, root):
        self.root = root
        self.lock = threading.RLock()
        self.mode = "diagnostic"

    @contextmanager
    def _db(self, path):
        path = safe_path(self.root, Path(path).name)
        db = sqlite3.connect(path.as_uri()+"?mode=ro", uri=True, timeout=2)
        try:
            db.execute("PRAGMA query_only=ON")
            yield db
        finally:
            db.close()

    def has_ledger(self):
        if not safe_path(self.root, "core.db").is_file():
            return False
        with self._db(self.root / "core.db") as db:
            if db.execute("SELECT value FROM metadata WHERE key='mode'").fetchone() != ("diagnostic",):
                raise ValueError("diagnostic database required")
            return bool(db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='rf_incidents'").fetchone())

    def snapshot(self):
        if not safe_path(self.root, "core.db").is_file():
            return {"mode":"diagnostic", "radios":[], "events":[], "pending_writes":0}
        return super().snapshot()


class _BorrowedShell:
    """Only a running slot can lend its authenticated channel for scheduled read-only CLI."""
    def __init__(self, session):
        self.source = session
        self.deadline = 0
        self.last_reply_at = None
        self.stopped = None

    @property
    def transport(self):
        return self.source.transport

    def run_response(self, name, *, target=None, timeout=30, idle_timeout=10):
        remaining = min(timeout, self.deadline-time.monotonic())
        if self.stopped.is_set() or remaining < 1:
            raise TimeoutError("desktop collection budget exhausted")
        try:
            return receive_reply(self.source, name, target=target, timeout=remaining,
                                 idle_timeout=min(remaining,idle_timeout))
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
    def __init__(self, root, *, profiles, usage=shutil.disk_usage):
        self.root = _safe_user_root(root)
        self._profiles = profiles
        self._usage = usage
        self._lock = threading.RLock()
        self._key = secrets.token_bytes(32)
        self._runtime = self._resources = self._heartbeat = self._stop = None
        self._targets = {}
        self._manual = self._config = None
        self._reader = _ReadStore(self.root)
        self._view = DiagnosticView(self._reader, time.time, key=self._key)
        self._publication = DashboardPublication(self._view)
        self._error = None
        self._level = "unknown"
        self._last_status = {}
        self._bindings = {}
        self._captures = None
        try:
            self._restore_view()
        except (ValueError, OSError, sqlite3.Error) as exc:
            self._fail(type(exc).__name__)

    def _restore_view(self):
        self._view.incidents = Incidents(self._reader, initialize=False) if self._reader.has_ledger() else None
        self._view.publish({}, current=())
        self._view.publish({"paused":True}, available=False)

    def view(self):
        return self._view

    def _desktop_config(self, wanted):
        root = self.root.parent
        targets = tuple(Target(name, host, user, root / "unused")
                        for name, (host, user) in wanted.items())
        return Config(root, "desktop", "desktop", root / "unused", targets)

    def approval_statuses(self, profiles):
        """Read the current registrations and in-memory identity evidence without opening a collector."""
        wanted = {p.id:(p.host, p.username) for p in profiles}
        if not wanted:
            return {}
        now = int(time.time())
        runtime = self._runtime
        if runtime and self._targets == wanted:
            statuses = {name:approval_status(worker.rf_approval_evidence(now), now, not self._error)
                        for name, worker in runtime.engine.workers.items() if name in wanted}
            if self._runtime is runtime:
                return statuses
        try:
            grants = load_approvals(self._desktop_config(wanted), now)
        except (OSError, ValueError, TypeError, RecursionError):
            return dict.fromkeys(wanted, "unavailable")
        return {name:approval_status({"status":"identity_pending", "valid_until":grants[name].valid_until}, now)
                if name in grants else "unconfigured" for name in wanted}

    def status(self):
        with self._lock:
            return {**self._last_status, "root":str(self.root), "disk_level":self._level,
                    "storage_error":self._error, "writer_active":self._runtime is not None}

    def _fail(self, reason):
        self._error = reason
        self._view.publish({"paused":True, "storage_error":reason}, available=False)

    def _check_disk(self):
        mount = next(p for p in (self.root, *self.root.parents) if p.exists())
        usage = self._usage(mount)
        self._level = disk_level(usage.free, usage.total)
        if self._level == "critical":
            self._fail("disk_protection")
            raise RuntimeError("진단 저장 공간 부족 · 수집 중지")

    def check_ready(self):
        with self._lock:
            if self._runtime is None or self._error:
                raise RuntimeError("진단 저장소 확인 필요")
            try:
                self._check_disk()
            except OSError as exc:
                self._fail(type(exc).__name__)
                raise RuntimeError("진단 저장소 접근 실패") from None

    def open_writer(self, profile):
        """DeviceMonitor calls this only after entering its machine-wide collection lease."""
        with self._lock:
            wanted = {p.id:(p.host,p.username) for p in self._profiles()}
            wanted[profile.id] = (profile.host,profile.username)
            if self._runtime and self._targets == wanted:
                self.check_ready()
                return
            try:
                self._check_disk()
                # Rebuild grants for an actual registration change. Old identity frames are never reused.
                if self._resources:
                    self._resources.close()
                    self._resources = self._runtime = None
                self._error = None
                self._targets = wanted
                self._manual = None
                cfg = self._desktop_config(wanted)
                if self._stop is None:
                    self._stop = threading.Event()
                # Reject existing reparse points in every database and local maintenance state file.
                if self.root.exists():
                    for entry in self.root.iterdir():
                        safe_path(self.root, entry.name)
                with ExitStack() as setup:
                    runtime = build_diagnostic_runtime(cfg,setup,_no_connection,self._stop,store_factory=_LocalStore)
                    for worker in runtime.engine.workers.values():
                        # The native monitor has already scheduled and parsed these six commands.
                        worker.schedule.polls = {k:p for k,p in worker.schedule.polls.items() if k not in DIAGNOSTIC_COMMANDS}
                    self._view.incidents = Incidents(self._reader, initialize=False)
                    self._view.selected_history = SelectedHistory(self._reader, initialize=False) if runtime.engine.selected_history else None
                    self._view.selected_controllers = frozenset(wanted)
                    self._view.selected_disclosure_days = runtime.disclosure_days
                    h = runtime.history
                    self._view.association_history = AssociationHistory(self._reader,h.site,h.key,h.approvals,initialize=False) if h else None
                    self._publication = DashboardPublication(self._view)
                    self._runtime = runtime
                    self._config = cfg
                    self._resources = setup.pop_all()
                if self._heartbeat is None:
                    self._heartbeat = threading.Thread(target=self._refresh, args=(self._stop,), daemon=True,
                                                       name="AWQM-diagnostic-publication")
                    self._heartbeat.start()
            except Exception as exc:
                self._fail(self._error or type(exc).__name__)
                raise RuntimeError("진단 저장소를 열 수 없습니다. 저장 공간과 접근 권한을 확인하세요.") from exc

    def _refresh(self, stop):
        while not stop.wait(5):
            with self._lock:
                if stop.is_set() or self._runtime is None or self._error:
                    continue
                try:
                    self._check_disk()
                    self._pulse({})
                except Exception as exc:
                    self._fail(self._error or type(exc).__name__)

    def _pulse(self, frames):
        try:
            return self._publish_frames(frames)
        except Exception as exc:
            self._fail(self._error or type(exc).__name__)
            raise RuntimeError("진단 이력을 저장하거나 읽을 수 없습니다.") from exc

    def _publish_frames(self, frames):
        engine = self._runtime.engine
        engine.store.new_samples = {}
        result = engine.pulse(external_frames=frames)
        if engine.error:
            self._fail(engine.error)
            raise RuntimeError("진단 이력 저장 실패")
        self._publication.publish_if_due(engine,result,self._level,time.monotonic(),time.time)
        maintenance = self._runtime.maintenance
        maintenance.tick()
        self._last_status = maintenance.web_status(self._runtime.retention_enabled,self._runtime.archive_days)
        return engine.store.new_samples

    def accept(self, slot_id, session, readings, at, attempted, sources, captures, identity_epoch,
               *, started, stopped, supplemental):
        """Return connection loss and the last supplemental SSH completion in this round."""
        with self._lock:
            self.check_ready()
            if stopped.is_set():
                return False, None
            engine = self._runtime.engine
            worker = engine.workers[slot_id]
            shell = worker.session
            if shell is None or shell.source is not session:
                worker.quiesce_collection(False)
                shell = worker.session = _BorrowedShell(session)
                worker.generation += 1
                worker.next_connect = worker.clock()
            last = None
            for item in attempted:
                cmd = item["command"]
                if cmd not in DIAGNOSTIC_COMMANDS:
                    continue
                status = item["status"]
                last = worker._record(cmd, "success" if status == "parsed" else status,
                                      readings.get(cmd), diagnostics=item.get("diagnostics"),
                                      observed_at=at.get(cmd))
                if cmd == CPU:
                    worker.schedule.protection.cpu(readings.get(cmd) if status == "parsed" else None,worker.clock())
            worker.schedule.protection.account(started,worker.clock())
            committed = self._pulse({slot_id:engine.observation_frame(worker,last)})
            radio = next((s for s in sources if s["command"] == RADIO),None)
            if radio and RADIO in at and radio["status"] == "parsed":
                self._bind(engine,slot_id,radio,captures,identity_epoch,at[RADIO],committed)
            if (not supplemental or stopped.is_set() or worker.schedule.protection.effective(worker.clock()) != "normal"
                    or not 0 <= (readings.get(CPU) if CPU in readings else 100) < 70
                    or time.monotonic() + 1 >= started + 30):
                return False, None
            shell.deadline, shell.stopped, shell.last_reply_at = started + 30, stopped, None
            representative = slot_id == engine.cluster_monitor.representative
        # Only the device's existing slot thread executes supplementary, protected commands.
        # Never hold the coordinator lock across network I/O.
        reading = worker.tick(cluster_load=representative, prefer_manual=True)
        with self._lock:
            if self._runtime is None or self._runtime.engine is not engine or stopped.is_set():
                return False, shell.last_reply_at
            self.check_ready()
            if reading is not None:
                self._pulse({slot_id:engine.observation_frame(worker,reading)})
                if radio and RADIO in at and radio["status"] == "parsed":
                    self._bind(engine,slot_id,radio,captures,identity_epoch,at[RADIO],committed)
            return bool(reading and reading.status == "transport_error"), shell.last_reply_at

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
                or meta.snapshot_id != side["snapshot_id"] or meta.run_id != run
                or meta.transport_status not in ("complete", "capture_limit") or meta.parse_status != "parsed"
                or diag.get("source_kind") != "ssh" or diag.get("prompt_status") != "matched"
                or captures.identity_epoch(slot) != epoch):
            return
        self._captures = captures
        binding = dict(slot_id=slot,command=RADIO,run_id=run,snapshot_id=side["snapshot_id"],
                       identity_epoch=epoch,captured_at=side["captured_at"],observed_at=at,scope="radio",schema=1)
        # Any confirmed Radio row can identify its own raw source. Incident
        # evidence additionally requires the original attested policy context.
        snapshot = engine.snapshots.get(slot)
        if not snapshot or snapshot.observed_at != at:
            return
        selected = [row for (_, stamp), row in committed.items() if row.controller == slot and stamp == at]
        rows = {row.radio_id:None for row in selected}
        if snapshot.field_tag and not meta.truncated and meta.transport_status == "complete":
            prefix = snapshot.field_tag+"|"+snapshot.field_connection+"|"
            rows.update({rid:context for rid,(context,q) in engine.quality_ledger.cache.items()
                         if rid in rows and q["observed_at"] == at and context.startswith(prefix)})
        if rows:
            captures.bind_radio_source(meta, slot, epoch, snapshot, selected, self._view.token)
            self._bindings[slot] = (binding,rows)
            if len(self._bindings) > RECENT_MAX_SNAPSHOTS:
                self._bindings.pop(next(iter(self._bindings)))

    def capture_evidence(self, physical_radio_id, observed_at, *, observation=False):
        with self._lock:
            for slot,(binding,rows) in self._bindings.items():
                context = rows.get(physical_radio_id)
                if (physical_radio_id not in rows or (not observation and not context)
                        or binding["observed_at"] != observed_at or self._captures.identity_epoch(slot) != binding["identity_epoch"]):
                    continue
                current = self._captures.source_sidecar(slot,RADIO,source_run_id=binding["run_id"],source_status="parsed")
                if (current.get("availability") == "available" and current.get("relation") == "same_attempt"
                        and current.get("snapshot_id") == binding["snapshot_id"] and current.get("run_id") == binding["run_id"]):
                    return dict(binding, radio_id=physical_radio_id, epoch=context.rsplit("|",1)[-1] if context else None, context=context)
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

    def review(self, ident, revision, request_id, actor, verdict, reason, candidate):
        with self._lock:
            self.check_ready()
            return self._runtime.quality.incidents.review(ident,revision,request_id,actor,verdict,reason,candidate)

    def disconnect(self, slot_id, session):
        with self._lock:
            if not self._runtime:
                return
            engine = self._runtime.engine
            worker = engine.workers.get(slot_id)
            if worker and worker.session and worker.session.source is session:
                try:
                    worker.quiesce_collection(False)
                    if not self._error:
                        self._pulse({slot_id:engine.observation_frame(worker,None)})
                except Exception as exc:
                    # The slot already closed the real transport. Preserve any journal error
                    # while allowing its writer/lease cleanup to complete.
                    self._fail(self._error or type(exc).__name__)

    def close_writer(self):
        """Stop publication, join maintenance, drain accepted receipts and close before lease release."""
        with self._lock:
            if self._stop:
                self._stop.set()
            thread = self._heartbeat
        if thread and thread.is_alive():
            thread.join()
        with self._lock:
            try:
                if self._resources:
                    self._resources.close()
                if self._runtime and not self._error:
                    store = self._runtime.engine.store
                    store.recover()
                    with store._db(self.root / "core.db") as db:
                        db.execute("PRAGMA wal_checkpoint(PASSIVE)")
            except Exception as exc:
                self._fail(type(exc).__name__)
                raise
            finally:
                self._runtime = self._resources = self._stop = self._heartbeat = None
                self._config = self._manual = None
                self._view.publish({"paused":True, "storage_error":self._error}, available=False)
