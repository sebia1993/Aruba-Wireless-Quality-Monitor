"""Unpublished V2 read-back prearm candidate.

Only the isolated arm candidate publishes a V3 startup marker, while
originals and the external backup remain pinned. No function moves original
files or authorizes a reset. A returned checkpoint is never reusable
permission after owner gates close.
"""
from contextlib import ExitStack,contextmanager
from dataclasses import dataclass
from pathlib import Path
from secrets import token_hex
from .data_reset import Mode,ResetPlan,_identity as stat_identity,preview
from .data_reset_fence import RecoveryRequired,require_startup_clear
from .data_reset_journal import PendingReset
from .windows_partial_reset_seal import (PartialResetPreparation,encode_partial_reset_seal,
    decode_partial_reset_seal)
from .windows_reset_backup_seal import _leaf_for
from .windows_reset_plan import _plan_leaf,encode_windows_reset_plan,persist_original_windows_reset_plan
from .windows_reset_backup import _hold_verified_windows_reset_backup,_native_errors
from .windows_security import (_hold_approved_reset_root,_hold_reset_handle,_read_reset_content_receipt,
    _reset_handle_metadata,_hold_windows_reset_evidence,_write_held_desktop_reset_evidence,current_sid)


@dataclass(frozen=True,slots=True,repr=False)
class PartialPrearmCheckpoint:
    intent:PendingReset
    original_plan:bytes
    partial_seal:bytes


def _complete_sources(plan):
    if type(plan) is not ResetPlan or plan.scope!="desktop":raise RecoveryRequired()
    if plan.mode is Mode.FULL:
        from .windows_full_reset import _full_reset_sources
        return _full_reset_sources(plan,backup=False)
    if plan.mode is Mode.HISTORY:
        from .windows_history_purge import history_purge_paths
        from .data_reset_stage import _STAGES
        paths=history_purge_paths(plan)
        if (type(plan.mixed_databases) is not tuple or not set(plan.mixed_databases)<=_STAGES.keys()
                or len(set(plan.mixed_databases))!=len(plan.mixed_databases)):
            raise RecoveryRequired()
        names=tuple(sorted((*paths,*plan.mixed_databases)))
        reviewed=dict(plan.identities)
        if (not names or len(names)>10000 or len(set(names))!=len(names)
                or any(name not in reviewed for name in names)):
            raise RecoveryRequired()
        result=tuple((name,reviewed[name][2]) for name in names)
        if any(type(size) is not int or not 0<=size<=16*1024**3 for _,size in result) or sum(size for _,size in result)>16*1024**3:
            raise RecoveryRequired()
        return result
    raise RecoveryRequired()


@contextmanager
def _hold_complete_originals(plan,intent,owner,*,authorized):
    """Keep every original, including omitted files, share-read throughout."""
    sources=_complete_sources(plan)
    reviewed=dict(plan.identities)
    with _hold_approved_reset_root(plan.root,inserting_child=True) as (root,root_obj), ExitStack() as stack:
        # The native helper returns PureWindowsPath; filesystem stat requires Path.
        root=Path(root)
        if root_obj.identity!=intent.root_identity:raise RecoveryRequired()
        volume=root_obj.identity[0]
        parents={"":root_obj};seen={root_obj.identity};files=[];rows=[]
        for relative,size in sources:
            if authorized() is not True:raise RecoveryRequired()
            pieces=relative.split("/")
            for index in range(1,len(pieces)):
                name="/".join(pieces[:index])
                if name not in parents:
                    folder=stack.enter_context(_hold_reset_handle(root/name,directory=True,volume=volume,acl_owner=None))
                    if folder.identity in seen:raise RecoveryRequired()
                    parents[name]=folder;seen.add(folder.identity)
            source_path=root/relative
            source=stack.enter_context(_hold_reset_handle(source_path,directory=False,volume=volume,acl_owner=owner,read_content=True))
            if (source.identity in seen or source.size!=size or stat_identity(source_path)!=reviewed[relative]):
                raise RecoveryRequired()
            seen.add(source.identity)
            original=_read_reset_content_receipt(source,volume=volume)
            files.append((relative,source))
            rows.append((relative,parents["/".join(pieces[:-1])].identity,original))
        def held():
            if (authorized() is not True or current_sid()!=owner
                    or any(_reset_handle_metadata(folder.handle,directory=True,volume=volume).identity!=folder.identity for folder in parents.values())
                    or any(stat_identity(root/name)!=reviewed[name]
                           or _reset_handle_metadata(obj.handle,directory=False,volume=volume)!=obj for name,obj in files)):
                raise RecoveryRequired()
            return True
        held()
        yield tuple(rows),held
        held()


def persist_partial_reset_prearm_candidate(plan,preparation,*,authorized):
    """Durably create/read back plan + V2 seal ONLY in an authorized test scope.

    Without a versioned native recovery/rollback coordinator, arming the
    startup marker would strand the installation. Keep it absent, even
    on fault. Originals and approved backups are never modified.
    """
    return _prepare_partial_reset(plan,preparation,authorized=authorized,publish=False)


def arm_partial_reset_candidate(plan,preparation,*,authorized):
    """Isolated native qualification only: publish V3 under exact held proofs.

    No product caller and no subsequent moves here. A fresh V3 disarm can
    recover a successfully published but untouched candidate.
    """
    return _prepare_partial_reset(plan,preparation,authorized=authorized,publish=True)


def _prepare_partial_reset(plan,preparation,*,authorized,publish):
    from . import data_reset_quiescence as native
    from .windows_reset_backup_seal import _arm_leaf_for
    from .windows_security import promote_windows_backed_reset_marker,read_held_windows_reset_marker
    from .windows_reset_prearm_disarm import _exact_uncustodied_inventory
    if (not native._is_windows() or type(preparation) is not PartialResetPreparation
            or not callable(authorized) or authorized() is not True):
        raise RecoveryRequired()
    receipt=preparation.receipt
    review=receipt.review
    if (review.owner!=current_sid() or review.plan_signature!=plan.signature
            or native._native_scope_root("desktop")!=plan.root):
        raise RecoveryRequired()
    _complete_sources(plan)
    root=plan.root;owner=review.owner;root_stat=stat_identity(root)[:2]
    intent=PendingReset(token_hex(16),"desktop",plan.mode,review.root,plan.signature,
        len(plan.purge_files)+len(plan.mixed_databases),True,native=True,partial_backup=True)
    plan_bytes=encode_windows_reset_plan(plan,intent,owner,stat_root=root_stat)
    plan_name,seal_name,arm_name=_plan_leaf(intent),_leaf_for(intent),_arm_leaf_for(intent)
    published=False
    def present(name):
        try:(root/name).lstat()
        except FileNotFoundError:return False
        return True
    def still_current():
        if (authorized() is not True or current_sid()!=owner or native._native_scope_root("desktop")!=root
                or native._desktop_scm_state() not in ("stopped","missing") or stat_identity(root)[:2]!=root_stat):
            return False
        if published:
            if read_held_windows_reset_marker(root,intent.root_identity,owner)!=intent.bytes():
                return False
            _exact_uncustodied_inventory(plan,intent,marker_present=True)
            return True
        require_startup_clear(root)
        current=preview(root,"desktop",plan.mode)
        return (current.identities==plan.identities and current.purge_files==plan.purge_files
                and current.mixed_databases==plan.mixed_databases
                and current.unclassified_count==plan.unclassified_count+sum(present(name) for name in (plan_name,seal_name,arm_name)))
    def staged():
        return still_current() and present(plan_name) and present(seal_name)
    with _native_errors(), _hold_verified_windows_reset_backup(plan,review,receipt,authorized=authorized,
                                                   fenced_postcondition=staged):
        if present(plan_name) or present(seal_name) or present(arm_name) or not still_current():raise RecoveryRequired()
        with _hold_complete_originals(plan,intent,owner,authorized=still_current) as (records,held):
            raw=encode_partial_reset_seal(plan,intent,receipt,preparation.approval,records)
            persist_original_windows_reset_plan(plan,intent,owner,stat_root=root_stat,authorized=held)
            written=_write_held_desktop_reset_evidence(root,seal_name,intent.root_identity,owner,raw,authorized=held)
            with _hold_windows_reset_evidence(root,plan_name,intent.root_identity,owner,
                    inserting_child=True,include_identity=True) as (plan_identity,stored_plan), \
                 _hold_windows_reset_evidence(root,seal_name,intent.root_identity,owner,
                    inserting_child=True,include_identity=True) as (seal_identity,stored_seal):
                if (plan_identity==seal_identity or written!=seal_identity or stored_plan!=plan_bytes
                        or stored_seal!=raw or decode_partial_reset_seal(stored_seal,plan,intent,owner).originals!=
                            tuple(sorted(records,key=lambda row:row[0])) or not held() or not staged()):
                    raise RecoveryRequired()
                if publish:
                    staged_marker=_write_held_desktop_reset_evidence(root,arm_name,intent.root_identity,owner,
                                                                     intent.bytes(),authorized=held)
                    promote_windows_backed_reset_marker(root,intent,staged_marker,owner,authorized=held)
                    published=True
                    if not held() or not staged():raise RecoveryRequired()
    # A successful return is only evidence of untouched tested originals, NOT
    # a durable activation ticket. A later call must start from a new review.
    return PartialPrearmCheckpoint(intent,plan_bytes,raw)
