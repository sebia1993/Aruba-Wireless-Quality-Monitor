"""Bounded native Service snapshot; not a reset, recovery, or live UI route.

Reuse the Desktop projection, exclusive-copy and exact-readback primitives
only after independently proving Service custody and external destination.
"""
from contextlib import ExitStack,contextmanager
from pathlib import Path,PureWindowsPath
from re import fullmatch
from secrets import token_hex

from .data_reset import StalePlan
from .data_reset_fence import RecoveryRequired
from .service_reset_backup_scope import (review_service_backup_coverage,
    bind_service_backup_review,validate_service_backup_receipt)
from .service_reset_transaction import ServiceTransactionProof,_native_installed,_snapshot_under_guard
from .service_config import load_config
from . import service_reset_admission as admission
from .service_reset_custody import _acl_proof
from .windows_reset_backup import (_native_errors,_create_held_snapshot,_hold_verified_snapshot,
    _refuse_sidecars,COPY_LIMIT,_MAX_FILES,WindowsResetBackupReview)
from .windows_security import (_hold_approved_reset_root,_hold_reset_handle,
    _read_reset_content_receipt,_reset_handle_metadata,current_sid,check_reset_stage_handle_acl)
from .uninstall_scope import _parts


def _external_destination(raw,excluded_roots):
    path=PureWindowsPath(raw)
    if (str(path)!=raw or not path.is_absolute() or not fullmatch(r"[A-Za-z]:",path.drive)
            or len(path.parts)<2 or not excluded_roots):
        raise RecoveryRequired()
    try:
        _parts("/".join(path.parts[1:]))
        for value in excluded_roots:
            root=PureWindowsPath(value)
            if not root.is_absolute() or not fullmatch(r"[A-Za-z]:",root.drive):
                raise RecoveryRequired()
            if path.is_relative_to(root) or root.is_relative_to(path):
                raise RecoveryRequired()
    except ValueError:
        raise RecoveryRequired() from None
    return path


def _excluded_machine_roots():
    """Conservatively exclude all profiles and machine application roots."""
    import os,winreg
    from win32com.shell import shell,shellcon
    roots=[shell.SHGetFolderPath(0,constant,0,0) for constant in
           (shellcon.CSIDL_COMMON_APPDATA,shellcon.CSIDL_PROGRAM_FILES)]
    with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE,
        r"SOFTWARE\Microsoft\Windows NT\CurrentVersion\ProfileList",
        0,winreg.KEY_READ|winreg.KEY_WOW64_64KEY) as profiles:
        roots.append(os.path.expandvars(winreg.QueryValueEx(profiles,"ProfilesDirectory")[0]))
        index=0
        while True:
            try:name=winreg.EnumKey(profiles,index)
            except OSError as exc:
                if getattr(exc,"winerror",None)!=259:raise
                break
            index+=1
            if index>4096:raise RecoveryRequired()
            with winreg.OpenKey(profiles,name) as profile:
                value,kind=winreg.QueryValueEx(profile,"ProfileImagePath")
                if kind not in (winreg.REG_SZ,winreg.REG_EXPAND_SZ) or type(value) is not str:
                    raise RecoveryRequired()
                roots.append(os.path.expandvars(value))
    if any(type(root) is not str or not root or "%" in root for root in roots):
        raise RecoveryRequired()
    return tuple(roots)


# VERIFICATION REF ONLY: fixed stage labels, never data or path text.
VERIFICATION_BACKUP_STAGE="not-started"

@contextmanager
def _hold_external_destination(proof,destination):
    global VERIFICATION_BACKUP_STAGE
    VERIFICATION_BACKUP_STAGE="external-excluded-roots"
    owner=proof.seal.administrator_sid
    roots=(*_excluded_machine_roots(),str(proof.plan.root),str(_native_installed()))
    VERIFICATION_BACKUP_STAGE="external-path-admission"
    path=_external_destination(str(destination),roots)
    VERIFICATION_BACKUP_STAGE="external-root-hold"
    with _hold_approved_reset_root(path,inserting_child=True,acl_owner=owner) as (folder,obj):
        VERIFICATION_BACKUP_STAGE="external-owner"
        if obj.identity==proof.intent.root_identity or current_sid()!=owner:
            raise RecoveryRequired()
        yield folder,obj
        VERIFICATION_BACKUP_STAGE="external-revalidation"
        if current_sid()!=owner or obj.identity!=_reset_handle_metadata(obj.handle,
                directory=True,volume=obj.identity[0]).identity:
            raise RecoveryRequired()
        check_reset_stage_handle_acl(obj.handle,owner,require_protected=True)
        if roots!=(*_excluded_machine_roots(),str(proof.plan.root),str(_native_installed())):
            raise RecoveryRequired()


@contextmanager
def _held_proof(proof,authorized):
    if type(proof) is not ServiceTransactionProof or not callable(authorized) or authorized() is not True:
        raise RecoveryRequired()
    review_service_backup_coverage(proof)
    review=proof.custody.review
    cfg=load_config(proof.plan.root)
    with admission._held_service(proof.plan.root,review.operation,cfg) as checked:
        installed=_native_installed()
        def revalidate():
            if (authorized() is not True or checked()!=proof.intent.root_identity
                or _snapshot_under_guard(review,cfg,intent_id=proof.intent.id,
                    installed=installed,authorized=authorized)!=proof):
                raise RecoveryRequired()
            return True
        revalidate();yield revalidate;revalidate()


def review_service_external_backup(proof,destination,*,authorized,partial_acknowledged):
    """Read-only exact external directory review; no automatic backup/reset."""
    global VERIFICATION_BACKUP_STAGE
    VERIFICATION_BACKUP_STAGE="source-proof-hold"
    if partial_acknowledged is not True:
        raise RecoveryRequired()
    with _native_errors(),_held_proof(proof,authorized) as checked:
        with _hold_external_destination(proof,destination) as (path,obj):
            VERIFICATION_BACKUP_STAGE="source-proof-revalidation"
            checked()
            VERIFICATION_BACKUP_STAGE="destination-bind-review"
            return bind_service_backup_review(proof,destination=str(path),
                destination_identity=obj.identity,snapshot_id=token_hex(16),
                partial_acknowledged=partial_acknowledged)


@contextmanager
def _held_service_sources(proof,coverage,authorized,*,inserting_child=False):
    import win32file,win32con
    volume=proof.intent.root_identity[0];sid=proof.seal.service_sid
    originals={name:(parent,record,acl) for name,parent,record,acl in proof.custody.file_proofs}
    directories={name:(ident,acl) for name,ident,acl in proof.custody.directory_proofs}
    if not 0<len(coverage.selected)<=_MAX_FILES or sum(originals[name][1][1] for name in coverage.selected)>COPY_LIMIT:
        raise RecoveryRequired()
    with _hold_approved_reset_root(proof.plan.root,inserting_child=inserting_child) as (root,base),ExitStack() as stack:
        root=Path(root);held={"":base};sources=[]
        if base.identity!=proof.intent.root_identity or _acl_proof(root,sid)!=directories[""][1]:
            raise RecoveryRequired()
        for name in coverage.selected:
            path=root/name; parts=name.split("/")
            for index in range(1,len(parts)):
                parent="/".join(parts[:index])
                if parent not in held:
                    obj=stack.enter_context(_hold_reset_handle(root/parent,directory=True,volume=volume,acl_owner=None))
                    if (obj.identity,_acl_proof(root/parent,sid))!=directories[parent]:
                        raise RecoveryRequired()
                    held[parent]=obj
            parent,expected,acl=originals[name]
            if held["/".join(parts[:-1])].identity!=parent or authorized() is not True:
                raise RecoveryRequired()
            _refuse_sidecars(path,volume)
            obj=stack.enter_context(_hold_reset_handle(path,directory=False,volume=volume,acl_owner=None,read_content=True))
            if _acl_proof(path,sid)!=acl or _read_reset_content_receipt(obj,volume=volume)!=expected:
                raise RecoveryRequired()
            win32file.SetFilePointer(obj.handle,0,win32con.FILE_BEGIN)
            sources.append((name,path,obj))
        yield tuple(sources)
        for name,path,obj in sources:
            _refuse_sidecars(path,volume)
            win32file.SetFilePointer(obj.handle,0,win32con.FILE_BEGIN)
            if (authorized() is not True or _acl_proof(path,sid)!=originals[name][2]
                    or _read_reset_content_receipt(obj,volume=volume)!=originals[name][1]):
                raise RecoveryRequired()
        for name,obj in held.items():
            if (_reset_handle_metadata(obj.handle,directory=True,volume=volume).identity,
                    _acl_proof(root/name,sid))!=directories[name]:
                raise RecoveryRequired()


@contextmanager
def _held_service_backup_review(proof,review,authorized):
    if type(review) is not WindowsResetBackupReview or not callable(authorized) or authorized() is not True:
        raise RecoveryRequired()
    expected=bind_service_backup_review(proof,destination=str(review.destination),
        destination_identity=review.destination_identity,snapshot_id=review.snapshot_id,
        partial_acknowledged=True)
    if expected!=review:
        raise RecoveryRequired()
    with _native_errors(),_held_proof(proof,authorized) as checked:
        with _hold_external_destination(proof,review.destination) as (destination,obj):
            if obj.identity!=review.destination_identity:
                raise RecoveryRequired()
            with _held_service_sources(proof,review.partial_coverage,authorized) as sources:
                yield destination/("AWQM-reset-"+review.snapshot_id),sources
            checked()


def create_service_external_backup(proof,review,*,authorized):
    """Candidate snapshot copy. No overwrite, deletion or startup marker."""
    with _held_service_backup_review(proof,review,authorized) as (path,sources):
        receipt=_create_held_snapshot(path,sources,review,authorized)
        validate_service_backup_receipt(proof,review,receipt)
    return verify_service_external_backup(proof,review,receipt,authorized=authorized)


@contextmanager
def hold_verified_service_external_backup(proof,review,receipt,*,authorized):
    validate_service_backup_receipt(proof,review,receipt)
    with _held_service_backup_review(proof,review,authorized) as (path,sources):
        with _hold_verified_snapshot(path,sources,review,receipt,authorized) as checked:
            yield checked


def verify_service_external_backup(proof,review,receipt,*,authorized):
    with hold_verified_service_external_backup(proof,review,receipt,authorized=authorized) as checked:
        return checked


@contextmanager
def hold_prearm_service_backup_locked(backed,*,authorized):
    """Caller already holds Service runtime and exact SCM/owner gates.

    Original source and external copies remain open across marker publication.
    This intentionally does not reacquire the non-reentrant Service locks.
    """
    from .service_reset_transaction import _without_service_backup
    base=_without_service_backup(backed);receipt=backed.backup_receipt;review=receipt.review
    validate_service_backup_receipt(base,review,receipt)
    with _native_errors(),_hold_external_destination(base,review.destination) as (destination,obj):
        if obj.identity!=review.destination_identity:raise RecoveryRequired()
        with _held_service_sources(base,review.partial_coverage,authorized,inserting_child=True) as sources:
            with _hold_verified_snapshot(destination/("AWQM-reset-"+review.snapshot_id),
                                         sources,review,receipt,authorized):
                with hold_sealed_service_backup_destination(backed,authorized=authorized) as held:
                    yield held
                    if not held():raise RecoveryRequired()


@contextmanager
def hold_sealed_service_backup_destination(backed,*,authorized):
    """Independently verify exact copied bytes after the original may be gone.

    The protected transaction binds original custody and projected digest;
    no live Service config/source data is required for this recovery proof.
    """
    from hashlib import sha256
    from .service_reset_transaction import _without_service_backup
    from .windows_reset_backup import _payload,_MANIFEST,_check_closed_aggregate
    from .reset_backup_logical import radio_aggregate
    if not backed.intent.backup or authorized() is not True:raise RecoveryRequired()
    base=_without_service_backup(backed);receipt=backed.backup_receipt;review=receipt.review
    validate_service_backup_receipt(base,review,receipt)
    with _native_errors(),_hold_external_destination(base,review.destination) as (destination,obj),ExitStack() as stack:
        if obj.identity!=review.destination_identity:raise RecoveryRequired()
        snapshot=destination/("AWQM-reset-"+review.snapshot_id);volume=obj.identity[0];owner=review.owner
        directory=stack.enter_context(_hold_reset_handle(snapshot,directory=True,volume=volume,acl_owner=owner))
        if directory.identity!=receipt.directory:raise RecoveryRequired()
        members=[]
        for name,leaf,_,size,_,digest,identity in receipt.rows:
            copied=stack.enter_context(_hold_reset_handle(snapshot/leaf,directory=False,volume=volume,
                acl_owner=owner,read_content=True))
            check_reset_stage_handle_acl(copied.handle,owner,require_protected=True)
            if (copied.identity!=identity or _read_reset_content_receipt(copied,volume=volume)[3]!=digest
                or radio_aggregate(name) and copied.size!=size or authorized() is not True):
                raise RecoveryRequired()
            if radio_aggregate(name):_check_closed_aggregate(snapshot/leaf)
            members.append((leaf,copied))
        marker=stack.enter_context(_hold_reset_handle(snapshot/_MANIFEST,directory=False,volume=volume,
            acl_owner=owner,read_content=True))
        payload=_payload(review,receipt.directory,receipt.rows)
        if marker.identity!=receipt.manifest or marker.size!=len(payload) or _read_reset_content_receipt(marker,volume=volume)[3]!=sha256(payload).hexdigest():
            raise RecoveryRequired()
        members.append((_MANIFEST,marker))
        def held():
            if authorized() is not True or {path.name for path in Path(snapshot).iterdir()}!={name for name,_ in members}:
                return False
            check_reset_stage_handle_acl(directory.handle,owner,require_protected=True)
            for _,member in members:
                check_reset_stage_handle_acl(member.handle,owner,require_protected=True)
                if _reset_handle_metadata(member.handle,directory=False,volume=volume)!=member:return False
            return True
        if not held():raise RecoveryRequired()
        yield held
        if not held():raise RecoveryRequired()
