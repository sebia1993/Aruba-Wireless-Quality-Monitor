"""Native preparation of reviewed SQLite copies; never move or replace live files."""
from contextlib import ExitStack, closing, contextmanager
from dataclasses import dataclass
from hashlib import sha256
from pathlib import Path, PureWindowsPath
import re
import sqlite3

from .data_reset import Mode, ResetPlan
from .data_reset_fence import RecoveryRequired
from .data_reset_journal import _locked_source_versions
from .data_reset_quiescence import read_windows_desktop_recovery_intent
from .data_reset_stage import _STAGES, _precheck, _verify
from .windows_security import (
    _hold_approved_reset_root, _hold_reset_handle, _read_reset_content_receipt,
    _require_no_windows_reset_companions, _reset_handle_metadata, _reset_stage_names,
    capture_windows_mixed_reset_group, check_reset_stage_handle_acl,
    create_private_windows_reset_holding, current_sid,
)

COPY_LIMIT = 16 * 1024**3
CHUNK = 1024**2


@dataclass(frozen=True, slots=True)
class PreparedMixedReset:
    stage_identity: tuple
    holding_identity: tuple
    data_identity: tuple | None
    expected_stage: tuple
    rows: tuple


def _private_security(owner, *, descendants=False):
    import pywintypes
    import win32security
    if type(owner) is not str or not re.fullmatch(r"S-1-(?:[0-9]{1,14}-){1,14}[0-9]{1,10}", owner):
        raise RecoveryRequired()
    flags = "OICI" if descendants else ""
    attributes = pywintypes.SECURITY_ATTRIBUTES()
    attributes.bInheritHandle = False
    attributes.SECURITY_DESCRIPTOR = win32security.ConvertStringSecurityDescriptorToSecurityDescriptor(
        f"O:{owner}D:P(A;{flags};FA;;;{owner})(A;{flags};FA;;;SY)(A;{flags};FA;;;BA)",
        win32security.SDDL_REVISION_1,
    )
    return attributes


def _copy_chunks(source, destination, size, *, read, write, authorized):
    if type(size) is not int or not 0 < size <= COPY_LIMIT:
        raise RecoveryRequired()
    digest = sha256()
    remaining = size
    while remaining:
        if authorized() is not True:
            raise RecoveryRequired()
        exact = min(CHUNK, remaining)
        status, block = read(source, exact)
        if status != 0 or type(block) is not bytes or len(block) != exact:
            raise RecoveryRequired()
        status, written = write(destination, block)
        if status != 0 or written != exact:
            raise RecoveryRequired()
        digest.update(block)
        remaining -= exact
    return digest.hexdigest()


def _copy_native(original, staged, *, volume, owner, authorized):
    import win32con as const
    import win32file as files

    if authorized() is not True:
        raise RecoveryRequired()
    output = files.CreateFile(str(staged), const.GENERIC_WRITE | const.READ_CONTROL,
        0, _private_security(owner), const.CREATE_NEW, files.FILE_FLAG_OPEN_REPARSE_POINT, None)
    try:
        created = _reset_handle_metadata(output, directory=False, volume=volume)
        check_reset_stage_handle_acl(output, owner)
        if created.identity == original.identity or created.size != 0:
            raise RecoveryRequired()
        digest = _copy_chunks(original.handle, output, original.size,
            read=files.ReadFile, write=files.WriteFile, authorized=authorized)
        files.FlushFileBuffers(output)
        complete = _reset_handle_metadata(output, directory=False, volume=volume)
        if complete.identity != created.identity or complete.size != original.size:
            raise RecoveryRequired()
    finally:
        output.Close()
    if _reset_handle_metadata(original.handle, directory=False, volume=volume) != original:
        raise RecoveryRequired()
    with _hold_reset_handle(staged, directory=False, volume=volume, acl_owner=owner) as copied:
        if copied.identity != complete.identity or _read_reset_content_receipt(copied, volume=volume)[1:] != (
                complete.size, complete.modified, digest):
            raise RecoveryRequired()
    return created.identity, digest


@contextmanager
def _hold_staged_during_sqlite(staged, identity, owner):
    import win32con as const
    import win32file as files
    from ntsecuritycon import FILE_READ_ATTRIBUTES, FILE_READ_DATA
    # A metadata-only handle would not pin the SQLite file against rename.
    anchor = files.CreateFile(str(staged), FILE_READ_DATA | FILE_READ_ATTRIBUTES | const.READ_CONTROL,
        const.FILE_SHARE_READ | const.FILE_SHARE_WRITE, None,
        const.OPEN_EXISTING, files.FILE_FLAG_OPEN_REPARSE_POINT, None)
    try:
        if _reset_handle_metadata(anchor, directory=False, volume=identity[0]).identity != identity:
            raise RecoveryRequired()
        check_reset_stage_handle_acl(anchor, owner)
        yield
        if _reset_handle_metadata(anchor, directory=False, volume=identity[0]).identity != identity:
            raise RecoveryRequired()
        check_reset_stage_handle_acl(anchor, owner)
    finally:
        anchor.Close()


def _scrub_copy(staged, name):
    # mode=rw refuses to create an unexpected database. DELETE ensures the
    # resulting verified candidate is a single standalone file.
    with closing(sqlite3.connect(staged.as_uri() + "?mode=rw", uri=True, timeout=1)) as db:
        db.execute("PRAGMA trusted_schema=OFF")
        db.execute("PRAGMA temp_store=MEMORY")
        db.execute("PRAGMA foreign_keys=ON")
        if db.execute("PRAGMA journal_mode=DELETE").fetchone() != ("delete",):
            raise RecoveryRequired()
        db.execute("PRAGMA synchronous=FULL")
        if db.execute("PRAGMA secure_delete=ON").fetchone() != (1,):
            raise RecoveryRequired()
        db.execute("BEGIN IMMEDIATE")
        try:
            _precheck(db, staged)
            _STAGES[name](db)
            _verify(db)
            db.commit()
        except BaseException:
            db.rollback()
            raise
        _verify(db)


def prepare_windows_desktop_mixed_stage(confirmed, intent, *, authorized):
    """Under the recorded intent, exclusively prepare replacements and capture receipts.

    A failed or partial preparation is left fenced for explicit recovery; the
    caller must not adopt or overwrite an existing directory on retry.
    No manifest is persisted here; call the durable receipt boundary separately.
    """
    if type(confirmed) is not ResetPlan or confirmed.mode is not Mode.HISTORY:
        raise RecoveryRequired()
    paths = tuple(sorted(confirmed.mixed_databases))
    if not paths or len(paths) != len(set(paths)) or any(name not in _STAGES for name in paths):
        raise RecoveryRequired()
    try:
        with read_windows_desktop_recovery_intent(confirmed, intent, authorized=authorized,**({"allow_partial":True} if intent.partial_backup else {})) as revalidate:
            if type(intent.id) is not str or not re.fullmatch(r"[0-9a-f]{32}", intent.id):
                raise RecoveryRequired()
            import win32file
            owner = current_sid()
            root = PureWindowsPath(confirmed.root)
            volume = intent.root_identity[0]

            def confirm():
                if revalidate() is not True:
                    raise RecoveryRequired()
                _locked_source_versions(confirmed.root, confirmed)
                return True

            confirm()
            hashes = []
            initial = []
            with _hold_approved_reset_root(root, inserting_child=True) as (root, held), ExitStack() as stack:
                if held.identity != intent.root_identity:
                    raise RecoveryRequired()
                data = None
                if any(name.startswith("data/") for name in paths):
                    data = stack.enter_context(_hold_reset_handle(root / "data", directory=True,
                        volume=volume, acl_owner=None))
                originals = []
                for name in paths:
                    live = root / name
                    _require_no_windows_reset_companions(live, volume=volume)
                    originals.append(stack.enter_context(_hold_reset_handle(live, directory=False,
                        volume=volume, acl_owner=None, read_content=True)))
                if sum(item.size for item in originals) > COPY_LIMIT:
                    raise RecoveryRequired()
                stage = root / (".awqm-reset-stage-" + intent.id)
                confirm()
                win32file.CreateDirectory(str(stage), _private_security(owner, descendants=True))
                with _hold_reset_handle(stage, directory=True, volume=volume, acl_owner=owner,
                                        move="destination") as stage_object:
                    if _reset_stage_names(stage, 1):
                        raise RecoveryRequired()
                    for index, (name, original) in enumerate(zip(paths, originals, strict=True), 1):
                        confirm()
                        candidate = stage / f"{index:04d}.sqlite"
                        identity, digest = _copy_native(original, candidate, volume=volume,
                            owner=owner, authorized=revalidate)
                        initial.append((original.identity, original.size, original.modified, digest))
                        with _hold_staged_during_sqlite(candidate, identity, owner):
                            _scrub_copy(Path(candidate), name)
                        expected_names = tuple(f"{i:04d}.sqlite" for i in range(1, index + 1))
                        if _reset_stage_names(stage, index + 1) != expected_names:
                            raise RecoveryRequired()
                        with _hold_reset_handle(candidate, directory=False, volume=volume,
                                                acl_owner=owner) as scrubbed:
                            if scrubbed.identity != identity or not 0 < scrubbed.size <= COPY_LIMIT:
                                raise RecoveryRequired()
                            receipt = _read_reset_content_receipt(scrubbed, volume=volume)
                            hashes.append((receipt[1], receipt[3]))
                    stage_identity = stage_object.identity
                data_identity = data.identity if data is not None else None
                confirm()
            holding = create_private_windows_reset_holding(root, intent.root_identity, owner, intent.id,
                                                            authorized=confirm)
            expected = tuple(hashes)
            rows = capture_windows_mixed_reset_group(root, intent.id, owner, paths, expected,
                root_identity=intent.root_identity, stage_identity=stage_identity,
                holding_identity=holding, data_identity=data_identity)
            if intent.partial_backup:
                from .data_reset_quiescence import _check_partial_group
                _check_partial_group(intent,revalidate,tuple(row[:3] for row in rows),confirmed.mixed_databases)
            if tuple(row[2] for row in rows) != tuple(initial):
                raise RecoveryRequired()
            confirm()
            return PreparedMixedReset(stage_identity, holding, data_identity, expected, rows)
    except (OSError, ValueError, sqlite3.Error) as exc:
        if isinstance(exc, RecoveryRequired):
            raise
        raise RecoveryRequired() from None
    except Exception as exc:
        if type(getattr(exc, "winerror", None)) is not int:
            raise
        raise RecoveryRequired() from None
