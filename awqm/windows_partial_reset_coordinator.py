"""Private V3 native qualification coordinator; no Desktop/HTTP/startup route.

The committed deletion plan is complete and independent of external backup
coverage. Existing low-level native held-handle moves are used only after
their original custody is matched to the V3 all-original seal.
"""
from .data_reset import Mode,ResetPlan
from .data_reset_fence import RecoveryRequired
from .data_reset_journal import PendingReset,_decode_bound,_root
from .windows_partial_reset_prearm import arm_partial_reset_candidate
from .windows_reset_plan import _plan_leaf,decode_windows_reset_plan
from .windows_reset_backup import _native_errors


class PartialResetInterrupted(RecoveryRequired):
    def __init__(self,intent,phase):
        super().__init__()
        self.intent,self.phase=intent,phase


def _admit(plan,intent,authorized):
    if (type(plan) is not ResetPlan or plan.scope!="desktop" or type(intent) is not PendingReset
            or intent.partial_backup is not True or intent.native is not True or intent.backup is not True
            or intent.scope!=plan.scope or intent.mode!=plan.mode or intent.plan_signature!=plan.signature
            or intent.target_count!=len(plan.purge_files)+len(plan.mixed_databases)
            or not callable(authorized) or authorized() is not True):
        raise RecoveryRequired()


def prepare_partial_reset_custody_candidate(plan,intent,*,authorized):
    from . import data_reset_quiescence as native
    from .windows_reset_prepare import prepare_windows_desktop_mixed_stage
    from .windows_full_reset import persist_windows_desktop_full_custody
    _admit(plan,intent,authorized)
    if plan.mode is Mode.FULL:
        persist_windows_desktop_full_custody(plan,intent,authorized=authorized)
    elif plan.mode is Mode.HISTORY:
        if plan.mixed_databases:
            stage=prepare_windows_desktop_mixed_stage(plan,intent,authorized=authorized)
            manifest=native.persist_windows_desktop_mixed_manifest(plan,intent,
                stage_identity=stage.stage_identity,holding_identity=stage.holding_identity,
                data_identity=stage.data_identity,expected_stage=stage.expected_stage,authorized=authorized)
            if manifest.records!=stage.rows:raise RecoveryRequired()
        if plan.purge_files:
            native.persist_windows_desktop_history_purge(plan,intent,authorized=authorized)
            native.prepare_windows_desktop_history_custody(plan,intent,authorized=authorized)
    else:raise RecoveryRequired()
    # Both independently derived groups are required before any move.
    if plan.mode is Mode.FULL:
        from .windows_full_reset import inspect_windows_desktop_full_custody
        if inspect_windows_desktop_full_custody(plan,intent,authorized=authorized)!=("untouched",)*len(plan.purge_files):
            raise RecoveryRequired()
    else:
        if plan.purge_files and native.inspect_windows_desktop_history_custody(plan,intent,authorized=authorized)!=("untouched",)*len(plan.purge_files):
            raise RecoveryRequired()
        if plan.mixed_databases and native.inspect_windows_desktop_mixed_recovery(plan,intent,authorized=authorized)!=("untouched",)*len(plan.mixed_databases):
            raise RecoveryRequired()


def _resume(plan,intent,*,phase,disposition,authorized):
    from .windows_full_reset import _resume_full
    from .windows_history_reset import _resume_history
    _admit(plan,intent,authorized)
    if phase not in ("sealed","terminal","closeout") or disposition not in ("commit","rollback"):
        raise RecoveryRequired()
    run=_resume_full if plan.mode is Mode.FULL else _resume_history
    return run(plan,intent,phase=phase,disposition=disposition,authorized=authorized,backed=True)


def run_partial_reset_candidate(plan,preparation,*,authorized):
    """Disposable native fixture only, initial explicit V3 transaction."""
    armed=arm_partial_reset_candidate(plan,preparation,authorized=authorized)
    try:
        prepare_partial_reset_custody_candidate(plan,armed.intent,authorized=authorized)
    except RecoveryRequired as exc:
        raise PartialResetInterrupted(armed.intent,"unsealed") from exc
    return _resume(plan,armed.intent,phase="sealed",disposition="commit",authorized=authorized)


def load_partial_reset_candidate(*,operation_id,phase,disposition,authorize):
    """Fresh private plan + V3 seal; never infer approval from a marker."""
    import re
    from . import data_reset_quiescence as native
    from .windows_security import (_hold_approved_reset_root,_hold_windows_reset_evidence,
        read_held_windows_reset_marker,current_sid)
    from .windows_partial_reset_seal import hold_private_partial_reset_seal
    from .windows_partial_reset_terminal import hold_partial_rollback_seal
    if (not native._is_windows() or type(operation_id) is not str or not re.fullmatch(r"[0-9a-f]{32}",operation_id)
            or phase not in ("sealed","terminal","closeout") or disposition not in ("commit","rollback")
            or phase=="sealed" and disposition!="rollback"
            or not callable(authorize) or authorize(operation_id,phase,disposition) is not True):
        raise RecoveryRequired()
    root=_root(native._native_scope_root("desktop"),"desktop");owner=current_sid()
    def admitted():
        return (authorize(operation_id,phase,disposition) is True and current_sid()==owner
                and native._native_scope_root("desktop")==root and native._desktop_scm_state() in ("missing","stopped"))
    with _native_errors(),native.collection_lease(),native.settings_restore_guard(root,strict_global=True):
        if not admitted():raise RecoveryRequired()
        with _hold_approved_reset_root(root) as (_,base):
            marker=read_held_windows_reset_marker(root,base.identity,owner)
            intent=_decode_bound(marker,"desktop",base.identity,native=True,allow_partial=True)
            if intent.id!=operation_id or intent.partial_backup is not True:raise RecoveryRequired()
            with _hold_windows_reset_evidence(root,_plan_leaf(intent),base.identity,owner) as payload:
                plan=decode_windows_reset_plan(payload,root,intent,owner)
                hold=hold_partial_rollback_seal if disposition=="rollback" else hold_private_partial_reset_seal
                with hold(plan,intent,owner,authorized=admitted) as (_,proof,pinned):
                    if (pinned() is not True or not admitted()
                            or read_held_windows_reset_marker(root,base.identity,owner)!=marker):
                        raise RecoveryRequired()
                return plan,intent


def resume_partial_reset_candidate(*,operation_id,phase,disposition,authorize):
    plan,intent=load_partial_reset_candidate(operation_id=operation_id,phase=phase,
                                              disposition=disposition,authorize=authorize)
    return _resume(plan,intent,phase=phase,disposition=disposition,
                   authorized=lambda:authorize(operation_id,phase,disposition) is True)
