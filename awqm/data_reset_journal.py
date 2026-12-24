"""Prepare a bounded reset intent before any recovery-side data work.

Neither this marker nor its receipt authorizes deleting or moving any path.
The caller must hold the appropriate scope owner lock throughout reset and
recovery. Native write-through and replay of recovery staging are separate
qualification gates; this module has no deletion, restore or marker-retire
entry point.
"""
from contextlib import ExitStack
from dataclasses import dataclass, field
from hashlib import file_digest
import json
import os
from pathlib import Path
import re
import secrets
import stat

from .data_reset import Mode, ResetPlan, StalePlan, _MIXED_DATABASES, preview
from .data_reset_fence import RecoveryRequired, require_startup_clear
from .uninstall_scope import RESET_MARKER, ScopeUnsafe, _directory, _unique_fields, owned_file

_LIMIT = 4096
_HEX = re.compile("[0-9a-f]{64}", re.ASCII)
_OP_ID = re.compile("[0-9a-f]{32}", re.ASCII)
_FIELDS = {"format", "phase", "id", "root", "scope", "mode", "plan", "target_count", "backup"}


@dataclass(frozen=True)
class PendingReset:
    id: str
    scope: str
    mode: Mode
    root_identity: tuple[int, int] = field(repr=False)
    plan_signature: str = field(repr=False)
    target_count: int
    backup: bool
    native: bool = False
    partial_backup: bool = False

    def bytes(self):
        return (json.dumps({"format":3 if self.partial_backup else 2 if self.native else 1, "phase":"prepared", "id":self.id,
                            "scope":self.scope, "mode":self.mode.value, "root":self.root_identity,
                            "plan":self.plan_signature, "target_count":self.target_count,
                            "backup":self.backup}, separators=(",",":"),sort_keys=True)+"\n").encode("ascii")


def _root(root, scope):
    root = _directory(Path(root))
    if ((scope == "desktop" and (root.name,root.parent.name)==("desktop","AWQM"))
            or (scope == "service" and root.name=="AWQM")):
        return root
    raise ScopeUnsafe("installation scope does not match its data root")


def _identity(info):
    return info.st_dev, info.st_ino


def _decode(raw, scope, root_info):
    return _decode_bound(raw,scope,_identity(root_info),native=False)


def _decode_bound(raw, scope, root_identity, *, native, allow_partial=False):
    try:
        if (not raw or len(raw)>_LIMIT or not raw.endswith(b"\n")):
            raise ValueError()
        value=json.loads(raw.decode("ascii"),object_pairs_hook=_unique_fields)
        partial=(type(value) is dict and value.get("format")==3 and native is True and allow_partial is True)
        if (type(value) is not dict or value.keys()!=_FIELDS or type(value["format"]) is not int
                or value["format"]!=(3 if partial else 2 if native else 1)
                or partial and (scope!="desktop" or value["backup"] is not True) or value["phase"]!="prepared" or value["scope"]!=scope
                or value["root"]!=list(root_identity) or type(value["root"]) is not list
                or any(type(n) is not int or n<0 for n in value["root"])
                or type(value["id"]) is not str or not _OP_ID.fullmatch(value["id"])
                or type(value["plan"]) is not str or not _HEX.fullmatch(value["plan"])
                or type(value["backup"]) is not bool or type(value["target_count"]) is not int
                or not 0<=value["target_count"]<=1_000_000):
            raise ValueError()
        intent=PendingReset(value["id"],scope,Mode(value["mode"]),root_identity,
                            value["plan"],value["target_count"],value["backup"],native=native,partial_backup=partial)
        if intent.bytes()!=raw:
            raise ValueError()
        return intent
    except (TypeError, ValueError, RecursionError):
        raise RecoveryRequired() from None


def read_pending(root, scope):
    """Read only this verified root's marker. Unknown or incomplete data stops recovery."""
    try:
        root=_root(root,scope)
        marker=owned_file(root,RESET_MARKER)
        if marker is None:
            return None
        root_info=root.stat(follow_symlinks=False)
        expected=marker.stat(follow_symlinks=False)
        flags=(os.O_RDONLY|getattr(os,"O_NOFOLLOW",0)|getattr(os,"O_NONBLOCK",0)
               |getattr(os,"O_BINARY",0))
        # Compare the descriptor before reading any bytes. A local file swap
        # must not change which file is opened by the recovery code.
        fd=os.open(marker,flags)
        with os.fdopen(fd,"rb") as source:
            info=os.fstat(source.fileno())
            if (not stat.S_ISREG(info.st_mode) or info.st_nlink!=1
                    or _identity(info)!=_identity(expected) or info.st_size>_LIMIT):
                raise RecoveryRequired()
            raw=source.read(_LIMIT+1)
            after=os.fstat(source.fileno())
        current=owned_file(root,RESET_MARKER)
        if (current is None or _identity(current.stat(follow_symlinks=False))!=_identity(info)
                or _identity(root.stat(follow_symlinks=False))!=_identity(root_info)
                or (info.st_size,info.st_mtime_ns)!=(after.st_size,after.st_mtime_ns)
                or len(raw)!=info.st_size):
            raise RecoveryRequired()
        return _decode(raw,scope,root_info)
    except (OSError, ScopeUnsafe) as exc:
        if isinstance(exc,RecoveryRequired):
            raise
        raise RecoveryRequired() from None


def prepare_intent(confirmed, *, backup):
    """Create one exclusive, normally flushed intent under the existing owner lock.

    Failure leaves any started marker in place, so startup and repeated
    destructive requests remain fenced. Windows power-loss qualification and
    the writer/control lease verification are mandatory before wiring this
    call to native entry points.
    """
    if not isinstance(confirmed,ResetPlan) or type(backup) is not bool:
        raise StalePlan("reset confirmation no longer applies")
    root=_root(confirmed.root,confirmed.scope)
    require_startup_clear(root)
    if preview(root,confirmed.scope,confirmed.mode)!=confirmed:
        raise StalePlan("reset confirmation no longer applies")
    if not root.is_dir():
        raise StalePlan("reset target no longer exists")
    marker=root/RESET_MARKER
    intent=PendingReset(secrets.token_hex(16),confirmed.scope,confirmed.mode,
                        _identity(root.stat(follow_symlinks=False)),confirmed.signature,
                        len(confirmed.purge_files)+len(confirmed.mixed_databases),backup)
    try:
        flags=os.O_CREAT|os.O_EXCL|os.O_WRONLY|getattr(os,"O_NOFOLLOW",0)|getattr(os,"O_BINARY",0)
        fd=os.open(marker,flags,0o600)
        with os.fdopen(fd,"wb") as stream:
            stream.write(intent.bytes())
            stream.flush()
            os.fsync(stream.fileno())
        if os.name != "nt":
            fd=os.open(root,os.O_RDONLY|getattr(os,"O_DIRECTORY",0)|getattr(os,"O_NOFOLLOW",0))
            try:
                os.fsync(fd)
            finally:
                os.close(fd)
        if read_pending(root,confirmed.scope)!=intent:
            raise RecoveryRequired()
    except OSError:
        raise RecoveryRequired() from None
    return intent


@dataclass(frozen=True)
class StageReceipts:
    """Volatile evidence bound to one live marker, not an execution permit."""
    intent: PendingReset = field(repr=False)
    stage_identity: tuple[int, int] = field(repr=False)
    records: tuple = field(repr=False)


def _version(info):
    return (*_identity(info), info.st_size, info.st_mtime_ns, info.st_mode)


def _locked_source_versions(root, plan):
    expected = dict(plan.identities)
    for relative in (*plan.purge_files, *plan.mixed_databases):
        path = owned_file(root, relative)
        if path is None or _version(path.stat(follow_symlinks=False)) != expected.get(relative):
            raise RecoveryRequired()
    # Mixed DB copies cannot stand in for live SQLite state plus outstanding
    # sidecars. They must be fully quiesced before receipt capture.
    for name in plan.mixed_databases:
        if any(owned_file(root, name + suffix) is not None for suffix in ("-wal", "-shm", "-journal")):
            raise RecoveryRequired()


def _private_replacement(at, directory, uid, volume, files):
    flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
    with os.fdopen(os.open(at, flags, dir_fd=directory), "rb") as stream:
        before = os.fstat(stream.fileno())
        if (not stat.S_ISREG(before.st_mode) or before.st_uid != uid or before.st_dev != volume
                or before.st_nlink != 1 or before.st_mode & 0o077 or _identity(before) in files):
            raise RecoveryRequired()
        digest = file_digest(stream, "sha256").hexdigest()
        after = os.fstat(stream.fileno())
    current = os.stat(at, dir_fd=directory, follow_symlinks=False)
    if (_version(before) != _version(after) or _version(before) != _version(current)
            or before.st_ctime_ns != after.st_ctime_ns or before.st_ctime_ns != current.st_ctime_ns
            or current.st_nlink != 1 or current.st_uid != uid):
        raise RecoveryRequired()
    return _version(current), digest


def capture_stage_receipts(plan, intent):
    """Verify exact staged replacements and all original targets, read-only.

    Caller must hold writer/control quiescence. POSIX receipt testing is not
    evidence of NTFS ACL, file identity, or power-loss guarantees; native
    Windows must supply an independently verified adapter before use there.
    Never open a candidate SQLite DB, trust its content schema, delete or move
    anything here. These receipts must not be used alone after a restart.
    """
    if os.name != "posix" or not all(hasattr(os, name) for name in ("O_DIRECTORY","O_NOFOLLOW","O_NONBLOCK")):
        raise RecoveryRequired()
    if (not isinstance(plan, ResetPlan) or not isinstance(intent, PendingReset)
            or plan.mode is not intent.mode or plan.scope != intent.scope
            or plan.signature != intent.plan_signature
            or len(plan.mixed_databases)+len(plan.purge_files) != intent.target_count
            or len(set(plan.mixed_databases)) != len(plan.mixed_databases)
            or not set(plan.mixed_databases) <= _MIXED_DATABASES
            or not _OP_ID.fullmatch(intent.id)):
        raise RecoveryRequired()
    stage_name = ".awqm-reset-stage-" + intent.id
    uid = os.geteuid()
    dir_flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    try:
        root = _root(plan.root, plan.scope)
        if read_pending(root, plan.scope) != intent:
            raise RecoveryRequired()
        _locked_source_versions(root, plan)
        with ExitStack() as opened:
            root_fd = os.open(root, dir_flags)
            opened.callback(os.close, root_fd)
            root_info = os.fstat(root_fd)
            if _identity(root_info) != intent.root_identity or root_info.st_uid != uid or root_info.st_mode & 0o022:
                raise RecoveryRequired()
            stage = os.open(stage_name, dir_flags, dir_fd=root_fd)
            opened.callback(os.close, stage)
            stage_info = os.fstat(stage)
            if (stage_info.st_dev != root_info.st_dev or stage_info.st_uid != uid
                    or stage_info.st_mode & 0o077):
                raise RecoveryRequired()
            targets = dict(zip((f"{i:04d}.sqlite" for i in range(1,len(plan.mixed_databases)+1)),
                               sorted(plan.mixed_databases)))
            if set(os.listdir(stage)) != targets.keys():
                raise RecoveryRequired()
            records = []
            seen = {version[:2] for _, version in plan.identities}
            for index, relative in targets.items():
                version, digest = _private_replacement(index, stage, uid, root_info.st_dev, seen)
                seen.add(version[:2])
                records.append((relative, version, digest))
            if (set(os.listdir(stage)) != targets.keys()
                    or _version(os.stat(stage_name, dir_fd=root_fd, follow_symlinks=False)) != _version(stage_info)
                    or _identity(root.stat(follow_symlinks=False)) != intent.root_identity):
                raise RecoveryRequired()
            _locked_source_versions(root, plan)
            if read_pending(root, plan.scope) != intent:
                raise RecoveryRequired()
        return StageReceipts(intent,_identity(stage_info),tuple(records))
    except (OSError, ScopeUnsafe) as exc:
        if isinstance(exc, RecoveryRequired):
            raise
        raise RecoveryRequired() from None


def verify_stage_receipts(plan, intent, receipts):
    """Recheck fresh live evidence against the immutable staged receipts."""
    if not isinstance(receipts, StageReceipts) or capture_stage_receipts(plan, intent) != receipts:
        raise RecoveryRequired()


def _seal_bytes(receipts):
    payload = {"format":1, "intent":receipts.intent.id,
               "root":receipts.intent.root_identity, "scope":receipts.intent.scope,
               "plan":receipts.intent.plan_signature, "stage":receipts.stage_identity,
               "replacements":receipts.records}
    content = (json.dumps(payload, separators=(",",":"), sort_keys=True)+"\n").encode("ascii")
    if len(content) > _LIMIT:
        raise RecoveryRequired()
    return content


def _open_seal_root(stack, plan, intent):
    if os.name != "posix":
        raise RecoveryRequired()
    root = _root(plan.root, plan.scope)
    if read_pending(root, plan.scope) != intent:
        raise RecoveryRequired()
    uid = os.geteuid()
    descriptor = os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    stack.callback(os.close, descriptor)
    info = os.fstat(descriptor)
    if _identity(info) != intent.root_identity or info.st_uid != uid or info.st_mode & 0o022:
        raise RecoveryRequired()
    return descriptor, uid, ".awqm-reset-seal-" + intent.id


def _read_stage_seal(directory, name, uid):
    expected = os.stat(name, dir_fd=directory, follow_symlinks=False)
    fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory)
    with os.fdopen(fd, "rb") as source:
        before = os.fstat(source.fileno())
        if (not stat.S_ISREG(before.st_mode) or before.st_nlink != 1 or before.st_uid != uid
                or before.st_dev != os.fstat(directory).st_dev or before.st_mode & 0o077
                or _version(before) != _version(expected) or before.st_size > _LIMIT):
            raise RecoveryRequired()
        raw = source.read(_LIMIT+1)
        after = os.fstat(source.fileno())
    current = os.stat(name, dir_fd=directory, follow_symlinks=False)
    if (len(raw) != before.st_size or any(_version(info) != _version(before)
            or info.st_ctime_ns != before.st_ctime_ns or info.st_nlink != 1 or info.st_uid != uid
            for info in (expected, after, current))):
        raise RecoveryRequired()
    return raw


def seal_stage(plan, intent, receipts):
    """Persist POSIX staging evidence; keep the original startup fence intact.

    The approved owner must already hold all quiescence locks. A seal records
    exact prepared bytes, not authority to apply them. The call fails closed
    on a duplicate, torn or unflushed write. Windows uses a separate native
    path and this call deliberately refuses it.
    """
    verify_stage_receipts(plan, intent, receipts)
    content = _seal_bytes(receipts)
    try:
        with ExitStack() as stack:
            directory, uid, name = _open_seal_root(stack, plan, intent)
            flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW
            fd = os.open(name, flags, 0o600, dir_fd=directory)
            with os.fdopen(fd, "wb") as stream:
                stream.write(content)
                stream.flush()
                os.fsync(stream.fileno())
            os.fsync(directory)
            if _read_stage_seal(directory, name, uid) != content:
                raise RecoveryRequired()
            verify_stage_receipts(plan, intent, receipts)
    except (OSError, ScopeUnsafe):
        raise RecoveryRequired() from None


def verify_stage_seal(plan, intent):
    """Recompute POSIX evidence with every original still untouched.

    This does not resume any partially applied operation. An unverified or
    partially written manifest stays fenced for a distinct recovery workflow.
    """
    current = capture_stage_receipts(plan, intent)
    try:
        with ExitStack() as stack:
            directory, uid, name = _open_seal_root(stack, plan, intent)
            if _read_stage_seal(directory, name, uid) != _seal_bytes(current):
                raise RecoveryRequired()
            verify_stage_receipts(plan, intent, current)
    except (OSError, ScopeUnsafe):
        raise RecoveryRequired() from None
    return current


def _copy_approved_db(root_fd, stage_fd, relative, dest, expected):
    from shutil import copyfileobj

    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    pieces = relative.split("/")
    with ExitStack() as opened:
        folder = root_fd
        for part in pieces[:-1]:
            folder = os.open(part, flags, dir_fd=folder)
            opened.callback(os.close, folder)
        filename = pieces[-1]
        source = opened.enter_context(os.fdopen(os.open(
            filename, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=folder), "rb"))
        before = os.fstat(source.fileno())
        if (not stat.S_ISREG(before.st_mode) or before.st_nlink != 1
                or before.st_uid != os.geteuid() or _version(before) != expected):
            raise RecoveryRequired()
        target = opened.enter_context(os.fdopen(os.open(
            dest, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=stage_fd), "wb"))
        copyfileobj(source, target, length=1024*1024)
        target.flush()
        if os.fstat(target.fileno()).st_size != before.st_size:
            raise RecoveryRequired()
        os.fsync(target.fileno())
        for after in (os.fstat(source.fileno()),
                      os.stat(filename, dir_fd=folder, follow_symlinks=False)):
            if (_version(after) != expected or after.st_ctime_ns != before.st_ctime_ns
                    or after.st_uid != before.st_uid or after.st_nlink != 1):
                raise RecoveryRequired()


def prepare_history_copies(plan, intent):
    """Create private scrubbed SQLite replacements and seal them on POSIX.

    Call under the existing collection and control quiescence locks. This
    prepares copies only; originals, startup marker and application state are
    never replaced or removed. On partial preparation do not authorize replay.
    """
    from contextlib import closing
    import sqlite3
    from .data_reset_stage import _STAGES, _precheck, _verify

    if (os.name != "posix" or not isinstance(plan, ResetPlan) or not isinstance(intent, PendingReset)
            or plan.mode is not Mode.HISTORY or intent.mode is not Mode.HISTORY
            or plan.signature != intent.plan_signature or plan.scope != intent.scope
            or not _OP_ID.fullmatch(intent.id)
            or len(plan.mixed_databases) + len(plan.purge_files) != intent.target_count
            or len(set(plan.mixed_databases)) != len(plan.mixed_databases)
            or not set(plan.mixed_databases) <= _STAGES.keys()):
        raise RecoveryRequired()
    stage_name = ".awqm-reset-stage-" + intent.id
    try:
        root = _root(plan.root, plan.scope)
        _locked_source_versions(root, plan)
        expected = dict(plan.identities)
        with ExitStack() as opened:
            root_fd, uid, _ = _open_seal_root(opened, plan, intent)
            os.mkdir(stage_name, mode=0o700, dir_fd=root_fd)
            stage_fd = os.open(stage_name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=root_fd)
            opened.callback(os.close, stage_fd)
            stage_root = root / stage_name
            stage_info = os.fstat(stage_fd)
            if (stage_info.st_uid != uid or stage_info.st_dev != os.fstat(root_fd).st_dev
                    or stage_info.st_mode & 0o077):
                raise RecoveryRequired()
            for i, relative in enumerate(sorted(plan.mixed_databases), 1):
                dest = f"{i:04d}.sqlite"
                _copy_approved_db(root_fd, stage_fd, relative, dest, expected[relative])
                path = stage_root / dest
                entry = os.stat(dest, dir_fd=stage_fd, follow_symlinks=False)
                if (_identity(stage_root.lstat()) != _identity(stage_info)
                        or _version(entry) != _version(path.lstat())):
                    raise RecoveryRequired()
                with closing(sqlite3.connect(path.as_uri()+"?mode=rw", uri=True, timeout=1)) as db:
                    db.execute("PRAGMA trusted_schema=OFF")
                    db.execute("PRAGMA foreign_keys=ON")
                    if db.execute("PRAGMA journal_mode=DELETE").fetchone() != ("delete",):
                        raise RecoveryRequired()
                    db.execute("PRAGMA secure_delete=ON")
                    db.execute("PRAGMA synchronous=FULL")
                    db.execute("BEGIN IMMEDIATE")
                    try:
                        _precheck(db, path)
                        _STAGES[relative](db)
                        _verify(db)
                        db.commit()
                    except BaseException:
                        db.rollback()
                        raise
                with os.fdopen(os.open(dest, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK,
                                       dir_fd=stage_fd), "rb") as stream:
                    if _identity(os.fstat(stream.fileno())) != _identity(entry):
                        raise RecoveryRequired()
                    os.fsync(stream.fileno())
                _locked_source_versions(root, plan)
            os.fsync(stage_fd)
            os.fsync(root_fd)
        receipts = capture_stage_receipts(plan, intent)
        seal_stage(plan, intent, receipts)
        return verify_stage_seal(plan, intent)
    except (ScopeUnsafe, OSError, sqlite3.Error):
        raise RecoveryRequired() from None


@dataclass(frozen=True, repr=False)
class TransferProof:
    """Volatile before-state evidence; inspecting it does not grant a rename."""
    intent: PendingReset
    stage_identity: tuple
    holding_identity: tuple
    records: tuple


def _transfer_dir(stack, root_fd, name, expected=None):
    fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_DIRECTORY, dir_fd=root_fd)
    stack.callback(os.close, fd)
    info = os.fstat(fd)
    if (info.st_uid != os.geteuid() or info.st_mode & 0o077
            or info.st_dev != os.fstat(root_fd).st_dev
            or (expected is not None and _identity(info) != expected)):
        raise RecoveryRequired()
    return fd, _identity(info)


def _transfer_origin(stack, root_fd, relative):
    parts = relative.split("/")
    directory = root_fd
    flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_DIRECTORY
    for name in parts[:-1]:
        directory = os.open(name, flags, dir_fd=directory)
        stack.callback(os.close, directory)
        info = os.fstat(directory)
        if (info.st_uid != os.geteuid() or info.st_mode & 0o022
                or info.st_dev != os.fstat(root_fd).st_dev):
            raise RecoveryRequired()
    return directory, parts[-1], _identity(os.fstat(directory))


def _require_no_live_companions(folder, leaf):
    # Even empty or unowned companions are evidence that the SQLite file is
    # not the complete live state. Do not open or remove them.
    for suffix in ("-wal", "-shm", "-journal"):
        try:
            os.stat(leaf + suffix, dir_fd=folder, follow_symlinks=False)
        except FileNotFoundError:
            continue
        raise RecoveryRequired()


def _transfer_file(folder, name, expected=None):
    try:
        fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=folder)
    except FileNotFoundError:
        return None
    with os.fdopen(fd, "rb") as stream:
        before = os.fstat(stream.fileno())
        if (not stat.S_ISREG(before.st_mode) or before.st_uid != os.geteuid()
                or before.st_dev != os.fstat(folder).st_dev or before.st_nlink != 1
                or before.st_mode & 0o022
                or (expected is not None and _version(before) != expected)):
            raise RecoveryRequired()
        digest = file_digest(stream, "sha256").hexdigest()
        for after in (os.fstat(stream.fileno()), os.stat(name, dir_fd=folder, follow_symlinks=False)):
            if (_version(after) != _version(before) or after.st_ctime_ns != before.st_ctime_ns
                    or after.st_uid != before.st_uid or after.st_nlink != 1):
                raise RecoveryRequired()
    return _version(before), digest


def capture_transfer_proof(plan, intent):
    """Observe originals and sealed replacements while still untouched."""
    sealed = verify_stage_seal(plan, intent)
    expected = dict(plan.identities)
    try:
        with ExitStack() as stack:
            root_fd, _, _ = _open_seal_root(stack, plan, intent)
            holding, holding_id = _transfer_dir(stack, root_fd, ".awqm-reset-originals-" + intent.id)
            if os.listdir(holding):
                raise RecoveryRequired()
            result = []
            for relative, version, digest in sealed.records:
                folder, name, folder_id = _transfer_origin(stack, root_fd, relative)
                original = _transfer_file(folder, name, expected[relative])
                if original is None:
                    raise RecoveryRequired()
                result.append((relative, folder_id, original, (version,digest)))
            verify_stage_seal(plan, intent)
            return TransferProof(intent, sealed.stage_identity, holding_id, tuple(result))
    except (OSError, ScopeUnsafe):
        raise RecoveryRequired() from None


def classify_mixed_transfer(original, replacement, observed):
    """Resolve one three-location observation against already authenticated proof.

    The receipts include OS-bound identity and verified contents; the caller
    must hold or revalidate all approved paths. This never grants permission
    to rename, guesses a missing original, or retires the startup fence.
    """
    if (type(original) is not tuple or not original or type(replacement) is not tuple
            or not replacement or original == replacement or type(observed) is not tuple):
        raise RecoveryRequired()
    if observed == (original, None, replacement):
        return "untouched"
    if observed == (None, original, replacement):
        return "original_held"
    if observed == (replacement, original, None):
        return "replacement_present"
    raise RecoveryRequired()


def inspect_transfer(plan, intent, proof):
    """Classify observable interrupted states without changing paths or the fence."""
    if (os.name != "posix" or not isinstance(proof, TransferProof)
            or not isinstance(plan, ResetPlan) or not isinstance(intent, PendingReset)
            or proof.intent != intent or plan.signature != intent.plan_signature
            or tuple(row[0] for row in proof.records) != tuple(sorted(plan.mixed_databases))
            or not set(plan.mixed_databases) <= _MIXED_DATABASES):
        raise RecoveryRequired()
    try:
        with ExitStack() as stack:
            root_fd, _, _ = _open_seal_root(stack, plan, intent)
            stage, _ = _transfer_dir(stack, root_fd, ".awqm-reset-stage-" + intent.id, proof.stage_identity)
            holding, _ = _transfer_dir(stack, root_fd, ".awqm-reset-originals-" + intent.id,
                                      proof.holding_identity)
            result, staged, held = [], set(), set()
            for i, (relative, directory_id, orig, replace) in enumerate(proof.records, 1):
                folder, name, folder_id = _transfer_origin(stack, root_fd, relative)
                if folder_id != directory_id:
                    raise RecoveryRequired()
                dest, keep = f"{i:04d}.sqlite", f"{i:04d}.original"
                _require_no_live_companions(folder, name)
                found = (_transfer_file(folder, name), _transfer_file(holding, keep),
                         _transfer_file(stage, dest))
                phase = classify_mixed_transfer(orig, replace, found)
                result.append(phase)
                if phase != "replacement_present":
                    staged.add(dest)
                if phase != "untouched":
                    held.add(keep)
            if set(os.listdir(stage)) != staged or set(os.listdir(holding)) != held:
                raise RecoveryRequired()
            if read_pending(plan.root, plan.scope) != intent:
                raise RecoveryRequired()
            return tuple(result)
    except (OSError, ScopeUnsafe):
        raise RecoveryRequired() from None


def _transfer_bytes(proof):
    value = {"format": 1, "intent": proof.intent.id, "root": proof.intent.root_identity,
             "scope": proof.intent.scope, "plan": proof.intent.plan_signature,
             "stage": proof.stage_identity, "holding": proof.holding_identity,
             "records": proof.records}
    payload = (json.dumps(value, separators=(",", ":"), sort_keys=True) + "\n").encode("ascii")
    if len(payload) > _LIMIT:
        raise RecoveryRequired()
    return payload


def persist_transfer_proof(plan, intent, proof):
    """Seal before-state evidence while all originals are verified untouched."""
    if not isinstance(proof, TransferProof) or capture_transfer_proof(plan, intent) != proof:
        raise RecoveryRequired()
    data = _transfer_bytes(proof)
    name = ".awqm-reset-transfer-" + intent.id
    try:
        with ExitStack() as stack:
            directory, uid, _ = _open_seal_root(stack, plan, intent)
            fd = os.open(name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600,
                         dir_fd=directory)
            with os.fdopen(fd, "wb") as stream:
                stream.write(data)
                stream.flush()
                os.fsync(stream.fileno())
            os.fsync(directory)
            if (_read_stage_seal(directory, name, uid) != data
                    or capture_transfer_proof(plan, intent) != proof):
                raise RecoveryRequired()
    except (OSError, ScopeUnsafe):
        raise RecoveryRequired() from None


def _decode_transfer(data, plan, intent):
    def fields(value, length):
        if (type(value) is not list or len(value) != length
                or any(type(n) is not int or not 0 <= n < 2**64 for n in value)):
            raise RecoveryRequired()
        return tuple(value)

    def file(value):
        if (type(value) is not list or len(value) != 2
                or type(value[1]) is not str or not _HEX.fullmatch(value[1])):
            raise RecoveryRequired()
        return fields(value[0], 5), value[1]

    obj = json.loads(data.decode("ascii"), object_pairs_hook=_unique_fields)
    if (type(obj) is not dict or obj.keys() != {
            "format", "intent", "root", "scope", "plan", "stage", "holding", "records"
        } or type(obj["format"]) is not int or obj["format"] != 1
            or obj["intent"] != intent.id or obj["scope"] != intent.scope
            or obj["plan"] != intent.plan_signature or fields(obj["root"], 2) != intent.root_identity
            or type(obj["records"]) is not list or len(obj["records"]) != len(plan.mixed_databases)):
        raise RecoveryRequired()
    records = []
    identities = dict(plan.identities)
    for expected, record in zip(sorted(plan.mixed_databases), obj["records"], strict=True):
        if type(record) is not list or len(record) != 4 or record[0] != expected:
            raise RecoveryRequired()
        relative, parent, old, new = record
        original, replacement = file(old), file(new)
        if original[0] != identities.get(relative):
            raise RecoveryRequired()
        records.append((relative, fields(parent, 2), original, replacement))
    proof = TransferProof(intent, fields(obj["stage"], 2), fields(obj["holding"], 2), tuple(records))
    if _transfer_bytes(proof) != data:
        raise RecoveryRequired()
    return proof


def _read_transfer_status(plan, intent):
    """Compare durable private receipts and on-disk identities without using a live receipt."""
    if (os.name != "posix" or not isinstance(plan, ResetPlan) or not isinstance(intent, PendingReset)
            or plan.mode is not Mode.HISTORY or plan.signature != intent.plan_signature
            or plan.scope != intent.scope or not _OP_ID.fullmatch(intent.id)):
        raise RecoveryRequired()
    try:
        with ExitStack() as stack:
            directory, uid, seal = _open_seal_root(stack, plan, intent)
            payload = _read_stage_seal(directory, ".awqm-reset-transfer-" + intent.id, uid)
            proof = _decode_transfer(payload, plan, intent)
            expected_stage = StageReceipts(intent, proof.stage_identity,
                                            tuple((n, v, sha) for n, _, _, (v, sha) in proof.records))
            if _read_stage_seal(directory, seal, uid) != _seal_bytes(expected_stage):
                raise RecoveryRequired()
            result = inspect_transfer(plan, intent, proof)
            if _read_stage_seal(directory, ".awqm-reset-transfer-" + intent.id, uid) != payload:
                raise RecoveryRequired()
            return proof, result
    except (OSError, ScopeUnsafe, ValueError, RecursionError):
        raise RecoveryRequired() from None


def read_transfer_proof(plan, intent):
    return _read_transfer_status(plan, intent)[1]


def next_transfer_step(plan, intent, *, rollback):
    """Read the audited mixed-database order; never mutate data or clear the fence.

    Each verified database is replaced before the next original is moved;
    rollback reverses that exact sequence. Any other apparent progression
    requires separate recovery rather than a guessed repair. A None result
    only ends the mixed-database phase; it is not a completed reset.
    """
    if type(rollback) is not bool:
        raise RecoveryRequired()
    proof, states = _read_transfer_status(plan, intent)
    return _ordered_transfer(proof, states, rollback=rollback)


def _transfer_progress(states):
    phases={"untouched":0,"original_held":1,"replacement_present":2}
    if any(state not in phases for state in states):
        raise RecoveryRequired()
    progressed=tuple(phases[state] for state in states)
    if (progressed.count(1) > 1
            or any(prior < following for prior, following in zip(progressed, progressed[1:]))):
        raise RecoveryRequired()
    return progressed


def _ordered_transfer(proof, states, *, rollback):
    if type(rollback) is not bool or len(states)!=len(proof.records):
        raise RecoveryRequired()
    progressed = _transfer_progress(states)
    order = range(len(progressed) - 1, -1, -1) if rollback else range(len(progressed))
    for index in order:
        state = progressed[index]
        if state == (0 if rollback else 2):
            continue
        operation = "replacement" if state == (2 if rollback else 1) else "original"
        return proof.records[index][0], operation
    return None


def _rename_no_replacement(from_dir, source, to_dir, target):
    import ctypes
    import sys

    if sys.platform != "linux":
        raise RecoveryRequired()
    try:
        native = ctypes.CDLL(None, use_last_error=True).renameat2
    except AttributeError:
        raise RecoveryRequired() from None
    native.argtypes = (ctypes.c_int, ctypes.c_char_p, ctypes.c_int, ctypes.c_char_p, ctypes.c_uint)
    native.restype = ctypes.c_int
    # RENAME_NOREPLACE is atomic: a competing created destination is not overwritten.
    if native(from_dir, os.fsencode(source), to_dir, os.fsencode(target), 1) != 0:
        raise RecoveryRequired()


def move_approved_original(plan, intent, relative, *, authorized, rollback=False):
    """Rehearse moving one proven original into private hold, or returning it."""
    return _move_approved_transfer(plan, intent, relative, authorized=authorized,
                                   rollback=rollback, replacement=False)


def move_staged_replacement(plan, intent, relative, *, authorized, rollback=False):
    """Rehearse publishing one sealed copy or atomically returning it to staging.

    The original stays in the private hold. This is not a reset endpoint,
    a Windows implementation, or permission to clear the startup fence.
    """
    return _move_approved_transfer(plan, intent, relative, authorized=authorized,
                                   rollback=rollback, replacement=True)


def _move_approved_transfer(plan, intent, relative, *, authorized, rollback, replacement):
    """One reversible Linux step under the caller's existing owner locks."""
    import sys

    if (sys.platform != "linux" or type(rollback) is not bool or not callable(authorized)
            or authorized() is not True or not isinstance(plan, ResetPlan)
            or relative not in plan.mixed_databases):
        raise RecoveryRequired()
    proof, states = _read_transfer_status(plan, intent)
    next_operation = _ordered_transfer(proof,states,rollback=rollback)
    index = tuple(r[0] for r in proof.records).index(relative)
    record = proof.records[index]
    before, after = ("original_held", "replacement_present") if replacement else ("untouched", "original_held")
    if rollback:
        before, after = after, before
    if states[index] == after:
        return "already_in_place"
    operation = "replacement" if replacement else "original"
    if states[index] != before or next_operation != (relative,operation):
        raise RecoveryRequired()
    try:
        with ExitStack() as stack:
            root_fd, _, _ = _open_seal_root(stack, plan, intent)
            holding, _ = _transfer_dir(stack, root_fd, ".awqm-reset-originals-" + intent.id,
                                      proof.holding_identity)
            folder, leaf, parent = _transfer_origin(stack, root_fd, relative)
            if parent != record[1]:
                raise RecoveryRequired()
            keep = f"{index+1:04d}.original"
            _require_no_live_companions(folder, leaf)
            if replacement:
                stage, _ = _transfer_dir(stack, root_fd, ".awqm-reset-stage-" + intent.id,
                                         proof.stage_identity)
                if _transfer_file(holding, keep) != record[2]:
                    raise RecoveryRequired()
                args = (stage, f"{index+1:04d}.sqlite", folder, leaf)
                expected = record[3]
            else:
                args = (folder, leaf, holding, keep)
                expected = record[2]
            if rollback:
                args = (*args[2:], *args[:2])
            if (_transfer_file(*args[:2]) != expected
                    or _transfer_file(*args[2:]) is not None or authorized() is not True):
                raise RecoveryRequired()
            # Re-check the exact live name for SQLite companions after the
            # final authorization check and before the atomic namespace change.
            _require_no_live_companions(folder, leaf)
            if (read_pending(plan.root,plan.scope) != intent
                    or _read_transfer_status(plan,intent) != (proof,states)):
                raise RecoveryRequired()
            _rename_no_replacement(*args)
            os.fsync(args[0])
            if args[2] != args[0]:
                os.fsync(args[2])
            if _transfer_file(*args[2:]) != expected:
                raise RecoveryRequired()
        next_proof, next_states = _read_transfer_status(plan, intent)
        if next_proof != proof or next_states != (*states[:index], after, *states[index+1:]):
            raise RecoveryRequired()
        return after
    except (OSError, ScopeUnsafe):
        raise RecoveryRequired() from None
