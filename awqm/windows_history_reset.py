"""Owner-approved common Windows Desktop HISTORY backend (not a route).

Each native operation reacquires the established owner/SCM/control gates.
Between operations the exact pending marker fences collection and startup.
No real-device or process control is performed. FULL, Service, uninstall
entrypoints and requested backups are deliberately outside this backend.
"""
from dataclasses import dataclass,field

from . import data_reset_quiescence as native
from .data_reset import Mode,ResetPlan
from .data_reset_fence import RecoveryRequired
from .data_reset_journal import PendingReset
from .windows_reset_prepare import prepare_windows_desktop_mixed_stage
from .windows_history_purge import history_purge_paths


@dataclass(frozen=True,slots=True)
class WindowsHistoryResetCompletion:
    intent: PendingReset=field(repr=False)
    disposition: str
    status: str


class WindowsHistoryResetInterrupted(RecoveryRequired):
    """Resume information is an advisory checkpoint, never proof of consent."""

    def __init__(self,intent,phase):
        super().__init__()
        self.intent=intent
        self.phase=phase


def _admit(confirmed,authorized):
    if (type(confirmed) is not ResetPlan or confirmed.scope!="desktop"
            or confirmed.mode is not Mode.HISTORY or not callable(authorized)
            or authorized() is not True):
        raise RecoveryRequired()
    return len(history_purge_paths(confirmed)),len(confirmed.mixed_databases)


def _bounded_phases(step,count,final):
    for _ in range(count+1):
        if step()==final:
            return
    raise RecoveryRequired()


def _bounded_cleanup(step,count):
    for _ in range(count+1):
        if step() is None:
            return
    raise RecoveryRequired()


def _sealed_transfers(confirmed,intent,disposition,authorized,history,mixed):
    rollback=disposition=="rollback"
    if history:
        _bounded_phases(lambda: native.advance_windows_desktop_history_custody(
            confirmed,intent,rollback=rollback,authorized=authorized),
            history,("untouched" if rollback else "held",)*history)
    if mixed:
        _bounded_phases(lambda: native.advance_windows_desktop_mixed_recovery(
            confirmed,intent,rollback=rollback,authorized=authorized),
            2*mixed,("untouched" if rollback else "replacement_present",)*mixed)
    native.persist_windows_desktop_terminal(confirmed,intent,disposition=disposition,authorized=authorized)


def _cleanup(confirmed,intent,disposition,authorized,history,mixed):
    keys=dict(disposition=disposition,authorized=authorized)
    files=history+mixed if disposition=="commit" else mixed
    directories=int(bool(history))+2*int(bool(mixed))
    if directories:
        # After all files are gone one or more private directories can already
        # be retired. Use the exact directory planner first, so a resumed
        # prefix is not confused with the earlier all-directories-present
        # phase. Only its validated 'files remain' result permits a file step.
        # The read-only probe reconstructs valid terminal evidence again;
        # no error authorizes guessing that a file or directory was removed.
        if native.classify_windows_desktop_terminal_cleanup(confirmed,intent,**keys)=="files":
            _bounded_cleanup(lambda: native.advance_windows_desktop_terminal_cleanup(
                confirmed,intent,**keys),files)
        _bounded_cleanup(lambda: native.advance_windows_desktop_terminal_directory_cleanup(
            confirmed,intent,**keys),directories)
    native.persist_windows_desktop_terminal_closeout(confirmed,intent,**keys)


def resume_windows_desktop_history_reset(confirmed,intent,*,phase,disposition,authorized):
    return _resume_history(confirmed,intent,phase=phase,disposition=disposition,authorized=authorized,backed=False)


def resume_windows_desktop_backed_history_reset(confirmed,intent,*,phase,disposition,authorized):
    if getattr(intent,"partial_backup",False) is True:raise RecoveryRequired()
    return _resume_history(confirmed,intent,phase=phase,disposition=disposition,authorized=authorized,backed=True)


def _resume_history(confirmed,intent,*,phase,disposition,authorized,backed):
    """Resume one exact evidenced phase from the reviewed original plan.

    'sealed' requires every original move receipt; 'terminal' requires its
    durable terminal seal; 'closeout' requires the derived closeout. An
    interrupted unsealed preparation is intentionally not adopted or retried.
    """
    history,mixed=_admit(confirmed,authorized)
    if (not history+mixed or type(intent) is not PendingReset or intent.backup is not backed or backed and mixed and not intent.partial_backup
            or phase not in ("sealed","terminal","closeout")
            or disposition not in ("commit","rollback")):
        raise RecoveryRequired()
    keys=dict(disposition=disposition,authorized=authorized)
    try:
        if phase=="sealed":
            _sealed_transfers(confirmed,intent,disposition,authorized,history,mixed)
            phase="terminal"
        if phase=="terminal":
            _cleanup(confirmed,intent,disposition,authorized,history,mixed)
            phase="closeout"
        finish=lambda: native.finish_windows_desktop_terminal_closeout(confirmed,intent,**keys)
        # If the marker was already retired, the final replay may succeed
        # without re-entering the earlier gate (which requires a live marker).
        if native.windows_closeout_marker_present(confirmed,intent):
            proofs=2*int(bool(history))+int(bool(mixed))+1
            _bounded_cleanup(lambda: native.advance_windows_desktop_terminal_control_cleanup(
                confirmed,intent,**keys),proofs)
        return WindowsHistoryResetCompletion(intent,disposition,finish())
    except RecoveryRequired as exc:
        raise WindowsHistoryResetInterrupted(intent,phase) from exc


def run_windows_desktop_history_reset(confirmed,*,backup,authorized):
    """Execute a newly approved transaction. No backup capability is implied."""
    if type(backup) is not bool or backup:
        raise RecoveryRequired()
    history,mixed=_admit(confirmed,authorized)
    if not history+mixed:
        raise RecoveryRequired()
    intent=native.prepare_windows_desktop_reset_intent(confirmed,backup=False,authorized=authorized)
    try:
        if mixed:
            stage=prepare_windows_desktop_mixed_stage(confirmed,intent,authorized=authorized)
            manifest=native.persist_windows_desktop_mixed_manifest(
                confirmed,intent,stage_identity=stage.stage_identity,holding_identity=stage.holding_identity,
                data_identity=stage.data_identity,expected_stage=stage.expected_stage,authorized=authorized)
            if manifest.records!=stage.rows:
                raise RecoveryRequired()
        if history:
            native.persist_windows_desktop_history_purge(confirmed,intent,authorized=authorized)
            native.prepare_windows_desktop_history_custody(confirmed,intent,authorized=authorized)
    except RecoveryRequired as exc:
        raise WindowsHistoryResetInterrupted(intent,"unsealed") from exc
    return resume_windows_desktop_history_reset(
        confirmed,intent,phase="sealed",disposition="commit",authorized=authorized)


def prepare_windows_desktop_backed_history_custody(confirmed,receipt,*,authorized):
    """Private preparation only; no original move or destructive dispatch."""
    from .windows_reset_backup_seal import prepare_windows_backup_bound_reset_intent

    history,mixed = _admit(confirmed,authorized)
    if not history or mixed:
        raise RecoveryRequired()
    intent = prepare_windows_backup_bound_reset_intent(confirmed,receipt,authorized=authorized)
    try:
        native.persist_windows_desktop_history_purge(confirmed,intent,authorized=authorized)
        native.prepare_windows_desktop_history_custody(confirmed,intent,authorized=authorized)
    except RecoveryRequired as exc:
        raise WindowsHistoryResetInterrupted(intent,"unsealed") from exc
    return intent


def run_windows_desktop_backed_history_reset(confirmed,receipt,*,authorized):
    """Initial authorized backed operation, distinct from restart discovery."""
    intent = prepare_windows_desktop_backed_history_custody(confirmed,receipt,authorized=authorized)
    return resume_windows_desktop_backed_history_reset(confirmed,intent,phase="sealed",
                                                        disposition="commit",authorized=authorized)
