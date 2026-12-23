"""Canonical private before-state proof for the read-only Windows reset observer.

Decoding validates structure and plan binding. The caller must independently
authenticate ACL, scope and quiescence; this module does not trust a path or
move, create, or retire any file.
"""
from dataclasses import dataclass
from datetime import datetime, timezone
import json
import re

from .data_reset import Mode, ResetPlan, _MIXED_DATABASES
from .data_reset_fence import RecoveryRequired
from .data_reset_journal import PendingReset
from .uninstall_scope import _unique_fields

_LIMIT = 4096
_FORMAT = "awqm-ntfs-mixed-1"


@dataclass(frozen=True, repr=False)
class WindowsTransferManifest:
    intent: PendingReset
    owner: str
    stage: tuple
    holding: tuple
    records: tuple

    def bytes(self):
        def file(receipt):
            identity,size,modified,digest = receipt
            if not isinstance(modified,datetime) or modified.utcoffset() is None:
                raise RecoveryRequired()
            return identity,size,modified.astimezone(timezone.utc).isoformat(timespec="microseconds"),digest
        value = {"format":_FORMAT,"intent":self.intent.id,"root":self.intent.root_identity,
                 "plan":self.intent.plan_signature,"count":self.intent.target_count,
                 "backup":self.intent.backup,"owner":self.owner,
                 "stage":self.stage,"holding":self.holding,
                 "records":[(path,parent,file(original),file(replacement))
                            for path,parent,original,replacement in self.records]}
        payload = (json.dumps(value,sort_keys=True,separators=(",",":"))+"\n").encode("ascii")
        if len(payload)>_LIMIT:
            raise RecoveryRequired()
        return payload


def decode_windows_transfer(payload, plan, intent, owner):
    """Reject malformed, foreign, aliased, or noncanonical recorded evidence."""
    if (type(payload) is not bytes or not 0 < len(payload) <= _LIMIT
            or type(plan) is not ResetPlan or plan.scope != "desktop" or plan.mode is not Mode.HISTORY
            or type(intent) is not PendingReset or intent.native is not True
            or intent.scope != plan.scope or intent.mode is not plan.mode
            or intent.plan_signature != plan.signature
            or type(intent.backup) is not bool or type(intent.target_count) is not int
            or intent.target_count != len(plan.purge_files)+len(plan.mixed_databases)
            or type(owner) is not str
            or not re.fullmatch(r"S-1-(?:[0-9]{1,14}-){1,14}[0-9]{1,10}",owner)
            or type(intent.id) is not str or not re.fullmatch(r"[0-9a-f]{32}",intent.id)
            or type(plan.signature) is not str or not re.fullmatch(r"[0-9a-f]{64}",plan.signature)
            or type(intent.root_identity) is not tuple or len(intent.root_identity)!=2):
        raise RecoveryRequired()
    volume = intent.root_identity[0]

    def identity(row):
        if (type(row) is not list or len(row)!=2 or type(row[0]) is not int
                or not 0 <= row[0] < 2**32 or row[0]!=volume
                or type(row[1]) is not int or not 0 < row[1] < 2**64):
            raise RecoveryRequired()
        return tuple(row)

    def file(row):
        if (type(row) is not list or len(row)!=4 or type(row[1]) is not int
                or not 0 <= row[1] < 2**63 or type(row[2]) is not str
                or not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}\.[0-9]{6}\+00:00",row[2])
                or type(row[3]) is not str or not re.fullmatch(r"[0-9a-f]{64}",row[3])):
            raise RecoveryRequired()
        return identity(row[0]),row[1],datetime.fromisoformat(row[2]),row[3]

    try:
        obj = json.loads(payload.decode("ascii"),object_pairs_hook=_unique_fields)
        if (type(obj) is not dict
                or obj.keys()!={"format","intent","root","plan","count","backup","owner","stage","holding","records"}
                or obj["format"]!=_FORMAT or obj["intent"]!=intent.id or obj["plan"]!=intent.plan_signature
                or obj["owner"]!=owner or identity(obj["root"])!=intent.root_identity
                or type(obj["count"]) is not int or obj["count"]!=intent.target_count
                or obj["backup"] is not intent.backup or type(obj["records"]) is not list
                or not 1<=len(obj["records"])==len(plan.mixed_databases)<=len(_MIXED_DATABASES)):
            raise RecoveryRequired()
        stage,holding = identity(obj["stage"]),identity(obj["holding"])
        directories = {intent.root_identity,stage,holding}
        if len(directories)!=3:
            raise RecoveryRequired()
        rows, files, data_parent = [], set(), None
        reviewed = dict(plan.identities)
        paths = sorted(set(plan.mixed_databases))
        if len(paths)!=len(obj["records"]):
            raise RecoveryRequired()
        for expected,row in zip(paths,obj["records"],strict=True):
            if (expected not in _MIXED_DATABASES or type(row) is not list
                    or len(row)!=4 or row[0]!=expected or expected not in reviewed):
                raise RecoveryRequired()
            parent = identity(row[1])
            if expected.startswith("data/"):
                if data_parent is None:
                    if parent in directories:
                        raise RecoveryRequired()
                    directories.add(parent)
                    data_parent = parent
                elif data_parent!=parent:
                    raise RecoveryRequired()
            elif parent!=intent.root_identity:
                raise RecoveryRequired()
            original,replacement = file(row[2]),file(row[3])
            if original[1]!=reviewed[expected][2]:
                raise RecoveryRequired()
            for leaf in (original,replacement):
                if leaf[0] in files:
                    raise RecoveryRequired()
                files.add(leaf[0])
            rows.append((expected,parent,original,replacement))
        if files & directories:
            raise RecoveryRequired()
        value = WindowsTransferManifest(intent,owner,stage,holding,tuple(rows))
        if value.bytes()!=payload:
            raise RecoveryRequired()
        return value
    except (TypeError,ValueError,IndexError,RecursionError,OverflowError):
        raise RecoveryRequired() from None


@dataclass(frozen=True, repr=False)
class WindowsMixedStep:
    """One reversible move, derived only from validated evidence.

    This is a descriptor, never a permission or a filesystem operation.
    """
    original_index: int
    source: object
    target: object
    receipt: tuple
    destination_parent: tuple
    source_owner: str
    destination_owner: str | None
    after: tuple


def plan_windows_mixed_move(plan,intent,owner,payload,phases,*,rollback):
    """Select only the next ordered, no-overwrite mixed-database move.

    Originals are never deleted. Re-observe all slots under the existing
    owner gates before using a descriptor and after any native action.
    """
    from pathlib import PureWindowsPath
    from .data_reset_journal import _ordered_transfer

    if type(rollback) is not bool or type(phases) is not tuple:
        raise RecoveryRequired()
    manifest=decode_windows_transfer(payload,plan,intent,owner)
    operation=_ordered_transfer(manifest,phases,rollback=rollback)
    if operation is None:
        return None
    relative,kind=operation
    index=tuple(row[0] for row in manifest.records).index(relative)
    _,parent,original,replacement=manifest.records[index]
    root=PureWindowsPath(plan.root)
    live=root/relative
    stage=root/(".awqm-reset-stage-"+intent.id)/f"{index+1:04d}.sqlite"
    holding=root/(".awqm-reset-originals-"+intent.id)/f"{index+1:04d}.original"
    if kind=="original":
        source,target=live,holding
        receipt=original
        destination=manifest.holding
        before,after="untouched","original_held"
    else:
        source,target=stage,live
        receipt=replacement
        destination=parent
        before,after="original_held","replacement_present"
    if rollback:
        source,target=target,source
        destination=parent if kind=="original" else manifest.stage
        before,after=after,before
    if phases[index]!=before:
        raise RecoveryRequired()
    # A source moving into private custody must already have the permitted
    # user/SYSTEM/Administrators ACL; never copy broad rights into the hold.
    private=target.parent in (stage.parent,holding.parent)
    return WindowsMixedStep(index,source,target,receipt,destination,owner,
                            owner if private else None,(*phases[:index],after,*phases[index+1:]))
