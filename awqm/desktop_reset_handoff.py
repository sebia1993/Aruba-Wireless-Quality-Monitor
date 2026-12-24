"""Memory-only Desktop reset handoff after explicit, fully drained app exit."""
from dataclasses import dataclass, field
from threading import Lock
from time import monotonic

from .data_reset import Mode, ResetPlan, StalePlan, preview
from .collection_owner import CollectionBusy
from .control_ledger import ControlRestoreBlocked
from .data_reset_fence import RecoveryRequired, ResetAdmissionFailure, require_startup_clear
from .windows_security import current_sid

RESET_CONFIRMATION = {Mode.HISTORY: "수집 이력 초기화", Mode.FULL: "전체 초기화"}
_HANDOFF_LIFETIME = 180
# Keep the shipped route fail-closed until the exact hosted NTFS candidate
# verifies both backed dispositions and the post-drain handoff.
BACKED_RESET_NATIVE_QUALIFIED = False
# Fresh partial V3 handoff qualified through actual installed standard-user
# HISTORY and FULL with separate consent, cancellation, and external readback.
PARTIAL_RESET_NATIVE_QUALIFIED = True
# Interrupted startup is separately qualified by real native messages and
# NTFS disarm/rollback/terminal/closeout, plus installed process recovery.
PARTIAL_RESET_RECOVERY_NATIVE_QUALIFIED = True


def validate_reset_plan_support(plan, *, backup, partial=False):
    """Reject unsupported backup and unhandled FULL targets before issuing reset work."""
    from .windows_full_reset import _full_reset_sources
    from .windows_history_purge import history_purge_paths
    from .data_reset_stage import _STAGES
    if type(plan) is not ResetPlan or plan.scope != "desktop" or type(backup) is not bool or type(partial) is not bool or partial and not backup:
        raise RecoveryRequired()
    if backup:
        from .windows_reset_backup import _approved_sources
        if partial:
            from .reset_backup_logical import review_reset_backup_coverage
            _approved_sources(plan,partial_coverage=review_reset_backup_coverage(plan))
            validate_reset_plan_support(plan,backup=False)
        else:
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
    partial_preparation: object = field(default=None,repr=False)


class DesktopResetHandoff:
    """One ticket, no persistent authorization, no user-supplied filesystem path."""
    def __init__(self, *, clock=monotonic, backed_enabled=BACKED_RESET_NATIVE_QUALIFIED, partial_enabled=PARTIAL_RESET_NATIVE_QUALIFIED):
        self._lock = Lock()
        self._clock = clock
        self._ticket = None
        self._explicit_exit = False
        self._running = False
        self._backed_enabled = backed_enabled is True
        self._partial_enabled = partial_enabled is True

    @property
    def backed_enabled(self):
        return self._backed_enabled

    def pending(self):
        with self._lock:
            return bool(self._running or self._ticket and self._ticket.deadline>self._clock())

    @property
    def partial_enabled(self):
        return self._partial_enabled

    def queue(self, plan, *, session, receipt, backup_evidence=None, partial_preparation=None, partial_job=None):
        from .reset_storage_scope import default_reset_storage_scope
        if type(plan) is not ResetPlan or not default_reset_storage_scope(plan.root):
            return False
        backed = backup_evidence is not None
        partial = partial_preparation is not None
        if backed and partial or backed and not self._backed_enabled or partial and not self._partial_enabled or not partial and partial_job is not None:
            return False
        validate_reset_plan_support(plan,backup=backed or partial,**({"partial":True} if partial else {}))
        sid = current_sid()
        if partial:
            from .windows_partial_reset_seal import PartialResetPreparation,PartialResetConsent,bind_partial_reset_consent
            from .windows_reset_backup import WindowsResetBackupReceipt,WindowsResetBackupReview
            from .reset_backup_logical import review_reset_backup_coverage
            if (type(partial_preparation) is not PartialResetPreparation
                    or type(partial_preparation.approval) is not PartialResetConsent
                    or type(partial_preparation.receipt) is not WindowsResetBackupReceipt
                    or type(partial_preparation.receipt.review) is not WindowsResetBackupReview
                    or partial_preparation.receipt.review.owner!=sid
                    or partial_preparation.receipt.review.plan_signature!=plan.signature
                    or partial_preparation.receipt.review.partial_coverage!=review_reset_backup_coverage(plan)
                    or partial_preparation.approval!=bind_partial_reset_consent(plan,partial_preparation.receipt,
                        owner_session=session,reset_receipt=receipt,job=partial_job,
                        partial_acknowledged=True,final_confirmed=True)):
                return False
        if backed:
            from .windows_reset_backup import WindowsResetBackupReceipt, WindowsResetBackupReview
            if (type(backup_evidence) is not WindowsResetBackupReceipt
                    or type(backup_evidence.review) is not WindowsResetBackupReview
                    or backup_evidence.review.partial_coverage is not None
                    or backup_evidence.review.owner != sid or backup_evidence.review.plan_signature != plan.signature):
                return False
        if (type(sid) is not str or not sid or type(session) is not str or not session
                or type(receipt) is not str or len(receipt) != 32):
            return False
        with self._lock:
            now = self._clock()
            if self._explicit_exit or self._running or (self._ticket and self._ticket.deadline > now):
                return False
            self._ticket = _Ticket(plan, sid, now + _HANDOFF_LIFETIME, session, receipt,backup_evidence,partial_preparation)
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

    def finish(self, *, drained, reconfirm=None):
        with self._lock:
            ticket, self._ticket = self._ticket, None
            if ticket is None:
                return None
            if (drained is not True or not self._explicit_exit or self._running
                    or ticket.deadline <= self._clock() or current_sid() != ticket.sid):
                return "not_started"
            self._running = True
        from .reset_storage_scope import default_reset_storage_scope
        active = True
        def authorized():
            return active and current_sid() == ticket.sid and default_reset_storage_scope(ticket.plan.root)
        try:
            if not authorized():return "not_started"
            if ticket.partial_preparation is not None:
                if not self._partial_enabled:
                    return "not_started"
                # The drained candidate reopens held native original custody
                # and selected backup evidence; never reinterpret it as V1.
                from .windows_partial_reset_coordinator import run_partial_reset_candidate
                return "completed" if run_partial_reset_candidate(ticket.plan,ticket.partial_preparation,
                    authorized=authorized).status=="completed" else "unconfirmed"
            if ticket.backup_evidence is not None:
                if not self._backed_enabled:
                    return "not_started"
                if ticket.plan.mode is Mode.HISTORY:
                    from .windows_history_reset import run_windows_desktop_backed_history_reset as run
                else:
                    from .windows_full_reset import run_windows_desktop_backed_full_reset as run
                return "completed" if run(ticket.plan,ticket.backup_evidence,
                                          authorized=authorized).status == "completed" else "unconfirmed"
            # Shutdown may flush SQLite or retire WAL sidecars. The old
            # consent cannot authorize a different inventory. At most one
            # native re-review; no marker may exist during a fresh review.
            plan=ticket.plan
            reviewed_again=False
            guard_failed=False
            if plan.mode is Mode.HISTORY:
                from .windows_history_reset import run_windows_desktop_history_reset as run
            else:
                from .windows_full_reset import run_windows_desktop_full_reset as run
            for _ in range(2):
                require_startup_clear(plan.root)
                current=preview(plan.root,plan.scope,plan.mode)
                if current!=plan:
                    if reviewed_again or not callable(reconfirm):
                        return "not_started"
                    from .data_reset_quiescence import _native_scope_root, _desktop_scm_state
                    def current_owner():
                        return (authorized() and _native_scope_root("desktop")==plan.root
                                and _desktop_scm_state() in ("stopped","missing"))
                    if not current_owner():
                        return "not_started"
                    try:
                        validate_reset_plan_support(current,backup=False)
                    except RecoveryRequired:
                        return "not_started"
                    deadline=self._clock()+_HANDOFF_LIFETIME
                    reviewed_again=True
                    if reconfirm(plan,current) is not True or self._clock()>=deadline or not current_owner():
                        return "not_started"
                    require_startup_clear(plan.root)
                    if preview(plan.root,plan.scope,plan.mode)!=current:
                        return "not_started"
                    plan=current
                elif guard_failed:
                    # The guard reported changed data that cannot be
                    # independently identified outside it; never blindly repeat.
                    return "not_started"
                try:
                    return "completed" if run(plan,backup=False,
                                              authorized=authorized).status=="completed" else "unconfirmed"
                except ResetAdmissionFailure as exc:
                    # Only these exact pre-marker categories allow another
                    # review, and only if the prior consent is visibly stale.
                    if exc.diagnostic not in ("guard_acquire.stale_inventory",
                                              "guard_revalidate.stale_inventory"):
                        raise
                    require_startup_clear(plan.root)
                    if reviewed_again:
                        return "not_started"
                    guard_failed=True
            return "not_started"
        except ControlRestoreBlocked:
            # If the marker was already installed, recovery stays fenced;
            # never imply there was no mutation. Otherwise a normal clean
            # shutdown/checkpoint and a new preview are required.
            require_startup_clear(ticket.plan.root)
            return "control_pending"
        except (StalePlan, CollectionBusy):
            return "not_started"
        finally:
            active = False
            with self._lock:
                self._running = False
