"""Disk figures for the diagnostic store, independent of the installed program and backup roots."""
from pathlib import Path
from dataclasses import asdict
import shutil
from threading import Lock
import time

from .storage import collection_disk_level, disk_level
from .storage_capacity import COLLECTION_RESUME_BYTES, COLLECTION_STOP_BYTES, stop_floor_bytes


# Full retained synthetic trial in docs/VALIDATION.md (7d raw, 30d/365d aggregates).
REFERENCE_RADIOS = 4_000
REFERENCE_BYTES = 42_933_936_128


class Capacity:
    def __init__(self, root, clock=time.monotonic, *, backup_root=None, backup_selection=None,
                 usage=shutil.disk_usage,growth=None,storage_revision=0,wall_clock=time.time):
        self.root = Path(root)
        self.backup_root = Path(backup_root) if backup_root is not None else None
        self.backup_selection = backup_selection
        self.cached_selection = None
        self.usage = usage
        self.growth,self.storage_revision,self.wall_clock=growth,storage_revision,wall_clock
        self.clock = clock
        self.lock = Lock()
        self.next_check = 0
        self.cached = {}

    def _volume(self, root, *, exact=False, collection=False):
        if root is None:
            return {"state":"unavailable"}
        try:
            mount = root if exact else next(p for p in (root, *root.parents) if p.exists())
            if exact and (not mount.is_dir() or mount.is_symlink()):
                return {"state":"unavailable"}
            space = self.usage(mount)
            total, free = space.total, space.free
            if type(total) is not int or type(free) is not int or not 0 <= free <= total < 2**63 or not total:
                return {"state":"unavailable"}
            result = {"total_bytes":total, "used_bytes":total-free, "free_bytes":free,
                      "free_percent":round(free*100/total, 1)}
            if collection:
                return {**result, "state":collection_disk_level(free,total),
                        "stop_below_bytes":COLLECTION_STOP_BYTES, "resume_above_bytes":COLLECTION_RESUME_BYTES}
            return {**result, "state":disk_level(free,total), "stop_below_bytes":stop_floor_bytes(total),
                    "stop_percent":5,"resume_above_bytes":max(10_000_000_000,total//10)}
        except (OSError, StopIteration, ValueError, AttributeError):
            return {"state":"unavailable"}

    def report(self, observed_radios, *, show_path):
        with self.lock:
            now = self.clock()
            selected = (self.backup_selection() if show_path and self.backup_selection is not None
                        else (self.backup_root, False, 0) if self.backup_selection is None else None)
            if not self.cached or now >= self.next_check or self.cached_selection != selected:
                collection=self._volume(self.root,collection=True)
                backup = self._volume(selected[0], exact=selected[1]) if selected is not None else {"state":"unavailable"}
                if selected is not None and selected[1] and self.backup_selection() != selected:
                    backup = {"state":"unavailable"}
                    selected = None
                result = {"used_bytes":None, "free_bytes":collection.get("free_bytes"),
                          "volumes":{"collection":collection,"backup":backup}}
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
                self.cached_selection = selected
                self.next_check = now + 60
            data = self.cached.copy()
        if not show_path:
            data.pop("volumes", None)
        elif self.backup_root is None and self.backup_selection is None:
            data.pop("volumes", None)
        elif self.growth is not None:
            volume=data["volumes"]["collection"]
            if volume.get("state")=="unavailable":
                data["collection_forecast"]={"reason":"disk_unavailable"}
            else:
                projected=asdict(self.growth.forecast(self.root,self.storage_revision,volume.get("total_bytes"),
                                                      volume.get("free_bytes"),now=self.wall_clock()))
                for key in ("stop_on","full_on"):
                    if projected[key] is not None:
                        projected[key]=projected[key].isoformat()
                data["collection_forecast"]=projected
        estimated = (round(observed_radios * REFERENCE_BYTES / REFERENCE_RADIOS)
                     if type(observed_radios) is int and observed_radios > 0 else None)
        basis = ("현재 관측 Radio 수 기준 · 4,000 Radio 합성 이력 실측값을 비례 환산. "
                 "원시 7일·5분 30일·시간 365일 기준, 백업·단말 이력 제외. 실제 사용량은 보존 설정과 수집 주기에 따라 다릅니다."
                 if estimated is not None else "전체 WLC의 현재 Radio 수를 확인한 후 합성 이력 기준으로 산정합니다.")
        return {**data, "path":str(self.root) if show_path else None, "estimated_bytes":estimated, "estimate_basis":basis}
