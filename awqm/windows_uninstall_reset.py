"""Uninstaller's in-process current-user B/C handoff; no path or CLI contract."""
from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path
from threading import Lock
from time import monotonic

from .data_reset import Mode, StalePlan, preview
from .data_reset_quiescence import _desktop_scm_state, _is_windows, _native_scope_root
from .desktop_reset_handoff import validate_reset_plan_support
from .windows_full_reset import run_windows_desktop_full_reset
from .windows_history_reset import run_windows_desktop_history_reset
from .windows_security import current_sid


class Choice(Enum):
    A = "program_only"
    B = "program_and_history"
    C = "program_and_data"


_MODES = {Choice.B: Mode.HISTORY, Choice.C: Mode.FULL}
_LIFETIME = 180


@dataclass(frozen=True, slots=True)
class UninstallReview:
    root: Path = field(repr=False)
    choice: Choice
    file_count: int
    mixed_database_count: int
    reclaim_bytes: int
    unclassified_count: int
    retain: tuple[str, ...]


@dataclass(frozen=True, slots=True, repr=False)
class _Approval:
    review: UninstallReview
    sid: str = field(repr=False)
    plan: object = field(repr=False)
    expires: float


def _current_scope():
    if not _is_windows():
        raise StalePlan("current Windows user uninstall required")
    try:
        # Never delete data on a PC with an existing or unverifiable legacy registration.
        if _desktop_scm_state() != "missing":
            raise StalePlan("AWQM service registration persists or is unknown")
        sid = current_sid()
        if type(sid) is not str or not sid:
            raise StalePlan("current Windows owner cannot be verified")
        return sid, _native_scope_root("desktop")
    except Exception as exc:
        if isinstance(exc, StalePlan):
            raise
        raise StalePlan("current Windows uninstall scope cannot be verified") from None


class WindowsUninstallReset:
    """A trusted local uninstall UI owns this object and its one-use review.

    The caller must render the review and obtain an explicit positive choice;
    call before removing program files so failure can retain recovery.
    This object does not stop any program/service or remove program binaries.
    """
    def __init__(self, *, clock=monotonic, authority=None):
        self._clock = clock
        self._authority=authority
        self._authority_revoked=False
        self._lock = Lock()
        self._pending = None
        self._running = False

    def _transport_live(self):
        if self._authority_revoked:
            return False
        try:
            allowed=callable(self._authority) and self._authority() is True
        except Exception:
            allowed=False
        if not allowed:
            self._authority_revoked=True
        return allowed

    def preview(self, choice):
        with self._lock:
            self._pending = None
            if not self._transport_live() or self._running or type(choice) is not Choice or choice not in _MODES:
                raise StalePlan("data removal was not selected")
            sid, root = _current_scope()
            plan = preview(root, "desktop", _MODES[choice])
            validate_reset_plan_support(plan, backup=False)
            if not self._transport_live() or _current_scope() != (sid, root):
                raise StalePlan("uninstall scope changed during review")
            summary = plan.public()
            review = UninstallReview(plan.root, choice, summary["file_count"], summary["mixed_database_count"],
                                     summary["reclaim_bytes"], summary["unclassified_count"],
                                     summary["retain"])
            self._pending = _Approval(review, sid, plan, self._clock() + _LIFETIME)
            return review

    def cancel(self):
        with self._lock:
            self._pending = None

    def execute(self, review, *, choice, approved):
        with self._lock:
            ticket = self._pending
            if (not self._transport_live() or self._running or approved is not True or ticket is None or ticket.review is not review
                    or ticket.review.choice is not choice or ticket.expires <= self._clock()):
                raise StalePlan("uninstall data confirmation no longer applies")
            plan = ticket.plan
            if (_current_scope() != (ticket.sid, plan.root)
                    or preview(plan.root, "desktop", plan.mode) != plan):
                raise StalePlan("uninstall reviewed scope changed")
            self._pending = None
            self._running = True

        active = True

        def authorized():
            if not active or not self._transport_live():
                return False
            try:
                return _current_scope() == (ticket.sid, plan.root)
            except StalePlan:
                return False

        try:
            runner = (run_windows_desktop_history_reset if plan.mode is Mode.HISTORY
                      else run_windows_desktop_full_reset)
            result = runner(plan, backup=False, authorized=authorized)
            return "completed" if result.status == "completed" and authorized() else "unconfirmed"
        finally:
            active = False
            with self._lock:
                self._running = False
