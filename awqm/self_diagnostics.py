"""AWQM self-health diagnostics (UI-021, REV-11).

Reuses health_metrics.py and internal_diagnostics.py. Persists bounded storage
failure records and 7-day KST daily DB size snapshots OUTSIDE core.db so failures
and growth trends remain inspectable across DB write failures and restarts.
No paths, usernames, credentials, or raw CLI text are exposed.
"""
from collections import deque
import json
import math
import os
from pathlib import Path
import re
import shutil
import stat
import sys
import threading
import time

from .collection_policy import kst_date_str
from .fs_safe import atomic_write_text
from .health_metrics import process_usage, wal_bytes
from .internal_diagnostics import record_suppressed_exception, suppressed_exception_snapshot
from .service_config import safe_path

SELF_DIAG_FILE = "logs/awqm-self-diag.json"
MAX_DIAG_FILE_BYTES = 65536
MAX_FAILURE_EVENTS = 256
MAX_DAILY_SNAPSHOTS = 14
_DB_PATTERNS = (
    re.compile(r"^core\.db(?:-wal|-shm)?$"),
    re.compile(r"^web-audit\.db(?:-wal|-shm)?$"),
    re.compile(r"^radio_[0-9]{8}\.db(?:-wal|-shm)?$"),
    re.compile(r"^radio_(?:5m|1h)_[0-9]{6}\.db(?:-wal|-shm)?$"),
)


def _regular_size(path: Path) -> int:
    try:
        info = path.lstat()
        if not stat.S_ISREG(info.st_mode):
            return 0
        if getattr(info, "st_file_attributes", 0) & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400):
            return 0
        return int(info.st_size)
    except OSError:
        return 0


def deduplicated_database_bytes(state_root: Path, *, collection_root=None) -> dict:
    """Measure deduplicated bytes across data/core.db, logs/web-audit.db, radio_*.db, and WAL/SHM sidecars."""
    root = Path(state_root).resolve()
    seen_inodes = set()
    breakdown = {"core": 0, "audit": 0, "raw_daily": 0, "agg_5m": 0, "agg_1h": 0, "wal_shm": 0}
    total = 0
    errors = []

    for sub in ("data", "logs"):
        folder = Path(collection_root) if sub=="data" and collection_root is not None else root/sub
        if not folder.is_dir():
            continue
        try:
            with os.scandir(folder) as entries:
                for idx, entry in enumerate(entries):
                    if idx >= 8192:
                        errors.append("entry_limit_reached")
                        break
                    name = entry.name
                    if not any(pat.fullmatch(name) for pat in _DB_PATTERNS):
                        continue
                    try:
                        st = entry.stat(follow_symlinks=False)
                    except OSError:
                        continue
                    if not stat.S_ISREG(st.st_mode):
                        continue
                    if getattr(st, "st_file_attributes", 0) & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400):
                        continue
                    key = (st.st_dev, st.st_ino) if st.st_ino else (sub, name)
                    if key in seen_inodes:
                        continue
                    seen_inodes.add(key)
                    size = int(st.st_size)
                    total += size
                    if name.endswith(("-wal", "-shm")):
                        breakdown["wal_shm"] += size
                    elif name.startswith("core.db"):
                        breakdown["core"] += size
                    elif name.startswith("web-audit.db"):
                        breakdown["audit"] += size
                    elif name.startswith("radio_5m_"):
                        breakdown["agg_5m"] += size
                    elif name.startswith("radio_1h_"):
                        breakdown["agg_1h"] += size
                    elif name.startswith("radio_"):
                        breakdown["raw_daily"] += size
        except OSError:
            errors.append(f"scan_failed_{sub}")

    return {"total_bytes": total, "breakdown": breakdown, "errors": errors}


class ProcessResourceSampler:
    """Cross-platform process CPU % (interval-based) and actual RSS/WorkingSet."""

    def __init__(self, *, clock=time.monotonic):
        self._clock = clock
        self._lock = threading.Lock()
        self._prev_mono = None
        self._prev_cpu = None

    def sample(self) -> dict:
        rss_bytes = None
        handle_count = None
        cpu_percent = None
        interval_seconds = None
        errors = []
        now = self._clock()
        proc_cpu = time.process_time()

        with self._lock:
            if self._prev_mono is not None and self._prev_cpu is not None:
                dt = now - self._prev_mono
                if dt > 0.05:
                    dcpu = max(0.0, proc_cpu - self._prev_cpu)
                    cpu_percent = round((dcpu / dt) * 100.0, 2)
                    interval_seconds = round(dt, 2)
            self._prev_mono = now
            self._prev_cpu = proc_cpu

        if sys.platform == "win32":
            try:
                rss_bytes, handle_count = process_usage()
            except Exception as exc:
                record_suppressed_exception("self_diagnostics.win32_usage", exc)
                errors.append("process_memory_unavailable")
        else:
            # Linux /proc/self/statm gives exact resident pages (RSS), not lifetime peak.
            try:
                statm = Path("/proc/self/statm").read_text(encoding="ascii").split()
                rss_bytes = int(statm[1]) * os.sysconf("SC_PAGE_SIZE")
            except (OSError, ValueError, IndexError):
                errors.append("process_memory_unavailable")
            try:
                handle_count = len(os.listdir("/proc/self/fd"))
            except OSError:
                handle_count = None

        return {
            "cpu_percent": cpu_percent,
            "cpu_interval_seconds": interval_seconds,
            "rss_bytes": rss_bytes,
            "handle_count": handle_count,
            "python_threads": threading.active_count(),
            "errors": errors,
        }


def compute_storage_forecast(
    daily_snapshots: list,
    *,
    disk_free_bytes: int | None,
    db_limit_bytes: int | None = None,
    current_db_bytes: int | None = None,
    retention_days_reached: bool = False,
) -> dict:
    """Compute 7-day average net daily growth and estimated remaining storage days (UI-021, REV-11).

    Distinguishes:
    - low_space: available space <= 0
    - stable_retention_plateau: >=2 valid consecutive deltas, average net growth <= 0, retention plateau reached
    - unavailable: insufficient continuous daily snapshots (<1 valid delta) or non-positive growth without plateau
    - ok: positive average daily net growth -> floor/rounded remaining days
    """
    available_bytes = disk_free_bytes
    if db_limit_bytes is not None and current_db_bytes is not None:
        limit_rem = max(0, db_limit_bytes - current_db_bytes)
        available_bytes = limit_rem if available_bytes is None else min(available_bytes, limit_rem)

    # Sort by date string and collect consecutive non-broken deltas within recent 7 days.
    ordered = sorted(
        (s for s in (daily_snapshots or ()) if isinstance(s, dict) and isinstance(s.get("date"), str)
         and isinstance(s.get("total_bytes"), int) and s["total_bytes"] >= 0),
        key=lambda x: x["date"],
    )[-8:]

    deltas = []
    for prev, cur in zip(ordered, ordered[1:]):
        if cur.get("continuity_break"):
            continue
        # Only consecutive calendar days (or valid continuous span <= 7 days).
        try:
            d0 = time.mktime(time.strptime(prev["date"], "%Y-%m-%d"))
            d1 = time.mktime(time.strptime(cur["date"], "%Y-%m-%d"))
            day_gap = round((d1 - d0) / 86400)
        except ValueError:
            continue
        if day_gap == 1:
            deltas.append(cur["total_bytes"] - prev["total_bytes"])

    avg_daily_bytes = (sum(deltas) / len(deltas)) if deltas else None

    if available_bytes is not None and available_bytes <= 0:
        return {
            "status": "low_space",
            "label": "공간 부족",
            "available_bytes": 0,
            "avg_daily_growth_bytes": round(avg_daily_bytes) if avg_daily_bytes is not None else None,
            "valid_delta_days": len(deltas),
            "estimated_remaining_days": 0.0,
        }

    if avg_daily_bytes is None:
        return {
            "status": "unavailable",
            "label": "산출 불가 (유효 일별 증가 이력 부족)",
            "available_bytes": available_bytes,
            "avg_daily_growth_bytes": None,
            "valid_delta_days": 0,
            "estimated_remaining_days": None,
        }

    if avg_daily_bytes <= 0:
        if retention_days_reached:
            return {
                "status": "stable_retention_plateau",
                "label": "용량 안정 (보관 주기 도달)",
                "available_bytes": available_bytes,
                "avg_daily_growth_bytes": round(avg_daily_bytes),
                "valid_delta_days": len(deltas),
                "estimated_remaining_days": None,
            }
        return {
            "status": "unavailable",
            "label": "산출 불가 (순증가 없음 또는 복원·정리 직후)",
            "available_bytes": available_bytes,
            "avg_daily_growth_bytes": round(avg_daily_bytes),
            "valid_delta_days": len(deltas),
            "estimated_remaining_days": None,
        }

    if available_bytes is None:
        return {
            "status": "unavailable",
            "label": "산출 불가 (디스크 잔여 공간 확인 불가)",
            "available_bytes": None,
            "avg_daily_growth_bytes": round(avg_daily_bytes),
            "valid_delta_days": len(deltas),
            "estimated_remaining_days": None,
        }

    est_days = round(available_bytes / avg_daily_bytes, 1)
    return {
        "status": "ok",
        "label": f"약 {est_days:g}일",
        "available_bytes": available_bytes,
        "avg_daily_growth_bytes": round(avg_daily_bytes),
        "valid_delta_days": len(deltas),
        "estimated_remaining_days": est_days,
    }


class SelfDiagnosticsStore:
    """Bounded external diagnostic tracker for AWQM process, collection lag, queue, and storage."""

    def __init__(self, state_root, *, collection_root=None, owner="desktop", clock=time.time,
                 mono=time.monotonic, usage=shutil.disk_usage):
        self.root = Path(state_root).resolve()
        self.collection_root=Path(collection_root) if collection_root is not None else self.root/"data"
        self.owner = owner if owner in ("desktop", "service") else "unknown"
        self.clock = clock
        self.mono = mono
        self._usage = usage
        self._lock = threading.RLock()
        self._proc = ProcessResourceSampler(clock=mono)
        self._started_at = int(clock())
        self._failures = deque(maxlen=MAX_FAILURE_EVENTS)
        self._daily_sizes = []
        self._round_metrics = {
            "last_round_started_at": None,
            "last_round_finished_at": None,
            "last_round_duration_ms": None,
            "last_start_delay_ms": None,
            "last_normal_collection_at": None,
            "last_processed_at": None,
            "last_published_at": None,
        }
        self._queues = {
            "routine_pending": 0,
            "routine_oldest_wait_seconds": 0.0,
            "routine_defer_reason": None,
            "investigation_pending": 0,
            "investigation_oldest_wait_seconds": 0.0,
            "investigation_defer_reason": None,
        }
        self._load()

    def _sidecar_path(self) -> Path:
        return safe_path(self.root, SELF_DIAG_FILE)

    def _load(self):
        try:
            path = self._sidecar_path()
            if not path.is_file() or path.stat().st_size > MAX_DIAG_FILE_BYTES:
                return
            data = json.loads(path.read_text(encoding="utf-8"))
            if not isinstance(data, dict):
                return
            for item in data.get("failures", ())[-MAX_FAILURE_EVENTS:]:
                if isinstance(item, dict) and isinstance(item.get("at"), int) and isinstance(item.get("reason"), str):
                    self._failures.append({"at": item["at"], "reason": item["reason"][:120]})
            snaps = data.get("daily_sizes", ())
            if isinstance(snaps, list):
                self._daily_sizes = [
                    s for s in snaps[-MAX_DAILY_SNAPSHOTS:]
                    if isinstance(s, dict) and isinstance(s.get("date"), str) and isinstance(s.get("total_bytes"), int)
                ]
        except (OSError, ValueError) as exc:
            record_suppressed_exception("self_diagnostics.load", exc)

    def _persist_locked(self):
        try:
            path = self._sidecar_path()
            path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
            payload = {
                "version": 1,
                "failures": list(self._failures),
                "daily_sizes": self._daily_sizes[-MAX_DAILY_SNAPSHOTS:],
            }
            atomic_write_text(path, json.dumps(payload, ensure_ascii=False, separators=(",", ":")))
        except (OSError, ValueError) as exc:
            record_suppressed_exception("self_diagnostics.persist", exc)

    def record_storage_failure(self, reason: str, *, at: int | None = None):
        now = int(self.clock()) if at is None else int(at)
        safe_reason = re.sub(r"[\r\n\t]+", " ", str(reason or "storage_write_failed"))[:120]
        with self._lock:
            self._failures.append({"at": now, "reason": safe_reason})
            self._persist_locked()

    def record_daily_size(self, total_bytes: int | None = None, *, at: int | None = None, continuity_break: bool = False):
        now = int(self.clock()) if at is None else int(at)
        day = kst_date_str(now)
        if total_bytes is None:
            total_bytes = deduplicated_database_bytes(self.root,collection_root=self.collection_root)["total_bytes"]
        with self._lock:
            existing = next((s for s in self._daily_sizes if s["date"] == day), None)
            if existing is not None:
                existing["total_bytes"] = int(total_bytes)
                existing["measured_at"] = now
                if continuity_break:
                    existing["continuity_break"] = True
            else:
                self._daily_sizes.append({
                    "date": day,
                    "total_bytes": int(total_bytes),
                    "measured_at": now,
                    "continuity_break": bool(continuity_break),
                })
                self._daily_sizes = self._daily_sizes[-MAX_DAILY_SNAPSHOTS:]
            self._persist_locked()

    def mark_continuity_break(self, *, at: int | None = None):
        self.record_daily_size(at=at, continuity_break=True)

    def record_round(self, *, started_at=None, finished_at=None, start_delay_ms=None,
                     normal_ok=False, processed_at=None, published_at=None):
        with self._lock:
            if started_at is not None:
                self._round_metrics["last_round_started_at"] = int(started_at)
            if finished_at is not None:
                self._round_metrics["last_round_finished_at"] = int(finished_at)
            if started_at is not None and finished_at is not None and finished_at >= started_at:
                self._round_metrics["last_round_duration_ms"] = round((finished_at - started_at) * 1000.0, 1)
            if start_delay_ms is not None and isfinite(start_delay_ms):
                self._round_metrics["last_start_delay_ms"] = round(max(0.0, float(start_delay_ms)), 1)
            if normal_ok and finished_at is not None:
                self._round_metrics["last_normal_collection_at"] = int(finished_at)
            if processed_at is not None:
                self._round_metrics["last_processed_at"] = int(processed_at)
            if published_at is not None:
                self._round_metrics["last_published_at"] = int(published_at)

    def update_queues(self, *, routine_pending=0, routine_oldest_wait=0.0, routine_defer_reason=None,
                      investigation_pending=0, investigation_oldest_wait=0.0, investigation_defer_reason=None):
        with self._lock:
            self._queues = {
                "routine_pending": max(0, int(routine_pending)),
                "routine_oldest_wait_seconds": round(max(0.0, float(routine_oldest_wait)), 1),
                "routine_defer_reason": routine_defer_reason,
                "investigation_pending": max(0, int(investigation_pending)),
                "investigation_oldest_wait_seconds": round(max(0.0, float(investigation_oldest_wait)), 1),
                "investigation_defer_reason": investigation_defer_reason,
            }

    def snapshot(self, *, db_limit_bytes: int | None = None, retention_days_reached: bool = False) -> dict:
        """Read-only snapshot of AWQM self-health without full DB scans or SSH."""
        now = int(self.clock())
        proc = self._proc.sample()
        db_info = deduplicated_database_bytes(self.root,collection_root=self.collection_root)
        disk_free = disk_total = None
        disk_error = None
        try:
            mount = next((p for p in (self.collection_root,self.root,*self.collection_root.parents) if p.exists()), self.root)
            usage = self._usage(mount)
            disk_free, disk_total = int(usage.free), int(usage.total)
        except OSError:
            disk_error = "disk_usage_unavailable"

        with self._lock:
            cutoff = now - 86400
            recent_failures = [f for f in self._failures if cutoff <= f["at"] <= now]
            last_failure = recent_failures[-1] if recent_failures else (self._failures[-1] if self._failures else None)
            window_seconds = min(86400, max(0, now - self._started_at))
            forecast = compute_storage_forecast(
                self._daily_sizes,
                disk_free_bytes=disk_free,
                db_limit_bytes=db_limit_bytes,
                current_db_bytes=db_info["total_bytes"],
                retention_days_reached=retention_days_reached,
            )
            return {
                "owner": self.owner,
                "owner_label": "Desktop 단독 수집" if self.owner == "desktop" else (
                    "Windows Service 수집" if self.owner == "service" else "소유자 미확인"
                ),
                "observed_at": now,
                "process": proc,
                "collection_timing": dict(self._round_metrics),
                "queues": dict(self._queues),
                "storage": {
                    "total_db_bytes": db_info["total_bytes"],
                    "breakdown": db_info["breakdown"],
                    "scan_errors": db_info["errors"],
                    "wal_bytes": wal_bytes(self.collection_root),
                    "disk_free_bytes": disk_free,
                    "disk_total_bytes": disk_total,
                    "disk_error": disk_error,
                    "measured_at": now,
                    "daily_snapshots": list(self._daily_sizes[-7:]),
                    "forecast": forecast,
                },
                "storage_failures": {
                    "count_24h": len(recent_failures),
                    "window_seconds": window_seconds,
                    "last_failure_at": last_failure["at"] if last_failure else None,
                    "last_failure_reason": last_failure["reason"] if last_failure else None,
                },
                "internal_suppressed_exceptions": suppressed_exception_snapshot(),
            }
