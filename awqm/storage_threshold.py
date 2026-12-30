"""Collection protection holds and migration of the former percentage preference."""
import os
import re
import stat

from .fs_safe import atomic_write_bytes
from .service_config import safe_path

_LEGACY = "config/storage-stop-percent"
_DISPLAYED = "config/collection-space-notice-v1"


def _identity(info):
    if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1
            or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT):
        raise ValueError("invalid storage notice source")
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns


def collection_notice(root):
    """Only an actual saved preference (including reverting to 5%) qualifies.

    No legacy file is read on the collection path. A damaged or unsafe
    preference must never hold up a launch, a measurement or a write.
    """
    try:
        try:
            safe_path(root, _DISPLAYED).lstat()
        except FileNotFoundError:
            pass
        else:
            return None
        path = safe_path(root, _LEGACY)
        before = _identity(path.lstat())
        fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0))
        with os.fdopen(fd, "rb") as stream:
            value = stream.read(38)
            if _identity(os.fstat(stream.fileno())) != before or _identity(safe_path(root, _LEGACY).lstat()) != before:
                return None
        match = re.fullmatch(rb"[357] ([0-9a-f]{32})\n", value)
        return match[1].decode("ascii") if match else None
    except (OSError, RuntimeError, ValueError):
        return None


def mark_collection_notice_shown(root, revision, *, authorized):
    """Called under the desktop settings guard after the notice was painted."""
    if type(revision) is not str or collection_notice(root) != revision or authorized() is not True:
        raise ValueError("storage notice changed")
    atomic_write_bytes(safe_path(root, _DISPLAYED), b"shown\n")


class CollectionDiskStop:
    """Path-bound stop bit, separate from the DB, backup manifest and rejoin permissions."""

    def __init__(self, state, collection):
        from hashlib import sha256
        # Keep the marker on the app's state volume even when the data drive fills.
        # Match fixed_local() even if Windows supplied a short (8.3) path
        # to the same approved location. Only the key uses this spelling.
        from pathlib import Path
        canonical = os.path.normcase(Path(collection).resolve())
        key = sha256(os.fsencode(canonical)).hexdigest()
        self.state = state
        self.name = "collection-stop-v1-" + key

    def _existing(self):
        path = safe_path(self.state, self.name)
        try:
            info = path.lstat()
        except FileNotFoundError:
            return None
        _identity(info)
        if info.st_size:
            raise ValueError("invalid collection protection marker")
        return path

    def held(self):
        return self._existing() is not None

    def mark(self):
        # Called only by the active writer. Creation itself records the stop,
        # so interruption cannot leave a partial document or replace another file.
        if not self.held():
            path = safe_path(self.state, self.name)
            fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
            try:
                os.fsync(fd)
            finally:
                os.close(fd)

    def clear(self):
        path = self._existing()
        if path is not None:
            path.unlink()
