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


@dataclass(frozen=True,slots=True,repr=False)
class ClosedCollectionFile:
    name: str
    identity: tuple
    size: int
    modified_ns: int
    sha256: str


@dataclass(frozen=True,slots=True,repr=False)
class ClosedCollectionManifest:
    location: LocationPreview
    files: tuple
    total_bytes: int


def _collection_leaf(name):
    from .storage import DAY,MONTH
    # Only app data lives here. Account/config/policy and control ledgers in
    # other roots cannot be carried along, including accidental files.
    return name in ("core.db","association.db","hourly-rf-v2.db","interests.db",
                    "jobs.db","maintenance.json") or bool(DAY.fullmatch(name) or MONTH.fullmatch(name))


def _data_stat(st):
    if (not stat.S_ISREG(st.st_mode) or st.st_nlink!=1
            or getattr(st,"st_file_attributes",0)&stat.FILE_ATTRIBUTE_REPARSE_POINT
            or not 0<=st.st_size<2**63):
        raise ValueError("collection file is not a direct single-linked file")
    return (st.st_dev,st.st_ino),st.st_size,st.st_mtime_ns


def _collection_file_proof(path, *, quiescent):
    import hashlib,os
    if quiescent() is not True:
        raise PermissionError("collection must be quiescent")
    before=_data_stat(path.lstat())
    flag=os.O_RDONLY|getattr(os,"O_BINARY",0)|getattr(os,"O_NOFOLLOW",0)
    digest=hashlib.sha256();count=0
    with os.fdopen(os.open(path,flag),'rb') as stream:
        if _data_stat(os.fstat(stream.fileno()))!=before:
            raise ValueError("collection file changed during validation")
        for block in iter(lambda:stream.read(1024*1024),b""):
            if quiescent() is not True:raise PermissionError("collection resumed")
            digest.update(block);count+=len(block)
        if count!=before[1] or _data_stat(os.fstat(stream.fileno()))!=before:
            raise ValueError("collection file changed while reading")
    if _data_stat(path.lstat())!=before:
        raise ValueError("collection file identity changed")
    return ClosedCollectionFile(path.name,*before,digest.hexdigest())


def capture_closed_collection(location, *, quiescent):
    """Discover and verify an exact, closed, synthetic-testable source receipt.

    The caller must already hold writer/maintenance gates and prevent every
    process from opening this store. No live SQLite main-only copy is allowed.
    Unknown files, sidecars, pending writes, aliases or unverifiable integrity
    block relocation rather than silently losing data. No source or target
    bytes or configuration are modified here.
    """
    import sqlite3
    from .maintenance import _validate_restored_incident_links
    if (type(location) is not LocationPreview or location.kind!="collection"
            or not callable(quiescent) or quiescent() is not True):
        raise PermissionError("closed collection scope required")
    def check():
        if quiescent() is not True:raise PermissionError("collection resumed")
        for path,index in ((location.source,0),(location.other,1),(location.target,2)):
            if _directory(path)[1]!=location.identities[index]:
                raise ValueError("storage directory changed")
        if next(location.target.iterdir(),None) is not None:
            raise ValueError("destination is no longer empty")
    def inventory():
        names=[]
        for p in location.source.iterdir():
            if len(names)>=10000 or not _collection_leaf(p.name):
                raise ValueError("unrecognized collection data or SQLite sidecar")
            names.append(p.name)
        if "core.db" not in names or len({name.casefold() for name in names})!=len(names):
            raise ValueError("missing or ambiguous collection database")
        return tuple(sorted(names))
    check()
    names=inventory()
    files=tuple(_collection_file_proof(location.source/name,quiescent=quiescent) for name in names)
    if sum(f.size for f in files)>location.copy_bytes:
        raise ValueError("copy exceeds approved byte estimate")
    for name in names:
        if not name.endswith(".db"):continue
        check()
        db=sqlite3.connect((location.source/name).as_uri()+"?mode=ro&immutable=1",uri=True)
        try:
            if db.execute("PRAGMA integrity_check").fetchall()!=[("ok",)]:
                raise ValueError("collection database integrity failure")
            if name=="core.db" and db.execute("SELECT COUNT(*) FROM pending").fetchone()[0]!=0:
                raise ValueError("pending collection records must be recovered")
        except sqlite3.Error as exc:
            raise ValueError("collection database is not verifiable") from exc
        finally:db.close()
    _validate_restored_incident_links(location.source/"core.db")
    check()
    if inventory()!=names or tuple(_collection_file_proof(location.source/name,quiescent=quiescent)
                                    for name in names)!=files:
        raise ValueError("collection evidence changed during validation")
    check()
    return ClosedCollectionManifest(location,files,sum(f.size for f in files))


@dataclass(frozen=True,slots=True,repr=False)
class VerifiedCollectionStage:
    manifest: ClosedCollectionManifest
    path: Path
    identity: tuple
    copied: tuple


def stage_closed_collection(manifest, *, state_root, authorized, quiescent,
                            usage=shutil.disk_usage, protected_roots=()):
    """Copy approved closed evidence into an exclusive *unselected* stage.

    Never publish the path or remove original files. A power loss, revocation,
    disk error or verification failure leaves only an unselected partial
    directory for later explicitly reviewed handling, and the current config
    remains untouched.
    """
    import os,sqlite3
    from uuid import uuid4
    from .maintenance import _validate_restored_incident_links
    if type(manifest) is not ClosedCollectionManifest:
        raise ValueError("exact closed collection manifest required")
    location=manifest.location
    def allowed():
        return (callable(authorized) and authorized() is True
                and callable(quiescent) and quiescent() is True)
    if not allowed():raise PermissionError("storage approval or quiescence changed")
    current=prove_location_writable(location,state_root=state_root,authorized=allowed,
                                    usage=usage,protected_roots=protected_roots)
    recheck=capture_closed_collection(current,quiescent=allowed)
    if recheck.files!=manifest.files or recheck.total_bytes!=manifest.total_bytes:
        raise ValueError("source changed after approved inventory")
    if not allowed():raise PermissionError("storage approval changed")
    stage=location.target/(".awqm-relocation-"+uuid4().hex+".partial")
    stage.mkdir(mode=0o700)
    stage_id=_directory(stage)[1]
    def check():
        if not allowed():raise PermissionError("storage approval or quiescence changed")
        for path,index in ((location.source,0),(location.other,1),(location.target,2),(Path(state_root),3)):
            if _directory(path)[1]!=location.identities[index]:
                raise ValueError("storage directory changed during copy")
        if _directory(stage)[1]!=stage_id or tuple(location.target.iterdir())!=(stage,):
            raise ValueError("storage stage changed or destination no longer exclusive")
    def space(required=0):
        current=usage(location.target)
        if (type(current.total) is not int or type(current.free) is not int
                or not 0<=current.free<=current.total<2**63 or current.total!=location.target_total
                or current.free-required<=stop_floor_bytes(current.total)):
            raise ValueError("destination protection floor would be violated")
    copied=[]
    remaining=manifest.total_bytes
    for proof in manifest.files:
        check();space(remaining)
        source=location.source/proof.name
        want=(proof.identity,proof.size,proof.modified_ns)
        if _data_stat(source.lstat())!=want:
            raise ValueError("source file changed")
        flags=os.O_RDONLY|getattr(os,"O_BINARY",0)|getattr(os,"O_NOFOLLOW",0)
        with os.fdopen(os.open(source,flags),'rb') as src:
            if _data_stat(os.fstat(src.fileno()))!=want:raise ValueError("source file changed")
            dest=stage/proof.name
            flags=os.O_WRONLY|os.O_CREAT|os.O_EXCL|getattr(os,"O_BINARY",0)
            with os.fdopen(os.open(dest,flags,0o600),'wb') as out:
                count=0
                for block in iter(lambda:src.read(1024*1024),b""):
                    if not allowed():raise PermissionError("storage approval changed")
                    if count+len(block)>proof.size:
                        raise ValueError("source grew beyond approved size")
                    space(remaining-count)
                    if out.write(block)!=len(block):raise OSError("incomplete staged copy")
                    count+=len(block)
                if count!=proof.size:raise ValueError("source shrank during copy")
                out.flush();os.fsync(out.fileno())
            if _data_stat(os.fstat(src.fileno()))!=want:raise ValueError("source file changed during copy")
        check()
        result=_collection_file_proof(dest,quiescent=allowed)
        if (result.name,result.size,result.sha256)!=(proof.name,proof.size,proof.sha256):
            raise ValueError("staging checksum mismatch")
        copied.append(result);remaining-=proof.size
        if proof.name.endswith(".db"):
            db=sqlite3.connect(dest.as_uri()+"?mode=ro&immutable=1",uri=True)
            try:
                if db.execute("PRAGMA integrity_check").fetchall()!=[("ok",)]:
                    raise ValueError("staged database integrity failure")
                if proof.name=="core.db" and db.execute("SELECT COUNT(*) FROM pending").fetchone()[0]:
                    raise ValueError("staged database contains pending writes")
            except sqlite3.Error as exc:raise ValueError("staging database is unverifiable") from exc
            finally:db.close()
    _validate_restored_incident_links(stage/"core.db")
    check();space()
    names=tuple(f.name for f in manifest.files)
    if (tuple(sorted(p.name for p in stage.iterdir()))!=names
            or tuple(sorted(p.name for p in location.source.iterdir()))!=names
            or tuple(_collection_file_proof(location.source/name,quiescent=allowed) for name in names)!=manifest.files
            or tuple(_collection_file_proof(stage/name,quiescent=allowed) for name in names)!=tuple(copied)):
        raise ValueError("source or staged collection changed")
    check()
    return VerifiedCollectionStage(manifest,stage,stage_id,tuple(copied))


@dataclass(frozen=True,slots=True,repr=False)
class LocationSelection:
    collection: Path
    backup: Path
    identities: tuple
    revision: int=0

    def encode(self):
        import json
        return json.dumps({"version":1,"collection":str(self.collection),
            "backup":str(self.backup),"identities":self.identities,"revision":self.revision},
            sort_keys=True,separators=(",",":")).encode("utf-8")


class LocationSelectionStore:
    """Durable independent root selection under the caller's exclusive owner gate.

    The runtime must resolve this record before opening either store. It may
    never default to an old root after a corrupt/inaccessible selection.
    """
    def __init__(self,state_root):
        self.root,self.identity=_directory(state_root)

    def _path(self):
        from .service_config import safe_path
        if _directory(self.root)[1]!=self.identity:
            raise ValueError("storage state root changed")
        return safe_path(self.root,"config/storage-locations.json")

    def read(self):
        import json,os
        p=self._path()
        try:before=_data_stat(p.lstat())
        except FileNotFoundError:
            data,di=_directory(self.root/"data");backup,bi=_directory(self.root/"backup")
            return LocationSelection(data,backup,(di,bi))
        if not 0<before[1]<=16384:raise ValueError("invalid location selection")
        with os.fdopen(os.open(p,os.O_RDONLY|getattr(os,"O_NOFOLLOW",0)|getattr(os,"O_BINARY",0)),"rb") as stream:
            if _data_stat(os.fstat(stream.fileno()))!=before:raise ValueError("location selection changed")
            raw=stream.read(16385)
            if _data_stat(os.fstat(stream.fileno()))!=before or _data_stat(self._path().lstat())!=before:
                raise ValueError("location selection changed")
        try:
            d=json.loads(raw)
            if (type(d) is not dict or d.keys()!={"version","collection","backup","identities","revision"}
                    or type(d["version"]) is not int or d["version"]!=1
                    or type(d["revision"]) is not int or not 1<=d["revision"]<2**63
                    or type(d["collection"]) is not str or type(d["backup"]) is not str):
                raise ValueError("invalid location selection")
            data,di=_directory(d["collection"]);backup,bi=_directory(d["backup"])
            result=LocationSelection(data,backup,(di,bi),d["revision"])
            if _overlaps(data,backup) or result.encode()!=raw:
                raise ValueError("location selection does not match directory identities")
            return result
        except (TypeError,ValueError,RecursionError) as exc:
            raise ValueError("invalid or unavailable location selection") from exc

    def select_collection(self,expected,stage,*,authorized,quiescent,usage=shutil.disk_usage):
        """Revalidate all receipts; publish a copied child without replacement.

        The verified AWQM-data child is the effective collection root. Only
        after its publication and second verification is the state record
        atomically replaced. An interruption leaves the old selection intact
        and a recoverable, unselected copy. No original is removed.
        """
        from .fs_safe import atomic_write_bytes,publish_new_directory
        from .maintenance import _validate_restored_incident_links
        if type(expected) is not LocationSelection or type(stage) is not VerifiedCollectionStage:
            raise ValueError("exact location and copy receipts required")
        loc=stage.manifest.location
        def allowed():
            return callable(authorized) and authorized() is True and callable(quiescent) and quiescent() is True
        def check(path):
            if not allowed():raise PermissionError("storage approval or quiescence changed")
            if self.read()!=expected or (loc.source,loc.other)!=(expected.collection,expected.backup):
                raise ValueError("current location changed")
            for directory,identity in ((loc.source,loc.identities[0]),(loc.other,loc.identities[1]),
                    (loc.target,loc.identities[2]),(self.root,loc.identities[3]),(path,stage.identity)):
                if _directory(directory)[1]!=identity:raise ValueError("storage identity changed")
            if tuple(loc.target.iterdir())!=(path,):raise ValueError("target no longer exclusive")
            space=usage(loc.target)
            if (type(space.total) is not int or type(space.free) is not int
                    or space.total!=loc.target_total or not 0<=space.free<=space.total
                    or space.free<=stop_floor_bytes(space.total)):
                raise ValueError("destination protection floor violated")
            names=tuple(f.name for f in stage.manifest.files)
            if (tuple(sorted(p.name for p in loc.source.iterdir()))!=names
                    or tuple(sorted(p.name for p in path.iterdir()))!=names
                    or tuple(_collection_file_proof(loc.source/name,quiescent=allowed) for name in names)!=stage.manifest.files
                    or tuple(_collection_file_proof(path/name,quiescent=allowed) for name in names)!=stage.copied
                    or tuple((f.name,f.size,f.sha256) for f in stage.copied)!=
                       tuple((f.name,f.size,f.sha256) for f in stage.manifest.files)):
                raise ValueError("verified source or copy changed")
            _validate_restored_incident_links(path/"core.db")
            if not allowed() or self.read()!=expected:raise PermissionError("storage approval changed")
        if (loc.kind!="collection" or stage.path.parent!=loc.target
                or not stage.path.name.startswith(".awqm-relocation-") or not stage.path.name.endswith(".partial")):
            raise ValueError("invalid staged collection path")
        with _SELECTION_LOCK:
            check(stage.path)
            destination=loc.target/"AWQM-data"
            if not allowed():raise PermissionError("storage approval changed")
            publish_new_directory(stage.path,destination)
            check(destination)
            updated=LocationSelection(destination,expected.backup,(stage.identity,expected.identities[1]),expected.revision+1)
            p=self._path();p.parent.mkdir(mode=0o700,parents=True,exist_ok=True)
            if not allowed() or self.read()!=expected:raise PermissionError("storage approval changed")
            atomic_write_bytes(self._path(),updated.encode())
            if self.read()!=updated:raise ValueError("location selection publication not verified")
            return updated


from threading import RLock
_SELECTION_LOCK=RLock()
