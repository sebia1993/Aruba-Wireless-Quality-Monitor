"""Privacy-safe internal telemetry for suppressed non-fatal exceptions.

Only static code location names, exception class names, counts, and timestamps
are recorded. Never record exception message text, credentials, request bodies,
tokens, IP addresses, or raw CLI output.
"""
from collections import deque
from contextlib import contextmanager
import json
import os
from pathlib import Path
import stat
import sys
import logging
import re
import threading
import time

_LOGGER = logging.getLogger("awqm.diagnostics")
_MAX_ENTRIES = 256
_WINDOW_SECONDS = 300
_THRESHOLD = 10
_LABEL = re.compile(r"^[a-zA-Z0-9_.-]{1,128}$")
_monotonic = time.monotonic
_LOCK = threading.Lock()
_COUNTERS: dict[tuple[str, str], dict] = {}


def _safe_label(value):
    return value if isinstance(value, str) and _LABEL.fullmatch(value) else "unknown"


def _recent_count(entry, tick):
    recent = entry["recent"]
    while recent and recent[0] <= tick - _WINDOW_SECONDS:
        recent.popleft()
    return len(recent)


def _summary(entry, tick):
    recent = _recent_count(entry, tick)
    return {key: entry[key] for key in ("location", "exception_type", "count", "last_at")} | {
        "window_count_capped": recent, "escalated": recent >= _THRESHOLD,
    }


def record_suppressed_exception(location: str, exc: BaseException) -> dict:
    """Record a safe counter and emit one warning on crossing the window threshold."""
    loc = _safe_label(location)
    exc_type = _safe_label(type(exc).__name__)
    key = (loc, exc_type)
    with _LOCK:
        tick = _monotonic()
        entry = _COUNTERS.get(key)
        if entry is None:
            if len(_COUNTERS) >= _MAX_ENTRIES:
                oldest = min(_COUNTERS, key=lambda item: _COUNTERS[item]["last_tick"])
                del _COUNTERS[oldest]
            entry = {"location": loc, "exception_type": exc_type, "count": 0,
                     "last_at": 0, "last_tick": tick, "recent": deque(maxlen=_THRESHOLD)}
            _COUNTERS[key] = entry
        was_escalated = _recent_count(entry, tick) >= _THRESHOLD
        entry["recent"].append(tick)
        entry["count"] += 1
        entry["last_at"] = int(time.time())
        entry["last_tick"] = tick
        snapshot = _summary(entry, tick)
    emit = _LOGGER.warning if snapshot["escalated"] and not was_escalated else _LOGGER.debug
    emit("suppressed_exception location=%s type=%s count=%d window_count_capped=%d",
         loc, exc_type, snapshot["count"], snapshot["window_count_capped"])
    return snapshot


def suppressed_exception_snapshot() -> dict:
    """Return sorted safe summaries, not the timestamps in the sliding window."""
    with _LOCK:
        tick = _monotonic()
        entries = sorted(
            (_summary(entry, tick) for entry in _COUNTERS.values()),
            key=lambda item: (item["location"], item["exception_type"]),
        )
        total = sum(item["count"] for item in entries)
    return {"total": total, "entries": entries}


def reset_suppressed_exceptions() -> None:
    """Clear accumulated suppressed-exception counters (primarily for tests)."""
    with _LOCK:
        _COUNTERS.clear()


_CRASH_LOG_LIMIT = 64 * 1024


def _safe_traceback(tb):
    frames = deque(maxlen=12)
    for _ in range(64):
        if tb is None:
            break
        code = tb.tb_frame.f_code
        module = tb.tb_frame.f_globals.get("__name__")
        if isinstance(module, str) and module.startswith("awqm.") and _LABEL.fullmatch(module):
            frames.append({"file": module.rsplit(".", 1)[-1] + ".py", "line": tb.tb_lineno,
                           "function": _safe_label(code.co_name)})
        tb = tb.tb_next
    return list(frames)


def _can_append(info):
    return (stat.S_ISREG(info.st_mode) and info.st_nlink == 1 and
            not (getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT))


def _append_crash(log_dir, record):
    from .service_config import safe_path

    root = Path(log_dir).parent
    if root.is_symlink() or getattr(root, "is_junction", lambda: False)():
        raise ValueError("redirected crash log root")
    path = safe_path(root, Path(log_dir).name + "/runtime-crash.jsonl")
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    try:
        existing = path.lstat()
    except FileNotFoundError:
        pass
    else:
        if not _can_append(existing):
            return
    encoded = (json.dumps(record, ensure_ascii=True, separators=(",", ":")) + "\n").encode("utf-8")
    flags = os.O_WRONLY | os.O_APPEND | os.O_CREAT | getattr(os,"O_BINARY", 0) | getattr(os, "O_NOFOLLOW", 0)
    fd = os.open(path, flags, 0o600)
    try:
        info = os.fstat(fd)
        if _can_append(info) and info.st_size + len(encoded) <= _CRASH_LOG_LIMIT:
            os.write(fd, encoded)
    finally:
        os.close(fd)


@contextmanager
def install_runtime_crash_guards(log_dir):
    """Scope Python hooks to a single app runtime. Never capture native frame paths."""
    main, thread = sys.excepthook, threading.excepthook
    lock = threading.Lock()

    def report(kind, cls, tb):
        record = {"kind": kind, "type": _safe_label(cls.__name__), "frames": _safe_traceback(tb)}
        with lock:
            try:
                _append_crash(log_dir, record)
            except (ValueError, OSError):
                _LOGGER.warning("crash report unavailable kind=%s type=%s", kind, record["type"])

    def on_main(cls, value, tb):
        if not issubclass(cls, (KeyboardInterrupt, SystemExit)):
            report("main", cls, tb)

    def on_thread(args):
        if not issubclass(args.exc_type, (KeyboardInterrupt, SystemExit)):
            report("thread", args.exc_type, args.exc_traceback)

    sys.excepthook, threading.excepthook = on_main, on_thread
    try:
        yield
    except Exception as exc:
        report("main", type(exc), exc.__traceback__)
        raise
    finally:
        if sys.excepthook is on_main:
            sys.excepthook = main
        if threading.excepthook is on_thread:
            threading.excepthook = thread
