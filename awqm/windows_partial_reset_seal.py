"""Candidate V2 private evidence, not an enabled reset route.

V1 complete-backup seals are unchanged. V2 separates all deletion custody
from selected external copies. The native coordinator must independently
hold the exact owner, original handles, private seal and external copies
before any move; decoding this evidence alone never grants permission.
"""
from dataclasses import dataclass
from datetime import datetime,timezone
from hashlib import sha256
import json
import re

from .data_reset import Mode,ResetPlan
from .data_reset_fence import RecoveryRequired
from .data_reset_journal import PendingReset,_decode_bound
from .reset_backup_logical import ResetBackupCoverage,review_reset_backup_coverage
from .uninstall_scope import _unique_fields
from .windows_reset_backup import (WindowsResetBackupReceipt,WindowsResetBackupReview,
    _approved_sources,_leaf,_OBSERVATION_EXPORTS)
from .windows_reset_backup_seal import MAX_SEAL_BYTES,_identity,_hex,_destination
from .collection_policy import POLICY_FILE

_FIELDS={"format","intent","owner","state","coverage","destination","destination_id",
    "directory_id","manifest_id","snapshot_id","files","originals","consent"}


def _canonical(value):
    return (json.dumps(value,ensure_ascii=True,allow_nan=False,sort_keys=True,separators=(",",":"))+"\n").encode("ascii")


def _coverage(coverage):
    return dict(selected=coverage.selected,credentials=coverage.credentials,
                unsupported=coverage.unsupported,retained_count=coverage.retained_count)


def _expected_coverage(plan):
    result=review_reset_backup_coverage(plan)
    _approved_sources(plan,partial_coverage=result)
    return result


def _receipt_value(receipt):
    if type(receipt) is not WindowsResetBackupReceipt or type(receipt.review) is not WindowsResetBackupReview:
        raise RecoveryRequired()
    review=receipt.review
    if type(review.partial_coverage) is not ResetBackupCoverage:
        raise RecoveryRequired()
    return dict(owner=review.owner,state=None,coverage=_coverage(review.partial_coverage),
                destination=str(review.destination),destination_id=review.destination_identity,
                directory_id=receipt.directory,manifest_id=receipt.manifest,
                snapshot_id=review.snapshot_id,files=receipt.rows)


def _selection_digest(plan,receipt):
    return sha256(_canonical([plan.signature,receipt.review.root,_receipt_value(receipt)])).hexdigest()


@dataclass(frozen=True,slots=True,repr=False)
class PartialResetConsent:
    selection_digest:str
    approval_digest:str


def bind_partial_reset_consent(plan,receipt,*,owner_session,reset_receipt,job,
                               partial_acknowledged,final_confirmed):
    """Called only after a *trusted* controller validates its one-use session.

    Binds both consent steps to exact copies without persisting session tokens.
    This is evidence, not itself a session authenticator or reset grant.
    """
    if (partial_acknowledged is not True or final_confirmed is not True
            or type(owner_session) is not str or not 0<len(owner_session)<=256
            or any(type(token) is not str or not re.fullmatch(r"[A-Za-z0-9_-]{32}",token)
                   for token in (reset_receipt,job))
            or type(receipt) is not WindowsResetBackupReceipt
            or type(receipt.review) is not WindowsResetBackupReview
            or receipt.review.partial_coverage!=_expected_coverage(plan)
            or receipt.review.plan_signature!=plan.signature):
        raise RecoveryRequired()
    selection=_selection_digest(plan,receipt)
    approval=sha256(_canonical(["partial-reset-final-confirmed-v2",selection,owner_session,reset_receipt,job])).hexdigest()
    return PartialResetConsent(selection,approval)


@dataclass(frozen=True,slots=True,repr=False)
class PartialResetSeal:
    receipt:WindowsResetBackupReceipt
    approval:PartialResetConsent
    originals:tuple


@dataclass(frozen=True,slots=True,repr=False)
class PartialResetPreparation:
    receipt:WindowsResetBackupReceipt
    approval:PartialResetConsent


def _intent(plan,intent,owner):
    if (type(plan) is not ResetPlan or plan.scope!="desktop" or plan.mode not in (Mode.HISTORY,Mode.FULL)
            or type(intent) is not PendingReset or intent.native is not True or intent.backup is not True or intent.partial_backup is not True
            or intent.scope!=plan.scope or intent.mode is not plan.mode or intent.plan_signature!=plan.signature
            or intent.target_count!=len(plan.purge_files)+len(plan.mixed_databases)
            or type(owner) is not str or not re.fullmatch(r"S-1-(?:[0-9]{1,14}-){1,14}[0-9]{1,10}",owner)
            or _decode_bound(intent.bytes(),"desktop",_identity(intent.root_identity),native=True,allow_partial=True)!=intent):
        raise RecoveryRequired()


def _originals(plan,intent,records):
    """Validate independently captured *all* originals, never backup subset."""
    targets=set(plan.purge_files+plan.mixed_databases)
    if type(records) is not tuple or len(records)!=len(targets):
        raise RecoveryRequired()
    rows=[];files=set();parents={intent.root_identity};names=set()
    parent_paths={"":intent.root_identity}
    reviewed=dict(plan.identities)
    for row in records:
        if type(row) is not tuple or len(row)!=3:raise RecoveryRequired()
        path,parent,original=row
        if type(path) is not str or path not in targets or path in names or type(original) is not tuple or len(original)!=4:
            raise RecoveryRequired()
        parent=_identity(parent)
        identity,size,stamp,digest=original
        identity=_identity(identity)
        if (parent[0]!=intent.root_identity[0] or identity[0]!=parent[0] or identity in files
                or type(size) is not int or size!=reviewed[path][2] or not _hex(digest,64)
                or not isinstance(stamp,datetime) or stamp.utcoffset() is None):
            raise RecoveryRequired()
        if ("/" not in path)!=(parent==intent.root_identity):raise RecoveryRequired()
        folder=path.rpartition("/")[0]
        if folder in parent_paths:
            if parent_paths[folder]!=parent:raise RecoveryRequired()
        elif parent in parent_paths.values():raise RecoveryRequired()
        parent_paths[folder]=parent
        names.add(path);files.add(identity);parents.add(parent)
        rows.append((path,parent,(identity,size,stamp.astimezone(timezone.utc),digest)))
    if names!=targets or files&parents:raise RecoveryRequired()
    return tuple(sorted(rows,key=lambda row:row[0]))


def _encode_originals(rows):
    return [(name,parent,(identity,size,stamp.isoformat(timespec="microseconds"),digest))
            for name,parent,(identity,size,stamp,digest) in rows]


def _decode_originals(rows):
    if type(rows) is not list:raise RecoveryRequired()
    out=[]
    for row in rows:
        if type(row) is not list or len(row)!=3 or type(row[2]) is not list or len(row[2])!=4:
            raise RecoveryRequired()
        name,parent,(identity,size,stamp,digest)=row
        if type(stamp) is not str or not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}\.[0-9]{6}\+00:00",stamp):
            raise RecoveryRequired()
        out.append((name,_identity(parent),(_identity(identity),size,datetime.fromisoformat(stamp),digest)))
    return tuple(out)


def _validate_receipt(plan,intent,owner,value,originals):
    coverage=_expected_coverage(plan)
    if _canonical(value["coverage"])!=_canonical(_coverage(coverage)):raise RecoveryRequired()
    destination=_destination(value["destination"],plan)
    dest,directory,manifest=(_identity(value[k]) for k in ("destination_id","directory_id","manifest_id"))
    file_ids={row[2][0] for row in originals};parent_ids={row[1] for row in originals}
    seen={intent.root_identity,dest,directory,manifest}
    if (len(seen)!=4 or not dest[0]==directory[0]==manifest[0]
            or {dest,directory,manifest}&(file_ids|parent_ids) or not _hex(value["snapshot_id"],32)):
        raise RecoveryRequired()
    files=value["files"]
    source_by_name={name:original for name,_,original in originals}
    selected=_approved_sources(plan,partial_coverage=coverage)
    if type(files) not in (tuple,list) or len(files)!=len(selected):raise RecoveryRequired()
    result=[]
    for number,((name,size),row) in enumerate(zip(selected,files,strict=True),1):
        if type(row) not in (tuple,list) or len(row)!=7:raise RecoveryRequired()
        src,copy=_identity(row[2]),_identity(row[6])
        original=source_by_name[name]
        if (row[0]!=name or row[1]!=_leaf(name,number) or type(row[3]) is not int or row[3]!=size
                or src!=original[0] or size!=original[1] or row[4]!=original[3] or not _hex(row[5],64)
                or (name!=POLICY_FILE and name not in _OBSERVATION_EXPORTS and row[4]!=row[5])
                or copy[0]!=dest[0] or copy in seen or copy in file_ids or copy in parent_ids):
            raise RecoveryRequired()
        seen.add(copy)
        result.append((name,row[1],src,size,row[4],row[5],copy))
    return WindowsResetBackupReceipt(WindowsResetBackupReview(plan.signature,owner,intent.root_identity,
        destination,dest,value["snapshot_id"],coverage),directory,manifest,tuple(result))


def encode_partial_reset_seal(plan,intent,receipt,approval,records):
    value=_receipt_value(receipt)
    _intent(plan,intent,receipt.review.owner)
    if (receipt.review.root!=intent.root_identity or receipt.review.plan_signature!=plan.signature
            or type(approval) is not PartialResetConsent or not _hex(approval.approval_digest,64)
            or approval.selection_digest!=_selection_digest(plan,receipt)):
        raise RecoveryRequired()
    originals=_originals(plan,intent,records)
    value.update(format=2,intent=intent.bytes().decode("ascii"),state=str(plan.root),
                 originals=_encode_originals(originals),consent={
                    "selection":approval.selection_digest,"approval":approval.approval_digest,
                    "omissions_acknowledged":True,"final_confirmed":True})
    raw=_canonical(value)
    if not 0<len(raw)<=MAX_SEAL_BYTES or decode_partial_reset_seal(raw,plan,intent,receipt.review.owner)!=PartialResetSeal(receipt,approval,originals):
        raise RecoveryRequired()
    return raw


def decode_partial_reset_seal(raw,plan,intent,owner):
    _intent(plan,intent,owner)
    try:
        if type(raw) is not bytes or not 0<len(raw)<=MAX_SEAL_BYTES:raise RecoveryRequired()
        value=json.loads(raw.decode("ascii"),object_pairs_hook=_unique_fields)
        if (type(value) is not dict or value.keys()!=_FIELDS or type(value["format"]) is not int or value["format"]!=2
                or value["intent"]!=intent.bytes().decode("ascii") or value["owner"]!=owner
                or value["state"]!=str(plan.root) or _canonical(value)!=raw):
            raise RecoveryRequired()
        originals=_originals(plan,intent,_decode_originals(value["originals"]))
        if _canonical(value["originals"])!=_canonical(_encode_originals(originals)):raise RecoveryRequired()
        receipt=_validate_receipt(plan,intent,owner,value,originals)
        consent=value["consent"]
        if (type(consent) is not dict or consent.keys()!={"selection","approval","omissions_acknowledged","final_confirmed"}
                or consent["omissions_acknowledged"] is not True or consent["final_confirmed"] is not True
                or not _hex(consent["approval"],64) or consent["selection"]!=_selection_digest(plan,receipt)):
            raise RecoveryRequired()
        return PartialResetSeal(receipt,PartialResetConsent(consent["selection"],consent["approval"]),originals)
    except (ValueError,TypeError,IndexError,KeyError,OverflowError,RecursionError):
        raise RecoveryRequired() from None


def require_partial_reset_complete_custody(raw,plan,intent,owner,records):
    proof=decode_partial_reset_seal(raw,plan,intent,owner)
    if _originals(plan,intent,records)!=proof.originals:raise RecoveryRequired()
    return proof


# Read-only native candidate guard. Existing V1 reset recovery deliberately
# does not call this entry point until V2 native orchestration is qualified.
from contextlib import ExitStack,contextmanager


@contextmanager
def hold_partial_backup_destination(plan,intent,raw,owner,*,authorized):
    """Pin verified partial copies during recovery; never require originals.

    The canonical private V2 seal describes full pre-move custody. A separate
    original-custody check remains mandatory for every native transition.
    """
    from pathlib import Path
    import sys
    from .windows_reset_backup import (_holding_destination,_native_errors,_payload,
        _MANIFEST,_check_closed_aggregate)
    from .windows_security import (_hold_reset_handle,_read_reset_content_receipt,
        _reset_handle_metadata,check_reset_stage_handle_acl,current_sid)
    from .portable_settings_backup import decode_device_policy_bundle
    from .reset_management_capsule import REGISTRY_HISTORY,decode_management_continuity,MAX_CAPSULE_BYTES
    from .reset_focus_capsule import FOCUS_HISTORY,decode_focus_observation_capsule
    from .reset_core_hang_capsule import CORE_HISTORY,HANG_HISTORY,decode_core_hang_capsule
    from .collection_policy import MAX_POLICY_BYTES

    if sys.platform!="win32" or not callable(authorized) or authorized() is not True or current_sid()!=owner:
        raise RecoveryRequired()
    proof=decode_partial_reset_seal(raw,plan,intent,owner)
    receipt=proof.receipt
    review=receipt.review
    volume=review.destination_identity[0]
    def admitted():
        return authorized() is True and current_sid()==owner
    with _native_errors(), _holding_destination(plan,review.destination,owner) as (destination,target), ExitStack() as stack:
        if target.identity!=review.destination_identity:raise RecoveryRequired()
        path=destination/("AWQM-reset-"+review.snapshot_id)
        directory=stack.enter_context(_hold_reset_handle(path,directory=True,volume=volume,acl_owner=owner))
        check_reset_stage_handle_acl(directory.handle,owner,require_protected=True)
        if directory.identity!=receipt.directory:raise RecoveryRequired()
        held=[];leaves={_MANIFEST}
        for name,leaf,_,original_size,_,digest,identity in receipt.rows:
            if not admitted():raise RecoveryRequired()
            member=path/leaf
            handle=stack.enter_context(_hold_reset_handle(member,directory=False,volume=volume,acl_owner=owner,read_content=True))
            check_reset_stage_handle_acl(handle.handle,owner,require_protected=True)
            got,size,_,current=_read_reset_content_receipt(handle,volume=volume)
            if got!=identity or current!=digest:raise RecoveryRequired()
            if name==POLICY_FILE or name in _OBSERVATION_EXPORTS:
                limit=MAX_POLICY_BYTES if name==POLICY_FILE else MAX_CAPSULE_BYTES
                if not 0<size<=limit:raise RecoveryRequired()
                # The same native deny-write/delete handle stays held while
                # the bounded canonical portable/capsule decoder reads.
                with Path(member).open("rb") as stream:payload=stream.read(limit+1)
                if len(payload)!=size or sha256(payload).hexdigest()!=digest:raise RecoveryRequired()
                if name==POLICY_FILE:decode_device_policy_bundle(payload)
                elif name==REGISTRY_HISTORY:decode_management_continuity(payload)
                elif name==FOCUS_HISTORY:decode_focus_observation_capsule(payload)
                elif name in (CORE_HISTORY,HANG_HISTORY):decode_core_hang_capsule(payload,name)
                else:raise RecoveryRequired()
            else:
                if size!=original_size:raise RecoveryRequired()
                _check_closed_aggregate(member)
            held.append(handle);leaves.add(leaf)
        marker=stack.enter_context(_hold_reset_handle(path/_MANIFEST,directory=False,volume=volume,acl_owner=owner,read_content=True))
        check_reset_stage_handle_acl(marker.handle,owner,require_protected=True)
        expected=_payload(review,receipt.directory,receipt.rows)
        mid,size,_,digest=_read_reset_content_receipt(marker,volume=volume)
        if (mid,size,digest)!=(receipt.manifest,len(expected),sha256(expected).hexdigest()):
            raise RecoveryRequired()
        held.append(marker)
        def revalidate():
            if (not admitted() or {member.name for member in Path(path).iterdir()}!=leaves
                    or _reset_handle_metadata(directory.handle,directory=True,volume=volume)!=directory
                    or any(_reset_handle_metadata(obj.handle,directory=False,volume=volume)!=obj for obj in held)):
                raise RecoveryRequired()
            return True
        revalidate()
        yield proof,revalidate
        revalidate()


@contextmanager
def hold_private_partial_reset_seal(plan,intent,owner,*,authorized,inserting_child=False):
    """Hold owner-private V2 bytes and external copies; no marker publication."""
    from .windows_reset_backup_seal import _leaf_for
    from .windows_reset_backup import _native_errors
    from .windows_security import _hold_windows_reset_evidence,current_sid
    _intent(plan,intent,owner)
    if not callable(authorized) or authorized() is not True or current_sid()!=owner:
        raise RecoveryRequired()
    with _native_errors(), _hold_windows_reset_evidence(plan.root,_leaf_for(intent),intent.root_identity,
             owner,include_identity=True,inserting_child=inserting_child) as (identity,raw):
        with hold_partial_backup_destination(plan,intent,raw,owner,authorized=authorized) as (proof,held):
            originals={row[2][0] for row in proof.originals};parents={row[1] for row in proof.originals}
            review=proof.receipt.review
            if identity in (originals|parents|{intent.root_identity,review.destination_identity,
                    proof.receipt.directory,proof.receipt.manifest}|{row[6] for row in proof.receipt.rows}):
                raise RecoveryRequired()
            yield raw,proof,held
            held()
