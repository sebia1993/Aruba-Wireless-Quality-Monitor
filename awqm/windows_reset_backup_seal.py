"""Exact private binding between a native reset intent and an external backup.

Decoding is evidence validation only. It does not grant permission to move
or remove any data.
"""
from contextlib import ExitStack, contextmanager
from hashlib import sha256
import json
from pathlib import Path, PureWindowsPath
import re

from .data_reset import ResetPlan
from .data_reset_fence import RecoveryRequired, require_startup_clear
from .data_reset_journal import PendingReset, _decode_bound
from .collection_policy import POLICY_FILE, MAX_POLICY_BYTES
from .uninstall_scope import _unique_fields
from .windows_reset_backup import (
    WindowsResetBackupReceipt, WindowsResetBackupReview, _approved_sources,
    _check_closed_aggregate, _holding_destination, _leaf, _MANIFEST,
    _native_errors, _payload,
)
from .windows_security import (
    _hold_reset_handle, _hold_windows_reset_evidence, _read_reset_content_receipt,
    _write_held_desktop_reset_evidence, check_reset_stage_handle_acl, current_sid,
)

MAX_SEAL_BYTES = 256 * 1024
_PREFIX = ".awqm-reset-backup-seal-"
_FIELDS = {"format", "intent", "state", "owner", "destination", "destination_id",
           "directory_id", "manifest_id", "snapshot_id", "files"}


def _identity(value):
    if (type(value) not in (list, tuple) or len(value) != 2
            or any(type(x) is not int for x in value)
            or not 0 <= value[0] < 2**32 or not 0 < value[1] < 2**64):
        raise RecoveryRequired()
    return tuple(value)


def _hex(value, length):
    return type(value) is str and re.fullmatch("[0-9a-f]{" + str(length) + "}", value) is not None


def _leaf_for(intent):
    if type(intent) is not PendingReset or not _hex(intent.id, 32):
        raise RecoveryRequired()
    return _PREFIX + intent.id


def _arm_leaf_for(intent):
    if type(intent) is not PendingReset or intent.backup is not True or not _hex(intent.id,32):
        raise RecoveryRequired()
    return ".awqm-reset-backup-arm-" + intent.id


def _check_binding(plan, intent):
    if (type(plan) is not ResetPlan or type(intent) is not PendingReset or intent.backup is not True
            or intent.native is not True or intent.scope != "desktop" or plan.scope != "desktop"
            or intent.mode is not plan.mode or intent.plan_signature != plan.signature
            or intent.target_count != len(plan.purge_files) + len(plan.mixed_databases)):
        raise RecoveryRequired()
    if _decode_bound(intent.bytes(), "desktop", _identity(intent.root_identity), native=True) != intent:
        raise RecoveryRequired()
    return _approved_sources(plan)


def _destination(raw, plan):
    if type(raw) is not str or len(raw) > 1024 or any(ord(c) < 32 for c in raw):
        raise RecoveryRequired()
    path = PureWindowsPath(raw)
    if (str(path) != raw or not path.is_absolute() or not re.fullmatch("[A-Za-z]:", path.drive)
            or len(path.parts) < 2 or any(p in (".", "..") or ":" in p or p.endswith((".", " "))
                                           for p in path.parts[1:])):
        raise RecoveryRequired()
    desktop = PureWindowsPath(plan.root).parent
    if path.is_relative_to(desktop) or desktop.is_relative_to(path):
        raise RecoveryRequired()
    return path


def _validated(value, plan, intent, owner):
    selected = _check_binding(plan, intent)
    if (type(value) is not dict or value.keys() != _FIELDS
            or type(value["format"]) is not int or value["format"] != 1
            or value["intent"] != intent.bytes().decode("ascii") or value["state"] != str(plan.root)
            or type(owner) is not str or not re.fullmatch(r"S-1-(?:[0-9]{1,14}-){1,14}[0-9]{1,10}", owner)
            or value["owner"] != owner or not _hex(value["snapshot_id"], 32)):
        raise RecoveryRequired()
    root = intent.root_identity
    target, directory, manifest = (_identity(value[key]) for key in ("destination_id", "directory_id", "manifest_id"))
    dest = _destination(value["destination"], plan)
    seen = {root, target, directory, manifest}
    if len(seen) != 4 or not target[0] == directory[0] == manifest[0]:
        raise RecoveryRequired()
    rows = value["files"]
    if type(rows) not in (list, tuple) or len(rows) != len(selected):
        raise RecoveryRequired()
    verified = []
    for number, ((name, size), row) in enumerate(zip(selected, rows, strict=True), 1):
        if type(row) not in (list, tuple) or len(row) != 7:
            raise RecoveryRequired()
        src, copy = _identity(row[2]), _identity(row[6])
        if (row[0] != name or row[1] != _leaf(name, number) or type(row[3]) is not int or row[3] != size
                or not _hex(row[4], 64) or not _hex(row[5], 64)
                or name != POLICY_FILE and row[4] != row[5]
                or src[0] != root[0] or copy[0] != target[0]
                or src == copy or src in seen or copy in seen):
            raise RecoveryRequired()
        seen.update((src,copy))
        verified.append((name,row[1],src,size,row[4],row[5],copy))
    return WindowsResetBackupReceipt(WindowsResetBackupReview(
        plan.signature,owner,root,dest,target,value["snapshot_id"]),directory,manifest,tuple(verified))


def _encode(value):
    return (json.dumps(value, ensure_ascii=True, allow_nan=False, sort_keys=True, separators=(",", ":"))+"\n").encode("ascii")


def encode_windows_reset_backup_seal(plan, intent, receipt):
    if type(receipt) is not WindowsResetBackupReceipt or type(receipt.review) is not WindowsResetBackupReview:
        raise RecoveryRequired()
    review = receipt.review
    _check_binding(plan,intent)
    if (review.partial_coverage is not None or review.plan_signature != plan.signature
            or review.root != intent.root_identity):
        raise RecoveryRequired()
    value = dict(format=1, intent=intent.bytes().decode("ascii"), state=str(plan.root), owner=review.owner,
                 destination=str(review.destination), destination_id=review.destination_identity,
                 directory_id=receipt.directory, manifest_id=receipt.manifest, snapshot_id=review.snapshot_id,
                 files=receipt.rows)
    _validated(value,plan,intent,review.owner)
    result = _encode(value)
    if not 0 < len(result) <= MAX_SEAL_BYTES:
        raise RecoveryRequired()
    return result


def decode_windows_reset_backup_seal(raw, plan, intent, owner):
    try:
        if type(raw) is not bytes or not 0 < len(raw) <= MAX_SEAL_BYTES:
            raise RecoveryRequired()
        value = json.loads(raw.decode("ascii"), object_pairs_hook=_unique_fields)
        receipt = _validated(value,plan,intent,owner)
        if _encode(value) != raw:
            raise RecoveryRequired()
        return receipt
    except (ValueError, TypeError, RecursionError):
        raise RecoveryRequired() from None


def require_backed_history_matches_custody(receipt, records):
    if (type(receipt) is not WindowsResetBackupReceipt or type(records) is not tuple
            or type(receipt.review) is not WindowsResetBackupReview or receipt.review.partial_coverage is not None):
        raise RecoveryRequired()
    try:
        reviewed = tuple((path, identity, size, digest)
                         for path, _, identity, size, digest, _, _ in receipt.rows)
        captured = tuple((path, original[0], original[1], original[3])
                         for path, _, original in records)
    except (ValueError, IndexError, TypeError):
        raise RecoveryRequired() from None
    if not reviewed or reviewed != captured:
        raise RecoveryRequired()


@contextmanager
def hold_windows_reset_sealed_backup_destination(plan,intent,receipt,*,authorized):
    """Pin copies and manifest, independently of the location of originals."""
    encode_windows_reset_backup_seal(plan,intent,receipt)
    review = receipt.review
    owner = review.owner
    volume = review.destination_identity[0]
    if not callable(authorized) or authorized() is not True or current_sid() != owner:
        raise RecoveryRequired()
    with _native_errors(), _holding_destination(plan,review.destination,owner) as (destination,target), ExitStack() as stack:
        if target.identity != review.destination_identity:
            raise RecoveryRequired()
        path = destination / ("AWQM-reset-" + review.snapshot_id)
        directory = stack.enter_context(_hold_reset_handle(path,directory=True,volume=volume,acl_owner=owner))
        check_reset_stage_handle_acl(directory.handle,owner,require_protected=True)
        if directory.identity != receipt.directory:
            raise RecoveryRequired()
        leaves = {_MANIFEST}
        for name,leaf,_,original_size,_,digest,identity in receipt.rows:
            if not callable(authorized) or authorized() is not True or current_sid() != owner:
                raise RecoveryRequired()
            copied = stack.enter_context(_hold_reset_handle(path/leaf,directory=False,volume=volume,
                                                           acl_owner=owner,read_content=True))
            check_reset_stage_handle_acl(copied.handle,owner,require_protected=True)
            got,size,_,current = _read_reset_content_receipt(copied,volume=volume)
            if (got != identity or current != digest or (name != POLICY_FILE and size != original_size)
                    or (name == POLICY_FILE and not 0 < size <= MAX_POLICY_BYTES)):
                raise RecoveryRequired()
            if name != POLICY_FILE:
                _check_closed_aggregate(path/leaf)
            leaves.add(leaf)
        manifest = stack.enter_context(_hold_reset_handle(path/_MANIFEST,directory=False,volume=volume,
                                                         acl_owner=owner,read_content=True))
        check_reset_stage_handle_acl(manifest.handle,owner,require_protected=True)
        payload = _payload(review,receipt.directory,receipt.rows)
        mid,size,_,digest = _read_reset_content_receipt(manifest,volume=volume)
        if (mid,size,digest) != (receipt.manifest,len(payload),sha256(payload).hexdigest()):
            raise RecoveryRequired()
        def revalidate():
            if (authorized() is not True or current_sid() != owner
                    or {item.name for item in Path(path).iterdir()} != leaves):
                raise RecoveryRequired()
            return True
        revalidate()
        yield revalidate
        revalidate()


def persist_windows_reset_backup_seal(plan,intent,receipt,*,authorized):
    raw = encode_windows_reset_backup_seal(plan,intent,receipt)
    owner = receipt.review.owner
    leaf = _leaf_for(intent)
    with _native_errors(), hold_windows_reset_sealed_backup_destination(plan,intent,receipt,
                                                                        authorized=authorized) as held:
        written = _write_held_desktop_reset_evidence(plan.root,leaf,intent.root_identity,owner,raw,authorized=held)
        with _hold_windows_reset_evidence(plan.root,leaf,intent.root_identity,owner,include_identity=True) as (identity,stored):
            if identity != written or raw != stored:
                raise RecoveryRequired()
            held()


@contextmanager
def hold_windows_reset_backup_seal(plan,intent,owner,*,authorized,with_revalidate=False):
    _check_binding(plan,intent)
    if not callable(authorized) or authorized() is not True or current_sid() != owner:
        raise RecoveryRequired()
    options={"inserting_child":True} if with_revalidate is True else {}
    with _native_errors(), _hold_windows_reset_evidence(plan.root,_leaf_for(intent),intent.root_identity,owner,
                                                       **options) as raw:
        receipt = decode_windows_reset_backup_seal(raw,plan,intent,owner)
        with hold_windows_reset_sealed_backup_destination(plan,intent,receipt,authorized=authorized) as held:
            yield (receipt,held) if with_revalidate else receipt


def prepare_windows_backup_bound_reset_intent(plan,receipt,*,authorized):
    """Persist the exact backed Desktop fence, original plan and backup seal; no moves."""
    from secrets import token_hex
    from . import data_reset_quiescence as native
    from .data_reset import Mode, _identity as stat_identity, preview
    from .windows_reset_backup import _hold_verified_windows_reset_backup
    from .windows_reset_plan import _plan_leaf, encode_windows_reset_plan, persist_original_windows_reset_plan
    from .windows_security import promote_windows_backed_reset_marker, read_held_windows_reset_marker

    if (not native._is_windows() or type(plan) is not ResetPlan or plan.mode not in (Mode.HISTORY,Mode.FULL)
            or type(receipt) is not WindowsResetBackupReceipt or type(receipt.review) is not WindowsResetBackupReview
            or not callable(authorized) or authorized() is not True or receipt.review.owner != current_sid()):
        raise RecoveryRequired()
    owner,root = receipt.review.owner,plan.root
    intent = PendingReset(token_hex(16),"desktop",plan.mode,receipt.review.root,plan.signature,
                          len(plan.purge_files)+len(plan.mixed_databases),True,native=True)
    with _native_errors():
        stat_root = stat_identity(root)[:2]
        plan_bytes=encode_windows_reset_plan(plan,intent,owner,stat_root=stat_root)
        seal_bytes=encode_windows_reset_backup_seal(plan,intent,receipt)
        plan_name,seal_name,stage_name=_plan_leaf(intent),_leaf_for(intent),_arm_leaf_for(intent)
        names=(plan_name,seal_name,stage_name)

        def installation_current():
            return (authorized() is True and owner==current_sid()
                    and native._native_scope_root("desktop")==root
                    and native._desktop_scm_state() in ("stopped","missing")
                    and stat_identity(root)[:2]==stat_root)

        def present(name):
            try:
                (root/name).lstat()
            except FileNotFoundError:
                return False
            return True

        def prearm():
            if not installation_current():
                return False
            require_startup_clear(root)
            current=preview(root,"desktop",plan.mode)
            return (current.identities==plan.identities
                    and current.purge_files==plan.purge_files
                    and current.mixed_databases==plan.mixed_databases
                    and current.unclassified_count==plan.unclassified_count+sum(map(present,names)))

        def still_fenced():
            if not installation_current():
                return False
            raw = read_held_windows_reset_marker(root,intent.root_identity,owner)
            return _decode_bound(raw,"desktop",intent.root_identity,native=True) == intent

        with _hold_verified_windows_reset_backup(plan,receipt.review,receipt,authorized=authorized,
                                                fenced_postcondition=still_fenced):
            if any(map(present,names)) or not prearm():
                raise RecoveryRequired()
            persist_original_windows_reset_plan(plan,intent,owner,stat_root=stat_root,authorized=prearm)
            persist_windows_reset_backup_seal(plan,intent,receipt,authorized=prearm)
            # Keep both immutable local proofs and the already reverified
            # external copies open across the only startup-marker publication.
            with _hold_windows_reset_evidence(root,plan_name,intent.root_identity,owner,
                                               inserting_child=True) as original, \
                 _hold_windows_reset_evidence(root,seal_name,intent.root_identity,owner,
                                               inserting_child=True) as seal:
                if original!=plan_bytes or seal!=seal_bytes or not prearm():
                    raise RecoveryRequired()
                staged=_write_held_desktop_reset_evidence(root,stage_name,intent.root_identity,owner,
                                                        intent.bytes(),authorized=prearm)
                promote_windows_backed_reset_marker(root,intent,staged,owner,authorized=prearm)
                if not still_fenced():
                    raise RecoveryRequired()
    return intent
