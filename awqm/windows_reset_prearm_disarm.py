"""Private recovery for a backed fence armed before any custody operation.

Only the exact pending marker may be retired. Original and external files,
the original plan and the backup seal remain unchanged. No startup caller
uses this until native qualification.
"""
from pathlib import Path

from .collection_owner import collection_lease
from .data_reset import ResetPlan, _identity
from .data_reset_fence import RecoveryRequired
from .data_reset_journal import PendingReset
from .data_reset_quiescence import _desktop_scm_state, _is_windows, _native_scope_root, settings_restore_guard
from .uninstall_scope import RESET_MARKER, plan_owned_files
from .windows_reset_backup import _approved_sources, _held_sources, _native_errors
from .windows_reset_backup_seal import _leaf_for, hold_windows_reset_backup_seal
from .windows_reset_plan import _plan_leaf, encode_windows_reset_plan
from .windows_security import (
    _delete_held_terminal_receipt, _hold_approved_reset_root, _hold_windows_reset_evidence,
    _read_reset_content_receipt, _reset_handle_metadata, check_reset_stage_handle_acl, current_sid,
)


def _exact_uncustodied_inventory(plan,intent,*,marker_present):
    root=Path(plan.root)
    control = {_plan_leaf(intent),_leaf_for(intent)}
    observed = {p.name for p in root.iterdir()
                if p.name.casefold().startswith(".awqm-reset-")
                and p.name.casefold().endswith("-"+intent.id)}
    if observed!=control:
        raise RecoveryRequired()
    inventory=plan_owned_files(root,"desktop")
    expected={path for path,_ in plan.identities}
    if marker_present:
        expected.add(RESET_MARKER)
    if set(inventory.owned)!=expected or inventory.unclassified!=plan.unclassified_count+len(control):
        raise RecoveryRequired()


def disarm_backed_reset_before_custody(plan,intent,*,authorize,finish):
    """Inspect or retire the exact unchanged pre-custody fence under its owner.

    Authorize exactly (intent id, "pre_custody", "disarm"). This is not the
    normal reset executor and never switches a backed intent to unbacked.
    No cancellation by path, no cleanup of proofs, and no inferred recovery
    if either original or external state cannot still be proved unchanged.
    """
    if (not _is_windows() or type(finish) is not bool or not callable(authorize)
            or type(plan) is not ResetPlan or type(intent) is not PendingReset
            or plan.scope!="desktop" or intent.scope!="desktop" or intent.backup is not True
            or intent.native is not True or intent.mode is not plan.mode
            or intent.plan_signature!=plan.signature or plan.mixed_databases
            or intent.target_count!=len(plan.purge_files)):
        raise RecoveryRequired()
    selected=_approved_sources(plan)
    owner=current_sid()

    def authorized():
        return (bool(owner) and current_sid()==owner
                and authorize(intent.id,"pre_custody","disarm") is True
                and _native_scope_root("desktop")==plan.root
                and _desktop_scm_state() in ("missing","stopped"))

    if authorized() is not True:
        raise RecoveryRequired()
    with _native_errors(), collection_lease(), settings_restore_guard(plan.root,strict_global=True):
        if authorized() is not True:
            raise RecoveryRequired()
        with _hold_approved_reset_root(plan.root) as (root,root_obj):
            if root_obj.identity!=intent.root_identity:
                raise RecoveryRequired()
            _exact_uncustodied_inventory(plan,intent,marker_present=True)
            plan_bytes=encode_windows_reset_plan(plan,intent,owner,stat_root=_identity(plan.root)[:2])
            with _hold_windows_reset_evidence(plan.root,_plan_leaf(intent),intent.root_identity,owner) as original, \
                 hold_windows_reset_backup_seal(plan,intent,owner,authorized=authorized,with_revalidate=True) as external, \
                 _held_sources(plan,root,root_obj,owner,selected,authorized) as sources:
                receipt,pins=external
                if original!=plan_bytes or receipt.review.owner!=owner or len(sources)!=len(receipt.rows):
                    raise RecoveryRequired()
                for (name,_,obj),row in zip(sources,receipt.rows,strict=True):
                    identity,size,_,digest=_read_reset_content_receipt(obj,volume=root_obj.identity[0])
                    if (name,identity,size,digest)!=(row[0],row[2],row[3],row[4]):
                        raise RecoveryRequired()
                with _hold_windows_reset_evidence(plan.root,RESET_MARKER,intent.root_identity,owner,
                     include_identity=True,delete_access=finish) as (marker,raw):
                    if raw!=intent.bytes() or pins() is not True or authorized() is not True:
                        raise RecoveryRequired()
                    _exact_uncustodied_inventory(plan,intent,marker_present=True)
                    if not finish:
                        return "available"
                    if _reset_handle_metadata(marker.handle,directory=False,
                                               volume=root_obj.identity[0])!=marker:
                        raise RecoveryRequired()
                    check_reset_stage_handle_acl(marker.handle,owner,require_protected=True)
                    _delete_held_terminal_receipt(marker)
                _exact_uncustodied_inventory(plan,intent,marker_present=False)
                if pins() is not True or authorized() is not True:
                    raise RecoveryRequired()
                return "disarmed"
