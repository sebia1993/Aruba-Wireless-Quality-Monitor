"""Fresh native V3 pre-custody disarm. No original/backup file moves."""
from .data_reset import _identity
from .data_reset_fence import RecoveryRequired
from .data_reset_journal import _decode_bound,_root
from .uninstall_scope import RESET_MARKER
from .windows_reset_plan import _plan_leaf,decode_windows_reset_plan
from .windows_partial_reset_seal import require_partial_reset_complete_custody
from .windows_partial_reset_prearm import _hold_complete_originals
from .windows_partial_reset_terminal import hold_partial_rollback_seal
from .windows_reset_prearm_disarm import _exact_uncustodied_inventory
from .windows_reset_backup import _native_errors


def disarm_partial_reset_candidate(*,operation_id,authorize,finish=False):
    """Explicitly inspect/retire only a never-moved V3 startup marker.

    Discover the original plan afresh from the owner-private checkpoint.
    Missing external backup is not fatal to rollback: all originals must
    be present and pinned with their exact complete original hashes.
    No original or outside copy is modified; retain both private proofs.
    """
    import re
    from . import data_reset_quiescence as native
    from .windows_security import (_hold_approved_reset_root,_hold_windows_reset_evidence,
        read_held_windows_reset_marker,current_sid,_delete_held_terminal_receipt,
        _reset_handle_metadata,check_reset_stage_handle_acl)
    if (not native._is_windows() or type(finish) is not bool or not callable(authorize)
            or type(operation_id) is not str or not re.fullmatch(r"[0-9a-f]{32}",operation_id)
            or authorize(operation_id,"pre_custody","disarm") is not True):
        raise RecoveryRequired()
    root=_root(native._native_scope_root("desktop"),"desktop");owner=current_sid()
    def admitted():
        return (bool(owner) and current_sid()==owner and authorize(operation_id,"pre_custody","disarm") is True
                and native._native_scope_root("desktop")==root and native._desktop_scm_state() in ("stopped","missing"))
    if not admitted():raise RecoveryRequired()
    with _native_errors(), native.collection_lease(), native.settings_restore_guard(root,strict_global=True):
        with _hold_approved_reset_root(root) as (_,root_obj):
            marker_raw=read_held_windows_reset_marker(root,root_obj.identity,owner)
            intent=_decode_bound(marker_raw,"desktop",root_obj.identity,native=True,allow_partial=True)
            if intent.partial_backup is not True or intent.id!=operation_id:raise RecoveryRequired()
            with _hold_windows_reset_evidence(root,_plan_leaf(intent),intent.root_identity,owner) as plan_raw:
                plan=decode_windows_reset_plan(plan_raw,root,intent,owner)
                _exact_uncustodied_inventory(plan,intent,marker_present=True)
                # The stored plan's retained identities must still match.
                native._check_terminal_retained_paths(plan)
                with hold_partial_rollback_seal(plan,intent,owner,authorized=admitted) as (raw,proof,pinned), \
                     _hold_complete_originals(plan,intent,owner,authorized=admitted) as (records,held):
                    require_partial_reset_complete_custody(raw,plan,intent,owner,records)
                    with _hold_windows_reset_evidence(root,RESET_MARKER,intent.root_identity,owner,
                         include_identity=True,delete_access=finish) as (marker,actual):
                        if actual!=marker_raw or pinned() is not True or held() is not True:
                            raise RecoveryRequired()
                        _exact_uncustodied_inventory(plan,intent,marker_present=True)
                        if not finish:return "available"
                        if _reset_handle_metadata(marker.handle,directory=False,volume=root_obj.identity[0])!=marker:
                            raise RecoveryRequired()
                        check_reset_stage_handle_acl(marker.handle,owner,require_protected=True)
                        _delete_held_terminal_receipt(marker)
                    _exact_uncustodied_inventory(plan,intent,marker_present=False)
                    if pinned() is not True or held() is not True:raise RecoveryRequired()
                    return "disarmed"
