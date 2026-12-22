"""Read-only admission and held NTFS receipts for a Desktop FULL reset.

Not a reset route. There is no consent to move or delete files, create an
intent, register a service, overwrite an export, or resume a FULL reset
from these in-memory observations.
"""
from contextlib import ExitStack
from dataclasses import dataclass, field
from pathlib import Path

from .data_reset import Mode, ResetPlan
from .data_reset_fence import RecoveryRequired
from .data_reset_quiescence import windows_reset_guard
from .uninstall_scope import RESET_MARKER, _DIRECTORIES, _known_root_file
from .windows_security import (
    _hold_approved_reset_root, _hold_reset_handle, _read_reset_content_receipt,
    _reset_handle_metadata, current_sid,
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
    reviewed_identities = dict(confirmed.identities)
    try:
        with windows_reset_guard(confirmed, authorized=authorized) as revalidate:
            owner = current_sid()
            if type(owner) is not str or not owner:
                raise RecoveryRequired()
            with _hold_approved_reset_root(confirmed.root) as (root, held), ExitStack() as parents:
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
                revalidate()
                return WindowsFullResetBeforeState(confirmed, held.identity, owner, tuple(rows))
    except (OSError, ValueError) as exc:
        if isinstance(exc, RecoveryRequired):
            raise
        raise RecoveryRequired() from None
    except Exception as exc:
        if type(getattr(exc, "winerror", None)) is not int:
            raise
        raise RecoveryRequired() from None
