"""Local atomic document writes with bounded Windows sharing-lock retries."""
import os
import re
import stat
from pathlib import Path
from threading import Lock
from time import sleep, time
from uuid import uuid4

from .internal_diagnostics import record_suppressed_exception

_WINDOWS = os.name == "nt"
_REPLACE_DELAYS = (.05, .15, .30)
_OWNED_TEMP = re.compile(r"\.awqm-[0-9a-f]{32}\.awqm\.tmp")
_TEMP_LOCK = Lock()
_ACTIVE_TEMPS = set()
_MAX_SCAN_PER_DIRECTORY = 2048


def _reparse(info):
    return bool(getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT)


def _retryable(exc):
    if not _WINDOWS:
        return False
    winerror = getattr(exc, "winerror", None)
    return winerror in (5, 32, 33) or (winerror is None and isinstance(exc, PermissionError))


def atomic_write_bytes(path, payload):
    """Replace only after a same-directory, exclusive temporary file is synced."""
    path = Path(path)
    temp = path.parent.resolve() / f".awqm-{uuid4().hex}.awqm.tmp"
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0)
    with _TEMP_LOCK:
        fd = os.open(temp, flags, 0o600)
        _ACTIVE_TEMPS.add(temp)
    try:
        with os.fdopen(fd, "wb") as out:
            out.write(payload)
            out.flush()
            os.fsync(out.fileno())
        for delay in (*_REPLACE_DELAYS, None):
            try:
                os.replace(temp, path)
                return
            except OSError as exc:
                if delay is None or not _retryable(exc):
                    raise
                sleep(delay)
    finally:
        try:
            temp.unlink(missing_ok=True)
        except OSError as exc:
            # Preserve the original failure and never delete outside the
            # exclusively created temp name. Telemetry carries no path.
            record_suppressed_exception("fs_safe.atomic_cleanup", exc)
        finally:
            with _TEMP_LOCK:
                _ACTIVE_TEMPS.discard(temp)



def cleanup_stale_temp_files(directories, *, max_age_seconds=3600, now=None):
    """Only call under the application's writer lease in owned directories.

    Non-recursive; never follows symlinks/junctions or touches backup contents.
    A candidate must be helper-minted, single-linked, old and inactive.
    """
    if max_age_seconds < 3600:
        raise ValueError("temp cleanup requires at least one hour")
    cutoff = (time() if now is None else now) - max_age_seconds
    removed = 0
    for directory in directories:
        directory = Path(directory)
        try:
            info = directory.lstat()
            if _reparse(info) or not stat.S_ISDIR(info.st_mode):
                continue
            directory = directory.resolve()
            with os.scandir(directory) as entries:
                for index, entry in enumerate(entries):
                    if index >= _MAX_SCAN_PER_DIRECTORY:
                        break
                    if not _OWNED_TEMP.fullmatch(entry.name):
                        continue
                    candidate = directory / entry.name
                    with _TEMP_LOCK:
                        if candidate in _ACTIVE_TEMPS:
                            continue
                        try:
                            info = candidate.lstat()
                            if (not stat.S_ISREG(info.st_mode) or _reparse(info) or info.st_nlink != 1
                                    or max(info.st_mtime, getattr(info,"st_birthtime",info.st_mtime)) > cutoff):
                                continue
                            candidate.unlink()
                            removed += 1
                        except (FileNotFoundError, PermissionError):
                            continue
                        except OSError as exc:
                            record_suppressed_exception("fs_safe.stale_temp_entry", exc)
        except (FileNotFoundError, PermissionError):
            continue
        except OSError as exc:
            record_suppressed_exception("fs_safe.stale_temp_scan", exc)
    return removed


def atomic_write_text(path, value):
    atomic_write_bytes(path, value.encode("utf-8"))


def configure_utf8_output(*streams):
    """Frozen GUI/SCM entries may have no stdio or may expose a stub."""
    for stream in streams:
        configure = getattr(stream, "reconfigure", None)
        if configure is None:
            continue
        try:
            configure(encoding="utf-8", errors="replace")
        except (OSError, ValueError, TypeError, AttributeError) as exc:
            record_suppressed_exception("fs_safe.configure_utf8_output", exc)


def publish_new_directory(source,destination):
    """Publish a new directory atomically without replacing an existing entry."""
    import sys
    source,destination=Path(source),Path(destination)
    if source.is_symlink() or getattr(source,"is_junction",lambda:False)() or not source.is_dir():
        raise ValueError("unverified staging directory")
    if sys.platform=="win32":
        # Windows os.rename fails when destination already exists.
        os.rename(source,destination)
        return
    if sys.platform=="linux":
        import ctypes,errno
        libc=ctypes.CDLL(None,use_errno=True)
        rename=getattr(libc,"renameat2",None)
        if rename is None:
            raise OSError(errno.ENOTSUP,"no-replace directory publication unavailable")
        rename.argtypes=(ctypes.c_int,ctypes.c_char_p,ctypes.c_int,ctypes.c_char_p,ctypes.c_uint)
        rename.restype=ctypes.c_int
        if rename(-100,os.fsencode(source),-100,os.fsencode(destination),1)!=0:
            error=ctypes.get_errno()
            raise OSError(error,os.strerror(error),str(destination))
        return
    raise OSError("no-replace directory publication unavailable on this host")
