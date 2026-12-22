"""Terminal evidence for the common native history-reset transaction.

The receipt proves both groups reached one exact reversible end state. It is
not consent to delete, a durable commitment, a backup receipt, or authority to
retire the startup marker. The native coordinator must independently hold
owner/control gates, verify retained paths and persist the receipt before any
future finalization. Backup-requested commit intentionally fails closed here
until a verified same-transaction backup receipt is implemented.
"""
from dataclasses import dataclass
from hashlib import sha256
import json
import re

from .data_reset import Mode, ResetPlan
from .data_reset_fence import RecoveryRequired
from .data_reset_journal import PendingReset
from .windows_history_purge import history_purge_paths,decode_history_purge,decode_history_custody
from .windows_reset_manifest import decode_windows_transfer


@dataclass(frozen=True,repr=False)
class WindowsResetTerminalEvidence:
    intent: PendingReset
    owner: str
    disposition: str
    history_digest: str | None
    custody_digest: str | None
    mixed_digest: str | None

    def bytes(self):
        evidence={"format":"awqm-ntfs-terminal-1","intent":self.intent.id,
                  "marker":sha256(self.intent.bytes()).hexdigest(),"owner":self.owner,
                  "disposition":self.disposition,"history":self.history_digest,
                  "custody":self.custody_digest,"mixed":self.mixed_digest}
        return (json.dumps(evidence,sort_keys=True,separators=(",",":"))+"\n").encode("ascii")


def terminal_reset_evidence(plan,intent,owner,*,history_raw,custody_raw,mixed_raw,
                            history_phases,mixed_phases,disposition):
    """Combine independently decoded groups; reject partial, foreign or aliased evidence."""
    if (type(plan) is not ResetPlan or plan.scope!="desktop" or plan.mode is not Mode.HISTORY
            or type(intent) is not PendingReset or intent.native is not True
            or intent.scope!=plan.scope or intent.mode is not plan.mode
            or intent.plan_signature!=plan.signature or type(intent.backup) is not bool
            or type(intent.target_count) is not int or not 0<intent.target_count==len(plan.purge_files)+len(plan.mixed_databases)
            or type(owner) is not str or not re.fullmatch(r"S-1-(?:[0-9]{1,14}-){1,14}[0-9]{1,10}",owner)
            or type(disposition) is not str or disposition not in ("commit","rollback")
            or type(history_phases) is not tuple or type(mixed_phases) is not tuple
            or (disposition=="commit" and intent.backup)):
        raise RecoveryRequired()
    commit=disposition=="commit"
    paths=history_purge_paths(plan)
    files=[];directories=[intent.root_identity];data_parents=set()
    if paths:
        proof=decode_history_purge(history_raw,plan,intent,owner)
        seal=decode_history_custody(custody_raw,proof)
        if history_phases!=("held" if commit else "untouched",)*len(paths):
            raise RecoveryRequired()
        directories.append(seal.holding)
        for _,parent,original in proof.records:
            data_parents.add(parent);files.append(original[0])
    elif history_raw is not None or custody_raw is not None or history_phases:
        raise RecoveryRequired()
    if plan.mixed_databases:
        mixed=decode_windows_transfer(mixed_raw,plan,intent,owner)
        if mixed_phases!=("replacement_present" if commit else "untouched",)*len(mixed.records):
            raise RecoveryRequired()
        directories.extend((mixed.stage,mixed.holding))
        for path,parent,original,replacement in mixed.records:
            if path.startswith("data/"):data_parents.add(parent)
            files.extend((original[0],replacement[0]))
    elif mixed_raw is not None or mixed_phases:
        raise RecoveryRequired()
    # Both manifests legitimately share the exact live data directory. No
    # other private directory or original/replacement can alias across groups.
    if len(data_parents)>1:
        raise RecoveryRequired()
    directories.extend(data_parents)
    if len(set(directories))!=len(directories) or len(set(files))!=len(files) or set(files)&set(directories):
        raise RecoveryRequired()
    digest=lambda raw:None if raw is None else sha256(raw).hexdigest()
    return WindowsResetTerminalEvidence(intent,owner,disposition,digest(history_raw),
                                        digest(custody_raw),digest(mixed_raw))


def decode_terminal_reset_evidence(payload,expected):
    """Accept only the canonical exact receipt independently recomputed from held evidence."""
    if (type(expected) is not WindowsResetTerminalEvidence or type(payload) is not bytes
            or not 0<len(payload)<=4096 or payload!=expected.bytes()):
        raise RecoveryRequired()
    return expected
