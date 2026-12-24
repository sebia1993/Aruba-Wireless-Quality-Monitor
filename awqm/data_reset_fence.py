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


_RESET_ADMISSION_STAGES = frozenset((
    "capture_root", "capture_parent", "capture_file", "capture_identity",
    "capture_read", "capture_revalidate", "prepare_root", "prepare_plan", "prepare_marker",
    "guard_acquire", "guard_owner", "guard_revalidate", "guard_release",
))
_RESET_ADMISSION_CAUSES = {
    2: "missing", 3: "missing", 5: "access_denied", 32: "sharing",
    33: "sharing", 80: "already_exists", 183: "already_exists",
}


_RESET_ATTESTATION_CAUSES = {
    "unexpected reset stage owner": "acl_owner",
    "unexpected reset stage ACL grant": "acl_grant",
    "null reset stage DACL": "acl_null",
    "unverified reset stage ACL entry": "acl_shape",
    "reset stage DACL must be protected": "acl_unprotected",
    "unexpected reset stage object": "object_identity",
    "unverified reset stage identity fields": "metadata_fields",
    "unverified reset stage handle information": "metadata_shape",
    "unverified reset staging path or volume": "path_volume",
}
_RESET_TARGET_GROUPS = frozenset(("root", "config", "control", "data", "logs", "secrets", "backup"))


class ResetAdmissionFailure(RecoveryRequired):
    """Pre-commit failure with a fixed categorical, non-sensitive support code."""

    def __init__(self, stage, cause, *, target_group=None):
        super().__init__()
        if (stage not in _RESET_ADMISSION_STAGES
                or cause not in {*_RESET_ADMISSION_CAUSES.values(), *_RESET_ATTESTATION_CAUSES.values(),
                                 "attestation", "stale_inventory", "stale_scope", "stale_confirmation"}
                or (target_group is not None and
                    (stage!="capture_file" or target_group not in _RESET_TARGET_GROUPS))):
            raise ValueError("invalid reset admission diagnostic")
        self.diagnostic = f"{stage}.{cause}" + (f".{target_group}" if target_group else "")

    def __str__(self):
        return f"{super().__str__()}\n[AWQM reset: {self.diagnostic}]"


@contextmanager
def classify_reset_admission(stage, *, target_group=None):
    """Classify only bounded native/review errors without exposing messages or paths."""
    from .data_reset import StalePlan

    if (stage not in _RESET_ADMISSION_STAGES or (target_group is not None and
            (stage!="capture_file" or target_group not in _RESET_TARGET_GROUPS))):
        raise ValueError("invalid reset admission stage")
    try:
        yield
    except (StalePlan, ResetAdmissionFailure):
        raise
    except Exception as exc:
        code = getattr(exc, "winerror", None)
        if type(code) is not int and not isinstance(exc, (ValueError, OSError)):
            raise
        cause = _RESET_ADMISSION_CAUSES.get(code, "attestation")
        if cause == "attestation" and type(exc) is ValueError:
            cause = _RESET_ATTESTATION_CAUSES.get(str(exc), "attestation")
        raise ResetAdmissionFailure(stage, cause, target_group=target_group) from None


# Caption-only support IDs let support distinguish a native recovery gate from
# an OS dialog that has no readable body, without recording any native strings.
_RESET_SUPPORT_MODULES = {
    "awqm.data_reset_fence": "fence",
    "awqm.data_reset_journal": "journal",
    "awqm.data_reset_quiescence": "guard",
    "awqm.windows_full_reset": "full",
    "awqm.windows_history_reset": "history",
    "awqm.windows_reset_plan": "plan",
    "awqm.windows_reset_terminal": "terminal",
    "awqm.windows_security": "native",
    "awqm.desktop_reset_handoff": "handoff",
}


def reset_failure_dialog_title(error):
    """Return the deepest bounded product support location, never a path or error text."""
    if not isinstance(error, RecoveryRequired):
        return "AWQM 초기화"
    selected = None
    category = None
    visited = set()
    # A valid RecoveryRequired may wrap the exact failing native step in
    # an orchestration interruption. Follow explicit causes only; never
    # print messages, arguments, filenames, or suppressed contexts.
    for _ in range(8):
        if id(error) in visited:
            break
        visited.add(id(error))
        frame = error.__traceback__
        for _ in range(64):
            if frame is None:
                break
            label = _RESET_SUPPORT_MODULES.get(frame.tb_frame.f_globals.get("__name__"))
            if label is not None and 0 < frame.tb_lineno < 10_000:
                selected = f"{label}:{frame.tb_lineno}"
            frame = frame.tb_next
        # Fixed categorical Win32 errors and the uint32 returned by our
        # exact held rename operation are not file/owner information.
        winerror = getattr(error, "winerror", None)
        native_status = getattr(error, "reset_native_status", None)
        if type(winerror) is int and winerror in _RESET_ADMISSION_CAUSES:
            category = _RESET_ADMISSION_CAUSES[winerror]
        if type(native_status) is int and 0 < native_status < 2**32:
            category = f"ntstatus-{native_status:08x}"
        acl_kind=getattr(error,"reset_acl_kind",None)
        acl_flags=getattr(error,"reset_acl_flags",None)
        acl_scope=getattr(error,"reset_acl_scope",None)
        acl_location=getattr(error,"reset_acl_location","unknown")
        if (acl_kind in ("owner_rights","creator_owner","everyone","builtin_users",
                         "authenticated_users","application_packages","other")
                and type(acl_flags) is int and 0<=acl_flags<=255
                and acl_scope in ("protected","existing")
                and acl_location in ("held_file","held_dir","proof","live","unknown")):
            category=f"acl-{acl_kind}-{acl_flags:02x}-{acl_scope}-{acl_location}"
        cause = error.__cause__
        if not isinstance(cause, (RecoveryRequired, OSError, ValueError)) and type(getattr(cause, "winerror", None)) is not int:
            break
        error = cause
    return f"AWQM 초기화 [{selected}{':' + category if category else ''}]" if selected else "AWQM 초기화"
