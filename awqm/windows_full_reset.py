"""Desktop FULL reset admission, immutable before-state, and custody setup.

No route uses these primitives. The exact owner and stopped-process guards
are required; creating private evidence does not move files, authorize
deletion or establish terminal completion.
"""
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass, field
from datetime import datetime, timezone
from hashlib import sha256
import json
import re
from pathlib import Path

from .data_reset import Mode, ResetPlan, StalePlan
from .data_reset_fence import RecoveryRequired, ResetAdmissionFailure, classify_reset_admission
from .data_reset_journal import PendingReset, _locked_source_versions
from .data_reset_quiescence import (prepare_windows_desktop_reset_intent,
    read_windows_desktop_recovery_intent, windows_reset_guard)
from .uninstall_scope import RESET_MARKER, _DIRECTORIES, _known_root_file, _unique_fields
from .windows_security import (
    _hold_approved_reset_root, _hold_reset_handle, _read_reset_content_receipt,
    _reset_handle_metadata, current_sid, _hold_windows_reset_evidence,
    _write_held_desktop_reset_evidence, _hold_reset_move_endpoint, _reset_stage_names,
    rename_held_reset_object, require_windows_reset_terminal_absent,
)

_MAX_FILES = 10_000
_MAX_BYTES = 16 * 1024**3
# Registration and other-scope data do not belong to this Desktop operation,
# even if a file matching their basename happens to exist beneath its root.
_EXCLUDED = frozenset((RESET_MARKER, "config/service.json", "secrets/control-cred-service.json"))


@dataclass(frozen=True, slots=True, repr=False)
class WindowsFullResetBeforeState:
    plan: ResetPlan = field(repr=False)
    root_identity: tuple
    owner: str = field(repr=False)
    records: tuple = field(repr=False)


def _allowed_source(relative):
    if type(relative) is not str or relative in _EXCLUDED:
        return False
    parts=relative.split("/")
    if len(parts)==3 and parts[0]=="backup":
        # The canonical persisted reset-plan grammar already admits only
        # archive names and recognized manifest members. The live owner
        # guard independently reconstructs the manifest/hash-reviewed plan.
        from .windows_reset_plan import _name_allowed
        try:return _name_allowed(relative)
        except ValueError:return False
    return _known_root_file(relative) and len(parts)<=2 and (len(parts)==1 or parts[0] in _DIRECTORIES)


def _full_reset_sources(plan, *, backup):
    """Reject the entire plan if any reviewed target cannot be handled safely."""
    if (type(backup) is not bool or backup or type(plan) is not ResetPlan
            or plan.scope != "desktop" or plan.mode is not Mode.FULL
            or plan.mixed_databases != () or type(plan.purge_files) is not tuple
            or not 1 <= len(plan.purge_files) <= _MAX_FILES
            or type(plan.identities) is not tuple or len(plan.identities) != len(plan.purge_files)):
        raise RecoveryRequired()
    paths = plan.purge_files
    if any(not _allowed_source(relative) for relative in paths):
        raise RecoveryRequired()
    unique_paths = set(paths)
    if len(unique_paths) != len(paths):
        raise RecoveryRequired()
    sizes = {}
    for entry in plan.identities:
        if type(entry) is not tuple or len(entry) != 2:
            raise RecoveryRequired()
        name, identity = entry
        if (type(name) is not str or name not in unique_paths or name in sizes
                or type(identity) is not tuple or len(identity) != 5
                or any(type(value) is not int for value in identity)
                or not 0 <= identity[2] <= _MAX_BYTES):
            raise RecoveryRequired()
        sizes[name] = identity[2]
    if set(sizes) != unique_paths or sum(sizes.values()) > _MAX_BYTES:
        raise RecoveryRequired()
    return tuple((name, sizes[name]) for name in sorted(paths,key=lambda n:(n.endswith("/manifest.json"),n)))


def _full_reset_sources_for_intent(plan, intent):
    if type(intent) is not PendingReset or type(intent.backup) is not bool:
        raise RecoveryRequired()
    if intent.partial_backup:
        return _full_reset_sources(plan,backup=False)
    if intent.backup:
        from .windows_reset_backup import _approved_sources
        if type(plan) is not ResetPlan or plan.mode is not Mode.FULL:
            raise RecoveryRequired()
        return _approved_sources(plan)
    return _full_reset_sources(plan,backup=False)


def _bind_full_backup(intent,gate,records):
    if intent.partial_backup:
        from .data_reset_quiescence import _check_history_backup_binding
        _check_history_backup_binding(intent,gate,records)
    elif intent.backup:
        from .windows_reset_backup_seal import require_backed_history_matches_custody
        require_backed_history_matches_custody(getattr(gate,"backup_receipt",None),records)



@contextmanager
def _classify_full_guard(stage):
    """Bounded failure category, not underlying path, content or token."""
    try:
        with classify_reset_admission(stage):
            yield
    except StalePlan as exc:
        # Only these fixed internal values are recognized, never interpolate text.
        cause = {"reset target changed": "stale_inventory",
                 "reset confirmation does not match the current installation": "stale_scope"
                 }.get(str(exc), "stale_confirmation")
        raise ResetAdmissionFailure(stage, cause) from None


def capture_windows_desktop_full_before_state(confirmed, *, backup, authorized):
    """Validate current admission and hash the exact reviewed allowlisted files.

    Recognized managed backup members are held under their exact nested
    parent chain. Unclassified items are not enumerated or opened here;
    the existing owner guard validates the original preview. The
    receipts remain advisory and expire with that review.
    """
    sources = _full_reset_sources(confirmed, backup=backup)
    try:
        with ExitStack() as guards:
            with _classify_full_guard("guard_acquire"):
                revalidate = guards.enter_context(windows_reset_guard(confirmed, authorized=authorized))
            with _classify_full_guard("guard_owner"):
                owner = current_sid()
            result = _capture_full(confirmed, sources, owner, authorized)
            with _classify_full_guard("guard_revalidate"):
                revalidate()
            with _classify_full_guard("guard_release"):
                guards.close()
            return result
    except (OSError, ValueError) as exc:
        if isinstance(exc, RecoveryRequired):
            raise
        raise RecoveryRequired() from None
    except Exception as exc:
        if type(getattr(exc, "winerror", None)) is not int:
            raise
        raise RecoveryRequired() from None


def _capture_full(confirmed, sources, owner, authorized, *, expected_root=None):
    if type(owner) is not str or not owner:
        raise RecoveryRequired()
    reviewed_identities = dict(confirmed.identities)
    with ExitStack() as parents:
        with classify_reset_admission("capture_root"):
            root, held = parents.enter_context(_hold_approved_reset_root(confirmed.root))
        if expected_root is not None and held.identity != expected_root:
            raise RecoveryRequired()
        volume = held.identity[0]
        seen = {held.identity}
        directory_objects = {"": held}
        rows = []
        for relative, size in sources:
            if authorized() is not True:
                raise RecoveryRequired()
            pieces = relative.split("/")
            directory="/".join(pieces[:-1])
            for i in range(1,len(pieces)):
                ancestor="/".join(pieces[:i])
                if ancestor not in directory_objects:
                    with classify_reset_admission("capture_parent"):
                        folder=parents.enter_context(_hold_reset_handle(root/ancestor,
                            directory=True,volume=volume,acl_owner=None))
                    if folder.identity in seen:raise RecoveryRequired()
                    directory_objects[ancestor]=folder
                    seen.add(folder.identity)
            folder=directory_objects[directory]
            candidate = root.joinpath(*pieces)
            with ExitStack() as opened:
                # Fixed directory category only; never include the name,
                # full path, SID, ACL or underlying native exception.
                with classify_reset_admission("capture_file",target_group=(pieces[0] if pieces[0] in _DIRECTORIES else "backup" if directory.startswith("backup/") else "root")):
                    source = opened.enter_context(_hold_reset_handle(
                        candidate, directory=False, volume=volume, acl_owner=owner, read_content=True))
                with classify_reset_admission("capture_identity"):
                    reviewed = reviewed_identities[relative]
                    metadata = Path(candidate).stat(follow_symlinks=False)
                    if (source.identity in seen or source.size != size or
                            (metadata.st_dev, metadata.st_ino, metadata.st_size,
                             metadata.st_mtime_ns, metadata.st_mode) != reviewed):
                        raise RecoveryRequired()
                    seen.add(source.identity)
                with classify_reset_admission("capture_read"):
                    receipt = _read_reset_content_receipt(source, volume=volume)
                if authorized() is not True:
                    raise RecoveryRequired()
                rows.append((relative, folder.identity, receipt))
        with classify_reset_admission("capture_revalidate"):
            for folder in directory_objects.values():
                if _reset_handle_metadata(folder.handle, directory=True,
                                          volume=volume).identity != folder.identity:
                    raise RecoveryRequired()
            if current_sid() != owner:
                raise RecoveryRequired()
        return WindowsFullResetBeforeState(confirmed, held.identity, owner, tuple(rows))


_PURGE_FORMAT = "awqm-ntfs-full-purge-1"
_CUSTODY_FORMAT = "awqm-ntfs-full-custody-1"
_PROOF_MAX = 4 * 1024**2


def _intent_leaves(intent):
    if (type(intent) is not PendingReset or intent.scope != "desktop" or intent.mode is not Mode.FULL
            or intent.native is not True or type(intent.backup) is not bool
            or type(intent.id) is not str or not re.fullmatch(r"[0-9a-f]{32}", intent.id)):
        raise RecoveryRequired()
    return (".awqm-reset-full-purge-" + intent.id, ".awqm-reset-full-custody-" + intent.id,
            ".awqm-reset-full-originals-" + intent.id)


def _canonical(value):
    return (json.dumps(value, sort_keys=True, separators=(",", ":")) + "\n").encode("ascii")


def _identity(value, volume=None):
    if (type(value) not in (tuple, list) or len(value) != 2
            or any(type(n) is not int for n in value) or not 0 <= value[0] < 2**32
            or not 0 < value[1] < 2**64 or (volume is not None and value[0] != volume)):
        raise RecoveryRequired()
    return tuple(value)


@dataclass(frozen=True, slots=True, repr=False)
class WindowsFullResetProof:
    intent: PendingReset = field(repr=False)
    owner: str = field(repr=False)
    records: tuple = field(repr=False)

    def bytes(self):
        rows = []
        for path, parent, (file, size, stamp, digest) in self.records:
            if not isinstance(stamp, datetime) or stamp.utcoffset() is None:
                raise RecoveryRequired()
            rows.append((path, parent, (file, size, stamp.astimezone(timezone.utc).isoformat(
                timespec="microseconds"), digest)))
        raw = _canonical(dict(format=_PURGE_FORMAT, marker=sha256(self.intent.bytes()).hexdigest(),
                              owner=self.owner, records=rows))
        if not 0 < len(raw) <= _PROOF_MAX:
            raise RecoveryRequired()
        return raw


def decode_windows_full_reset_proof(raw, plan, intent, owner):
    _intent_leaves(intent)
    sources = _full_reset_sources_for_intent(plan,intent)
    if (type(raw) is not bytes or not 0 < len(raw) <= _PROOF_MAX
            or type(owner) is not str or not re.fullmatch(r"S-1-(?:[0-9]{1,14}-){1,14}[0-9]{1,10}", owner)
            or type(intent.target_count) is not int or intent.target_count != len(sources)
            or intent.plan_signature != plan.signature):
        raise RecoveryRequired()
    root = _identity(intent.root_identity)
    try:
        doc = json.loads(raw.decode("ascii"), object_pairs_hook=_unique_fields)
        if (type(doc) is not dict or doc.keys() != {"format", "marker", "owner", "records"}
                or doc["format"] != _PURGE_FORMAT or doc["owner"] != owner
                or doc["marker"] != sha256(intent.bytes()).hexdigest()
                or type(doc["records"]) is not list or len(doc["records"]) != len(sources)):
            raise RecoveryRequired()
        records = []
        folders = {"": root}
        seen = {root}
        for (expected, expected_size), row in zip(sources, doc["records"], strict=True):
            if type(row) is not list or len(row) != 3 or row[0] != expected:
                raise RecoveryRequired()
            dirname = expected.rpartition("/")[0]
            parent = _identity(row[1], root[0])
            if dirname not in folders:
                if parent in seen:
                    raise RecoveryRequired()
                folders[dirname] = parent
                seen.add(parent)
            elif folders[dirname] != parent:
                raise RecoveryRequired()
            receipt = row[2]
            if type(receipt) is not list or len(receipt) != 4:
                raise RecoveryRequired()
            file, size, stamp, digest = receipt
            file = _identity(file, root[0])
            if (file in seen or type(size) is not int or size != expected_size
                    or type(stamp) is not str or not re.fullmatch(
                        r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}\.[0-9]{6}\+00:00", stamp)
                    or type(digest) is not str or not re.fullmatch(r"[0-9a-f]{64}", digest)):
                raise RecoveryRequired()
            seen.add(file)
            records.append((expected, parent, (file, size, datetime.fromisoformat(stamp), digest)))
        proof = WindowsFullResetProof(intent, owner, tuple(records))
        if proof.bytes() != raw:
            raise RecoveryRequired()
        return proof
    except (ValueError, TypeError, OverflowError, RecursionError):
        raise RecoveryRequired() from None


@dataclass(frozen=True, slots=True, repr=False)
class WindowsFullResetCustody:
    proof: WindowsFullResetProof = field(repr=False)
    holding: tuple

    def bytes(self):
        return _canonical(dict(format=_CUSTODY_FORMAT, before=sha256(self.proof.bytes()).hexdigest(),
                               holding=self.holding))


def decode_windows_full_reset_custody(raw, proof):
    if type(raw) is not bytes or not 0 < len(raw) <= 4096 or type(proof) is not WindowsFullResetProof:
        raise RecoveryRequired()
    try:
        doc = json.loads(raw.decode("ascii"), object_pairs_hook=_unique_fields)
        if type(doc) is not dict or doc.keys() != {"format", "before", "holding"}:
            raise RecoveryRequired()
        holding = _identity(doc["holding"], proof.intent.root_identity[0])
        occupied = {proof.intent.root_identity}
        for _, parent, original in proof.records:
            occupied.update((parent, original[0]))
        result = WindowsFullResetCustody(proof, holding)
        if holding in occupied or result.bytes() != raw:
            raise RecoveryRequired()
        return result
    except (ValueError, TypeError, RecursionError):
        raise RecoveryRequired() from None


def prepare_windows_desktop_full_intent(confirmed, *, backup, authorized):
    """Reject incomplete support before creating the startup fence."""
    capture_windows_desktop_full_before_state(confirmed, backup=backup, authorized=authorized)
    return prepare_windows_desktop_reset_intent(confirmed, backup=False, authorized=authorized)


def persist_windows_desktop_full_custody(confirmed, intent, *, authorized):
    """Seal original-file evidence and an exclusive empty holding directory.

    Partial failures never retire the startup marker or adopt earlier staging.
    A seal alone does not authorize an original move or terminal cleanup.
    """
    from .windows_security import create_private_windows_reset_holding, _reset_stage_names

    purge_leaf, custody_leaf, holding_leaf = _intent_leaves(intent)
    sources = _full_reset_sources_for_intent(confirmed,intent)
    try:
        with read_windows_desktop_recovery_intent(confirmed,intent,authorized=authorized,
                **({"allow_backed_full":True} if intent.backup else {}),**({"allow_partial":True} if intent.partial_backup else {})) as revalidate:
            owner = current_sid()
            root = confirmed.root

            def admit():
                if revalidate() is not True or current_sid() != owner:
                    raise RecoveryRequired()
                _locked_source_versions(root, confirmed)
                return True

            def observe():
                admit()
                result = _capture_full(confirmed, sources, owner, authorized,
                                       expected_root=intent.root_identity)
                admit()
                _bind_full_backup(intent,revalidate,result.records)
                return result.records

            proof = WindowsFullResetProof(intent, owner, observe())
            payload = proof.bytes()
            if decode_windows_full_reset_proof(payload, confirmed, intent, owner) != proof:
                raise RecoveryRequired()
            purge_id = _write_held_desktop_reset_evidence(root, purge_leaf, intent.root_identity,
                owner, payload, authorized=admit)
            holding = create_private_windows_reset_holding(root, intent.root_identity, owner,
                intent.id, authorized=admit, full=True)
            custody = WindowsFullResetCustody(proof, holding)
            sealed = custody.bytes()
            if decode_windows_full_reset_custody(sealed, proof) != custody:
                raise RecoveryRequired()
            if purge_id in {holding, intent.root_identity} or any(
                    purge_id in (parent, original[0]) for _, parent, original in proof.records):
                raise RecoveryRequired()
            with _hold_windows_reset_evidence(root, purge_leaf, intent.root_identity, owner,
                inserting_child=True, include_identity=True) as before:
                if before != (purge_id, payload) or observe() != proof.records:
                    raise RecoveryRequired()
                with _hold_reset_handle(root / holding_leaf, directory=True,
                                        volume=holding[0], acl_owner=owner) as opened:
                    if opened.identity != holding or _reset_stage_names(root / holding_leaf, 1):
                        raise RecoveryRequired()
                    seal_id = _write_held_desktop_reset_evidence(root, custody_leaf,
                        intent.root_identity, owner, sealed, authorized=admit)
                    with _hold_windows_reset_evidence(root, custody_leaf, intent.root_identity,
                                                     owner, include_identity=True) as readback:
                        if readback != (seal_id, sealed) or seal_id in (purge_id, holding) or any(
                                seal_id in (parent, original[0]) for _, parent, original in proof.records):
                            raise RecoveryRequired()
                        if observe() != proof.records or _reset_stage_names(root / holding_leaf, 1):
                            raise RecoveryRequired()
            return custody
    except (OSError, ValueError) as exc:
        if isinstance(exc, RecoveryRequired):
            raise
        raise RecoveryRequired() from None
    except Exception as exc:
        if type(getattr(exc, "winerror", None)) is not int:
            raise
        raise RecoveryRequired() from None


def _full_transfer_leaf(target):
    """Constrain the private ABI request to one admitted definition and index."""
    if type(target) is not tuple or len(target) != 3:
        raise RecoveryRequired()
    relative, index, rollback = target
    if (not _allowed_source(relative) or type(index) is not int
            or not 1 <= index <= _MAX_FILES or type(rollback) is not bool):
        raise RecoveryRequired()
    return relative.rsplit("/", 1)[-1] if rollback else f"{index:05d}.full-original"


@contextmanager
def _held_full_custody(confirmed, intent, *, authorized, rollback=False):
    purge_leaf, custody_leaf, _ = _intent_leaves(intent)
    _full_reset_sources_for_intent(confirmed,intent)
    with read_windows_desktop_recovery_intent(confirmed,intent,authorized=authorized,
                **({"allow_backed_full":True} if intent.backup else {}),**({"allow_partial":True,"partial_rollback":rollback} if intent.partial_backup else {})) as revalidate:
        owner = current_sid()
        with _hold_windows_reset_evidence(confirmed.root, purge_leaf,
                intent.root_identity, owner, include_identity=True) as (before_id, before), \
             _hold_windows_reset_evidence(confirmed.root, custody_leaf,
                intent.root_identity, owner, include_identity=True) as (seal_id, seal):
            proof = decode_windows_full_reset_proof(before, confirmed, intent, owner)
            _bind_full_backup(intent,revalidate,proof.records)
            custody = decode_windows_full_reset_custody(seal, proof)
            occupied = {intent.root_identity, custody.holding}
            for _, parent, original in proof.records:
                occupied.update((parent, original[0]))
            if before_id == seal_id or before_id in occupied or seal_id in occupied or revalidate() is not True:
                raise RecoveryRequired()
            yield custody, revalidate


def _missing_file(exc):
    # ERROR_FILE_NOT_FOUND is distinct from a missing parent, sharing
    # violations, or access denied. Unknown/native failures are never absence.
    return type(getattr(exc, "winerror", None)) is int and exc.winerror == 2


def _receipt_or_missing(path, owner, volume, expected):
    try:
        with _hold_reset_handle(path, directory=False, volume=volume,
                                acl_owner=owner, read_content=True) as opened:
            if (opened.identity, opened.size, opened.modified) != expected[:3]:
                raise RecoveryRequired()
            return _read_reset_content_receipt(opened, volume=volume)
    except Exception as exc:
        if _missing_file(exc):
            return None
        raise


def _observe_full_custody(plan, custody):
    from .windows_history_purge import classify_history_custody, history_custody_phases

    proof = custody.proof
    _, _, holding_leaf = _intent_leaves(proof.intent)
    with _hold_approved_reset_root(plan.root) as (root, base), ExitStack() as stack:
        if base.identity != proof.intent.root_identity:
            raise RecoveryRequired()
        volume = base.identity[0]
        parents = {"": base}
        holding_path = root / holding_leaf
        holding = stack.enter_context(_hold_reset_handle(holding_path, directory=True,
                                           volume=volume, acl_owner=proof.owner))
        if holding.identity != custody.holding:
            raise RecoveryRequired()
        states = []
        for index, (relative, expected_parent, original) in enumerate(proof.records, 1):
            directory = relative.rpartition("/")[0]
            parts=relative.split("/")[:-1]
            for i in range(1,len(parts)+1):
                ancestor="/".join(parts[:i])
                if ancestor not in parents:
                    opened=stack.enter_context(_hold_reset_handle(root/ancestor,directory=True,
                        volume=volume,acl_owner=None))
                    if opened.identity in {p.identity for p in parents.values()}|{holding.identity}:
                        raise RecoveryRequired()
                    parents[ancestor]=opened
            if parents[directory].identity != expected_parent:
                raise RecoveryRequired()
            current = _receipt_or_missing(root / relative, proof.owner, volume, original)
            held = _receipt_or_missing(holding_path / _full_transfer_leaf((relative, index, False)),
                                       proof.owner, volume, original)
            states.append(classify_history_custody(original, current, held))
        states = tuple(states)
        count = history_custody_phases(states, len(proof.records))
        expected_names = tuple(f"{index:05d}.full-original" for index in range(1, count + 1))
        if _reset_stage_names(holding_path, len(proof.records) + 1) != expected_names:
            raise RecoveryRequired()
        return states


def _move_full_verified(plan, custody, index, *, rollback, revalidate):
    proof = custody.proof
    _, _, holding_leaf = _intent_leaves(proof.intent)
    relative, parent_identity, original = proof.records[index - 1]
    directory = relative.rpartition("/")[0]
    target = (relative, index, rollback)
    with _hold_approved_reset_root(plan.root, inserting_child=rollback and not directory) as (
            root, base), ExitStack() as stack:
        if base.identity != proof.intent.root_identity:
            raise RecoveryRequired()
        volume = base.identity[0]
        parent=base
        ancestors={base.identity}
        parts=relative.split("/")[:-1]
        for i in range(1,len(parts)+1):
            parent=stack.enter_context(_hold_reset_handle(root/"/".join(parts[:i]),directory=True,
                volume=volume,acl_owner=None,move="destination" if rollback and i==len(parts) else None))
            if parent.identity in ancestors:raise RecoveryRequired()
            ancestors.add(parent.identity)
        holding_path = root / holding_leaf
        holding = stack.enter_context(_hold_reset_handle(holding_path, directory=True, volume=volume,
            acl_owner=proof.owner, move=None if rollback else "destination"))
        if parent.identity != parent_identity or holding.identity != custody.holding or holding.identity in ancestors:
            raise RecoveryRequired()
        live = root / relative
        stored = holding_path / _full_transfer_leaf((relative, index, False))
        source, dest = (stored, live) if rollback else (live, stored)
        with _hold_reset_move_endpoint(source, expected_identity=original[0], directory=False,
                                       owner_sid=proof.owner) as held:
            if ((held.identity, held.size, held.modified) != original[:3]
                    or _read_reset_content_receipt(held, volume=volume) != original):
                raise RecoveryRequired()
            if _receipt_or_missing(dest, proof.owner, volume, original) is not None or revalidate() is not True:
                raise RecoveryRequired()
            rename_held_reset_object(held, parent if rollback else holding, dest.name,
                                     full_target=target)


def inspect_windows_desktop_full_custody(confirmed, intent, *, authorized):
    """Inspect a sealed FULL operation without modifying files or retiring evidence."""
    return _full_custody_step(confirmed, intent, authorized=authorized, phases=None, rollback=None)


def advance_windows_desktop_full_custody(confirmed, intent, phases, *, rollback, authorized):
    """At most one no-replacement held-handle move, matching the prior observed prefix."""
    if type(phases) is not tuple or type(rollback) is not bool:
        raise RecoveryRequired()
    return _full_custody_step(confirmed, intent, authorized=authorized, phases=phases, rollback=rollback)


def _full_custody_step(confirmed, intent, *, authorized, phases, rollback):
    from .windows_history_purge import plan_history_custody_move

    try:
        with _held_full_custody(confirmed, intent, authorized=authorized,**({"rollback":rollback is not False} if intent.partial_backup else {})) as (custody, revalidate):
            observed = _observe_full_custody(confirmed, custody)
            if revalidate() is not True or (phases is not None and observed != phases):
                raise RecoveryRequired()
            if phases is None:
                return observed
            step = plan_history_custody_move(observed, len(custody.proof.records), rollback=rollback)
            if step is None:
                return observed
            def reversible():
                return (revalidate() is True and require_windows_reset_terminal_absent(
                    confirmed.root, intent.id, intent.root_identity, custody.proof.owner) is True)
            if not reversible():
                raise RecoveryRequired()
            _move_full_verified(confirmed, custody, step.index, rollback=rollback, revalidate=reversible)
            if _observe_full_custody(confirmed, custody) != step.after or revalidate() is not True:
                raise RecoveryRequired()
            return step.after
    except (OSError, ValueError) as exc:
        if isinstance(exc, RecoveryRequired):
            raise
        raise RecoveryRequired() from exc
    except Exception as exc:
        if type(getattr(exc, "winerror", None)) is not int:
            raise
        raise RecoveryRequired() from exc


@dataclass(frozen=True, slots=True)
class WindowsFullResetCompletion:
    intent: PendingReset = field(repr=False)
    disposition: str
    status: str


class WindowsFullResetInterrupted(RecoveryRequired):
    """Advisory phase only; native gates and durable records are rechecked."""

    def __init__(self, intent, phase):
        super().__init__()
        self.intent, self.phase = intent, phase


def resume_windows_desktop_full_reset(confirmed, intent, *, phase, disposition, authorized):
    return _resume_full(confirmed,intent,phase=phase,disposition=disposition,authorized=authorized,backed=False)


def resume_windows_desktop_backed_full_reset(confirmed,intent,*,phase,disposition,authorized):
    """Restart may finish only an already durable commit, never infer one."""
    if getattr(intent,"partial_backup",False) is True or phase=="sealed" and disposition!="rollback":
        raise RecoveryRequired()
    return _resume_full(confirmed,intent,phase=phase,disposition=disposition,authorized=authorized,backed=True)


def _resume_full(confirmed,intent,*,phase,disposition,authorized,backed):
    """Continue from the exact named evidence stage; never infer a missing proof."""
    from . import data_reset_quiescence as native
    from .windows_history_reset import _bounded_cleanup, _cleanup

    _intent_leaves(intent)
    sources = _full_reset_sources_for_intent(confirmed,intent)
    if (intent.backup is not backed
            or phase not in ("sealed", "terminal", "closeout") or disposition not in ("commit", "rollback")
            or not callable(authorized) or authorized() is not True):
        raise RecoveryRequired()
    try:
        keys = dict(disposition=disposition, authorized=authorized)
        if phase == "sealed":
            rollback = disposition == "rollback"
            wanted = ("untouched" if rollback else "held",) * len(sources)
            current = inspect_windows_desktop_full_custody(confirmed, intent, authorized=authorized)
            for _ in range(len(sources)):
                if current == wanted:
                    break
                current = advance_windows_desktop_full_custody(confirmed, intent, current,
                                                               rollback=rollback, authorized=authorized)
            if current != wanted:
                raise RecoveryRequired()
            native.persist_windows_desktop_terminal(confirmed, intent, **keys)
            phase = "terminal"
        if phase == "terminal":
            _cleanup(confirmed, intent, disposition, authorized, len(sources), 0)
            phase = "closeout"
        if native.windows_closeout_marker_present(confirmed, intent):
            _bounded_cleanup(lambda: native.advance_windows_desktop_terminal_control_cleanup(
                confirmed, intent, **keys), 3)
        final = native.finish_windows_desktop_terminal_closeout(confirmed, intent, **keys)
        return WindowsFullResetCompletion(intent, disposition, final)
    except RecoveryRequired as exc:
        raise WindowsFullResetInterrupted(intent, phase) from exc


def run_windows_desktop_full_reset(confirmed, *, backup, authorized):
    """Run a newly approved FULL transaction; not currently an exposed user route."""
    intent = prepare_windows_desktop_full_intent(confirmed, backup=backup, authorized=authorized)
    try:
        persist_windows_desktop_full_custody(confirmed, intent, authorized=authorized)
    except RecoveryRequired as exc:
        raise WindowsFullResetInterrupted(intent, "unsealed") from exc
    return resume_windows_desktop_full_reset(confirmed, intent, phase="sealed", disposition="commit",
                                           authorized=authorized)

def prepare_windows_desktop_backed_full_custody(confirmed,receipt,*,authorized):
    """Private preparation; never move or retire an original here."""
    from .windows_reset_backup import _approved_sources
    from .windows_reset_backup_seal import prepare_windows_backup_bound_reset_intent
    if type(confirmed) is not ResetPlan or confirmed.mode is not Mode.FULL:
        raise RecoveryRequired()
    _approved_sources(confirmed)
    intent = prepare_windows_backup_bound_reset_intent(confirmed,receipt,authorized=authorized)
    try:
        persist_windows_desktop_full_custody(confirmed,intent,authorized=authorized)
    except RecoveryRequired as exc:
        raise WindowsFullResetInterrupted(intent,"unsealed") from exc
    return intent

def run_windows_desktop_backed_full_reset(confirmed,receipt,*,authorized):
    """Explicit initial operation, distinct from restart; not an exposed route."""
    intent = prepare_windows_desktop_backed_full_custody(confirmed,receipt,authorized=authorized)
    return _resume_full(confirmed,intent,phase="sealed",disposition="commit",
                        authorized=authorized,backed=True)
