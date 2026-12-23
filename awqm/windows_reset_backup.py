"""Native Desktop reset snapshot substrate; no execution route or restore claim.

Only an exact, separately approved, private external destination is admitted.
The initial payload policy covers closed RF aggregates and the strict portable
collection policy. Other deletions are not reported as fully backed up.
"""
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass, field
from hashlib import sha256
import json
import io
import sqlite3
from contextlib import closing
from time import monotonic
from pathlib import Path, PureWindowsPath
import re

from .collection_policy import MAX_POLICY_BYTES, POLICY_FILE
from .data_reset import Mode, ResetPlan
from .data_reset_fence import RecoveryRequired
from .data_reset_quiescence import windows_reset_guard
from .reset_management_capsule import (REGISTRY_HISTORY, decode_management_continuity,
                                      render_management_continuity)
from .reset_focus_capsule import FOCUS_HISTORY, decode_focus_observation_capsule, render_focus_observation_capsule
from .reset_core_hang_capsule import (CORE_HISTORY, HANG_HISTORY, decode_core_hang_capsule, render_core_hang_capsule)
from .reset_backup_logical import ResetBackupCoverage, radio_aggregate, render_collection_policy, review_reset_backup_coverage
from .storage import AGG_COLUMNS
from .windows_full_reset import _full_reset_sources
from .windows_history_purge import history_purge_paths
from .windows_reset_prepare import CHUNK, COPY_LIMIT, _private_security
from .windows_security import (
    _hold_approved_reset_root, _hold_reset_handle, _read_reset_content_receipt,
    _reset_handle_metadata, check_reset_stage_handle_acl, current_sid,
)

_MAX_FILES = 256
_MANIFEST = "snapshot.json"
_OBSERVATION_EXPORTS = {REGISTRY_HISTORY:"management_continuity",FOCUS_HISTORY:"focus_observations",
                        CORE_HISTORY:"core_radio_timing_only", HANG_HISTORY:"hang_timing_relations_only"}


# Hosted-verifier-only diagnostics: fixed categorical stages, thread-local.
from contextvars import ContextVar
_NATIVE_BACKUP_STAGE = ContextVar("native_backup_stage",default="not_started")

@dataclass(frozen=True, slots=True, repr=False)
class WindowsResetBackupReview:
    plan_signature: str
    owner: str
    root: tuple
    destination: Path
    destination_identity: tuple
    snapshot_id: str
    partial_coverage: ResetBackupCoverage | None = None


@dataclass(frozen=True, slots=True, repr=False)
class WindowsResetBackupReceipt:
    review: WindowsResetBackupReview
    directory: tuple
    manifest: tuple
    rows: tuple = field(repr=False)


def _approved_sources(plan, *, allow_registry_projection=False, partial_coverage=None):
    if type(plan) is not ResetPlan or plan.scope != "desktop":
        raise RecoveryRequired()
    if plan.mode is Mode.FULL:
        paths = tuple(name for name, _ in _full_reset_sources(plan, backup=False))
    elif plan.mode is Mode.HISTORY:
        paths = history_purge_paths(plan)
        if allow_registry_projection is True and set(plan.mixed_databases)<=_OBSERVATION_EXPORTS.keys():
            paths = tuple(sorted((*paths,*plan.mixed_databases)))
    else:
        raise RecoveryRequired()
    if partial_coverage is not None:
        coverage = review_reset_backup_coverage(plan)
        if (type(partial_coverage) is not ResetBackupCoverage or partial_coverage != coverage
                or not coverage.selected or not (coverage.omissions)):
            raise RecoveryRequired()
        # This does not alter the ResetPlan or authorize partial custody.
        paths = coverage.selected
        allow_registry_projection = True
    try:
        identities = dict(plan.identities)
        if ((plan.mixed_databases and partial_coverage is None and not (allow_registry_projection is True and plan.mode is Mode.HISTORY
                                           and set(plan.mixed_databases)<=_OBSERVATION_EXPORTS.keys()
                                           and len(plan.mixed_databases)==len(set(plan.mixed_databases))))
                or not 1 <= len(paths) <= _MAX_FILES
                or len(identities) != len(plan.identities)
                or any(not radio_aggregate(name) and not (plan.mode is Mode.FULL and name == POLICY_FILE)
                       and not (name in _OBSERVATION_EXPORTS and plan.mode is Mode.HISTORY
                                and allow_registry_projection is True) for name in paths)):
            raise RecoveryRequired()
        selected = tuple((name, identities[name][2]) for name in paths)
        if (any(type(size) is not int or not (0 <= size <= COPY_LIMIT if name != POLICY_FILE
                    else 0 < size <= MAX_POLICY_BYTES) for name, size in selected)
                or any(name==REGISTRY_HISTORY and not 0<size<=64*1024*1024 for name,size in selected)
                or sum(size for _, size in selected) > COPY_LIMIT):
            raise RecoveryRequired()
        return selected
    except (ValueError, KeyError, IndexError, TypeError):
        raise RecoveryRequired() from None


def _stream_exact(size, read, write, authorized):
    if type(size) is not int or not 0 <= size <= COPY_LIMIT or authorized() is not True:
        raise RecoveryRequired()
    remaining = size
    digest = sha256()
    while remaining:
        if authorized() is not True:
            raise RecoveryRequired()
        count = min(CHUNK, remaining)
        status, block = read(count)
        if status != 0 or type(block) is not bytes or len(block) != count:
            raise RecoveryRequired()
        status, written = write(block)
        if status != 0 or type(written) is not int or written != count:
            raise RecoveryRequired()
        remaining -= count
        digest.update(block)
    return digest.hexdigest()


@contextmanager
def _native_errors():
    try:
        yield
    except RecoveryRequired:
        raise
    except Exception as exc:
        if not isinstance(exc, (ValueError, OSError)) and type(getattr(exc, "winerror", None)) is not int:
            raise
        raise RecoveryRequired() from None


@contextmanager
def _holding_destination(plan, destination, owner):
    from win32com.shell import shell, shellcon

    path = PureWindowsPath(destination)
    # Exclude all Desktop/service app trees, not merely the selected scope.
    desktop = PureWindowsPath(plan.root).parent
    programdata = shell.SHGetFolderPath(0,shellcon.CSIDL_COMMON_APPDATA,0,0)
    if not programdata:
        raise RecoveryRequired()
    service = PureWindowsPath(programdata) / "AWQM"
    if (path.is_relative_to(desktop) or desktop.is_relative_to(path)
            or path.is_relative_to(service) or service.is_relative_to(path)):
        raise RecoveryRequired()
    # READ_CONTROL plus same-handle ACL verification must be requested when
    # opening; a traversal-only directory handle cannot read its DACL.
    with _hold_approved_reset_root(path, inserting_child=True, acl_owner=owner) as (folder, held):
        yield folder, held


def review_windows_desktop_reset_backup(plan, destination, *, authorized, partial_coverage=None):
    """Read-only exact destination review; name chosen internally, not by web input."""
    import secrets

    _approved_sources(plan,allow_registry_projection=True,partial_coverage=partial_coverage)
    if type(destination) is not type(Path()) or not callable(authorized):
        raise RecoveryRequired()
    with _native_errors(), windows_reset_guard(plan, authorized=authorized) as revalidate:
        owner = current_sid()
        with _hold_approved_reset_root(plan.root) as (_, root), _holding_destination(
                plan, destination, owner) as (_, target):
            if root.identity == target.identity:
                raise RecoveryRequired()
            revalidate()
            return WindowsResetBackupReview(plan.signature, owner, root.identity, destination,
                                            target.identity, secrets.token_hex(16), partial_coverage)


def _admit(plan, review, authorized):
    if (type(review) is not WindowsResetBackupReview or review.plan_signature != plan.signature
            or type(review.snapshot_id) is not str or not re.fullmatch(r"[a-f0-9]{32}", review.snapshot_id)
            or type(review.destination) is not type(Path()) or not callable(authorized)
            or authorized() is not True):
        raise RecoveryRequired()
    return _approved_sources(plan,allow_registry_projection=True,partial_coverage=review.partial_coverage)


def _refuse_sidecars(path, volume):
    for suffix in ("-wal", "-shm", "-journal"):
        try:
            with _hold_reset_handle(path.with_name(path.name + suffix),
                                    directory=False, volume=volume, acl_owner=None):
                raise RecoveryRequired()
        except Exception as exc:
            if getattr(exc, "winerror", None) != 2:
                raise


@contextmanager
def _held_sources(plan, root, root_object, owner, selected, authorized):
    identities = dict(plan.identities)
    volume = root_object.identity[0]
    with ExitStack() as stack:
        parents = {}
        seen = {root_object.identity}
        sources = []
        for name, size in selected:
            directory, _, leaf = name.rpartition("/")
            if not directory:
                parent=root_object
            elif directory not in parents:
                parent = stack.enter_context(_hold_reset_handle(root / directory, directory=True,
                                                                volume=volume, acl_owner=None))
                if parent.identity in seen:
                    raise RecoveryRequired()
                seen.add(parent.identity)
                parents[directory] = parent
            path = root / directory / leaf
            if name != POLICY_FILE:
                _refuse_sidecars(path, volume)
            obj = stack.enter_context(_hold_reset_handle(path, directory=False,
                              volume=volume, acl_owner=owner, read_content=True))
            stat = Path(path).stat(follow_symlinks=False)
            if (authorized() is not True or obj.identity in seen or obj.size != size
                    or (stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns, stat.st_mode)
                    != identities[name]):
                raise RecoveryRequired()
            seen.add(obj.identity)
            sources.append((name, path, obj))
        yield sources
        for name, path, obj in sources:
            if name != POLICY_FILE:
                _refuse_sidecars(path, volume)
        if any(_reset_handle_metadata(parent.handle, directory=True, volume=volume).identity != parent.identity
               for parent in parents.values()):
            raise RecoveryRequired()
        for _, _, obj in sources:
            if _reset_handle_metadata(obj.handle, directory=False, volume=volume) != obj:
                raise RecoveryRequired()


def _copy_new(path, *, owner, dest_volume, size, read, authorized):
    import win32file as files
    import win32con as const

    if authorized() is not True:
        raise RecoveryRequired()
    access = const.GENERIC_READ | const.GENERIC_WRITE | const.READ_CONTROL
    handle = files.CreateFile(str(path), access, 0, _private_security(owner), const.CREATE_NEW,
        files.FILE_FLAG_OPEN_REPARSE_POINT | const.FILE_FLAG_WRITE_THROUGH, None)
    try:
        check_reset_stage_handle_acl(handle, owner, require_protected=True)
        before = _reset_handle_metadata(handle, directory=False, volume=dest_volume)
        if before.size != 0:
            raise RecoveryRequired()
        digest = _stream_exact(size, read, lambda block: files.WriteFile(handle, block), authorized)
        files.FlushFileBuffers(handle)
        after = _reset_handle_metadata(handle, directory=False, volume=dest_volume)
        if after.identity != before.identity or after.size != size:
            raise RecoveryRequired()
        files.SetFilePointer(handle, 0, const.FILE_BEGIN)
        if _read_reset_content_receipt(after, volume=dest_volume)[3] != digest:
            raise RecoveryRequired()
        return after.identity, digest
    finally:
        handle.Close()


def _check_closed_aggregate(path):
    """Require a standalone readable aggregate SQLite, not only matching bytes."""
    deadline = monotonic() + 5
    try:
        with closing(sqlite3.connect(Path(path).as_uri() + "?mode=ro&immutable=1",
                                     uri=True, timeout=0)) as db:
            db.set_progress_handler(lambda: monotonic() >= deadline, 1000)
            db.execute("PRAGMA trusted_schema=OFF")
            schema = db.execute(
                "SELECT type, name, tbl_name FROM sqlite_schema ORDER BY type,name").fetchall()
            base = [("index", "sqlite_autoindex_radio_aggregate_1", "radio_aggregate"),
                    ("table", "radio_aggregate", "radio_aggregate")]
            # Store._aggregate_resolution creates this exact read index on
            # actual monthly partitions. Permit it only with the ordinary,
            # non-unique/non-partial, ascending BINARY radio_id,bucket keys.
            known_index = ("index", "idx_aggregate_radio_time", "radio_aggregate")
            if schema == [known_index, *base]:
                indexes = db.execute("PRAGMA index_list(radio_aggregate)").fetchall()
                if (len(indexes)!=2 or {tuple(row[1:]) for row in indexes} != {
                        ("idx_aggregate_radio_time",0,"c",0),
                        ("sqlite_autoindex_radio_aggregate_1",1,"pk",0)}
                        or db.execute("PRAGMA index_xinfo(idx_aggregate_radio_time)").fetchall() != [
                            (0,1,"radio_id",0,"BINARY",1),(1,0,"bucket",0,"BINARY",1),
                            (2,-1,None,0,"BINARY",0)]):
                    raise RecoveryRequired()
            elif schema != base:
                raise RecoveryRequired()
            if tuple(row[1] for row in db.execute("PRAGMA table_info(radio_aggregate)")) != AGG_COLUMNS:
                raise RecoveryRequired()
            if db.execute("PRAGMA quick_check(1)").fetchall() != [("ok",)] or monotonic() >= deadline:
                raise RecoveryRequired()
    except (sqlite3.Error, ValueError, OSError):
        raise RecoveryRequired() from None


def _payload(review, directory, rows):
    # Local evidence only; no raw source content, credentials or absolute paths.
    projected=any(row[0] in _OBSERVATION_EXPORTS for row in rows)
    # Keep the mixed originals' source identity and whole-file digest in the
    # private receipt, not the external logical snapshot manifest.
    public_rows=tuple((_OBSERVATION_EXPORTS[row[0]],row[1],None,None,None,row[5],row[6])
                      if row[0] in _OBSERVATION_EXPORTS else row for row in rows)
    partial = review.partial_coverage
    disclosure = ({"coverage": partial.public(), "scope": "partial-backup-only"}
                  if partial is not None else {})
    return (json.dumps({"format": "awqm-reset-logical-partial-snapshot-1" if partial is not None
                         else "awqm-reset-logical-snapshot-3" if projected else "awqm-reset-logical-snapshot-2",
                         **disclosure,
                        "reset_plan": review.plan_signature, "owner": review.owner,
                        "source_root": review.root, "destination": review.destination_identity,
                        "snapshot": review.snapshot_id, "directory": directory, "files": public_rows},
                       sort_keys=True, separators=(",", ":"))+"\n").encode("ascii")


@contextmanager
def _held_review(plan, review, authorized, *, fenced_postcondition=None):
    _NATIVE_BACKUP_STAGE.set("admit_and_guard")
    selected = _admit(plan, review, authorized)
    with _native_errors(), windows_reset_guard(plan, authorized=authorized) as revalidate:
        if current_sid() != review.owner:
            raise RecoveryRequired()
        # Only backed intent publication has a fenced postcondition. Its
        # root directory must permit insertion while all original files and
        # external copies remain share-read and protected against deletion.
        root_options={"inserting_child":True} if fenced_postcondition is not None else {}
        _NATIVE_BACKUP_STAGE.set("hold_roots")
        with _hold_approved_reset_root(plan.root,**root_options) as (source, root), _holding_destination(
                plan, review.destination, review.owner) as (destination, target):
            if (root.identity != review.root or target.identity != review.destination_identity
                    or root.identity == target.identity):
                raise RecoveryRequired()
            _NATIVE_BACKUP_STAGE.set("hold_sources")
            with _held_sources(plan, source, root, review.owner, selected, authorized) as sources:
                _NATIVE_BACKUP_STAGE.set("revalidate_source")
                revalidate()
                yield destination / ("AWQM-reset-" + review.snapshot_id), sources
                _NATIVE_BACKUP_STAGE.set("post_copy_source_revalidate")
                if fenced_postcondition is None:
                    revalidate()
                elif fenced_postcondition() is not True:
                    raise RecoveryRequired()


def _read_policy(source):
    import win32file as files
    if not 0 < source.size <= MAX_POLICY_BYTES:
        raise RecoveryRequired()
    status, raw = files.ReadFile(source.handle, source.size)
    if (status != 0 or type(raw) is not bytes or len(raw) != source.size
            or _reset_handle_metadata(source.handle, directory=False,
                                      volume=source.identity[0]) != source):
        raise RecoveryRequired()
    return sha256(raw).hexdigest(), render_collection_policy(raw)


def _leaf(name, number):
    suffix={POLICY_FILE:"policy.json",REGISTRY_HISTORY:"continuity.json",FOCUS_HISTORY:"focus.json",
            CORE_HISTORY:"core-timing.json",HANG_HISTORY:"hang-timing.json"}.get(name,"db")
    return f"{number:04d}.{suffix}"


def _source_projection(name,path,source,volume):
    if name==POLICY_FILE:
        return _read_policy(source)
    if name in _OBSERVATION_EXPORTS:
        original=_read_reset_content_receipt(source,volume=volume)[3]
        render,decode=((render_management_continuity,decode_management_continuity) if name==REGISTRY_HISTORY
                       else (render_focus_observation_capsule,decode_focus_observation_capsule))
        capsule=(render_core_hang_capsule(path,name) if name in (CORE_HISTORY,HANG_HISTORY) else render(path))
        if _reset_handle_metadata(source.handle,directory=False,volume=volume)!=source:
            raise RecoveryRequired()
        if name in (CORE_HISTORY,HANG_HISTORY):
            decode_core_hang_capsule(capsule,name)
        else:
            decode(capsule)
        return original,capsule
    return _read_reset_content_receipt(source,volume=volume)[3],None


def create_windows_desktop_reset_backup(plan, review, *, authorized):
    """Create safely on an approved native destination; never overwrite/delete."""
    with _held_review(plan, review, authorized) as (path, sources):
        receipt = _create_held_snapshot(path, sources, review, authorized)
    # Reopen completed snapshot under the same admission, not a cached proof.
    return verify_windows_desktop_reset_backup(plan, review, receipt, authorized=authorized)


def _create_held_snapshot(path,sources,review,authorized):
    """Shared native copy primitive, after separate scope-specific custody."""
    import win32file as files
    if authorized() is not True:
        raise RecoveryRequired()
    _NATIVE_BACKUP_STAGE.set("create_snapshot_folder")
    files.CreateDirectory(str(path), _private_security(review.owner, descendants=True))
    volume = review.destination_identity[0]
    with _hold_reset_handle(path, directory=True, volume=volume, acl_owner=review.owner,
                           move="destination") as directory:
        if directory.identity in (review.destination_identity, review.root):
            raise RecoveryRequired()
        rows = []
        for i, (name, original, source) in enumerate(sources, 1):
            leaf = _leaf(name, i)
            if name==POLICY_FILE or name in _OBSERVATION_EXPORTS:
                _NATIVE_BACKUP_STAGE.set("project_review_only_source" if name in _OBSERVATION_EXPORTS else "project_policy")
                original_digest, projection = _source_projection(name,original,source,review.root[0])
                stream = io.BytesIO(projection)
                _NATIVE_BACKUP_STAGE.set("copy_projection")
                identity, digest = _copy_new(path / leaf, owner=review.owner, dest_volume=volume,
                    size=len(projection), read=lambda count: (0, stream.read(count)), authorized=authorized)
                if digest != sha256(projection).hexdigest():
                    raise RecoveryRequired()
            else:
                _NATIVE_BACKUP_STAGE.set("copy_aggregate")
                identity, digest = _copy_new(path / leaf, owner=review.owner, dest_volume=volume,
                    size=source.size, read=lambda count: files.ReadFile(source.handle, count),
                    authorized=authorized)
                original_digest = digest
                _NATIVE_BACKUP_STAGE.set("validate_aggregate_schema")
                _check_closed_aggregate(path / leaf)
            rows.append((name, leaf, source.identity, source.size, original_digest, digest, identity))
        _NATIVE_BACKUP_STAGE.set("write_manifest")
        payload = _payload(review, directory.identity, rows)
        manifest, digest = _copy_new(path / _MANIFEST, owner=review.owner, dest_volume=volume,
            size=len(payload), read=lambda count: (0, payload[:count]), authorized=authorized)
        if digest != sha256(payload).hexdigest():
            raise RecoveryRequired()
        receipt = WindowsResetBackupReceipt(review, directory.identity, manifest, tuple(rows))
    return receipt


@contextmanager
def _hold_verified_windows_reset_backup(plan, review, receipt, *, authorized, fenced_postcondition=None):
    """Reverify bytes, exact membership, owner and identity; never mutate."""
    _admit(plan, review, authorized)
    if type(receipt) is not WindowsResetBackupReceipt or receipt.review != review:
        raise RecoveryRequired()
    kwargs = {} if fenced_postcondition is None else {"fenced_postcondition":fenced_postcondition}
    with _held_review(plan, review, authorized, **kwargs) as (path, sources):
        with _hold_verified_snapshot(path,sources,review,receipt,authorized) as verified:
            yield verified


@contextmanager
def _hold_verified_snapshot(path,sources,review,receipt,authorized):
    """Shared exact destination proof, with scope-specific originals held."""
    _NATIVE_BACKUP_STAGE.set("verify_snapshot_folder")
    with ExitStack() as stack:
        volume = review.destination_identity[0]
        owner = review.owner
        directory = stack.enter_context(_hold_reset_handle(path, directory=True, volume=volume,
                                                           acl_owner=owner))
        if directory.identity != receipt.directory or len(receipt.rows) != len(sources):
            raise RecoveryRequired()
        leaves = {_MANIFEST}
        seen = {receipt.manifest, receipt.directory, review.destination_identity}
        if len(seen) != 3:
            raise RecoveryRequired()
        for i, ((name, original, source), row) in enumerate(zip(sources, receipt.rows, strict=True), 1):
            leaf = _leaf(name, i)
            _NATIVE_BACKUP_STAGE.set("verify_projection" if name in _OBSERVATION_EXPORTS else "verify_source_digest")
            original_digest,projection = _source_projection(name,original,source,review.root[0])
            digest = original_digest if projection is None else sha256(projection).hexdigest()
            _NATIVE_BACKUP_STAGE.set("verify_copied_bytes")
            copied = stack.enter_context(_hold_reset_handle(path / leaf, directory=False, volume=volume,
                                                           acl_owner=owner, read_content=True))
            check_reset_stage_handle_acl(copied.handle, owner, require_protected=True)
            identity, size, _, copied_digest = _read_reset_content_receipt(copied, volume=volume)
            if (authorized() is not True or identity in seen or identity == source.identity
                    or (source.size if projection is None else len(projection)) != size or copied_digest != digest
                    or row != (name, leaf, source.identity, source.size, original_digest, digest, identity)):
                raise RecoveryRequired()
            if projection is None:
                _check_closed_aggregate(path / leaf)
            # For policy exports exact digest equality attests canonical bytes
            # independently encoded and decoded by the existing restore codec.
            seen.add(identity)
            leaves.add(leaf)
        _NATIVE_BACKUP_STAGE.set("verify_manifest")
        marker = stack.enter_context(_hold_reset_handle(path / _MANIFEST, directory=False, volume=volume,
                                                       acl_owner=owner, read_content=True))
        check_reset_stage_handle_acl(marker.handle, owner, require_protected=True)
        payload = _payload(review, receipt.directory, receipt.rows)
        if marker.identity != receipt.manifest or marker.size != len(payload):
            raise RecoveryRequired()
        if (_read_reset_content_receipt(marker, volume=volume)[3] != sha256(payload).hexdigest()
                or {item.name for item in Path(path).iterdir()} != leaves
                or authorized() is not True):
            raise RecoveryRequired()
        yield receipt
        if {item.name for item in Path(path).iterdir()} != leaves or authorized() is not True:
            raise RecoveryRequired()


def verify_windows_desktop_reset_backup(plan, review, receipt, *, authorized):
    with _hold_verified_windows_reset_backup(plan, review, receipt, authorized=authorized) as exact:
        return exact


def create_consented_windows_desktop_reset_backup(plan, review, coverage, consents,
                                                  *, owner_session, token, authorized):
    """One-use admission for a complete compatible backup, not reset permission."""
    from .reset_backup_logical import ResetBackupConsents
    selected = _admit(plan, review, authorized)
    if (type(consents) is not ResetBackupConsents
            or type(coverage) is not ResetBackupCoverage
            or coverage.omissions
            or coverage.selected != tuple(name for name, _ in selected)):
        raise RecoveryRequired()
    consents.consume(owner_session, token, plan, coverage, review.destination_identity)
    return create_windows_desktop_reset_backup(plan, review, authorized=authorized)
