"""Bounded before-state receipt for history-only native purge candidates.

This is a read-only codec; a receipt is neither consent nor an array of
paths that may be deleted. Native custody, durable write/readback, explicit
commit authorization and crash recovery must be proven separately.
"""
from dataclasses import dataclass
from datetime import datetime, timezone
import json
import re

from .data_reset import Mode, ResetPlan, _HISTORY_FILES
from .data_reset_fence import RecoveryRequired
from .data_reset_journal import PendingReset
from .uninstall_scope import _DB_END, _RADIO, _known_root_file, _unique_fields

_LIMIT = 4 * 1024 * 1024
_MAX_FILES = 10_000
_FORMAT = "awqm-ntfs-history-purge-1"


def history_purge_paths(plan):
    if type(plan) is not ResetPlan or plan.scope!="desktop" or plan.mode is not Mode.HISTORY:
        raise RecoveryRequired()
    paths=plan.purge_files
    if type(paths) is not tuple or len(paths)>_MAX_FILES:
        raise RecoveryRequired()
    for relative in paths:
        if (type(relative) is not str or not relative.startswith("data/")
                or relative.count("/")!=1 or "\\" in relative or not _known_root_file(relative)):
            raise RecoveryRequired()
        stem=_DB_END.sub("",relative)
        if stem not in _HISTORY_FILES and not _RADIO.fullmatch(stem):
            raise RecoveryRequired()
        # Plain maintenance.json has no SQLite companions.
        if stem=="data/maintenance.json" and stem!=relative:
            raise RecoveryRequired()
    if len(set(paths))!=len(paths):
        raise RecoveryRequired()
    return tuple(sorted(paths))


@dataclass(frozen=True, repr=False)
class WindowsHistoryPurgeProof:
    intent: PendingReset
    owner: str
    records: tuple

    def bytes(self):
        def encode_receipt(receipt):
            identity,size,modified,digest=receipt
            if not isinstance(modified,datetime) or modified.utcoffset() is None:
                raise RecoveryRequired()
            return identity,size,modified.astimezone(timezone.utc).isoformat(timespec="microseconds"),digest
        data={"format":_FORMAT,"intent":self.intent.id,"root":self.intent.root_identity,
              "plan":self.intent.plan_signature,"count":self.intent.target_count,
              "backup":self.intent.backup,"owner":self.owner,
              "records":[(path,parent,encode_receipt(receipt)) for path,parent,receipt in self.records]}
        raw=(json.dumps(data,sort_keys=True,separators=(",",":"))+"\n").encode("ascii")
        if len(raw)>_LIMIT:
            raise RecoveryRequired()
        return raw


def decode_history_purge(raw,plan,intent,owner):
    paths=history_purge_paths(plan)
    if (type(raw) is not bytes or not 0<len(raw)<=_LIMIT
            or type(intent) is not PendingReset or intent.native is not True
            or intent.scope!="desktop" or intent.mode is not Mode.HISTORY
            or intent.plan_signature!=plan.signature
            or type(intent.target_count) is not int
            or intent.target_count!=len(paths)+len(plan.mixed_databases)
            or type(intent.backup) is not bool
            or type(owner) is not str or not re.fullmatch(r"S-1-(?:[0-9]{1,14}-){1,14}[0-9]{1,10}",owner)
            or type(intent.id) is not str or not re.fullmatch(r"[a-f0-9]{32}",intent.id)
            or type(plan.signature) is not str or not re.fullmatch(r"[a-f0-9]{64}",plan.signature)
            or type(intent.root_identity) is not tuple or len(intent.root_identity)!=2):
        raise RecoveryRequired()
    volume=intent.root_identity[0]

    def identity(row):
        if (type(row) is not list or len(row)!=2 or type(row[0]) is not int
                or not 0<=row[0]<2**32 or row[0]!=volume
                or type(row[1]) is not int or not 0<row[1]<2**64):
            raise RecoveryRequired()
        return tuple(row)

    try:
        value=json.loads(raw.decode("ascii"),object_pairs_hook=_unique_fields)
        if (type(value) is not dict or value.keys()!={"format","intent","root","plan","count","backup","owner","records"}
                or value["format"]!=_FORMAT or value["intent"]!=intent.id
                or value["plan"]!=intent.plan_signature or value["owner"]!=owner
                or identity(value["root"])!=intent.root_identity
                or type(value["count"]) is not int or value["count"]!=intent.target_count
                or value["backup"] is not intent.backup
                or type(value["records"]) is not list or len(value["records"])!=len(paths)):
            raise RecoveryRequired()
        reviewed=dict(plan.identities)
        seen={intent.root_identity};parent=None;records=[]
        for path,row in zip(paths,value["records"],strict=True):
            if type(row) is not list or len(row)!=3 or row[0]!=path or path not in reviewed:
                raise RecoveryRequired()
            folder=identity(row[1])
            if parent is None:
                if folder in seen:raise RecoveryRequired()
                parent=folder;seen.add(folder)
            elif folder!=parent:raise RecoveryRequired()
            r=row[2]
            if (type(r) is not list or len(r)!=4 or type(r[1]) is not int or not 0<=r[1]<2**63
                or r[1]!=reviewed[path][2] or type(r[2]) is not str
                or not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}\.[0-9]{6}\+00:00",r[2])
                or type(r[3]) is not str or not re.fullmatch(r"[a-f0-9]{64}",r[3])):
                raise RecoveryRequired()
            file_id=identity(r[0])
            if file_id in seen:raise RecoveryRequired()
            seen.add(file_id)
            records.append((path,parent,(file_id,r[1],datetime.fromisoformat(r[2]),r[3])))
        proof=WindowsHistoryPurgeProof(intent,owner,tuple(records))
        if proof.bytes()!=raw:raise RecoveryRequired()
        return proof
    except (ValueError,TypeError,IndexError,RecursionError,OverflowError):
        raise RecoveryRequired() from None
