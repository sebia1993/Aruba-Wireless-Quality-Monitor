"""Rehearse reset preparation under the application's established owner gates."""
from contextlib import contextmanager, nullcontext
import os
from pathlib import Path

from .collection_owner import CollectionBusy, collection_lease, local_collection_lease
from .control_ledger import settings_restore_guard
from .data_reset import ResetPlan, StalePlan, preview
from .data_reset_fence import RecoveryRequired, require_startup_clear
from .data_reset_journal import _root, prepare_intent


@contextmanager
def prepare_desktop_reset(confirmed, *, backup, authorized):
    """Prepare, but never apply a Desktop reset, while both owner gates hold.

    Call only after an explicitly stopped local writer and reviewed owner
    action. Do not stop another process, clear an unknown owner, or open the
    product routes from this POSIX rehearsal. On exit, leave the startup
    fence even after failure. Service and native NTFS need separate proof.
    """
    if (not isinstance(confirmed, ResetPlan) or confirmed.scope != "desktop"
            or type(backup) is not bool or not callable(authorized)
            or authorized() is not True):
        raise StalePlan("reset confirmation no longer applies")
    if os.name != "posix":
        raise RecoveryRequired()
    root = _root(confirmed.root, confirmed.scope)
    if not root.is_dir():
        raise StalePlan("reset target no longer exists")
    require_startup_clear(root)
    with local_collection_lease(), settings_restore_guard(root):
        if authorized() is not True:
            raise StalePlan("reset confirmation no longer applies")
        # Rebuild the exact plan after owner acquisition, before the first
        # preparation write. Changes from the stopped writer invalidate consent.
        yield prepare_intent(confirmed, backup=backup)



def _is_windows():
    return os.name == "nt"


def _native_scope_root(scope):
    from win32com.shell import shell, shellcon
    from .uninstall_scope import scope_root

    # Use the current token's known folder, not request fields or env overrides.
    local = shell.SHGetFolderPath(0, shellcon.CSIDL_LOCAL_APPDATA, 0, 0)
    common = shell.SHGetFolderPath(0, shellcon.CSIDL_COMMON_APPDATA, 0, 0)
    return scope_root(scope, local, common)


def _desktop_scm_state():
    from .desktop_app import service_state
    return service_state()


@contextmanager
def _native_registered_service(root):
    from win32com.shell import shell, shellcon
    from .service_config import fixed_local, load_config
    from .windows_security import account_sid, check_acl
    from .windows_update import require_admin, scm_stopped

    require_admin()
    cfg = load_config(root)
    if cfg.root != root:
        raise StalePlan("registered service root changed")
    program_files = shell.SHGetFolderPath(0, shellcon.CSIDL_PROGRAM_FILES, 0, 0)
    installed = fixed_local(Path(program_files) / "AWQM")
    sid = account_sid(cfg.account)
    with scm_stopped(cfg, installed) as still_stopped:
        def revalidate():
            still_stopped()
            check_acl(root, sid)
        yield revalidate


@contextmanager
def windows_reset_guard(confirmed, *, authorized):
    """Prove stopped current-user Desktop or registered Service scope.

    No reset marker, deletion or service change here. Hold the machine owner
    and the existing global control mutex; validate again before the eventual
    first mutation. The administrator uninstall with removed registration is
    a distinct entry point and is not admitted by this guard.
    """
    if (not _is_windows() or not isinstance(confirmed, ResetPlan)
            or not callable(authorized) or authorized() is not True):
        raise StalePlan("reset confirmation no longer applies")
    root = _root(confirmed.root, confirmed.scope)
    if root != _native_scope_root(confirmed.scope) or not root.is_dir():
        raise StalePlan("reset confirmation does not match the current installation")
    require_startup_clear(root)

    def desktop_stopped():
        try:
            state = _desktop_scm_state()
        except Exception:
            state = "unknown"
        if state not in ("stopped", "missing"):
            raise CollectionBusy(reason="service_unknown" if state == "unknown"
                                 else "service_active")

    with collection_lease():
        if confirmed.scope == "desktop":
            desktop_stopped()
            scm = nullcontext(desktop_stopped)
        else:
            scm = _native_registered_service(root)
        with scm as stopped, settings_restore_guard(root, strict_global=True):
            def revalidate():
                if authorized() is not True or _native_scope_root(confirmed.scope) != root:
                    raise StalePlan("reset confirmation no longer applies")
                stopped()
                require_startup_clear(root)
                if preview(root, confirmed.scope, confirmed.mode) != confirmed:
                    raise StalePlan("reset target changed")
            revalidate()
            yield revalidate
