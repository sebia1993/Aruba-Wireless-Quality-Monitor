"""Local AWQM process health only. No paths, host data, or user identifiers."""
from collections import deque
import json
import logging
import math
import os
import re
import stat
import sys
from threading import active_count
from time import monotonic

from .fs_safe import atomic_write_text
from .service_config import safe_path
from .internal_diagnostics import record_suppressed_exception

_LOG = logging.getLogger("awqm.health")
_WAL = re.compile(r"(?:core|radio_(?:[0-9]{8}|(?:5m|1h)_[0-9]{6}))\.db-wal")


def wal_bytes(root):
    total = 0
    try:
        with os.scandir(root) as entries:
            for index, entry in enumerate(entries):
                if index >= 4096:
                    return None
                if not _WAL.fullmatch(entry.name):
                    continue
                try:
                    info = entry.stat(follow_symlinks=False)
                except FileNotFoundError:
                    continue
                if (stat.S_ISREG(info.st_mode) and not
                        (getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT)):
                    total += info.st_size
    except OSError:
        return None
    return total


def process_usage():
    if sys.platform != "win32":
        # Do not present a lifetime maximum as current working set.
        return None, None
    import ctypes as ct
    from ctypes import wintypes as wt

    class MemoryCounters(ct.Structure):
        _fields_ = [("cb", wt.DWORD), ("faults", wt.DWORD)] + [
            (name, ct.c_size_t) for name in (
                "peak_working", "working", "peak_paged", "paged",
                "peak_nonpaged", "nonpaged", "pagefile", "peak_pagefile")
        ]

    kernel = ct.WinDLL("kernel32", use_last_error=True)
    process = kernel.GetCurrentProcess
    process.argtypes = ()
    process.restype = wt.HANDLE
    count = kernel.GetProcessHandleCount
    count.argtypes = (wt.HANDLE, ct.POINTER(wt.DWORD))
    count.restype = wt.BOOL
    memory = ct.WinDLL("psapi", use_last_error=True).GetProcessMemoryInfo
    memory.argtypes = (wt.HANDLE, ct.POINTER(MemoryCounters), wt.DWORD)
    memory.restype = wt.BOOL
    handle = process()  # Process pseudo-handle: not owned, never CloseHandle.
    handles = wt.DWORD()
    usage = MemoryCounters()
    usage.cb = ct.sizeof(usage)
    return (usage.working if memory(handle, ct.byref(usage), usage.cb) else None,
            handles.value if count(handle, ct.byref(handles)) else None)


def awake_monotonic():
    """Windows unbiased uptime excludes sleep. Fall back to monotonic elsewhere."""
    if sys.platform == "win32":
        try:
            import ctypes as ct
            query = ct.WinDLL("kernel32", use_last_error=True).QueryUnbiasedInterruptTime
            query.argtypes = (ct.POINTER(ct.c_ulonglong),)
            query.restype = ct.c_int
            out = ct.c_ulonglong()
            if query(ct.byref(out)):
                return out.value / 10_000_000
        except (AttributeError,OSError,ValueError) as exc:
            record_suppressed_exception("health_metrics.awake_monotonic",exc)
    return monotonic()


class CollectionGapHistory:
    """Bounded desktop wake/clock-gap evidence. It never drives collection."""
    _name = "collection-gaps.json"
    _limit = 24
    _file_limit = 8192

    def __init__(self, root):
        self._root = root
        self._last = None
        self._dirty = False
        self._events = deque(self._load(),maxlen=self._limit)

    @staticmethod
    def _valid(event):
        return (isinstance(event,dict) and set(event) == {"at","seconds"}
                and type(event["at"]) is int and 0 <= event["at"] <= 253402300799
                and type(event["seconds"]) is int and 60 <= event["seconds"] <= 253402300799)

    def _load(self):
        try:
            path=safe_path(self._root,self._name)
            info=path.lstat()
            if not stat.S_ISREG(info.st_mode) or info.st_size>self._file_limit:
                return ()
            with path.open("rb") as src:
                data=src.read(self._file_limit+1)
            if len(data)>self._file_limit:
                return ()
            events=json.loads(data)
            return [event for event in events[-self._limit:] if self._valid(event)] if isinstance(events,list) else ()
        except FileNotFoundError:
            return ()
        except (OSError,ValueError) as exc:
            record_suppressed_exception("health_metrics.read_gap_history",exc)
            return ()

    def snapshot(self):
        return [dict(event) for event in self._events.copy()]

    def reset_anchor(self):
        self._last = None

    def observe(self, wall, awake, *, persist):
        if not math.isfinite(wall) or not math.isfinite(awake):
            self._last = None
            return
        last,self._last = self._last,(wall,awake)
        if last is not None:
            dw,da = wall-last[0],awake-last[1]
            if da>=0 and dw-da>=60:
                event={"at":int(wall),"seconds":int(dw-da)}
                if self._valid(event):
                    self._events.append(event)
                    self._dirty=True
        if self._dirty and persist:
            try:
                path=safe_path(self._root,self._name)
                atomic_write_text(path,json.dumps(self.snapshot(),separators=(",",":")))
                self._dirty=False
            except (OSError,ValueError) as exc:
                # A health sidecar failure must never stop the collection loop.
                record_suppressed_exception("health_metrics.write_gap_history",exc)


class HealthSampler:
    def __init__(self, owner, *, probe=process_usage, wal_probe=wal_bytes, clock=monotonic,
                 rss_limit=512 * 1024**2, wal_limit=128 * 1024**2):
        self.owner = owner if owner in ("service", "desktop") else "unknown"
        self._probe, self._wal, self._clock = probe, wal_probe, clock
        self._limits = (rss_limit, wal_limit)
        self._next = float("-inf")
        self._streaks = (0, 0)
        self._state = {}

    def sample(self, root, *, now=None):
        now = self._clock() if now is None else now
        if now < self._next:
            return dict(self._state)
        self._next = now + 300
        try:
            rss, handles = self._probe()
        except (OSError, AttributeError, ValueError) as exc:
            record_suppressed_exception("health_metrics.process_usage", exc)
            rss = handles = None
        wal = self._wal(root)
        prior = max(self._streaks) >= 3
        rss_limit,wal_limit = self._limits
        rss_high = rss is not None and rss >= rss_limit
        wal_high = wal is not None and wal > wal_limit
        self._streaks = tuple(min(3, streak + 1) if high else 0
                              for high,streak in zip((rss_high,wal_high),self._streaks))
        warning = max(self._streaks) >= 3
        self._state = dict(rss_bytes=rss, handle_count=handles, python_threads=active_count(),
                           wal_bytes=wal, pressure_warning=warning,rss_warning=self._streaks[0] >= 3)
        log = _LOG.warning if warning and not prior else _LOG.info
        log("health scope=%s rss_bytes=%s handle_count=%s python_threads=%d wal_bytes=%s pressure_warning=%s",
            self.owner, rss, handles, self._state["python_threads"], wal, warning)
        return dict(self._state)
