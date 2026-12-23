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


def _whole_paths(plan):
    if type(plan) is ResetPlan and plan.mode is Mode.FULL:
        from .windows_full_reset import _full_reset_sources
        return tuple(path for path, _ in _full_reset_sources(plan, backup=False))
    return history_purge_paths(plan)


def _whole_proof(plan, intent, owner, before, custody):
    if plan.mode is Mode.FULL:
        from .windows_full_reset import decode_windows_full_reset_proof, decode_windows_full_reset_custody
        proof = decode_windows_full_reset_proof(before, plan, intent, owner)
        return proof, decode_windows_full_reset_custody(custody, proof)
    proof = decode_history_purge(before, plan, intent, owner)
    return proof, decode_history_custody(custody, proof)


def _whole_leaves(plan, intent):
    if plan.mode is Mode.FULL:
        from .windows_full_reset import _intent_leaves
        return _intent_leaves(intent)
    return (".awqm-reset-history-purge-" + intent.id, ".awqm-reset-history-custody-" + intent.id,
            ".awqm-reset-history-originals-" + intent.id)


@dataclass(frozen=True,repr=False)
class WindowsResetTerminalEvidence:
    intent: PendingReset
    owner: str
    disposition: str
    history_digest: str | None
    custody_digest: str | None
    mixed_digest: str | None
    partial_backup_digest: str | None = None

    def bytes(self):
        format_name = "awqm-ntfs-full-terminal-1" if self.intent.mode is Mode.FULL else "awqm-ntfs-terminal-1"
        evidence={"format":format_name,"intent":self.intent.id,
                  "marker":sha256(self.intent.bytes()).hexdigest(),"owner":self.owner,
                  "disposition":self.disposition,"history":self.history_digest,
                  "custody":self.custody_digest,"mixed":self.mixed_digest}
        if self.partial_backup_digest is not None:
            evidence["format"]=format_name.replace("-1","-2")
            evidence["partial_backup"]=self.partial_backup_digest
        return (json.dumps(evidence,sort_keys=True,separators=(",",":"))+"\n").encode("ascii")


def terminal_reset_evidence(plan,intent,owner,*,history_raw,custody_raw,mixed_raw,
                            history_phases,mixed_phases,disposition,partial_seal_raw=None):
    """Combine independently decoded groups; reject partial, foreign or aliased evidence."""
    if (type(plan) is not ResetPlan or plan.scope!="desktop" or plan.mode not in (Mode.HISTORY, Mode.FULL)
            or type(intent) is not PendingReset or intent.native is not True
            or intent.scope!=plan.scope or intent.mode is not plan.mode
            or intent.plan_signature!=plan.signature or type(intent.backup) is not bool
            or type(intent.target_count) is not int or not 0<intent.target_count==len(plan.purge_files)+len(plan.mixed_databases)
            or type(owner) is not str or not re.fullmatch(r"S-1-(?:[0-9]{1,14}-){1,14}[0-9]{1,10}",owner)
            or type(disposition) is not str or disposition not in ("commit","rollback")
            or type(history_phases) is not tuple or type(mixed_phases) is not tuple):
        raise RecoveryRequired()
    if (partial_seal_raw is not None)!=(intent.partial_backup is True):
        raise RecoveryRequired()
    if disposition=="commit" and intent.backup and partial_seal_raw is None:
        from .windows_reset_backup import _approved_sources
        _approved_sources(plan)
    commit=disposition=="commit"
    paths=_whole_paths(plan)
    files=[];directories=[intent.root_identity];data_parents=set();full_parents=set()
    originals=[]
    if paths:
        proof,seal=_whole_proof(plan,intent,owner,history_raw,custody_raw)
        if history_phases!=("held" if commit else "untouched",)*len(paths):
            raise RecoveryRequired()
        directories.append(seal.holding)
        originals.extend(proof.records)
        for _,parent,original in proof.records:
            if plan.mode is Mode.FULL:
                if parent != intent.root_identity:
                    full_parents.add(parent)
            else:
                data_parents.add(parent)
            files.append(original[0])
    elif history_raw is not None or custody_raw is not None or history_phases:
        raise RecoveryRequired()
    if plan.mixed_databases:
        mixed=decode_windows_transfer(mixed_raw,plan,intent,owner)
        if mixed_phases!=("replacement_present" if commit else "untouched",)*len(mixed.records):
            raise RecoveryRequired()
        directories.extend((mixed.stage,mixed.holding))
        originals.extend(row[:3] for row in mixed.records)
        for path,parent,original,replacement in mixed.records:
            if path.startswith("data/"):data_parents.add(parent)
            files.extend((original[0],replacement[0]))
    elif mixed_raw is not None or mixed_phases:
        raise RecoveryRequired()
    # Both manifests legitimately share the exact live data directory. No
    # other private directory or original/replacement can alias across groups.
    if len(data_parents)>1:
        raise RecoveryRequired()
    directories.extend(data_parents | full_parents)
    if len(set(directories))!=len(directories) or len(set(files))!=len(files) or set(files)&set(directories):
        raise RecoveryRequired()
    if partial_seal_raw is not None:
        from .windows_partial_reset_seal import require_partial_reset_complete_custody
        require_partial_reset_complete_custody(partial_seal_raw,plan,intent,owner,tuple(originals))
    digest=lambda raw:None if raw is None else sha256(raw).hexdigest()
    return WindowsResetTerminalEvidence(intent,owner,disposition,digest(history_raw),
                                        digest(custody_raw),digest(mixed_raw),digest(partial_seal_raw))


def decode_terminal_reset_evidence(payload,expected):
    """Accept only the canonical exact receipt independently recomputed from held evidence."""
    if (type(expected) is not WindowsResetTerminalEvidence or type(payload) is not bytes
            or not 0<len(payload)<=4096 or payload!=expected.bytes()):
        raise RecoveryRequired()
    return expected


@dataclass(frozen=True,repr=False)
class TerminalCleanupTarget:
    folder: str
    leaf: str
    receipt: tuple


@dataclass(frozen=True,repr=False)
class TerminalCleanupInventory:
    """Immutable exact private objects and live paths to recheck before cleanup.

    This is an inventory, not authorization to delete. Only the native
    coordinator may act, while retaining the owner gates and original proof.
    """
    evidence: WindowsResetTerminalEvidence
    directories: tuple
    live: tuple
    live_parents: tuple
    targets: tuple


def terminal_cleanup_inventory(plan,intent,owner,*,history_raw,custody_raw,
                               mixed_raw,terminal_raw,disposition,partial_seal_raw=None):
    """Reconstruct the sealed end-state without requiring originals to exist.

    A committed reset may discard only held originals. A rolled-back reset
    may discard only staged replacements. The sealed manifest binds the
    identity, size, mtime and digest of every such file.
    """
    commit=disposition=="commit"
    history_phases=("held" if commit else "untouched",)*len(_whole_paths(plan))
    mixed_phases=("replacement_present" if commit else "untouched",)*len(plan.mixed_databases)
    evidence=terminal_reset_evidence(plan,intent,owner,history_raw=history_raw,
        custody_raw=custody_raw,mixed_raw=mixed_raw,history_phases=history_phases,
        mixed_phases=mixed_phases,disposition=disposition,partial_seal_raw=partial_seal_raw)
    decode_terminal_reset_evidence(terminal_raw,evidence)
    directories=[];live=[];live_parents=[];targets=[]
    if history_phases:
        proof,custody=_whole_proof(plan,intent,owner,history_raw,custody_raw)
        folder=_whole_leaves(plan,intent)[2]
        directories.append((folder,custody.holding))
        for i,(relative,parent,original) in enumerate(proof.records,1):
            live_parents.append((relative,parent))
            live.append((relative,None if commit else original))
            if commit:
                suffix = "full-original" if plan.mode is Mode.FULL else "history-original"
                targets.append(TerminalCleanupTarget(folder,f"{i:05d}.{suffix}",original))
    if mixed_phases:
        mixed=decode_windows_transfer(mixed_raw,plan,intent,owner)
        stage=".awqm-reset-stage-"+intent.id
        holding=".awqm-reset-originals-"+intent.id
        directories.extend(((stage,mixed.stage),(holding,mixed.holding)))
        for i,(relative,parent,original,replacement) in enumerate(mixed.records,1):
            live_parents.append((relative,parent))
            live.append((relative,replacement if commit else original))
            if commit:
                targets.append(TerminalCleanupTarget(holding,f"{i:04d}.original",original))
            else:
                targets.append(TerminalCleanupTarget(stage,f"{i:04d}.sqlite",replacement))
    return TerminalCleanupInventory(evidence,tuple(directories),tuple(live),tuple(live_parents),tuple(targets))


def next_terminal_cleanup(inventory,live,folders):
    """Admit the next exact private receipt after a contiguous removed prefix.

    Inputs are observations of already-held native directory/file identities;
    None means proven file-not-found, never an inaccessible or unknown file.
    Every private directory must remain present. Unknown files or a gap in
    the cleanup sequence stop recovery instead of admitting a new target.
    """
    if (type(inventory) is not TerminalCleanupInventory or type(live) is not dict
            or live!=dict(inventory.live) or type(folders) is not dict
            or folders.keys()!=dict(inventory.directories).keys()):
        raise RecoveryRequired()
    expected={folder:{} for folder,_ in inventory.directories}
    for item in inventory.targets:
        expected[item.folder][item.leaf]=item.receipt
    for folder,identity in inventory.directories:
        entry=folders[folder]
        if (type(entry) is not tuple or len(entry)!=2 or entry[0]!=identity
                or type(entry[1]) is not dict or not entry[1].keys()<=expected[folder].keys()
                or any(receipt!=expected[folder][leaf] for leaf,receipt in entry[1].items())):
            raise RecoveryRequired()
    first=None
    for item in inventory.targets:
        present=item.leaf in folders[item.folder][1]
        if present and first is None:
            first=item
        elif not present and first is not None:
            raise RecoveryRequired()
    return first


def next_terminal_directory_cleanup(inventory,live,folders):
    """Admit only the next empty sealed directory after a contiguous absent prefix."""
    if (type(inventory) is not TerminalCleanupInventory or type(live) is not dict
            or live!=dict(inventory.live) or type(folders) is not dict
            or folders.keys()!=dict(inventory.directories).keys()):
        raise RecoveryRequired()
    first=None
    for folder,identity in inventory.directories:
        observed=folders[folder]
        if observed is None:
            if first is not None:
                raise RecoveryRequired()
        else:
            if observed!=(identity,{}) or type(observed) is not tuple:
                raise RecoveryRequired()
            if first is None:
                first=(folder,identity)
    return first


_CLOSEOUT_MAX=6*1024*1024


def terminal_control_leaves(plan,intent):
    """Exactly the private control receipts, in deterministic retirement order."""
    from .uninstall_scope import RESET_MARKER
    suffix=intent.id
    return ((_whole_leaves(plan,intent)[:2] if plan.purge_files else ())
            + ((".awqm-reset-transfer-"+suffix,) if plan.mixed_databases else ())
            + (".awqm-reset-terminal-"+suffix,RESET_MARKER))


def terminal_closeout_bytes(plan,intent,owner,disposition,controls,*,partial_seal_raw=None):
    """Bind original proof bytes and exact control identities for later recovery.

    This serialization is not evidence that the directories are absent. The
    native admission and persistence coordinator must prove that separately.
    """
    from base64 import b64encode
    leaves=terminal_control_leaves(plan,intent)
    if type(controls) is not tuple or len(controls)!=len(leaves):
        raise RecoveryRequired()
    seen={intent.root_identity}
    before_leaf,custody_leaf,_ = _whole_leaves(plan,intent)
    rows=[]
    for expected,row in zip(leaves,controls):
        if type(row) is not tuple or len(row)!=3 or row[0]!=expected:
            raise RecoveryRequired()
        leaf,identity,payload=row
        if (type(identity) is not tuple or len(identity)!=2
                or any(type(value) is not int for value in identity)
                or identity[0]!=intent.root_identity[0] or not 0<identity[1]<2**64
                or identity in seen or type(payload) is not bytes or not payload
                or len(payload)>(4*1024*1024 if leaf==before_leaf else 4096)):
            raise RecoveryRequired()
        seen.add(identity)
        rows.append([leaf,list(identity),sha256(payload).hexdigest(),b64encode(payload).decode("ascii")])
    by_name={name:payload for name,_,payload in controls}
    if controls[-1][2]!=intent.bytes():
        raise RecoveryRequired()
    inv=terminal_cleanup_inventory(plan,intent,owner,disposition=disposition,
        history_raw=by_name.get(before_leaf), custody_raw=by_name.get(custody_leaf),
        mixed_raw=by_name.get(".awqm-reset-transfer-"+intent.id),
        terminal_raw=controls[-2][2],partial_seal_raw=partial_seal_raw)
    if seen & ({identity for _,identity in inv.directories}
               | {identity for _,identity in inv.live_parents if identity!=intent.root_identity}
               | {receipt[0] for _,receipt in inv.live if receipt is not None}
               | {target.receipt[0] for target in inv.targets}):
        raise RecoveryRequired()
    partial_binding=({"partial_backup":sha256(partial_seal_raw).hexdigest()}
                     if partial_seal_raw is not None else {})
    result=(json.dumps({"format":"awqm-ntfs-closeout-2" if partial_binding else "awqm-ntfs-closeout-1",
           **partial_binding,"intent":intent.id,
           "plan":plan.signature,"root":list(intent.root_identity),"owner":owner,
           "disposition":disposition,"controls":rows},
           sort_keys=True,separators=(",",":"))+"\n").encode("ascii")
    if len(result)>_CLOSEOUT_MAX:
        raise RecoveryRequired()
    return result,inv


def decode_terminal_closeout(payload,plan,intent,owner,disposition,*,partial_seal_raw=None):
    """Rebuild inventory without depending on still-present old proof files."""
    from base64 import b64decode
    if type(payload) is not bytes or not 0<len(payload)<=_CLOSEOUT_MAX:
        raise RecoveryRequired()
    try:
        document=json.loads(payload)
        rows=document["controls"]
        if type(rows) is not list or len(rows)!=len(terminal_control_leaves(plan,intent)):
            raise RecoveryRequired()
        if any(type(row) is not list or len(row)!=4 or type(row[1]) is not list
               or type(row[3]) is not str for row in rows):
            raise RecoveryRequired()
        controls=tuple((leaf,tuple(identity),b64decode(raw,validate=True)) for leaf,identity,_,raw in rows)
        expected,inventory=terminal_closeout_bytes(plan,intent,owner,disposition,controls,partial_seal_raw=partial_seal_raw)
    except (KeyError,TypeError,ValueError,RecursionError):
        raise RecoveryRequired() from None
    if expected!=payload:
        raise RecoveryRequired()
    return controls,inventory


def next_terminal_control_cleanup(controls,observed):
    """Admit one exact private proof; the live reset marker is never a target."""
    from .uninstall_scope import RESET_MARKER
    if (type(controls) is not tuple or not controls or controls[-1][0]!=RESET_MARKER
            or type(observed) is not dict or observed.keys()!={row[0] for row in controls}):
        raise RecoveryRequired()
    marker=controls[-1]
    if observed[RESET_MARKER]!=marker[1:]:
        raise RecoveryRequired()
    first=None
    for leaf,identity,raw in controls[:-1]:
        row=observed[leaf]
        if row is None:
            if first is not None:
                raise RecoveryRequired()
        else:
            if row!=(identity,raw):
                raise RecoveryRequired()
            if first is None:
                first=leaf
    return first


def terminal_marker_state(controls,observed):
    """Resolve completion only when every earlier proof has already retired."""
    from .uninstall_scope import RESET_MARKER
    if (type(controls) is not tuple or not controls or controls[-1][0]!=RESET_MARKER
            or type(observed) is not dict or observed.keys()!={row[0] for row in controls}
            or any(observed[row[0]] is not None for row in controls[:-1])):
        raise RecoveryRequired()
    marker=observed[RESET_MARKER]
    if marker is None:
        return "completed"
    if marker!=controls[-1][1:]:
        raise RecoveryRequired()
    return "ready"
