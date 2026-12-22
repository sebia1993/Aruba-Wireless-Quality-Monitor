"""Memory-only Desktop reset handoff after explicit, fully drained app exit."""
from dataclasses import dataclass, field
from threading import Lock
from time import monotonic

from .data_reset import Mode, ResetPlan, StalePlan
from .collection_owner import CollectionBusy
from .data_reset_fence import RecoveryRequired
from .windows_security import current_sid

RESET_CONFIRMATION = {Mode.HISTORY: "수집 이력 초기화", Mode.FULL: "전체 초기화"}
_HANDOFF_LIFETIME = 180
# Keep the shipped route fail-closed until the exact hosted NTFS candidate
# verifies both backed dispositions and the post-drain handoff.
BACKED_RESET_NATIVE_QUALIFIED = False


def validate_reset_plan_support(plan, *, backup):
    """Reject unsupported backup and unhandled FULL targets before issuing reset work."""
    from .windows_full_reset import _full_reset_sources
    from .windows_history_purge import history_purge_paths
    from .data_reset_stage import _STAGES
    if type(plan) is not ResetPlan or plan.scope != "desktop" or type(backup) is not bool:
        raise RecoveryRequired()
    if backup:
        from .windows_reset_backup import _approved_sources
        _approved_sources(plan)
        return
    if plan.mode is Mode.FULL:
        _full_reset_sources(plan, backup=False)
    elif plan.mode is Mode.HISTORY:
        paths = history_purge_paths(plan)
        mixed = plan.mixed_databases
        if (type(mixed) is not tuple or any(name not in _STAGES for name in mixed)
                or len(mixed) != len(set(mixed)) or not (paths or mixed)):
            raise RecoveryRequired()
    else:
        raise RecoveryRequired()


@dataclass(frozen=True, slots=True, repr=False)
class _Ticket:
    plan: ResetPlan
    sid: str
    deadline: float
    session: str = field(repr=False)
    receipt: str = field(repr=False)
    backup_evidence: object = field(default=None,repr=False)


class DesktopResetHandoff:
    """One ticket, no persistent authorization, no user-supplied filesystem path."""
    def __init__(self, *, clock=monotonic, backed_enabled=BACKED_RESET_NATIVE_QUALIFIED):
        self._lock = Lock()
        self._clock = clock
        self._ticket = None
        self._explicit_exit = False
        self._running = False
        self._backed_enabled = backed_enabled is True

    @property
    def backed_enabled(self):
        return self._backed_enabled

    def queue(self, plan, *, session, receipt, backup_evidence=None):
        backed = backup_evidence is not None
        if backed and not self._backed_enabled:
            return False
        validate_reset_plan_support(plan, backup=backed)
        sid = current_sid()
        if backed:
            from .windows_reset_backup import WindowsResetBackupReceipt, WindowsResetBackupReview
            if (type(backup_evidence) is not WindowsResetBackupReceipt
                    or type(backup_evidence.review) is not WindowsResetBackupReview
                    or backup_evidence.review.owner != sid or backup_evidence.review.plan_signature != plan.signature):
                return False
        if (type(sid) is not str or not sid or type(session) is not str or not session
                or type(receipt) is not str or len(receipt) != 32):
            return False
        with self._lock:
            now = self._clock()
            if self._explicit_exit or self._running or (self._ticket and self._ticket.deadline > now):
                return False
            self._ticket = _Ticket(plan, sid, now + _HANDOFF_LIFETIME, session, receipt,backup_evidence)
            return True

    def cancel(self, *, session, receipt):
        with self._lock:
            ticket = self._ticket
            if (self._explicit_exit or ticket is None or ticket.deadline <= self._clock()
                    or ticket.session != session or ticket.receipt != receipt):
                return False
            self._ticket = None
            return True

    def explicit_exit(self):
        with self._lock:
            self._explicit_exit = True

    def abandon(self):
        with self._lock:
            self._ticket = None

    def needs_drained_exit(self):
        with self._lock:
            return bool(self._explicit_exit and self._ticket)

    def finish(self, *, drained):
        with self._lock:
            ticket, self._ticket = self._ticket, None
            if ticket is None:
                return None
            if (drained is not True or not self._explicit_exit or self._running
                    or ticket.deadline <= self._clock() or current_sid() != ticket.sid):
                return "not_started"
            self._running = True
        active = True
        def authorized():
            return active and current_sid() == ticket.sid
        try:
            if ticket.backup_evidence is not None:
                if not self._backed_enabled:
                    return "not_started"
                if ticket.plan.mode is Mode.HISTORY:
                    from .windows_history_reset import run_windows_desktop_backed_history_reset as run
                else:
                    from .windows_full_reset import run_windows_desktop_backed_full_reset as run
                return "completed" if run(ticket.plan,ticket.backup_evidence,
                                          authorized=authorized).status == "completed" else "unconfirmed"
            if ticket.plan.mode is Mode.HISTORY:
                from .windows_history_reset import run_windows_desktop_history_reset as run
            else:
                from .windows_full_reset import run_windows_desktop_full_reset as run
            return "completed" if run(ticket.plan, backup=False,
                                      authorized=authorized).status == "completed" else "unconfirmed"
        except (StalePlan, CollectionBusy):
            return "not_started"
        finally:
            active = False
            with self._lock:
                self._running = False
