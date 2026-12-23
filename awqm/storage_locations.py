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
        def ancestry(path):
            return tuple(_identity(part) for part in (*reversed(path.parents), path))
        before = ancestry(p)
        resolved = fixed_local(p)
        # Windows DOS short names may have a different lexical spelling,
        # but only the same stable, non-reparse directory ancestry is valid.
        if ancestry(resolved) != before or ancestry(p) != before:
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
    first_ids,second_ids=(data_ids,backup_ids) if kind == 'collection' else (backup_ids,data_ids)
    return LocationPreview(kind,source,other,dest,(first_ids,second_ids,dest_ids,state_ids),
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
                    "jobs.db","maintenance.json","ap-focus.db","user-interventions.db",
                    "hang-investigations.sqlite3","investigation-history-v1.db") or bool(DAY.fullmatch(name) or MONTH.fullmatch(name))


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
            count+=len(block)
            if count>before[1]:raise ValueError("collection file grew during validation")
            digest.update(block)
        if count!=before[1] or _data_stat(os.fstat(stream.fileno()))!=before:
            raise ValueError("collection file changed while reading")
    if _data_stat(path.lstat())!=before:
        raise ValueError("collection file identity changed")
    return ClosedCollectionFile(path.name,*before,digest.hexdigest())


_OPERATOR_TABLES={
    "ap-focus.db":{"episode","note","ap_location"},
    "user-interventions.db":{"user_interventions"},
    "hang-investigations.sqlite3":{"hang_incidents_v15","hang_investigations"},
}


def _verify_collection_operator_tables(db,name):
    if name=="interests.db" or name in _OPERATOR_TABLES:
        names={row[0] for row in db.execute(
            "SELECT name FROM sqlite_schema WHERE type='table' AND substr(name,1,7)!='sqlite_'")}
    if name=="interests.db":
        from .user_interests import verify_schema
        if not {"user_interests"} <= names <= {"user_interests","interest_key",
                "physical_ap_interests","physical_ap_aliases","dashboard_versions"}:
            raise ValueError("operator metadata schema is not recognized")
        verify_schema(db)
        if "dashboard_versions" in names:
            db.execute("SELECT scope,version FROM dashboard_versions LIMIT 0")
    elif name in _OPERATOR_TABLES:
        if names!=_OPERATOR_TABLES[name]:
            raise ValueError("operator metadata schema is not recognized")


def capture_closed_collection(location, *, quiescent, service_source_inventory=None):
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
        if service_source_inventory is not None:
            return service_source_inventory(location.source)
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
        if not name.endswith((".db",".sqlite3")):continue
        check()
        if name=="investigation-history-v1.db":
            from .investigation_history_archive import verify_investigation_projection
            verify_investigation_projection(location.source/name,allowed=quiescent)
        db=sqlite3.connect((location.source/name).as_uri()+"?mode=ro&immutable=1",uri=True)
        try:
            if db.execute("PRAGMA integrity_check").fetchall()!=[("ok",)]:
                raise ValueError("collection database integrity failure")
            _verify_collection_operator_tables(db,name)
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


def _mkdir_storage_stage(path, *, desktop_private=False,service_sid=None):
    """Create an exclusive stage with verified, inheritable Desktop ACL.

    Windows Python mkdir's default/mode ACL is not a proof of private
    ownership. The caller already holds its approved native parent and
    consent. A new explicit owner-only tree avoids inheriting any unexpected
    grants; no existing folder's ACL is modified. Service remains separate.
    """
    if type(desktop_private) is not bool or desktop_private and service_sid is not None:
        raise ValueError("invalid storage stage owner")
    if service_sid is not None and sys.platform=="win32":
        from .service_storage_security import mkdir_service_stage
        mkdir_service_stage(path,service_sid)
        return
    if sys.platform!="win32" or not desktop_private:
        path.mkdir(mode=0o700)
        return
    import re
    import pywintypes,win32file,win32security,win32api
    from .windows_security import current_sid
    from .windows_manual_history_lease import _pin
    sid=current_sid()
    if type(sid) is not str or not re.fullmatch(r"S-1-(?:[0-9]{1,14}-){1,14}[0-9]{1,10}",sid):
        raise PermissionError("unverified Desktop stage owner")
    volume=win32api.GetVolumeInformation(path.anchor)
    if len(volume)!=5 or volume[4]!="NTFS":
        raise PermissionError("private NTFS stage required")
    attrs=pywintypes.SECURITY_ATTRIBUTES()
    attrs.bInheritHandle=False
    attrs.SECURITY_DESCRIPTOR=win32security.ConvertStringSecurityDescriptorToSecurityDescriptor(
        f"O:{sid}D:P(A;OICI;FA;;;{sid})(A;OICI;FA;;;SY)(A;OICI;FA;;;BA)",
        win32security.SDDL_REVISION_1)
    win32file.CreateDirectory(str(path),attrs)
    with _pin(path,directory=True,volume=volume[1]&0xffffffff,owner=sid):
        if current_sid()!=sid:
            raise PermissionError("Desktop stage owner changed")


def _open_storage_stage_file(path,flags,service_sid=None):
    if service_sid is not None and sys.platform=="win32":
        from .service_storage_security import open_service_stage_file
        return open_service_stage_file(path,service_sid)
    import os
    return os.fdopen(os.open(path,flags,0o600),"wb")


def stage_closed_collection(manifest, *, state_root, authorized, quiescent,
                            usage=shutil.disk_usage, protected_roots=(), service_source_inventory=None,
                            desktop_private=False,service_sid=None):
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
    recheck=capture_closed_collection(current,quiescent=allowed,service_source_inventory=service_source_inventory)
    if recheck.files!=manifest.files or recheck.total_bytes!=manifest.total_bytes:
        raise ValueError("source changed after approved inventory")
    if not allowed():raise PermissionError("storage approval changed")
    stage=location.target/(".awqm-relocation-"+uuid4().hex+".partial")
    _mkdir_storage_stage(stage,desktop_private=desktop_private,service_sid=service_sid)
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
            with _open_storage_stage_file(dest,flags,service_sid) as out:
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
        if proof.name=="investigation-history-v1.db":
            from .investigation_history_archive import verify_investigation_projection
            verify_investigation_projection(dest,allowed=allowed)
        if proof.name.endswith((".db",".sqlite3")):
            db=sqlite3.connect(dest.as_uri()+"?mode=ro&immutable=1",uri=True)
            try:
                if db.execute("PRAGMA integrity_check").fetchall()!=[("ok",)]:
                    raise ValueError("staged database integrity failure")
                _verify_collection_operator_tables(db,proof.name)
                if proof.name=="core.db" and db.execute("SELECT COUNT(*) FROM pending").fetchone()[0]:
                    raise ValueError("staged database contains pending writes")
            except sqlite3.Error as exc:raise ValueError("staging database is unverifiable") from exc
            finally:db.close()
    _validate_restored_incident_links(stage/"core.db")
    check();space()
    names=tuple(f.name for f in manifest.files)
    if (tuple(sorted(p.name for p in stage.iterdir()))!=names
            or (service_source_inventory(location.source) if service_source_inventory is not None
                else tuple(sorted(p.name for p in location.source.iterdir())))!=names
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
    binding: tuple=()
    backup_available: bool=True

    def encode(self):
        import json
        fields={"version":2 if self.binding else 1,"collection":str(self.collection),
                "backup":str(self.backup),"identities":self.identities,"revision":self.revision}
        if self.binding:fields["binding"]=self.binding
        return json.dumps(fields,sort_keys=True,separators=(",",":")).encode("utf-8")


def _owner_state_directory(value):
    """Allow only an OS spelling alias of the same checked owner directories."""
    state=Path(value)
    if not state.is_absolute() or ".." in state.parts:
        raise ValueError("invalid owner state directory")
    paths=(*reversed(state.parents), state)
    prior=tuple(_identity(path) for path in paths)
    canonical,ids=_directory(state.resolve())
    if ids!=prior or tuple(_identity(path) for path in paths)!=prior:
        raise ValueError("owner state directory changed during validation")
    return canonical,ids


class LocationSelectionStore:
    """Durable independent root selection under the caller's exclusive owner gate.

    The runtime must resolve this record before opening either store. It may
    never default to an old root after a corrupt/inaccessible selection.
    """
    def __init__(self,state_root,*,owner=None,stopped_service_owner=None):
        self.root,self.identity=_owner_state_directory(Path(state_root).absolute())
        if owner not in (None,"desktop","service"):
            raise ValueError("unknown storage owner")
        self.owner=owner
        self._stopped_service_owner=stopped_service_owner
        if stopped_service_owner is not None:
            from .service_storage_binding import _StoppedServiceOwner
            if owner!="service" or type(stopped_service_owner) is not _StoppedServiceOwner:
                raise PermissionError("native SCM owner evidence required")

    def _binding(self):
        if self.owner is None:return ()
        if self._stopped_service_owner is not None:
            scope=self._stopped_service_owner.binding()
            if scope[0]!="service" or scope[2]!=self.identity:
                raise PermissionError("SCM scope differs from storage state")
            return scope
        if self.owner=="service" and sys.platform=="win32":
            from .service_storage_binding import runtime_service_storage_binding
            return runtime_service_storage_binding(self.root,self.identity)
        if sys.platform=="win32":
            from .windows_security import current_sid
            principal=current_sid()
        else:
            import os
            principal=f"uid:{os.getuid()}"
        if not principal:raise ValueError("unverified storage owner")
        return self.owner,principal,self.identity

    def bound_selection(self,collection,backup,identities,revision):
        return LocationSelection(collection,backup,identities,revision,self._binding())

    def _path(self):
        from .service_config import safe_path
        if _directory(self.root)[1]!=self.identity:
            raise ValueError("storage state root changed")
        return safe_path(self.root,"config/storage-locations.json")

    def read(self,*,allow_unavailable_backup=False):
        import json,os
        from .service_config import safe_path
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
            fields={"version","collection","backup","identities","revision"}
            if (type(d) is not dict or type(d.get("version")) is not int or d["version"] not in (1,2)
                    or d.keys()!=(fields if d["version"]==1 else fields|{"binding"})
                    or type(d["revision"]) is not int or not 1<=d["revision"]<2**63
                    or type(d["collection"]) is not str or type(d["backup"]) is not str):
                raise ValueError("invalid location selection")
            data,di=_directory(d["collection"])
            if (allow_unavailable_backup and d["version"]==2 and self.owner=="desktop"
                    and (data==safe_path(self.root,"data") or data.name=="AWQM-data")
                    and Path(d["backup"]).name=="AWQM-backup"):
                backup=Path(d["backup"])
                if (not backup.is_absolute() or ".." in backup.parts
                        or str(backup).startswith(("//",chr(92)*2))):
                    raise ValueError("invalid backup path")
                bi=tuple(tuple(pair) for pair in d["identities"][1])
                if len(bi)!=len(backup.parts) or any(
                        len(pair)!=2 or any(type(n) is not int or n<0 for n in pair)
                        for pair in bi):
                    raise ValueError("invalid backup receipt")
                try:available=_directory(backup)[1]==bi
                except (OSError,ValueError):available=False
            else:
                backup,bi=_directory(d["backup"])
                available=True
            if d["version"]==2 and (self.owner is None or type(d["binding"]) is not list
                    or len(d["binding"])!=3 or d["binding"][0]!=self.owner):
                raise ValueError("owner-scoped location reader required")
            result=(self.bound_selection(data,backup,(di,bi),d["revision"]) if d["version"]==2
                    else LocationSelection(data,backup,(di,bi),d["revision"]))
            if _overlaps(data,backup) or result.encode()!=raw:
                raise ValueError("location selection does not match directory identities")
            if not available:
                from dataclasses import replace
                result=replace(result,backup_available=False)
            return result
        except (TypeError,ValueError,RecursionError,IndexError,KeyError) as exc:
            raise ValueError("invalid or unavailable location selection") from exc

    def select_collection(self,expected,stage,*,authorized,quiescent,usage=shutil.disk_usage,
                          service_source_inventory=None, verify_destination=None):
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
            if ((service_source_inventory(loc.source) if service_source_inventory is not None
                    else tuple(sorted(p.name for p in loc.source.iterdir())))!=names
                    or tuple(sorted(p.name for p in path.iterdir()))!=names
                    or tuple(_collection_file_proof(loc.source/name,quiescent=allowed) for name in names)!=stage.manifest.files
                    or tuple(_collection_file_proof(path/name,quiescent=allowed) for name in names)!=stage.copied
                    or tuple((f.name,f.size,f.sha256) for f in stage.copied)!=
                       tuple((f.name,f.size,f.sha256) for f in stage.manifest.files)):
                raise ValueError("verified source or copy changed")
            _validate_restored_incident_links(path/"core.db")
            if verify_destination is not None:verify_destination(path)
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
            updated=self.bound_selection(destination,expected.backup,(stage.identity,expected.identities[1]),expected.revision+1)
            p=self._path();p.parent.mkdir(mode=0o700,parents=True,exist_ok=True)
            if not allowed() or self.read()!=expected:raise PermissionError("storage approval changed")
            if self.owner=="service" and sys.platform=="win32":
                from .service_storage_security import publish_service_selection
                if self._stopped_service_owner is None:raise PermissionError("stopped SCM owner required")
                publish_service_selection(self._path(),updated.encode(),self._binding()[1],authorized=allowed,
                                          current_expected=lambda:self.read()==expected)
            else:atomic_write_bytes(self._path(),updated.encode())
            if self.read()!=updated:raise ValueError("location selection publication not verified")
            return updated


    def select_backup(self,expected,stage,*,authorized,quiescent,usage=shutil.disk_usage,
                      service_source_inventory=None, verify_destination=None):
        """Keep collection selection unchanged and publish only a verified backup child."""
        from .fs_safe import atomic_write_bytes,publish_new_directory
        if type(expected) is not LocationSelection or type(stage) is not VerifiedBackupStage:
            raise ValueError("exact backup location and stage receipts required")
        loc=stage.manifest.location
        allowed=_backup_gate(authorized,quiescent)
        if (loc.kind!="backup" or stage.path.parent!=loc.target
                or not _backup_stage_name(stage.path.name)):
            raise ValueError("invalid staged backup path")

        def check(path):
            if self.read()!=expected or (loc.source,loc.other)!=(expected.backup,expected.collection):
                raise ValueError("current backup location changed")
            _check_backup_paths(loc,allowed,state_root=self.root,stage=path,stage_identity=stage.identity)
            _backup_space(loc,usage)
            if (_backup_inventory(loc.source,allowed,service_source_inventory=service_source_inventory)!=stage.manifest.snapshots
                    or _backup_inventory(path,allowed)!=stage.snapshots
                    or _backup_payload(stage.snapshots)!=_backup_payload(stage.manifest.snapshots)):
                raise ValueError("backup source or verified copy changed")
            _check_backup_paths(loc,allowed,state_root=self.root,stage=path,stage_identity=stage.identity)
            _backup_space(loc,usage)
            if verify_destination is not None:verify_destination(path)
            if self.read()!=expected or not allowed():
                raise PermissionError("backup location approval changed")

        with _SELECTION_LOCK:
            check(stage.path)
            destination=loc.target/"AWQM-backup"
            publish_new_directory(stage.path,destination)
            check(destination)
            updated=self.bound_selection(expected.collection,destination,
                                      (expected.identities[0],stage.identity),expected.revision+1)
            p=self._path()
            p.parent.mkdir(mode=0o700,parents=True,exist_ok=True)
            if self.read()!=expected or not allowed():raise PermissionError("backup location approval changed")
            atomic_write_bytes(self._path(),updated.encode())
            if self.read()!=updated:raise ValueError("backup location publication not verified")
            return updated



def desktop_backup_binding(state):
    """Opaque versioned installation/owner mark for newly verified backups."""
    from hashlib import sha256
    import json
    scope=LocationSelectionStore(state,owner="desktop")._binding()
    digest=sha256(json.dumps(scope,separators=(",",":")).encode("utf-8")).hexdigest()
    return "desktop-v1:"+digest


def valid_desktop_backup_binding(data):
    import re
    return type(data) is str and bool(re.fullmatch(r"desktop-v1:[0-9a-f]{64}",data))


@dataclass(frozen=True,slots=True,repr=False)
class ClosedBackupSnapshot:
    name: str
    identity: tuple
    files: tuple


@dataclass(frozen=True,slots=True,repr=False)
class ClosedBackupManifest:
    location: LocationPreview
    snapshots: tuple
    total_bytes: int


@dataclass(frozen=True,slots=True,repr=False)
class VerifiedBackupStage:
    manifest: ClosedBackupManifest
    path: Path
    identity: tuple
    snapshots: tuple


def _backup_stage_name(name):
    import re
    return bool(re.fullmatch(r"\.awqm-backup-relocation-[0-9a-f]{32}\.partial",name))


def _backup_gate(authorized,quiescent):
    def allowed():
        return (callable(authorized) and authorized() is True
                and callable(quiescent) and quiescent() is True)
    if not allowed():raise PermissionError("backup approval or quiescence changed")
    return allowed


def _check_backup_paths(location,allowed,*,state_root=None,stage=None,stage_identity=None):
    if not allowed():raise PermissionError("backup approval or quiescence changed")
    paths=(location.source,location.other,location.target)
    if state_root is not None:paths+=Path(state_root),
    if any(_directory(path)[1]!=identity for path,identity in zip(paths,location.identities)):
        raise ValueError("backup relocation directory changed")
    if stage is None:
        if next(location.target.iterdir(),None) is not None:
            raise ValueError("backup destination is no longer empty")
    elif _directory(stage)[1]!=stage_identity or tuple(location.target.iterdir())!=(stage,):
        raise ValueError("backup stage changed or destination no longer exclusive")


def _backup_space(location,usage,required=0):
    space=usage(location.target)
    if (type(space.total) is not int or type(space.free) is not int
            or not 0<=space.free<=space.total<2**63 or space.total!=location.target_total
            or space.free-required<=stop_floor_bytes(space.total)):
        raise ValueError("backup destination protection floor would be violated")


def _backup_inventory(root,allowed,*,selected_name=None,service_source_inventory=None):
    import json,os,re,sqlite3
    from .maintenance import verify,_validate_restored_incident_links
    from .storage import DAY,MONTH
    root_id=_directory(root)[1]
    def names():
        if not allowed():raise PermissionError("backup work resumed")
        result=[]
        if selected_name is not None:
            if type(selected_name) is not str or not re.fullmatch(
                    r"(?:manual-[0-9a-f]{32}|scheduled-[0-9]{1,12}-[0-9a-f]{12})",selected_name):
                raise ValueError("unverified selected restore point")
            return (selected_name,)
        if service_source_inventory is not None:
            return service_source_inventory(root)
        for child in root.iterdir():
            if len(result)>=10000 or not re.fullmatch(
                    r"(?:manual-[0-9a-f]{32}|scheduled-[0-9]{1,12}-[0-9a-f]{12}|aggregate-[0-9]{1,12}-[0-9a-f]{8})",
                    child.name):
                raise ValueError("unrecognized or incomplete backup snapshot")
            result.append(child.name)
        return tuple(sorted(result))
    def files(directory):
        result=[]
        for child in directory.iterdir():
            if len(result)>=10001 or not (child.name in ("manifest.json","core.db","web-audit.db","interests.db","hourly-rf-v2.db","investigation-history-v1.db")
                    or DAY.fullmatch(child.name) or MONTH.fullmatch(child.name)):
                raise ValueError("unrecognized backup file")
            result.append(child.name)
        return tuple(sorted(result))
    original=names()
    snapshots=[]
    for name in original:
        directory=root/name
        identity=_directory(directory)[1]
        entries=files(directory)
        if not {"manifest.json","core.db"}<=set(entries):
            raise ValueError("incomplete backup snapshot")
        manifest_info=_data_stat((directory/"manifest.json").lstat())
        if not 0<manifest_info[1]<=4*1024*1024:
            raise ValueError("unsupported backup manifest size")
        snapshot=tuple(_collection_file_proof(directory/leaf,quiescent=allowed) for leaf in entries)
        def unique_fields(pairs):
            result={}
            for key,value in pairs:
                if key in result:raise ValueError("duplicate backup manifest field")
                result[key]=value
            return result
        try:
            flags=os.O_RDONLY|getattr(os,"O_BINARY",0)|getattr(os,"O_NOFOLLOW",0)
            with os.fdopen(os.open(directory/"manifest.json",flags),"rb") as stream:
                if _data_stat(os.fstat(stream.fileno()))!=manifest_info:
                    raise ValueError("backup manifest changed")
                raw=stream.read(manifest_info[1]+1)
                if len(raw)!=manifest_info[1]:raise ValueError("backup manifest size changed")
            parsed=json.loads(raw,object_pairs_hook=unique_fields)
            receipt=verify(directory,authorized=allowed,file_proofs={f.name:f for f in snapshot})
            if (parsed!=receipt or (name.startswith("scheduled-")
                    and (type(receipt.get("scheduled_slot")) is not int
                         or receipt["scheduled_slot"]!=int(name.split("-")[1])))
                    or (not name.startswith("scheduled-") and "scheduled_slot" in receipt)):
                raise ValueError("backup manifest does not match snapshot kind")
            _validate_restored_incident_links(directory/"core.db",authorized=allowed)
        except (AttributeError,KeyError,TypeError,sqlite3.Error,RecursionError) as exc:
            raise ValueError("backup manifest or database is not verifiable") from exc
        if (set(entries)!=(set(receipt["files"])|{"manifest.json"})
                or any(receipt["sha256"][f.name]!=f.sha256 for f in snapshot if f.name!="manifest.json")
                or _directory(directory)[1]!=identity or files(directory)!=entries
                or tuple(_collection_file_proof(directory/leaf,quiescent=allowed)
                         for leaf in entries)!=snapshot):
            raise ValueError("backup inventory or checksum changed")
        snapshots.append(ClosedBackupSnapshot(name,identity,snapshot))
    if _directory(root)[1]!=root_id or names()!=original:
        raise ValueError("backup directory changed during verification")
    return tuple(snapshots)


def _backup_payload(snapshots):
    return tuple((snap.name,tuple((f.name,f.size,f.sha256) for f in snap.files)) for snap in snapshots)


def capture_closed_backup(location,*,quiescent,service_source_inventory=None):
    """Verify an exact full backup inventory without changing source or destination."""
    if type(location) is not LocationPreview or location.kind!="backup":
        raise ValueError("exact backup preview required")
    allowed=_backup_gate(lambda:True,quiescent)
    _check_backup_paths(location,allowed)
    snapshots=_backup_inventory(location.source,allowed,service_source_inventory=service_source_inventory)
    total=sum(f.size for snap in snapshots for f in snap.files)
    if total>location.copy_bytes:raise ValueError("backup exceeds approved copy estimate")
    _check_backup_paths(location,allowed)
    return ClosedBackupManifest(location,snapshots,total)


def stage_closed_backup(manifest,*,state_root,authorized,quiescent,
                        usage=shutil.disk_usage,protected_roots=(),service_source_inventory=None,
                        desktop_private=False,service_sid=None):
    """Exclusively copy verified snapshots. Partial stages never become selected."""
    import os
    from uuid import uuid4
    if type(manifest) is not ClosedBackupManifest:
        raise ValueError("exact closed backup inventory required")
    allowed=_backup_gate(authorized,quiescent)
    loc=manifest.location
    current=prove_location_writable(loc,state_root=state_root,authorized=allowed,
                                    usage=usage,protected_roots=protected_roots)
    verified=capture_closed_backup(current,quiescent=allowed,service_source_inventory=service_source_inventory)
    if (verified.snapshots!=manifest.snapshots or verified.total_bytes!=manifest.total_bytes
            or current.target_total!=loc.target_total):
        raise ValueError("backup changed after approved inventory")
    _check_backup_paths(loc,allowed,state_root=state_root)
    _backup_space(loc,usage,manifest.total_bytes)
    stage=loc.target/(".awqm-backup-relocation-"+uuid4().hex+".partial")
    _mkdir_storage_stage(stage,desktop_private=desktop_private,service_sid=service_sid)
    stage_id=_directory(stage)[1]
    remaining=manifest.total_bytes
    def check():
        _check_backup_paths(loc,allowed,state_root=state_root,stage=stage,stage_identity=stage_id)
    for snapshot in manifest.snapshots:
        check()
        original=loc.source/snapshot.name
        copied=stage/snapshot.name
        if _directory(original)[1]!=snapshot.identity:raise ValueError("backup snapshot changed")
        _mkdir_storage_stage(copied,desktop_private=desktop_private,service_sid=service_sid)
        copied_id=_directory(copied)[1]
        for expected in snapshot.files:
            check();_backup_space(loc,usage,remaining)
            if _directory(original)[1]!=snapshot.identity or _directory(copied)[1]!=copied_id:
                raise ValueError("backup snapshot directory changed")
            source=original/expected.name
            wanted=expected.identity,expected.size,expected.modified_ns
            if _data_stat(source.lstat())!=wanted:raise ValueError("backup source changed")
            flags=os.O_RDONLY|getattr(os,"O_BINARY",0)|getattr(os,"O_NOFOLLOW",0)
            with os.fdopen(os.open(source,flags),"rb") as incoming:
                if _data_stat(os.fstat(incoming.fileno()))!=wanted:raise ValueError("backup source changed")
                flags=os.O_WRONLY|os.O_CREAT|os.O_EXCL|getattr(os,"O_BINARY",0)
                with _open_storage_stage_file(copied/expected.name,flags,service_sid) as outgoing:
                    count=0
                    for chunk in iter(lambda:incoming.read(1024*1024),b""):
                        check();_backup_space(loc,usage,remaining-count)
                        if count+len(chunk)>expected.size:raise ValueError("backup source grew")
                        if outgoing.write(chunk)!=len(chunk):raise OSError("incomplete backup copy")
                        count+=len(chunk)
                    if count!=expected.size:raise ValueError("backup source shrank")
                    outgoing.flush();os.fsync(outgoing.fileno())
                if _data_stat(os.fstat(incoming.fileno()))!=wanted:raise ValueError("backup source changed")
            remaining-=expected.size
    check();_backup_space(loc,usage)
    snapshots=_backup_inventory(stage,allowed)
    if (_backup_payload(snapshots)!=_backup_payload(manifest.snapshots)
            or _backup_inventory(loc.source,allowed,service_source_inventory=service_source_inventory)!=manifest.snapshots):
        raise ValueError("backup source or staged copy changed")
    check();_backup_space(loc,usage)
    return VerifiedBackupStage(manifest,stage,stage_id,snapshots)


from threading import RLock
_SELECTION_LOCK=RLock()


@dataclass(frozen=True,slots=True,repr=False)
class RuntimeStorageLocations:
    state: Path
    collection: Path
    backup: Path
    revision: int=0
    binding: tuple=()
    identities: tuple=()
    backup_available: bool=True


def _runtime_state_directory(value):
    """Canonicalize a checked state root without creating a missing suffix."""
    state=Path(value).absolute()
    if ".." in state.parts or str(state).startswith(("\\", "//")):
        raise ValueError("invalid runtime storage state")
    def ancestry(path):
        identities=[]
        missing=False
        for part in (*reversed(path.parents),path):
            try:
                identity=_identity(part)
            except FileNotFoundError:
                missing=True
                identity=None
            else:
                if missing:raise ValueError("storage ancestry changed")
            identities.append(identity)
        return tuple(identities)
    before=ancestry(state)
    canonical=fixed_local(state)
    if ancestry(canonical)!=before or ancestry(state)!=before:
        raise ValueError("runtime storage state changed during validation")
    return canonical


def inspect_runtime_storage_locations(state_root,*,owner,protected_roots=(),check_service_acl=None):
    """Read and validate storage intent; never create data or perform fallbacks.

    Legacy defaults are allowed only when the canonical record is truly
    absent. A returned custom candidate is not runtime activation authority.
    """
    from .service_config import safe_path
    if owner not in ("desktop","service"):
        raise ValueError("unknown storage owner")
    state=_runtime_state_directory(state_root)
    restore=read_restore_pointer_receipt(state)
    if restore is not None:
        if owner=="service":
            from .service_storage_topology import (SERVICE_STORAGE_RESTORE_ENABLED,SERVICE_STORAGE_ROLLBACK_ENABLED,
                                                   SERVICE_STORAGE_FIXED_RESTORE_ENABLED)
            if not SERVICE_STORAGE_RESTORE_ENABLED:
                raise StorageRestoreRecoveryRequired("selected Service restore is not qualified")
            if restore["version"]==2 and not SERVICE_STORAGE_ROLLBACK_ENABLED:
                raise StorageRestoreRecoveryRequired("selected Service original reactivation is not qualified")
            if restore["version"]==4 and not SERVICE_STORAGE_FIXED_RESTORE_ENABLED:
                raise StorageRestoreRecoveryRequired("selected Service fixed-source restore is not qualified")
        import json
        scope=json.loads(json.dumps(LocationSelectionStore(state,owner=owner)._binding()))
        if restore["phase"]!="closed" or restore["binding"]!=scope:
            raise StorageRestoreRecoveryRequired("observation restore needs owner reconciliation")
    defaults=RuntimeStorageLocations(state,safe_path(state,"data"),safe_path(state,"backup"))
    record=safe_path(state,"config/storage-locations.json")
    try:_data_stat(record.lstat())
    except FileNotFoundError:return defaults

    selection=LocationSelectionStore(state,owner=owner).read(allow_unavailable_backup=owner=="desktop")
    if selection.revision==0:
        raise ValueError("location selection disappeared during inspection")
    boundaries=tuple(Path(p).resolve() for p in (*_system_protected_roots(),*protected_roots))
    if sys.platform=="win32":
        import os
        if owner=="desktop":
            from .service_config import default_root
            boundaries+=(default_root().resolve(),)
        else:
            from .service_storage_topology import _protected_user_profiles
            boundaries+=_protected_user_profiles()
    relocated=[]
    for path,default,name in ((selection.collection,defaults.collection,"AWQM-data"),
                              (selection.backup,defaults.backup,"AWQM-backup")):
        if path==default:continue
        if (path.name!=name or _synced(path) or _overlaps(path,state)
                or any(_overlaps(path,boundary) for boundary in boundaries)):
            raise ValueError("selected storage is outside its protected owner scope")
        relocated.append(path)
    if owner=="service":
        if not callable(check_service_acl):
            raise PermissionError("protected service storage ACL verification required")
        check_service_acl(record)
        checked=0
        for root in relocated:
            # Protect the selected root from broader parent replacement et al.
            check_service_acl(root.parent)
            stack=[root]
            while stack:
                path=stack.pop()
                checked+=1
                if checked>20000:raise ValueError("selected service storage ACL inventory exceeds bound")
                st=path.lstat()
                if stat.S_ISDIR(st.st_mode):
                    _directory(path)
                    for child in path.iterdir():
                        if len(stack)+checked>=20000:
                            raise ValueError("selected service storage ACL inventory exceeds bound")
                        stack.append(child)
                else:_data_stat(st)
                check_service_acl(path)
    if owner=="desktop" and sys.platform=="win32":
        # A verified owner-bound selection does not waive NTFS ACL checks on
        # a relocated collection root which may sit outside the profile.
        if selection.collection in relocated:
            from .desktop_backup_location import _hold_native_target
            from .windows_manual_history_lease import _pin
            from .windows_security import current_sid
            import win32api
            root=selection.collection
            sid=current_sid()
            volume=win32api.GetVolumeInformation(root.anchor)[1]&0xffffffff
            with _hold_native_target(root.parent,lambda:current_sid()==sid) as pinned:
                with _pin(root,directory=True,volume=volume,owner=sid):
                    if pinned() is not True:
                        raise PermissionError("Desktop collection destination changed")
    if LocationSelectionStore(state,owner=owner).read(allow_unavailable_backup=owner=="desktop")!=selection:
        raise ValueError("selected storage changed during inspection")
    return RuntimeStorageLocations(state,selection.collection,selection.backup,selection.revision,
                                   selection.binding,selection.identities,selection.backup_available)


def resolve_runtime_storage_locations(state_root,*,owner,protected_roots=(),check_service_acl=None):
    """Resolve only owner-bound and qualified runtime destinations."""
    result=inspect_runtime_storage_locations(state_root,owner=owner,protected_roots=protected_roots,
                                             check_service_acl=check_service_acl)
    if result.revision:
        if not result.binding:
            raise ValueError("selected storage not enabled without owner binding")
        if owner=="service":
            from .service_storage_topology import SERVICE_STORAGE_SELECTION_ENABLED
            if not SERVICE_STORAGE_SELECTION_ENABLED:
                raise ValueError("selected Service storage is not qualified")
    return result


def require_desktop_startup_storage(state_root, startup):
    """Revalidate the pinned topology without choosing a new writer root."""
    from dataclasses import replace
    state=_runtime_state_directory(state_root)
    if type(startup) is not RuntimeStorageLocations or startup.state!=state:
        raise ValueError("invalid Desktop startup storage")
    from .manual_history_raw_candidate import require_raw_candidate_startup_clear
    require_raw_candidate_startup_clear(state)
    current=resolve_runtime_storage_locations(state,owner="desktop")
    from .service_config import safe_path
    if startup.collection!=safe_path(state,"data") and startup.collection.name!="AWQM-data":
        raise ValueError("invalid Desktop startup storage")
    if replace(current,backup_available=True)!=replace(startup,backup_available=True):
        raise ValueError("Desktop storage selection changed; restart required")
    return current


class StorageRestoreRecoveryRequired(ValueError):
    """An interrupted restore requires explicit owner reconciliation."""


def read_restore_pointer_receipt(state):
    """Read a bounded canonical restore receipt without opening any store."""
    import json,os,re
    from .service_config import safe_path
    path=safe_path(state,"config/observation-restore-pointer.json")
    try:before=_data_stat(path.lstat())
    except FileNotFoundError:return None
    if not 0<before[1]<=16384:raise StorageRestoreRecoveryRequired("invalid restore pointer receipt")
    try:
        with os.fdopen(os.open(path,os.O_RDONLY|getattr(os,"O_BINARY",0)|getattr(os,"O_NOFOLLOW",0)),"rb") as f:
            if _data_stat(os.fstat(f.fileno()))!=before:
                raise ValueError
            raw=f.read(16385)
            if _data_stat(os.fstat(f.fileno()))!=before or _data_stat(path.lstat())!=before:
                raise ValueError
        d=json.loads(raw)
        keys={"version","operation","phase","binding","old","new","ledger","old_inventory","new_inventory"}
        version=d.get("version") if type(d) is dict else None
        if (type(version) is not int or version not in (2,3,4)
                or d.keys()!=(keys if version==2 else keys|{"retained_root"} if version==3
                              else keys|{"retained_root","fixed_private"})
                or not re.fullmatch(r"[0-9a-f]{32}",d["operation"])
                or d["phase"] not in ("in_progress","ready","closed")
                or type(d["binding"]) is not list or len(d["binding"])!=3
                or type(d["ledger"]) is not list or len(d["ledger"])!=3
                or type(d["ledger"][0]) is not str or len(d["ledger"][0])<16
                or type(d["ledger"][1]) is not int or d["ledger"][1]<0
                or not re.fullmatch(r"(?:GENESIS|[0-9a-f]{64})",d["ledger"][2])
                or not re.fullmatch(r"[0-9a-f]{64}",d["old"])
                or (d["new"] is not None and not re.fullmatch(r"[0-9a-f]{64}",d["new"]))
                or not re.fullmatch(r"[0-9a-f]{64}",d["old_inventory"])
                or ((d["new"] is None)!=(d["new_inventory"] is None))
                or (d["new_inventory"] is not None and not re.fullmatch(r"[0-9a-f]{64}",d["new_inventory"]))
                or (d["phase"]=="ready" and d["new"] is None)
                or raw!=json.dumps(d,sort_keys=True,separators=(",",":")).encode("utf-8")):
            raise ValueError
        if version in (3,4):
            retained=d["retained_root"]
            if (type(retained) is not list or len(retained)!=2 or type(retained[0]) is not str
                    or not 0<len(retained[0])<=1024 or not Path(retained[0]).is_absolute()
                    or ".." in Path(retained[0]).parts or type(retained[1]) is not list
                    or not 1<=len(retained[1])<=32 or any(type(pair) is not list or len(pair)!=2
                        or any(type(n) is not int or n<0 for n in pair) for pair in retained[1])):
                raise ValueError
        if version==4:
            expected_names={"controller-roles.sqlite3","observed-history.dpapi"}
            fixed=d["fixed_private"]
            if (d["binding"][0]!="service" or Path(retained[0])!=safe_path(state,"data")
                    or type(fixed) is not list or len(fixed)>2):
                raise ValueError
            recognized=[]
            for row in fixed:
                if (type(row) is not list or len(row)!=4 or type(row[0]) is not str
                        or row[0] not in expected_names or type(row[1]) is not list or len(row[1])!=2
                        or any(type(n) is not int or n<0 for n in row[1])
                        or type(row[2]) is not int or not 0<=row[2]<2**63
                        or type(row[3]) is not int or row[3]<0):
                    raise ValueError
                recognized.append(row[0])
            if recognized!=sorted(set(recognized)):raise ValueError
        return d
    except (OSError,ValueError,TypeError,RecursionError) as exc:
        raise StorageRestoreRecoveryRequired("invalid restore pointer receipt") from exc
