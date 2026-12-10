"""Local AWQM process health only. No paths, host data, or user identifiers."""
import logging
import os
import re
import stat
import sys
from threading import active_count
from time import monotonic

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
        self._streaks = tuple(min(3, streak + 1) if value is not None and value > limit else 0
                              for value, limit, streak in zip((rss, wal), self._limits, self._streaks))
        warning = max(self._streaks) >= 3
        self._state = dict(rss_bytes=rss, handle_count=handles, python_threads=active_count(),
                           wal_bytes=wal, pressure_warning=warning)
        log = _LOG.warning if warning and not prior else _LOG.info
        log("health scope=%s rss_bytes=%s handle_count=%s python_threads=%d wal_bytes=%s pressure_warning=%s",
            self.owner, rss, handles, self._state["python_threads"], wal, warning)
        return dict(self._state)
