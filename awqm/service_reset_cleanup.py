"""Private native Service terminal cleanup and protected closeout.

All irreversible dispositions are limited to exact previously held originals
(or staged rollback copies) after a durable terminal proof. Marker retirement
uses retained immutable closeout evidence and verifies live files, ACLs,
directory absence and the sealed SCM registration. No product route invokes
this; protected-ACL-only qualification remains mandatory.
"""
from base64 import b64encode,b64decode
from contextlib import ExitStack
from dataclasses import dataclass,field
from pathlib import Path
import json

from .data_reset_fence import RecoveryRequired
from .service_reset_seal import _canonical,_identity,_valid_text,_ID,decode_service_seal,verify_service_registration
from .service_reset_transaction import ServicePreparedReceipt,decode_transaction_proof,_read_native_preparation,_leaf
from .service_reset_transfer import (ServiceTerminal,decode_transfer_manifest,create_terminal,_originals,
    _holding_name,_stage_name,_transfer_leaf,_terminal_leaf,_slot)
from .uninstall_scope import RESET_MARKER,_unique_fields
from .windows_reset_terminal import next_terminal_control_cleanup,terminal_marker_state

_MAX_CLOSEOUT=24*1024*1024


@dataclass(frozen=True,slots=True,repr=False)
class CleanupTarget:
    folder: str
    leaf: str
    receipt: tuple=field(repr=False)
    acl: bytes=field(repr=False)


def cleanup_targets(terminal):
    if type(terminal) is not ServiceTerminal:
        raise RecoveryRequired()
    manifest=terminal.manifest; originals=_originals(manifest.prepared)
    replacements={name:(receipt,acl) for name,receipt,acl in manifest.replacements}
    create_terminal(manifest,terminal.phases,terminal.disposition)
    results=[]
    for index,name in enumerate(manifest.targets,1):
        if terminal.disposition=="commit":
            results.append(CleanupTarget("holding",f"{index:05d}.service-original",*originals[name]))
        elif name in replacements:
            results.append(CleanupTarget("stage",f"{index:05d}.service-sqlite",*replacements[name]))
    return tuple(results)


def _directories(terminal):
    m=terminal.manifest
    return (("holding",m.holding),)+((("stage",m.stage),) if m.stage is not None else ())


def next_cleanup(terminal,observed,dirs):
    targets=cleanup_targets(terminal)
    if (type(observed) is not tuple or len(observed)!=len(targets) or type(dirs) is not tuple
            or len(dirs)!=len(_directories(terminal)) or any(type(v) is not bool for v in dirs)):
        raise RecoveryRequired()
    first=None
    for i,(target,value) in enumerate(zip(targets,observed,strict=True)):
        if value is None:
            if first is not None:
                raise RecoveryRequired()
        elif value!=(target.receipt,target.acl):
            raise RecoveryRequired()
        elif first is None:
            first=i
    if first is not None:
        if not all(dirs):
            raise RecoveryRequired()
        return "file",first
    first_dir=None
    for i,present in enumerate(dirs):
        if present:
            if first_dir is None:first_dir=i
        elif first_dir is not None:
            raise RecoveryRequired()
    return ("directory",first_dir) if first_dir is not None else None


def _folder_path(prepared,folder):
    return prepared.proof.plan.root/(_holding_name(prepared) if folder=="holding" else _stage_name(prepared))


def _observe_cleanup(terminal,*,authorized):
    """Prove final live receipts plus exact cleanup prefix, without mutation."""
    from .windows_security import _hold_approved_reset_root,_hold_reset_handle,_reset_stage_names,_require_no_windows_reset_companions
    from .service_reset_custody import _acl_proof
    m=terminal.manifest; p=m.prepared; proof=p.proof; root=proof.plan.root
    owner=proof.seal.administrator_sid; sid=proof.seal.service_sid; volume=proof.intent.root_identity[0]
    originals=_originals(p); replacements={n:(r,a) for n,r,a in m.replacements}
    targets=set(m.targets)
    with _hold_approved_reset_root(root) as (_,base),ExitStack() as stack:
        if base.identity!=proof.intent.root_identity or authorized() is not True:
            raise RecoveryRequired()
        for name,identity,acl in proof.custody.directory_proofs:
            path=root/name
            obj=base if not name else stack.enter_context(_hold_reset_handle(path,directory=True,volume=volume,acl_owner=None))
            if obj.identity!=identity or _acl_proof(path,sid)!=acl:
                raise RecoveryRequired()
        for name,original in originals.items():
            expected=original
            if terminal.disposition=="commit" and name in targets:
                expected=replacements.get(name)
            if name in proof.plan.mixed_databases:
                _require_no_windows_reset_companions(root/name,volume=volume)
            if _slot(root/name,volume,sid)!=expected:
                raise RecoveryRequired()
        dirs=[]; present={}
        for folder,identity in _directories(terminal):
            path=_folder_path(p,folder)
            try:
                obj=stack.enter_context(_hold_reset_handle(path,directory=True,volume=volume,acl_owner=owner))
            except Exception as exc:
                if getattr(exc,"winerror",None)!=2:raise
                dirs.append(False)
            else:
                if obj.identity!=identity:raise RecoveryRequired()
                dirs.append(True);present[folder]=path
        observed=[]; names={folder:[] for folder in present}
        for target in cleanup_targets(terminal):
            value=_slot(present[target.folder]/target.leaf,volume,sid) if target.folder in present else None
            observed.append(value)
            if value is not None:names[target.folder].append(target.leaf)
        for folder,path in present.items():
            if _reset_stage_names(path,len(m.targets)+1)!=tuple(names[folder]):
                raise RecoveryRequired()
        if authorized() is not True:raise RecoveryRequired()
        return next_cleanup(terminal,tuple(observed),tuple(dirs))


def _cleanup_step(terminal,*,authorized):
    from .windows_security import (_hold_approved_reset_root,_hold_reset_handle,_hold_reset_move_endpoint,
        _read_reset_content_receipt,_reset_stage_names,_delete_held_terminal_receipt)
    from .service_reset_custody import _acl_proof
    p=terminal.manifest.prepared; proof=p.proof; owner=proof.seal.administrator_sid
    volume=proof.intent.root_identity[0]; sid=proof.seal.service_sid
    current=_observe_cleanup(terminal,authorized=authorized)
    if current is None:return None
    kind,index=current
    with _hold_approved_reset_root(proof.plan.root) as (_,base):
        if base.identity!=proof.intent.root_identity or authorized() is not True:raise RecoveryRequired()
        if kind=="file":
            target=cleanup_targets(terminal)[index]
            folder=_folder_path(p,target.folder)
            expected_id=dict(_directories(terminal))[target.folder]
            with _hold_reset_handle(folder,directory=True,volume=volume,acl_owner=owner) as directory:
                if directory.identity!=expected_id:raise RecoveryRequired()
                path=folder/target.leaf
                with _hold_reset_move_endpoint(path,expected_identity=target.receipt[0],directory=False,owner_sid=None) as item:
                    if (_read_reset_content_receipt(item,volume=volume)!=target.receipt
                            or _acl_proof(path,sid)!=target.acl or authorized() is not True):
                        raise RecoveryRequired()
                    _delete_held_terminal_receipt(item)
        else:
            folder,expected_id=_directories(terminal)[index]
            path=_folder_path(p,folder)
            with _hold_reset_handle(path,directory=True,volume=volume,acl_owner=owner,move="dispose-directory") as item:
                if item.identity!=expected_id or _reset_stage_names(path,1) or authorized() is not True:
                    raise RecoveryRequired()
                _delete_held_terminal_receipt(item)
    after=_observe_cleanup(terminal,authorized=authorized)
    if after==current:raise RecoveryRequired()
    return after


def _decode_terminal(raw,manifest,disposition):
    phases=(tuple("held" if name in manifest.prepared.proof.plan.purge_files else "replacement_present"
                  for name in manifest.targets) if disposition=="commit" else ("untouched",)*len(manifest.targets))
    terminal=create_terminal(manifest,phases,disposition)
    if terminal.bytes()!=raw:raise RecoveryRequired()
    return terminal


def _control_leaves(intent):
    return (_leaf(intent),".awqm-reset-service-seal-"+intent.id,
            ".awqm-reset-service-transfer-"+intent.id,".awqm-reset-service-terminal-"+intent.id,RESET_MARKER)


@dataclass(frozen=True,slots=True,repr=False)
class ServiceCloseout:
    terminal: ServiceTerminal=field(repr=False)
    controls: tuple=field(repr=False)
    def bytes(self):
        intent=self.terminal.manifest.prepared.proof.intent
        raw=_canonical({"format":"awqm-service-closeout-1","intent":intent.id,
                        "disposition":self.terminal.disposition,
                        "controls":[(leaf,identity,b64encode(data).decode("ascii")) for leaf,identity,data in self.controls]})
        if len(raw)>_MAX_CLOSEOUT:raise RecoveryRequired()
        return raw


def _decode_closeout(raw,root,root_id,owner,operation_id,registration_name,disposition):
    from .data_reset_journal import _decode_bound
    try:
        if type(raw) is not bytes or not 0<len(raw)<=_MAX_CLOSEOUT:raise ValueError()
        doc=json.loads(raw.decode("ascii"),object_pairs_hook=_unique_fields)
        if (type(doc) is not dict or doc.keys()!={"format","intent","disposition","controls"}
                or doc["format"]!="awqm-service-closeout-1" or doc["intent"]!=operation_id
                or doc["disposition"]!=disposition or disposition not in ("commit","rollback")):
            raise ValueError()
        controls=tuple((leaf,_identity(identity),b64decode(data,validate=True)) for leaf,identity,data in doc["controls"])
        marker=controls[-1][2]
        intent=_decode_bound(marker,"service",root_id,native=True)
        if (intent.id!=operation_id or tuple(leaf for leaf,_,_ in controls)!=_control_leaves(intent)
                or len({root_id,*(ident for _,ident,_ in controls)})!=6
                or any(ident[0]!=root_id[0] for _,ident,_ in controls)):
            raise ValueError()
        seal=decode_service_seal(controls[1][2],expected_id=intent.id,expected_root=root_id,expected_admin=owner)
        if seal.registration.name!=registration_name:raise ValueError()
        proof=decode_transaction_proof(controls[0][2],root,intent,seal)
        prepared=ServicePreparedReceipt(proof,controls[-1][1],controls[1][1],controls[0][1])
        manifest=decode_transfer_manifest(controls[2][2],prepared)
        terminal=_decode_terminal(controls[3][2],manifest,disposition)
        closeout=ServiceCloseout(terminal,controls)
        if closeout.bytes()!=raw:raise ValueError()
        return closeout
    except Exception:
        raise RecoveryRequired() from None


def _persist_closeout_locked(prepared,installed,*,disposition,authorized):
    """Resume exact terminal data cleanup; persist closeout before retiring controls."""
    from .windows_security import _hold_windows_reset_evidence,_write_private_reset_evidence
    proof=prepared.proof; root=proof.plan.root; owner=proof.seal.administrator_sid; intent=proof.intent
    def current():
        return _read_native_preparation(root,installed,operation_id=intent.id,root_identity=intent.root_identity,
              owner=owner,registration_name=proof.seal.registration.name,authorized=authorized)==prepared
    with ExitStack() as held:
        control_rows=[]
        for leaf in _control_leaves(intent):
            identity,data=held.enter_context(_hold_windows_reset_evidence(root,leaf,intent.root_identity,owner,include_identity=True))
            control_rows.append((leaf,identity,data))
        controls=tuple(control_rows)
        manifest=decode_transfer_manifest(controls[2][2],prepared)
        terminal=_decode_terminal(controls[3][2],manifest,disposition)
        closeout=ServiceCloseout(terminal,controls)
        payload=closeout.bytes()
        if _decode_closeout(payload,root,intent.root_identity,owner,intent.id,proof.seal.registration.name,disposition)!=closeout:
            raise RecoveryRequired()
        for _ in range(len(cleanup_targets(terminal))+len(_directories(terminal))+1):
            if _cleanup_step(terminal,authorized=current) is None:break
        else:raise RecoveryRequired()
        if _observe_cleanup(terminal,authorized=current) is not None:raise RecoveryRequired()
    leaf=".awqm-reset-service-closeout-"+intent.id
    identity=_write_private_reset_evidence(root,leaf,intent.root_identity,owner,payload,authorized=current)
    with _hold_windows_reset_evidence(root,leaf,intent.root_identity,owner,include_identity=True) as received:
        if received!=(identity,payload) or not current():raise RecoveryRequired()
    return closeout


def _finish_closeout_locked(root,installed,*,operation_id,root_id,owner,registration_name,disposition,authorized):
    """Revalidate sealed SCM and final live/ACL evidence after config/control loss.

    Retains the private closeout, as Desktop does, so an interrupted marker
    retirement can be replayed without reconstructing any original plan.
    """
    from .windows_security import (_hold_windows_reset_evidence,_delete_held_terminal_receipt,current_sid)
    from .service_reset_seal import _require_native_seal_root
    _require_native_seal_root(root,registration_name)
    if not _valid_text(operation_id,_ID) or current_sid()!=owner or authorized() is not True:
        raise RecoveryRequired()
    leaf=".awqm-reset-service-closeout-"+operation_id
    with _hold_windows_reset_evidence(root,leaf,root_id,owner,include_identity=True) as (closeout_id,raw):
        closeout=_decode_closeout(raw,root,root_id,owner,operation_id,registration_name,disposition)
        controls=closeout.controls; seal=closeout.terminal.manifest.prepared.proof.seal
        if closeout_id in {identity for _,identity,_ in controls}:raise RecoveryRequired()
        def gate():
            return (authorized() is True and current_sid()==owner
                    and verify_service_registration(seal,installed,current_admin=owner))
        def observe(delete=None):
            observed={}
            with ExitStack() as stack:
                target=None
                for name,_,_ in controls:
                    try:
                        obj,data=stack.enter_context(_hold_windows_reset_evidence(root,name,root_id,owner,
                            include_identity=True,delete_access=name==delete))
                    except Exception as exc:
                        if getattr(exc,"winerror",None)!=2:raise
                        observed[name]=None
                    else:
                        if name==delete:target=obj;obj=obj.identity
                        observed[name]=(obj,data)
                if observed[RESET_MARKER] is None:
                    state=terminal_marker_state(controls,observed)
                    if delete is not None:raise RecoveryRequired()
                    return state
                if delete==RESET_MARKER:
                    if terminal_marker_state(controls,observed)!="ready":raise RecoveryRequired()
                    next_leaf=RESET_MARKER
                else:
                    next_leaf=next_terminal_control_cleanup(controls,observed) or RESET_MARKER
                if delete is not None:
                    if delete!=next_leaf or target is None or not gate() or _observe_cleanup(closeout.terminal,authorized=gate) is not None:
                        raise RecoveryRequired()
                    _delete_held_terminal_receipt(target)
                return next_leaf
        if not gate() or _observe_cleanup(closeout.terminal,authorized=gate) is not None:
            raise RecoveryRequired()
        for _ in range(len(controls)+1):
            next_leaf=observe()
            if next_leaf=="completed":return "completed"
            observe(delete=next_leaf)
    raise RecoveryRequired()


def _resume_native_service_transaction(*,operation_id,disposition,authorize,permit=None):
    """Private native resume/rollback backend, no live admin UI or route.

    A host entry may additionally require operation qualification on the exact
    decoded proof, within these same native locks. Every wake needs a new
    exact administrator decision. No new marker is
    created. Partial unsealed staging is not adopted; such failures remain
    fenced. Existing terminal/closeout fixes the disposition permanently.
    """
    from . import service_reset_admission as admission
    from .collection_owner import collection_lease
    from .control_ledger import settings_restore_guard
    from .service_runtime import exclusive
    from .windows_security import _hold_approved_reset_root
    from .service_reset_transaction import _native_installed
    from .service_reset_transfer import (_prepare_native_transfer_locked,_advance_native_transfer_locked,
                                         _persist_native_terminal_locked)
    if (not _valid_text(operation_id,_ID) or disposition not in ("commit","rollback")
            or not callable(authorize) or authorize(operation_id,disposition) is not True
            or permit is not None and not callable(permit)):
        raise RecoveryRequired()
    root=admission._native_service_root()
    owner=admission._inspect_admin()
    installed=_native_installed()
    def authorized():
        admission.require_default_service_storage(root)
        return (authorize(operation_id,disposition) is True and admission._inspect_admin()==owner
                and admission._native_service_root()==root)
    def exists(path):
        try:path.lstat();return True
        except FileNotFoundError:return False
    with exclusive(root),collection_lease(),settings_restore_guard(root,strict_global=True):
        with _hold_approved_reset_root(root,inserting_child=True) as (_,held):
            root_id=held.identity
            admission.require_default_service_storage(root)
            closeout=root/(".awqm-reset-service-closeout-"+operation_id)
            from .service_reset_backup_native import hold_sealed_service_backup_destination
            from .windows_security import _hold_windows_reset_evidence
            with ExitStack() as backup_guard:
                if exists(closeout):
                    with _hold_windows_reset_evidence(root,closeout.name,root_id,owner) as raw:
                        decoded=_decode_closeout(raw,root,root_id,owner,operation_id,"AWQM",disposition)
                    proof=decoded.terminal.manifest.prepared.proof
                else:
                    p=_read_native_preparation(root,installed,operation_id=operation_id,root_identity=root_id,
                        owner=owner,registration_name="AWQM",authorized=authorized)
                    proof=p.proof
                if permit is not None and permit(proof) is not True:raise RecoveryRequired()
                backup_held=(backup_guard.enter_context(hold_sealed_service_backup_destination(proof,authorized=authorized))
                            if proof.intent.backup and disposition=="commit" else None)
                def gate():
                    return (authorized() is True and (permit is None or permit(proof) is True)
                            and (backup_held is None or backup_held() is True))
                if not gate():raise RecoveryRequired()
                if not exists(closeout):
                    if not exists(root/_terminal_leaf(p)):
                        if not exists(root/_transfer_leaf(p)):
                            _prepare_native_transfer_locked(p,installed,authorized=gate)
                        limit=len(p.proof.plan.purge_files)+2*len(p.proof.plan.mixed_databases)
                        final=(("held",)*len(p.proof.plan.purge_files)+("replacement_present",)*len(p.proof.plan.mixed_databases)
                               if disposition=="commit" else ("untouched",)*(len(p.proof.plan.purge_files)+len(p.proof.plan.mixed_databases)))
                        for _ in range(limit+1):
                            phases=_advance_native_transfer_locked(p,installed,rollback=disposition=="rollback",
                                                                   authorized=gate)
                            if phases==final:break
                        else:raise RecoveryRequired()
                        _persist_native_terminal_locked(p,installed,disposition=disposition,authorized=gate)
                    _persist_closeout_locked(p,installed,disposition=disposition,authorized=gate)
                return _finish_closeout_locked(root,installed,operation_id=operation_id,root_id=root_id,owner=owner,
                     registration_name="AWQM",disposition=disposition,authorized=gate)
