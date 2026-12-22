"""Desktop FULL reset admission, immutable before-state, and custody setup.

No route uses these primitives. The exact owner and stopped-process guards
are required; creating private evidence does not move files, authorize
deletion or establish terminal completion.
"""
from contextlib import ExitStack
from dataclasses import dataclass, field
from datetime import datetime, timezone
from hashlib import sha256
import json
import re
from pathlib import Path

from .data_reset import Mode, ResetPlan
from .data_reset_fence import RecoveryRequired
from .data_reset_journal import PendingReset, _locked_source_versions
from .data_reset_quiescence import (prepare_windows_desktop_reset_intent,
    read_windows_desktop_recovery_intent, windows_reset_guard)
from .uninstall_scope import RESET_MARKER, _DIRECTORIES, _known_root_file, _unique_fields
from .windows_security import (
    _hold_approved_reset_root, _hold_reset_handle, _read_reset_content_receipt,
    _reset_handle_metadata, current_sid, _hold_windows_reset_evidence,
    _write_held_desktop_reset_evidence,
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


def _full_reset_sources(plan, *, backup):
    """Reject the entire plan if any reviewed target cannot be handled safely."""
    if (type(backup) is not bool or backup or type(plan) is not ResetPlan
            or plan.scope != "desktop" or plan.mode is not Mode.FULL
            or plan.mixed_databases != () or type(plan.purge_files) is not tuple
            or not 1 <= len(plan.purge_files) <= _MAX_FILES
            or type(plan.identities) is not tuple or len(plan.identities) != len(plan.purge_files)):
        raise RecoveryRequired()
    paths = plan.purge_files
    for relative in paths:
        if type(relative) is not str or relative in _EXCLUDED or not _known_root_file(relative):
            raise RecoveryRequired()
        parts = relative.split("/")
        if len(parts) > 2 or (len(parts) == 2 and parts[0] not in _DIRECTORIES):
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
    return tuple((name, sizes[name]) for name in sorted(paths))


def capture_windows_desktop_full_before_state(confirmed, *, backup, authorized):
    """Validate current admission and hash the exact reviewed allowlisted files.

    A recognized managed backup archive creates an unsupported plan and is
    never silently omitted. Unclassified items are not enumerated or opened
    here; the existing owner guard validates the original preview. The
    receipts remain advisory and expire with that review.
    """
    sources = _full_reset_sources(confirmed, backup=backup)
    try:
        with windows_reset_guard(confirmed, authorized=authorized) as revalidate:
            owner = current_sid()
            result = _capture_full(confirmed, sources, owner, authorized)
            revalidate()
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
    with _hold_approved_reset_root(confirmed.root) as (root, held), ExitStack() as parents:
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
            directory = pieces[0] if len(pieces) == 2 else ""
            if directory not in directory_objects:
                folder = parents.enter_context(_hold_reset_handle(root / directory,
                    directory=True, volume=volume, acl_owner=None))
                if folder.identity in seen:
                    raise RecoveryRequired()
                directory_objects[directory] = folder
                seen.add(folder.identity)
            folder = directory_objects[directory]
            candidate = root.joinpath(*pieces)
            with _hold_reset_handle(candidate, directory=False, volume=volume,
                                    acl_owner=owner, read_content=True) as source:
                reviewed = reviewed_identities[relative]
                metadata = Path(candidate).stat(follow_symlinks=False)
                if (source.identity in seen or source.size != size or
                        (metadata.st_dev, metadata.st_ino, metadata.st_size,
                         metadata.st_mtime_ns, metadata.st_mode) != reviewed):
                    raise RecoveryRequired()
                seen.add(source.identity)
                receipt = _read_reset_content_receipt(source, volume=volume)
                if authorized() is not True:
                    raise RecoveryRequired()
                rows.append((relative, folder.identity, receipt))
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
            or intent.native is not True or intent.backup is not False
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
    sources = _full_reset_sources(plan, backup=intent.backup)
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
    sources = _full_reset_sources(confirmed, backup=intent.backup)
    try:
        with read_windows_desktop_recovery_intent(confirmed, intent, authorized=authorized) as revalidate:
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
