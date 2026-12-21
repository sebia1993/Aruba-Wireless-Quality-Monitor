"""Fail closed before startup can recreate data after an interrupted reset."""
from contextlib import contextmanager
from pathlib import Path

from .uninstall_scope import RESET_MARKER, ScopeUnsafe


class RecoveryRequired(ScopeUnsafe):
    """An interrupted reset must be resolved by the common recovery entry point."""

    def __init__(self):
        super().__init__("이전 초기화의 완료를 확인할 수 없습니다. 수집을 시작하지 않았습니다.")


def require_startup_clear(root):
    """An absent marker admits normal startup; no marker content grants admission.

    In particular, don't parse or auto-remove an empty, malformed, reparse-point
    or superficially 'completed' marker here. The recovery engine checks the
    receipts under the installation owner's lock and retires the marker.
    """
    path = Path(root) / RESET_MARKER
    try:
        path.lstat()
    except FileNotFoundError:
        return
    except OSError:
        raise RecoveryRequired() from None
    raise RecoveryRequired()


@contextmanager
def reset_startup_fence(root):
    """Recheck after the caller has acquired the existing owner locks."""
    require_startup_clear(root)
    yield
