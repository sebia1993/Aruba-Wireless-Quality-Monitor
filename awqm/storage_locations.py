"""Non-mutating preflight for independent operator-selected storage locations.

This is evidence for a preview, not a write permission or a copy transaction.
The caller must hold the current owner gate, revalidate after consent and
perform the separately verified copy/switch before publishing configuration.
"""
from dataclasses import dataclass
from pathlib import Path
import shutil
import stat
import sys

from .service_config import fixed_local
from .storage_capacity import stop_floor_bytes


@dataclass(frozen=True, slots=True)
class LocationPreview:
    kind: str
    source: Path
    other: Path
    target: Path
    identities: tuple
    copy_bytes: int
    target_total: int
    target_free: int
    after_copy_free: int


def _identity(p):
    info = p.lstat()
    if (not stat.S_ISDIR(info.st_mode) or p.is_symlink()
            or getattr(info, 'st_file_attributes', 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT):
        raise ValueError('storage path is not a direct directory')
    return info.st_dev, info.st_ino


def _directory(value):
    p = Path(value)
    if not p.is_absolute() or '..' in p.parts or str(p).startswith(('\\\\','//')):
        raise ValueError('absolute local storage directory required')
    if p == Path(p.anchor):
        raise ValueError('drive root not allowed')
    # Reparse checks must precede resolution: otherwise an ancestor alias can
    # vanish from the returned canonical path. Check again after fixed-drive probe.
    try:
        def ancestry():
            return tuple(_identity(part) for part in (*reversed(p.parents), p))
        before = ancestry()
        resolved = fixed_local(p)
        if resolved != p or ancestry() != before:
            raise ValueError('storage path changed during validation')
        return resolved, before
    except OSError as exc:
        raise ValueError('storage directory unavailable') from exc


def _system_protected_roots():
    if sys.platform != 'win32':
        return ()  # Linux is used only for synthetic qualification.
    from win32com.shell import shell, shellcon
    ids = (shellcon.CSIDL_WINDOWS, shellcon.CSIDL_PROGRAM_FILES,
           shellcon.CSIDL_PROGRAM_FILESX86, shellcon.CSIDL_SYSTEM)
    # Obtain protected folders from the operating system; never trust a form
    # field or environment override to define the system/install boundaries.
    return tuple(Path(shell.SHGetFolderPath(0, ident, 0, 0)).resolve() for ident in ids)


def _overlaps(a, b):
    return a == b or a in b.parents or b in a.parents


def _synced(path):
    names = ('onedrive', 'dropbox', 'google drive', 'icloud drive', 'sharepoint')
    return any(part.casefold() == prefix or part.casefold().startswith(prefix + ' - ')
               for part in path.parts for prefix in names)


def preview_location(kind, collection, backup, target, *, state_root,
                     copy_bytes, usage=shutil.disk_usage, protected_roots=()):
    """Select an existing empty directory; copy bytes include temporary overhead.

    The input is from the trusted local runtime plus the selected folder. The
    caller measures the closed/snapshotted source before final consent. Folder
    and volume identity are returned for comparison under the owner lock; this
    function does not probe writes, create folders, copy or change a setting.
    """
    if (kind not in ('collection', 'backup') or type(kind) is not str
            or type(copy_bytes) is not int or not 0 <= copy_bytes < 2**63):
        raise ValueError('invalid storage selection')
    data, data_ids = _directory(collection)
    backups, backup_ids = _directory(backup)
    dest, dest_ids = _directory(target)
    state, state_ids = _directory(state_root)
    if _overlaps(data, backups) or any(_overlaps(dest, current) for current in (data, backups, state)):
        raise ValueError('storage paths must be independent')
    if _synced(dest) or any(_overlaps(dest, Path(p).resolve()) for p in (*_system_protected_roots(), *protected_roots)):
        raise ValueError('protected or synchronized storage location')
    try:
        if next(dest.iterdir(), None) is not None:
            raise ValueError('new storage directory is not empty')
        space = usage(dest)
    except OSError as exc:
        raise ValueError('storage directory or volume unavailable') from exc
    if (type(space.total) is not int or type(space.free) is not int
            or not 0 <= space.free <= space.total < 2**63 or not space.total):
        raise ValueError('unverified destination capacity')
    remaining = space.free - copy_bytes
    if remaining <= stop_floor_bytes(space.total):
        raise ValueError('copy would violate destination protection floor')
    # Same volume does not count twice, and the original stays untouched.
    if any(_directory(path)[1] != expected for path, expected in
           ((data,data_ids),(backups,backup_ids),(dest,dest_ids),(state,state_ids))) or next(dest.iterdir(),None) is not None:
        raise ValueError('storage selection changed during validation')
    source, other = (data, backups) if kind == 'collection' else (backups, data)
    return LocationPreview(kind,source,other,dest,(data_ids,backup_ids,dest_ids,state_ids),
                           copy_bytes,space.total,space.free,remaining)


def prove_location_writable(approved, *, state_root, authorized,
                            usage=shutil.disk_usage, protected_roots=()):
    """Probe the current process account after exact operator authorization.

    This is not permission to move any customer data. The caller holds the
    same exclusive owner/control gate used for a later copy and verifies
    authority throughout. The probe writes only its own random sentinel,
    synchronizes, renames without replacement, and reads it back. No source
    content, credentials, or configuration are written.
    """
    import os
    from uuid import uuid4
    from .fs_safe import publish_new_directory

    def permitted():
        if not callable(authorized) or authorized() is not True:
            raise PermissionError('storage location approval changed')

    def recheck():
        if type(approved) is not LocationPreview:
            raise ValueError('exact storage preview required')
        collection,backup=(approved.source,approved.other) if approved.kind=='collection' else (approved.other,approved.source)
        current=preview_location(approved.kind,collection,backup,approved.target,
            state_root=state_root,copy_bytes=approved.copy_bytes,usage=usage,
            protected_roots=protected_roots)
        if current.identities != approved.identities:
            raise ValueError('storage identity changed after approval')
        return current

    permitted()
    current=recheck()
    # Probe source directory enumeration under the actual account as well.
    # Individual source file access is verified separately in the copy step.
    with os.scandir(current.source) as entries:
        next(entries,None)
    permitted()
    token=uuid4().hex
    stage=current.target/('.awqm-permission-'+token)
    renamed=current.target/('.awqm-permission-verified-'+token)
    stage_id=None
    file_id=None
    payload=bytes.fromhex(token)
    def check_parent():
        if _directory(current.target)[1]!=current.identities[2]:
            raise ValueError('storage target changed during probe')
    check_parent()
    stage.mkdir(mode=0o700)
    stage_id=_identity(stage)
    active=stage
    try:
        flag=os.O_WRONLY|os.O_CREAT|os.O_EXCL|getattr(os,'O_BINARY',0)
        path=stage/'probe'
        check_parent()
        if _identity(stage)!=stage_id:
            raise ValueError('probe directory changed')
        with os.fdopen(os.open(path,flag,0o600),'wb') as f:
            st=os.fstat(f.fileno());file_id=(st.st_dev,st.st_ino)
            f.write(payload);f.flush();os.fsync(f.fileno())
        permitted()
        check_parent()
        if _identity(stage)!=stage_id:
            raise ValueError('probe directory changed')
        publish_new_directory(stage,renamed)
        active=renamed
        check_parent()
        if _identity(active)!=stage_id:
            raise ValueError('renamed probe identity changed')
        path=active/'probe'
        st=path.lstat()
        if (not stat.S_ISREG(st.st_mode) or st.st_nlink!=1 or
                getattr(st,'st_file_attributes',0)&stat.FILE_ATTRIBUTE_REPARSE_POINT
                or (st.st_dev,st.st_ino)!=file_id or path.read_bytes()!=payload):
            raise ValueError('probe content or identity changed')
        permitted()
    finally:
        # Never recursively delete or touch a replaced path. A rare external
        # identity change leaves the isolated evidence unselected on failure.
        check_parent()
        if _identity(active)!=stage_id:
            raise ValueError('probe directory identity changed')
        path=active/'probe'
        if path.exists():
            st=path.lstat()
            if (stat.S_ISREG(st.st_mode) and st.st_nlink==1 and
                    not getattr(st,'st_file_attributes',0)&stat.FILE_ATTRIBUTE_REPARSE_POINT
                    and (st.st_dev,st.st_ino)==file_id):
                path.unlink()
            else:
                raise ValueError('probe file identity changed')
        active.rmdir()
    permitted()
    return recheck()
