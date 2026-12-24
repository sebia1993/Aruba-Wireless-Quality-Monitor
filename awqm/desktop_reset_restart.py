"""One in-process, same-token restart attempt after verified Desktop reset."""
from dataclasses import dataclass
import os
from pathlib import Path
import stat
from subprocess import Popen
import sys
from threading import Lock

from .data_reset_fence import RecoveryRequired, require_startup_clear


def _executable_identity(path):
    info = path.stat(follow_symlinks=False)
    if (not stat.S_ISREG(info.st_mode)
            or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT):
        raise OSError("not an ordinary Desktop executable")
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns


@dataclass(frozen=True)
class DesktopExecutable:
    path: Path
    identity: tuple


def capture_desktop_executable():
    """Use the running packaged image, not a command from settings, PATH or argv."""
    if sys.platform != "win32" or getattr(sys, "frozen", False) is not True:
        return None
    try:
        path = Path(sys.executable)
        if (not path.is_absolute() or path.suffix.casefold() != ".exe"
                or path.name.casefold() in {"awqm_service.exe", "awqm_manager.exe"}
                or path.resolve(strict=True) != path):
            return None
        return DesktopExecutable(path, _executable_identity(path))
    except (OSError, ValueError):
        return None


class DesktopResetRestart:
    def __init__(self, root, owner, executable):
        self._root, self._owner, self._executable = root, owner, executable
        self._spent = False
        self._lock = Lock()

    def launch_completed(self, status):
        """Call after closing the old Desktop singleton; never repeat a reset."""
        if status != "completed":
            return False
        with self._lock:
            if self._spent:
                return False
            self._spent = True
        from .data_reset_quiescence import _native_scope_root
        from .windows_security import current_sid

        try:
            require_startup_clear(self._root)
            if (not self._owner or current_sid() != self._owner
                    or _native_scope_root("desktop") != self._root
                    or self._executable is None
                    or capture_desktop_executable() != self._executable):
                return False
            # PyInstaller onefile must unpack a fresh process; never use
            # ShellExecute/elevation or inherit a manager/CLI argument.
            env = dict(os.environ, PYINSTALLER_RESET_ENVIRONMENT="1")
            path = str(self._executable.path)
            Popen([path], executable=path, cwd=str(self._executable.path.parent),
                  env=env, close_fds=True, shell=False)
            return True
        except (OSError, ValueError, RecoveryRequired):
            return False
