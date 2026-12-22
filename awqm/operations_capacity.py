"""Disk figures for the diagnostic store, independent of the installed program and backup roots."""
from pathlib import Path
import shutil
from threading import Lock
import time

from .storage import disk_level
from .storage_capacity import stop_floor_bytes


# Full retained synthetic trial in docs/VALIDATION.md (7d raw, 30d/365d aggregates).
REFERENCE_RADIOS = 4_000
REFERENCE_BYTES = 42_933_936_128


class Capacity:
    def __init__(self, root, clock=time.monotonic, *, backup_root=None, usage=shutil.disk_usage):
        self.root = Path(root)
        self.backup_root = Path(backup_root) if backup_root is not None else None
        self.usage = usage
        self.clock = clock
        self.lock = Lock()
        self.next_check = 0
        self.cached = {}

    def _volume(self, root):
        if root is None:
            return {"state":"unavailable"}
        try:
            mount = next(p for p in (root, *root.parents) if p.exists())
            space = self.usage(mount)
            total, free = space.total, space.free
            if type(total) is not int or type(free) is not int or not 0 <= free <= total < 2**63 or not total:
                return {"state":"unavailable"}
            return {"state":disk_level(free,total), "total_bytes":total, "used_bytes":total-free,
                    "free_bytes":free, "free_percent":round(free*100/total, 1),
                    "stop_below_bytes":stop_floor_bytes(total),
                    "resume_above_bytes":max(10_000_000_000,total//10)}
        except (OSError, StopIteration):
            return {"state":"unavailable"}

    def report(self, observed_radios, *, show_path):
        with self.lock:
            now = self.clock()
            if not self.cached or now >= self.next_check:
                collection = self._volume(self.root)
                result = {"used_bytes":None, "free_bytes":collection.get("free_bytes"),
                          "volumes":{"collection":collection,"backup":self._volume(self.backup_root)}}
                try:
                    if self.root.is_dir():
                        # The Store keeps the core, SQLite partitions and journals directly in this path.
                        files = self.root.iterdir()
                        result["used_bytes"] = sum(p.stat().st_size for p in files if not p.is_symlink()
                            and (p.suffix == ".db" or p.name.endswith((".db-shm", ".db-wal", ".db-journal")))
                            and p.is_file())
                    elif not self.root.exists():
                        result["used_bytes"] = 0
                except OSError:
                    pass
                self.cached = result
                self.next_check = now + 60
            data = self.cached.copy()
        if not show_path:
            data.pop("volumes", None)
        elif self.backup_root is None:
            data.pop("volumes", None)
        estimated = (round(observed_radios * REFERENCE_BYTES / REFERENCE_RADIOS)
                     if type(observed_radios) is int and observed_radios > 0 else None)
        basis = ("현재 관측 Radio 수 기준 · 4,000 Radio 합성 이력 실측값을 비례 환산. "
                 "원시 7일·5분 30일·시간 365일 기준, 백업·단말 이력 제외. 실제 사용량은 보존 설정과 수집 주기에 따라 다릅니다."
                 if estimated is not None else "전체 WLC의 현재 Radio 수를 확인한 후 합성 이력 기준으로 산정합니다.")
        return {**data, "path":str(self.root) if show_path else None, "estimated_bytes":estimated, "estimate_basis":basis}
