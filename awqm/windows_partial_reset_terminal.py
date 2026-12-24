"""Read-only native V2 terminal candidate, deliberately not a live reset route."""
from contextlib import ExitStack,contextmanager
from .data_reset import Mode,ResetPlan
from .data_reset_journal import PendingReset,_decode_bound,_root
from .data_reset_fence import RecoveryRequired
from .windows_partial_reset_seal import decode_partial_reset_seal,hold_private_partial_reset_seal
from .windows_reset_backup_seal import _leaf_for


@contextmanager
def hold_partial_rollback_seal(plan,intent,owner,*,authorized,inserting_child=False):
    """Rollback may prove originals even if external partial backup vanished.

    No credential or omitted data was exported. Never treat the selected copy
    as rollback data: validate the owner-private complete original custody.
    The caller must still check actual original locations and phases.
    """
    from .windows_security import _hold_windows_reset_evidence,current_sid
    from .windows_reset_backup import _native_errors
    if not callable(authorized) or authorized() is not True or current_sid()!=owner:
        raise RecoveryRequired()
    with _native_errors(), _hold_windows_reset_evidence(plan.root,_leaf_for(intent),intent.root_identity,
             owner,include_identity=True,inserting_child=inserting_child) as (identity,raw):
        proof=decode_partial_reset_seal(raw,plan,intent,owner)
        originals={row[2][0] for row in proof.originals};parents={row[1] for row in proof.originals}
        if identity in (originals|parents|{intent.root_identity}):raise RecoveryRequired()
        def held():
            if authorized() is not True or current_sid()!=owner:raise RecoveryRequired()
            return True
        held()
        yield raw,proof,held
        held()


def inspect_partial_terminal_candidate(plan,intent,*,disposition,authorized):
    """Reconstruct terminal evidence twice under actual native ownership.

    This is NOT cleanup/marker retirement. An armed V2 transaction requires
    a separate qualified native coordinator. Existing live V1 callers do
    not use this function.
    """
    from . import data_reset_quiescence as native
    from .collection_owner import collection_lease
    from .control_ledger import settings_restore_guard
    from .windows_security import (current_sid,read_held_windows_reset_marker,_hold_windows_reset_evidence,
        hold_windows_history_purge_proof,hold_windows_history_custody,hold_windows_reset_transfer_manifest,
        observe_windows_history_custody,observe_windows_mixed_reset_group)
    from .windows_history_purge import decode_history_purge,decode_history_custody
    from .windows_reset_manifest import decode_windows_transfer
    from .windows_full_reset import _observe_full_custody
    from .windows_reset_terminal import _whole_leaves,_whole_proof,terminal_reset_evidence
    from .windows_reset_backup import _native_errors

    if (not native._is_windows() or type(plan) is not ResetPlan or plan.scope!="desktop"
            or type(intent) is not PendingReset or intent.backup is not True or intent.native is not True or intent.partial_backup is not True
            or intent.scope!="desktop" or intent.mode!=plan.mode or intent.plan_signature!=plan.signature
            or disposition not in ("commit","rollback") or not callable(authorized)
            or authorized() is not True):
        raise RecoveryRequired()
    root=_root(plan.root,"desktop");owner=current_sid()
    if not owner or root!=native._native_scope_root("desktop"):raise RecoveryRequired()
    with _native_errors(), collection_lease(), settings_restore_guard(root,strict_global=True), ExitStack() as stack:
        def admitted():
            return (authorized() is True and current_sid()==owner and native._native_scope_root("desktop")==root
                    and native._desktop_scm_state() in ("stopped","missing")
                    and _decode_bound(read_held_windows_reset_marker(root,intent.root_identity,owner),
                                      "desktop",intent.root_identity,native=True,allow_partial=True)==intent)
        if not admitted():raise RecoveryRequired()
        hold=hold_private_partial_reset_seal if disposition=="commit" else hold_partial_rollback_seal
        raw,proof,pinned=stack.enter_context(hold(plan,intent,owner,authorized=admitted))
        hraw=craw=mraw=history=mixed=None
        if plan.mode is Mode.FULL:
            before_leaf,custody_leaf,_=_whole_leaves(plan,intent)
            hraw=stack.enter_context(_hold_windows_reset_evidence(root,before_leaf,intent.root_identity,owner))
            craw=stack.enter_context(_hold_windows_reset_evidence(root,custody_leaf,intent.root_identity,owner))
            _,history=_whole_proof(plan,intent,owner,hraw,craw)
        elif plan.purge_files:
            hraw=stack.enter_context(hold_windows_history_purge_proof(root,intent.id,intent.root_identity,owner))
            before=decode_history_purge(hraw,plan,intent,owner)
            craw=stack.enter_context(hold_windows_history_custody(root,intent.id,intent.root_identity,owner))
            history=decode_history_custody(craw,before)
        if plan.mixed_databases:
            mraw=stack.enter_context(hold_windows_reset_transfer_manifest(root,intent.id,intent.root_identity,owner))
            mixed=decode_windows_transfer(mraw,plan,intent,owner)
        def observe():
            if pinned() is not True or not admitted():raise RecoveryRequired()
            hphase=(_observe_full_custody(plan,history) if plan.mode is Mode.FULL else
                observe_windows_history_custody(root,intent,owner,history) if history else ())
            mphase=observe_windows_mixed_reset_group(root,intent.id,owner,mixed.records,
                root_identity=intent.root_identity,stage_identity=mixed.stage,holding_identity=mixed.holding) if mixed else ()
            native._check_terminal_retained_paths(plan)
            if pinned() is not True or not admitted():raise RecoveryRequired()
            return terminal_reset_evidence(plan,intent,owner,history_raw=hraw,custody_raw=craw,mixed_raw=mraw,
                history_phases=hphase,mixed_phases=mphase,disposition=disposition,partial_seal_raw=raw)
        result=observe()
        if observe()!=result:raise RecoveryRequired()
        return result
