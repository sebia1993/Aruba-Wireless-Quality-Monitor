"""Bounded Service transfer/rollback and terminal evidence (no product route).

Only a protected Service preparation and native move manifest may reach the
held-handle mover. Existing HISTORY scrubbers and custody classifiers are
shared. Native admission currently requires protected original file ACLs;
inherited ACL restoration and terminal/control cleanup are not yet admitted.
"""
from contextlib import ExitStack
from dataclasses import dataclass,field
from datetime import datetime,timezone
from hashlib import sha256
import json
from pathlib import Path

from .data_reset import StalePlan
from .data_reset_fence import RecoveryRequired
from .data_reset_journal import classify_mixed_transfer,_transfer_progress
from .windows_history_purge import classify_history_custody
from .service_reset_transaction import ServicePreparedReceipt
from .service_reset_seal import _canonical,_identity,_valid_text,_HEX
from .uninstall_scope import _unique_fields

_MAX=8*1024*1024


def _receipt_value(receipt):
    identity,size,modified,digest=receipt
    if (type(size) is not int or not 0<size<2**63 or not isinstance(modified,datetime)
            or modified.utcoffset() is None or not _valid_text(digest,_HEX)):
        raise StalePlan("invalid Service transfer receipt")
    return _identity(identity),size,modified.astimezone(timezone.utc).isoformat(timespec="microseconds"),digest


@dataclass(frozen=True,slots=True,repr=False)
class ServiceTransferManifest:
    prepared: ServicePreparedReceipt=field(repr=False)
    holding: tuple=field(repr=False)
    stage: tuple|None=field(repr=False)
    replacements: tuple=field(repr=False)

    @property
    def targets(self):
        plan=self.prepared.proof.plan
        return tuple(plan.purge_files)+tuple(sorted(plan.mixed_databases))

    def bytes(self):
        value=_canonical({"format":"awqm-service-transfer-1","intent":self.prepared.proof.intent.id,
            "before":sha256(self.prepared.proof.bytes()).hexdigest(),
            "prepared_ids":[self.prepared.marker_identity,self.prepared.seal_identity,self.prepared.transaction_identity],
            "holding":self.holding,"stage":self.stage,
            "replacements":[(name,_receipt_value(receipt),acl.hex()) for name,receipt,acl in self.replacements]})
        if len(value)>_MAX:
            raise StalePlan("Service transfer manifest exceeds bound")
        return value


def _originals(prepared):
    return {name:(receipt,acl) for name,_,receipt,acl in prepared.proof.custody.file_proofs}


def create_transfer_manifest(prepared,holding,stage,replacements):
    try:
        if type(prepared) is not ServicePreparedReceipt or type(replacements) is not tuple:
            raise ValueError()
        plan=prepared.proof.plan
        if plan.scope!="service" or not plan.purge_files and not plan.mixed_databases:
            raise ValueError()
        targets=tuple(plan.purge_files)+tuple(sorted(plan.mixed_databases))
        if len(set(targets))!=len(targets) or len(targets)>10000:
            raise ValueError()
        originals=_originals(prepared)
        if not set(targets)<=originals.keys():
            raise ValueError()
        seen={prepared.proof.intent.root_identity,prepared.marker_identity,prepared.seal_identity,prepared.transaction_identity}
        seen.update(identity for _,identity,_ in prepared.proof.custody.directory_proofs)
        seen.update(receipt[0] for receipt,_ in originals.values())
        volume=prepared.proof.intent.root_identity[0]
        for ident in (holding, *((stage,) if stage is not None else ())):
            if _identity(ident)[0]!=volume or ident in seen:
                raise ValueError()
            seen.add(ident)
        if bool(stage is not None)!=bool(plan.mixed_databases) or tuple(row[0] for row in replacements)!=tuple(sorted(plan.mixed_databases)):
            raise ValueError()
        for name,receipt,acl in replacements:
            ident=_receipt_value(receipt)[0]
            if ident[0]!=volume or ident in seen or acl!=originals[name][1]:
                raise ValueError()
            seen.add(ident)
        return ServiceTransferManifest(prepared,holding,stage,replacements)
    except Exception:
        raise StalePlan("unverified Service transfer manifest") from None


def decode_transfer_manifest(raw,prepared):
    try:
        if type(raw) is not bytes or not 0<len(raw)<=_MAX:
            raise ValueError()
        row=json.loads(raw.decode("ascii"),object_pairs_hook=_unique_fields)
        if type(row) is not dict or row.keys()!={"format","intent","before","prepared_ids","holding","stage","replacements"}:
            raise ValueError()
        replacements=[]
        for name,receipt,acl in row["replacements"]:
            ident,size,modified,digest=receipt
            if not _valid_text(acl,_HEX):
                raise ValueError()
            replacements.append((name,(_identity(ident),size,datetime.fromisoformat(modified),digest),bytes.fromhex(acl)))
        result=create_transfer_manifest(prepared,_identity(row["holding"]),
                    _identity(row["stage"]) if row["stage"] is not None else None,tuple(replacements))
        if result.bytes()!=raw:
            raise ValueError()
        return result
    except Exception:
        raise StalePlan("Service transfer manifest invalid or foreign") from None


def classify_service_transfer(manifest,observed):
    if type(manifest) is not ServiceTransferManifest or type(observed) is not tuple or len(observed)!=len(manifest.targets):
        raise RecoveryRequired()
    originals=_originals(manifest.prepared)
    replacements={name:(receipt,acl) for name,receipt,acl in manifest.replacements}
    states=[]
    for name,slots in zip(manifest.targets,observed,strict=True):
        if type(slots) is not tuple or len(slots)!=3:
            raise RecoveryRequired()
        if name in replacements:
            states.append(classify_mixed_transfer(originals[name],replacements[name],slots))
        else:
            if slots[2] is not None:
                raise RecoveryRequired()
            states.append(classify_history_custody(originals[name],slots[0],slots[1]))
    _transfer_progress(tuple("replacement_present" if state=="held" else state for state in states))
    return tuple(states)


@dataclass(frozen=True,slots=True)
class ServiceMove:
    index: int
    action: str


def next_service_move(manifest,phases,*,rollback):
    if type(rollback) is not bool or type(phases) is not tuple or len(phases)!=len(manifest.targets):
        raise RecoveryRequired()
    mixed=set(manifest.prepared.proof.plan.mixed_databases)
    for name,state in zip(manifest.targets,phases,strict=True):
        if state not in (("untouched","original_held","replacement_present") if name in mixed else ("untouched","held")):
            raise RecoveryRequired()
    progress=_transfer_progress(tuple("replacement_present" if state=="held" else state for state in phases))
    indexes=range(len(progress)-1,-1,-1) if rollback else range(len(progress))
    for index in indexes:
        status=progress[index]
        if status==(0 if rollback else 2):
            continue
        if rollback:
            action="unpublish_replacement" if phases[index]=="replacement_present" else "restore_original"
        else:
            action="publish_replacement" if phases[index]=="original_held" else "hold_original"
        return ServiceMove(index+1,action)
    return None


def native_target_leaf(manifest,step):
    """Allow only the exact target derived from the protected manifest."""
    if (type(manifest) is not ServiceTransferManifest or type(step) is not ServiceMove
            or type(step.index) is not int or not 1<=step.index<=len(manifest.targets)):
        raise RecoveryRequired()
    name=manifest.targets[step.index-1]
    if step.action=="hold_original":
        return f"{step.index:05d}.service-original"
    if step.action=="restore_original":
        return name.rsplit("/",1)[-1]
    if name not in manifest.prepared.proof.plan.mixed_databases:
        raise RecoveryRequired()
    if step.action=="publish_replacement":
        return name.rsplit("/",1)[-1]
    if step.action=="unpublish_replacement":
        return f"{step.index:05d}.service-sqlite"
    raise RecoveryRequired()


@dataclass(frozen=True,slots=True,repr=False)
class ServiceTerminal:
    manifest: ServiceTransferManifest=field(repr=False)
    disposition: str
    phases: tuple
    def bytes(self):
        return _canonical({"format":"awqm-service-terminal-1","intent":self.manifest.prepared.proof.intent.id,
            "transfer":sha256(self.manifest.bytes()).hexdigest(),"disposition":self.disposition,"phases":self.phases})
    def public(self):
        return {"terminal_evidenced":True,"disposition":self.disposition,"can_execute":False}


def create_terminal(manifest,phases,disposition):
    if disposition not in ("commit","rollback") or next_service_move(manifest,phases,rollback=disposition=="rollback") is not None:
        raise RecoveryRequired()
    return ServiceTerminal(manifest,disposition,phases)


def _transfer_leaf(prepared):
    return ".awqm-reset-service-transfer-"+prepared.proof.intent.id


def _terminal_leaf(prepared):
    return ".awqm-reset-service-terminal-"+prepared.proof.intent.id


def _holding_name(prepared):
    return ".awqm-reset-service-originals-"+prepared.proof.intent.id


def _stage_name(prepared):
    return ".awqm-reset-service-stage-"+prepared.proof.intent.id


def _protected_acl(path):
    # Native qualification is intentionally limited to protected ACLs
    # whose exact owner and permissions can be preserved on same-volume moves.
    import win32security as security
    from .service_reset_custody import _acl_proof
    flags=security.OWNER_SECURITY_INFORMATION|security.DACL_SECURITY_INFORMATION
    descriptor=security.GetNamedSecurityInfo(str(path),security.SE_FILE_OBJECT,flags)
    if not descriptor.GetSecurityDescriptorControl()[0]&security.SE_DACL_PROTECTED:
        raise StalePlan("inherited Service reset ACL requires separate qualification")
    return descriptor


def _clone_protected_acl(source,target,service_sid,expected):
    import win32security as security
    from .service_reset_custody import _acl_proof
    descriptor=_protected_acl(source)
    if _acl_proof(source,service_sid)!=expected:
        raise StalePlan("Service source ACL changed")
    flags=security.OWNER_SECURITY_INFORMATION|security.DACL_SECURITY_INFORMATION|security.PROTECTED_DACL_SECURITY_INFORMATION
    security.SetNamedSecurityInfo(str(target),security.SE_FILE_OBJECT,flags,
        descriptor.GetSecurityDescriptorOwner(),None,descriptor.GetSecurityDescriptorDacl(),None)
    if _acl_proof(target,service_sid)!=expected:
        raise StalePlan("Service replacement ACL cannot be preserved")


def _slot(path,volume,sid):
    from .windows_security import _hold_reset_handle,_read_reset_content_receipt
    from .service_reset_custody import _acl_proof
    try:
        with _hold_reset_handle(path,directory=False,volume=volume,acl_owner=None,read_content=True) as item:
            acl=_acl_proof(path,sid)
            receipt=_read_reset_content_receipt(item,volume=volume)
            if _acl_proof(path,sid)!=acl:
                raise RecoveryRequired()
            return receipt,acl
    except Exception as exc:
        if getattr(exc,"winerror",None)==2:
            return None
        raise


def _observe_native(manifest,*,authorized):
    """Reconstruct exact slot progression, identity and original ACL evidence."""
    from .windows_security import _hold_approved_reset_root,_hold_reset_handle,_reset_stage_names,_require_no_windows_reset_companions
    from .service_reset_custody import _acl_proof
    proof=manifest.prepared.proof; root=proof.plan.root; sid=proof.seal.service_sid
    owner=proof.seal.administrator_sid; volume=proof.intent.root_identity[0]
    originals=_originals(manifest.prepared); targets=set(manifest.targets)
    with _hold_approved_reset_root(root) as (_,base), ExitStack() as held:
        if base.identity!=proof.intent.root_identity or authorized() is not True:
            raise RecoveryRequired()
        for name,identity,acl in proof.custody.directory_proofs:
            path=root/name
            obj=base if not name else held.enter_context(_hold_reset_handle(path,directory=True,volume=volume,acl_owner=None))
            if obj.identity!=identity or _acl_proof(path,sid)!=acl:
                raise RecoveryRequired()
        hold_path=root/_holding_name(manifest.prepared)
        hold=held.enter_context(_hold_reset_handle(hold_path,directory=True,volume=volume,acl_owner=owner))
        if hold.identity!=manifest.holding:
            raise RecoveryRequired()
        stage_path=root/_stage_name(manifest.prepared)
        if manifest.stage is not None:
            stage=held.enter_context(_hold_reset_handle(stage_path,directory=True,volume=volume,acl_owner=owner))
            if stage.identity!=manifest.stage:
                raise RecoveryRequired()
        for name,original in originals.items():
            if name not in targets and _slot(root/name,volume,sid)!=original:
                raise RecoveryRequired()
        states=[]; expected_holding=[]; expected_stage=[]
        mixed=set(proof.plan.mixed_databases)
        for index,name in enumerate(manifest.targets,1):
            if name in mixed:
                _require_no_windows_reset_companions(root/name,volume=volume)
            a=_slot(root/name,volume,sid)
            b=_slot(hold_path/f"{index:05d}.service-original",volume,sid)
            c=_slot(stage_path/f"{index:05d}.service-sqlite",volume,sid) if name in mixed else None
            if b is not None: expected_holding.append(f"{index:05d}.service-original")
            if c is not None: expected_stage.append(f"{index:05d}.service-sqlite")
            states.append((a,b,c))
        if (_reset_stage_names(hold_path,len(manifest.targets)+1)!=tuple(expected_holding)
                or manifest.stage is not None and _reset_stage_names(stage_path,len(manifest.targets)+1)!=tuple(expected_stage)
                or authorized() is not True):
            raise RecoveryRequired()
        return classify_service_transfer(manifest,tuple(states))


def _prepare_native_transfer_locked(prepared,installed,*,authorized):
    """Prepare protected holding and scrubbed HISTORY copies; no original move."""
    import win32file
    from .windows_reset_prepare import _private_security,_copy_native,_scrub_copy,_hold_staged_during_sqlite
    from .windows_security import (_hold_approved_reset_root,_hold_reset_handle,
        _require_no_windows_reset_companions,_write_private_reset_evidence,_hold_windows_reset_evidence)
    from .service_reset_transaction import _read_native_preparation
    proof=prepared.proof; root=proof.plan.root; owner=proof.seal.administrator_sid
    sid=proof.seal.service_sid; volume=proof.intent.root_identity[0]
    def current():
        return _read_native_preparation(root,installed,operation_id=proof.intent.id,
            root_identity=proof.intent.root_identity,owner=owner,registration_name=proof.seal.registration.name,
            authorized=authorized)==prepared
    if not current():
        raise RecoveryRequired()
    originals=_originals(prepared)
    targets=tuple(proof.plan.purge_files)+tuple(sorted(proof.plan.mixed_databases))
    # Reject unsafe ACLs before staging, even when the slot content is exact.
    for name in targets:
        _protected_acl(root/name)
        if _slot(root/name,volume,sid)!=originals[name]:
            raise RecoveryRequired()
    holding_path=root/_holding_name(prepared); stage_path=root/_stage_name(prepared)
    replacements=[]; stage_id=None
    with _hold_approved_reset_root(root,inserting_child=True) as (_,base):
        if base.identity!=proof.intent.root_identity or not current():
            raise RecoveryRequired()
        win32file.CreateDirectory(str(holding_path),_private_security(owner,descendants=True))
        with _hold_reset_handle(holding_path,directory=True,volume=volume,acl_owner=owner) as holding:
            holding_id=holding.identity
        if proof.plan.mixed_databases:
            win32file.CreateDirectory(str(stage_path),_private_security(owner,descendants=True))
            with _hold_reset_handle(stage_path,directory=True,volume=volume,acl_owner=owner,
                                    move="destination") as stage:
                stage_id=stage.identity
                for index,name in enumerate(targets,1):
                    if name not in proof.plan.mixed_databases:
                        continue
                    live=root/name
                    _require_no_windows_reset_companions(live,volume=volume)
                    if not current():
                        raise RecoveryRequired()
                    candidate=stage_path/f"{index:05d}.service-sqlite"
                    with _hold_reset_handle(live,directory=False,volume=volume,acl_owner=None,read_content=True) as source:
                        if source.identity!=originals[name][0][0]:
                            raise RecoveryRequired()
                        identity,digest=_copy_native(source,candidate,volume=volume,owner=owner,authorized=current)
                        if digest!=originals[name][0][3]:
                            raise RecoveryRequired()
                    with _hold_staged_during_sqlite(candidate,identity,owner):
                        _scrub_copy(Path(candidate),name)
                    _clone_protected_acl(live,candidate,sid,originals[name][1])
                    observed=_slot(candidate,volume,sid)
                    if observed is None or observed[0][0]!=identity:
                        raise RecoveryRequired()
                    replacements.append((name,*observed))
    manifest=create_transfer_manifest(prepared,holding_id,stage_id,tuple(replacements))
    if _observe_native(manifest,authorized=current)!=("untouched",)*len(targets):
        raise RecoveryRequired()
    data=manifest.bytes()
    ident=_write_private_reset_evidence(root,_transfer_leaf(prepared),proof.intent.root_identity,
                                        owner,data,authorized=current)
    with _hold_windows_reset_evidence(root,_transfer_leaf(prepared),proof.intent.root_identity,owner,
                                      include_identity=True) as observed:
        if observed!=(ident,data) or decode_transfer_manifest(observed[1],prepared)!=manifest or not current():
            raise RecoveryRequired()
    return manifest


def _move_native_locked(manifest,step,*,authorized):
    """Move one exact NTFS member; no overwrite or path fallback."""
    from .windows_security import (_hold_approved_reset_root,_hold_reset_handle,_hold_reset_move_endpoint,
                                   _read_reset_content_receipt,rename_held_reset_object,_require_no_windows_reset_companions)
    from .service_reset_custody import _acl_proof
    proof=manifest.prepared.proof; root=proof.plan.root; volume=proof.intent.root_identity[0]
    owner=proof.seal.administrator_sid; sid=proof.seal.service_sid
    name=manifest.targets[step.index-1]
    mixed=name in proof.plan.mixed_databases
    originals=_originals(manifest.prepared)
    replacements={n:(r,a) for n,r,a in manifest.replacements}
    source_live=step.action in ("hold_original","unpublish_replacement")
    candidate=step.action in ("publish_replacement","unpublish_replacement")
    receipt,acl=(replacements if candidate else originals)[name]
    live=root/name; holding=root/_holding_name(manifest.prepared)
    private=root/_stage_name(manifest.prepared) if candidate else holding
    private_leaf=(f"{step.index:05d}.service-sqlite" if candidate else f"{step.index:05d}.service-original")
    private_file=private/private_leaf
    source,dest=(live,private_file) if source_live else (private_file,live)
    with _hold_approved_reset_root(root,inserting_child=not source_live and live.parent==root) as (_,base),ExitStack() as held:
        if base.identity!=proof.intent.root_identity or authorized() is not True:
            raise RecoveryRequired()
        parent=base
        parents={n:(i,a) for n,i,a in proof.custody.directory_proofs}
        parts=name.split("/")[:-1]
        for i in range(1,len(parts)+1):
            relative="/".join(parts[:i])
            parent=held.enter_context(_hold_reset_handle(root/relative,directory=True,volume=volume,
                acl_owner=None,**({"move":"destination"} if not source_live and i==len(parts) else {})))
            if (parent.identity,_acl_proof(root/relative,sid))!=parents[relative]:
                raise RecoveryRequired()
        private_parent=held.enter_context(_hold_reset_handle(private,directory=True,volume=volume,
            acl_owner=owner,**({"move":"destination"} if source_live else {})))
        if private_parent.identity!=(manifest.stage if candidate else manifest.holding):
            raise RecoveryRequired()
        if mixed:
            _require_no_windows_reset_companions(live,volume=volume)
        with _hold_reset_move_endpoint(source,expected_identity=receipt[0],directory=False,owner_sid=None) as item:
            _protected_acl(source)
            if (_acl_proof(source,sid)!=acl or _read_reset_content_receipt(item,volume=volume)!=receipt
                    or _slot(dest,volume,sid) is not None or authorized() is not True):
                raise RecoveryRequired()
            rename_held_reset_object(item,private_parent if source_live else parent,dest.name,
                                     service_target=(manifest,step))
        if _slot(dest,volume,sid)!=(receipt,acl):
            raise RecoveryRequired()


def _advance_native_transfer_locked(prepared,installed,*,rollback,authorized):
    """One independently authorized native step under caller-held Service locks."""
    from .windows_security import _hold_windows_reset_evidence
    from .service_reset_transaction import _read_native_preparation
    proof=prepared.proof; root=proof.plan.root; owner=proof.seal.administrator_sid
    def current():
        return _read_native_preparation(root,installed,operation_id=proof.intent.id,
            root_identity=proof.intent.root_identity,owner=owner,registration_name=proof.seal.registration.name,
            authorized=authorized)==prepared
    if not current():
        raise RecoveryRequired()
    try:
        (root/_terminal_leaf(prepared)).lstat()
    except FileNotFoundError:
        pass
    else:
        raise RecoveryRequired()
    with _hold_windows_reset_evidence(root,_transfer_leaf(prepared),proof.intent.root_identity,owner,
                                      inserting_child=True) as data:
        manifest=decode_transfer_manifest(data,prepared)
        phases=_observe_native(manifest,authorized=current)
        step=next_service_move(manifest,phases,rollback=rollback)
        if step is None:
            return phases
        _move_native_locked(manifest,step,authorized=current)
        changed=_observe_native(manifest,authorized=current)
        expected=list(phases)
        expected[step.index-1]={"hold_original":"original_held" if step.index-1>=len(proof.plan.purge_files) else "held",
            "restore_original":"untouched","publish_replacement":"replacement_present",
            "unpublish_replacement":"original_held"}[step.action]
        if changed!=tuple(expected):
            raise RecoveryRequired()
        return changed


def _persist_native_terminal_locked(prepared,installed,*,disposition,authorized):
    """Durable terminal evidence only; never dispose files or retire marker."""
    from .windows_security import _hold_windows_reset_evidence,_write_private_reset_evidence
    from .service_reset_transaction import _read_native_preparation
    proof=prepared.proof; root=proof.plan.root; owner=proof.seal.administrator_sid
    def current():
        return _read_native_preparation(root,installed,operation_id=proof.intent.id,
            root_identity=proof.intent.root_identity,owner=owner,registration_name=proof.seal.registration.name,
            authorized=authorized)==prepared
    with _hold_windows_reset_evidence(root,_transfer_leaf(prepared),proof.intent.root_identity,owner) as data:
        manifest=decode_transfer_manifest(data,prepared)
        phases=_observe_native(manifest,authorized=current)
        terminal=create_terminal(manifest,phases,disposition)
    raw=terminal.bytes()
    ident=_write_private_reset_evidence(root,_terminal_leaf(prepared),proof.intent.root_identity,owner,raw,authorized=current)
    with _hold_windows_reset_evidence(root,_terminal_leaf(prepared),proof.intent.root_identity,owner,
                                      include_identity=True) as received:
        if received!=(ident,raw) or not current():
            raise RecoveryRequired()
    return terminal
