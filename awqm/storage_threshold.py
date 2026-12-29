"""Read-only migration of the former collection percentage preference."""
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
