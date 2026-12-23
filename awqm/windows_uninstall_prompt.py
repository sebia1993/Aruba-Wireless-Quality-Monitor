"""Interactive current-user B/C confirmation seam; not a launcher/CLI route."""
from enum import Enum
import sys

from .collection_owner import CollectionBusy
from .uninstall_scope import ScopeUnsafe
from .windows_uninstall_reset import Choice, StalePlan, WindowsUninstallReset


class Outcome(Enum):
    PROGRAM_ONLY = "program_only"
    VERIFIED_COMPLETE = "verified_complete"
    CANCELLED = "cancelled"
    BLOCKED = "blocked"
    NOT_AVAILABLE = "not_available"
    REVIEW_REJECTED = "review_rejected"


def _interactive_token(*, service=False):
    if sys.platform != "win32":
        return False
    try:
        import pywintypes
        import win32api
        import win32con
        import win32security
        import win32ts

        from .windows_uninstall_transport import _query_process_token
        # Reject Session 0 and wrong elevation for the exact scope;
        # the same explicit handle Close path is used by the transport.
        _,session,elevated=_query_process_token(win32api.GetCurrentProcess())
        if type(service) is not bool or elevated is not service or session<=0:
            return False
        if service:
            from .windows_update import require_admin
            require_admin()
        try:
            thread = win32security.OpenThreadToken(win32api.GetCurrentThread(), win32con.TOKEN_QUERY, True)
        except pywintypes.error as exc:
            if exc.winerror != 1008:  # ERROR_NO_TOKEN, the ordinary non-impersonating case.
                return False
        else:
            thread.Close()
            return False
        session_state = win32ts.WTSQuerySessionInformation(
            win32ts.WTS_CURRENT_SERVER_HANDLE, win32ts.WTS_CURRENT_SESSION, win32ts.WTSConnectState)
        return session_state == win32ts.WTSActive
    except Exception:
        return False


def _interactive_standard_token():
    return _interactive_token()


def _interactive_service_admin_token():
    return _interactive_token(service=True)


def _ask(title, message):
    import win32con
    import win32gui

    # Cancel is the default and appears when pressing Esc or closing the dialog.
    # Only an explicit IDYES grants one operation.
    return win32gui.MessageBox(0, message, title,
        win32con.MB_YESNOCANCEL | win32con.MB_DEFBUTTON3 | win32con.MB_ICONWARNING) == win32con.IDYES


def _confirmation(choice, review):
    history = choice is Choice.B
    title = "수집 이력 삭제 후 제거" if history else "모든 데이터 삭제 후 제거"
    mixed = ("\n공유 데이터베이스 일부 기록을 정리합니다. 아래 용량은 이 기록의 크기를 포함하지 않습니다."
             if review.mixed_database_count else "")
    note = ("기존 백업에 과거 이력이 포함될 수 있습니다."
            if history else "선택한 범위의 AWQM 데이터를 제거합니다. 되돌릴 수 없습니다.")
    return title, (
        f"현재 사용자 데이터 폴더: {review.root}\n"
        f"삭제 대상 파일: {review.file_count}개 / 예정 용량: {review.reclaim_bytes:,}바이트"
        f"{mixed}\n분류하지 못한 항목 {review.unclassified_count}개는 제거하지 않습니다.\n"
        f"유지: {', '.join(review.retain)}\n\n{note}\n\n계속할까요?"
    )


def confirm_and_run(choice, *, transport=None):
    """Run only an interactive, exact confirmed Desktop transaction.

    A caller must already be the trusted installed-user UI. It must not
    continue program removal unless the exact result is VERIFIED_COMPLETE.
    This seam is deliberately not exposed via a command-line argument.
    """
    revoked=False
    def authority():
        nonlocal revoked
        if revoked:
            return False
        try:
            allowed=(_interactive_standard_token() and callable(transport)
                     and transport() is True)
        except Exception:
            allowed=False
        if not allowed:
            revoked=True
        return allowed
    if type(choice) is not Choice or choice not in (Choice.B, Choice.C) or not authority():
        return Outcome.NOT_AVAILABLE
    session = WindowsUninstallReset(authority=authority)
    try:
        try:
            review = session.preview(choice)
        except (StalePlan, ScopeUnsafe, CollectionBusy, OSError):
            # A distinct bounded status lets the installer tell the user
            # review failed BEFORE the final confirmation or any mutation.
            return Outcome.REVIEW_REJECTED
        if _ask(*_confirmation(choice, review)) is not True:
            return Outcome.CANCELLED
        if not authority():
            return Outcome.BLOCKED
        result = session.execute(review, choice=choice, approved=True)
        return Outcome.VERIFIED_COMPLETE if result == "completed" and authority() else Outcome.BLOCKED
    except (StalePlan, ScopeUnsafe, CollectionBusy, OSError):
        return Outcome.BLOCKED
    finally:
        session.cancel()



def run_held_uninstall_review(select_choice):
    """Candidate orchestration for one current-user native selector lifetime.

    The eventual packaged entry must supply its own trusted local selector;
    neither arbitrary caller data nor a prior attestation exit code is consent.
    This seam is not connected to a launcher or Inno removal decision.
    """
    from .windows_uninstall_transport import hold_verified_uninstall_review
    if not callable(select_choice) or not _interactive_standard_token():
        return Outcome.NOT_AVAILABLE
    try:
        with hold_verified_uninstall_review() as held:
            if held() is not True:
                return Outcome.BLOCKED
            choice=select_choice()
            if type(choice) is not Choice:
                return Outcome.CANCELLED
            if held() is not True or not _interactive_standard_token():
                return Outcome.BLOCKED
            if choice is Choice.A:
                return Outcome.PROGRAM_ONLY
            result=confirm_and_run(choice,transport=held)
            if result is Outcome.VERIFIED_COMPLETE and held() is not True:
                return Outcome.BLOCKED
            return result
    except (ValueError,ScopeUnsafe,CollectionBusy,OSError):
        return Outcome.BLOCKED
