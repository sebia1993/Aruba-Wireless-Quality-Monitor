"""Per-action, owner-scoped manual deletion of one managed backup point."""
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass
from hashlib import sha256
import os
import stat
import sys
from secrets import token_hex
from time import monotonic
import sqlite3
from threading import RLock

from .desktop_restore_review import _bounded_proof,_inventory,_metadata
from .fs_safe import publish_new_directory
from .maintenance import verify
from .manual_history_backup_choice import _POINT
from .storage_locations import _collection_file_proof, _data_stat, _directory, desktop_backup_binding

ROUTE = "/api/operations/backup-delete"
_PREFIX = ".awqm-backup-delete-"
_MAX_DIRECTORY_ENTRIES = 2048
_ERRORS = (OSError, ValueError, TypeError, RuntimeError, sqlite3.Error, OverflowError, RecursionError)


@dataclass(frozen=True, slots=True)
class _Listed:
    root: object
    identity: tuple
    points: dict
    owner: object
    expiry: float


class DesktopBackupDelete:
    def __init__(self):
        self._lock = RLock()
        self._listed = None
        self._offer = None

    def cancel_offer(self,owner,receipt):
        # Cancellation is memory-only; it remains possible when native
        # recovery fences prohibit opening or touching backup files.
        if not owner or type(receipt) is not str or len(receipt)!=48:return 400,{"state":"invalid_request"}
        with self._lock:
            offered=self._offer
            if not offered or offered[-2]!=receipt or offered[0].owner!=owner:return 409,{"state":"backup_delete_unavailable"}
            self._offer=None
            self._listed=None
            return 200,{"state":"cancelled"}

    def request(self, fields, *, owner, authorize, select, lease):
        if type(fields) is not dict or type(fields.get("action")) is not str:
            return 400, {"state": "invalid_request"}
        action = fields["action"]
        keys = {"list": {"action"}, "preview": {"action", "point"},
                "confirm": {"action", "receipt", "approved"}, "cancel": {"action", "receipt"}}
        if fields.keys() != keys.get(action) or any(
                type(fields[k]) is not str or len(fields[k]) != 48
                for k in ("point", "receipt") if k in fields):
            return 400, {"state": "invalid_request"}
        if action == "confirm" and fields["approved"] is not True:
            return 400, {"state": "confirmation_required"}
        with self._lock:
            try:
                with lease():
                    if not owner or authorize() is not True:
                        raise PermissionError
                    current = select()
                    if not current.backup_available:
                        raise PermissionError
                    root = current.backup
                    if action == "list" and not current.revision and not root.exists():
                        self._listed = self._offer = None
                        return 200, {"state": "listed", "points": [], "interrupted": False, "protected_only": 0}
                    identity = _directory(root)[1]
                    binding=desktop_backup_binding(current.state)
                    volume,within_limits=_bounded_proof(root,authorize)
                    def check():
                        if within_limits() is not True or select() != current or _directory(root)[1] != identity:
                            raise PermissionError
                    if action == "list":
                        self._listed = self._offer = None
                        points, rows, interrupted, protected = {}, [], False, 0
                        for n, child in enumerate(root.iterdir()):
                            if n >= _MAX_DIRECTORY_ENTRIES:
                                raise ValueError
                            if child.name.startswith(_PREFIX):
                                interrupted = True
                            if not _POINT.fullmatch(child.name):
                                continue
                            try:
                                meta = _metadata(child)
                            except _ERRORS:
                                continue
                            if meta[-1].get("desktop_binding")!=binding:
                                protected+=1
                                continue
                            handle = token_hex(24)
                            points[handle] = (child, meta)
                            rows.append({"point": handle, "created_at": meta[3]})
                        check()
                        self._listed = _Listed(current, identity, points, owner, monotonic()+90)
                        return 200, {"state": "listed", "points": sorted(
                            rows, key=lambda row: row["created_at"], reverse=True), "interrupted": interrupted,
                            "protected_only":protected}
                    if action == "preview":
                        saved = self._listed
                        self._offer = None
                        if (not saved or saved.root != current or saved.identity != identity
                                or saved.owner != owner or monotonic() >= saved.expiry):
                            raise PermissionError
                        child, meta = saved.points.get(fields["point"], (None, None))
                        if child is None or _metadata(child) != meta or meta[-1].get("desktop_binding")!=binding:
                            raise ValueError
                        proof = self._proof(child, check, volume)
                        if _metadata(child) != meta:
                            raise ValueError
                        receipt = token_hex(24)
                        self._offer = (saved, child, meta, proof, receipt, monotonic()+90)
                        return 200, {"state": "confirm_required", "receipt": receipt,
                                     "created_at": meta[3], "file_count": len(proof),
                                     "bytes": sum(item.size for item in proof)}
                    offered = self._offer
                    if (not offered or offered[-2] != fields["receipt"]
                            or offered[0].owner != owner):
                        raise PermissionError
                    self._offer = None
                    if (monotonic() >= offered[-1] or offered[0].root != current
                            or offered[0].identity != identity):
                        raise PermissionError
                    if action == "cancel":
                        return 200, {"state": "cancelled"}
                    self._listed = None
                    _, original, meta, proof, _, _ = offered
                    if (_metadata(original) != meta or meta[-1].get("desktop_binding")!=binding
                            or self._proof(original, check, volume) != proof):
                        raise ValueError
                    with _pin_root(root,relative_rename=True) as parent:
                        check()
                        return self._delete(root,original,meta,proof,check,volume,parent)
            except _ERRORS:
                return 409, {"state": "backup_delete_unavailable"}

    @classmethod
    def _delete(cls,root,original,meta,proof,check,volume,parent):
        quarantined = root/(_PREFIX+token_hex(24))
        try:
            directory_id=meta[0]
            with _move_held_quarantine(original,quarantined,directory_id[-1],parent,check) as remove_dir:
                if _metadata(quarantined)!=meta or cls._proof(quarantined,check,volume)!=proof:
                    raise ValueError
                remaining = {item.name: item for item in proof}
                # Keep manifest until all approved payloads are disposed.
                for item in sorted(proof,key=lambda item:item.name=="manifest.json"):
                    check()
                    if (_directory(quarantined)[1]!=directory_id
                            or {p.name for p in quarantined.iterdir()}!=remaining.keys()):
                        raise ValueError
                    _remove(quarantined/item.name,item,check)
                    del remaining[item.name]
                check()
                if _directory(quarantined)[1]!=directory_id:
                    raise ValueError
                remove_dir()
        except _ERRORS:
            # Visible interruption state; never scan-and-delete or
            # automatically resume a partially consumed receipt.
            return 409, {"state": "deletion_interrupted"}
        return 200, {"state": "deleted"}

    @staticmethod
    def _proof(child, check, volume):
        initial = _inventory(child)
        if sum(row[1] for row in initial.values()) > volume:
            raise ValueError
        def still_authorized():
            check()
            return True
        result=tuple(_collection_file_proof(child/name,quiescent=still_authorized)
                     for name in sorted(initial))
        verified=verify(child,authorized=still_authorized,file_proofs={f.name:f for f in result})
        if set(verified["files"])|{"manifest.json"} != initial.keys():
            raise ValueError
        if _inventory(child) != initial:
            raise ValueError
        if any(item.name != "manifest.json" and
               verified["sha256"].get(item.name) != item.sha256 for item in result):
            raise ValueError
        check()
        return result

@contextmanager
def _pin_root(root,*,relative_rename=False):
    if sys.platform!="win32":
        yield
        return
    import win32api
    import win32con
    import win32file
    from .windows_manual_history_lease import _handle_id,_pin
    from .windows_security import current_sid
    volume=win32api.GetVolumeInformation(root.anchor)
    if (volume[4]!="NTFS" or win32file.GetDriveType(root.anchor)!=win32con.DRIVE_FIXED):
        raise PermissionError
    with ExitStack() as stack:
        for child in (*reversed(root.parents),root):
            held,identity=stack.enter_context(_pin(child,directory=True,volume=volume[1]&0xffffffff,
                owner=current_sid() if child==root else None))
        if not relative_rename:
            yield held
            return
        # The relative target-open needs only traverse + metadata on this
        # exact already pinned parent, and shares write for the kernel's
        # target creation. It never grants delete sharing on either handle.
        from ntsecuritycon import FILE_TRAVERSE,FILE_READ_ATTRIBUTES
        target=win32file.CreateFile(str(root),FILE_TRAVERSE|FILE_READ_ATTRIBUTES,
            win32con.FILE_SHARE_READ|win32con.FILE_SHARE_WRITE,None,win32con.OPEN_EXISTING,
            win32file.FILE_FLAG_OPEN_REPARSE_POINT|win32con.FILE_FLAG_BACKUP_SEMANTICS,None)
        try:
            if _handle_id(target,directory=True,volume=volume[1]&0xffffffff)!=identity:
                raise ValueError("relative rename parent differs from the approved root")
            yield target
        finally:
            target.Close()


def _match_held_file(fd, expected, check):
    wanted=(expected.identity,expected.size,expected.modified_ns)
    if _data_stat(os.fstat(fd))!=wanted:
        raise ValueError("held backup file differs from the approved object")
    os.lseek(fd,0,os.SEEK_SET)
    size=0
    digest=sha256()
    for block in iter(lambda:os.read(fd,1024*1024),b""):
        check()
        size+=len(block)
        if size>expected.size:
            raise ValueError("held backup file grew")
        digest.update(block)
    if (size!=expected.size or digest.hexdigest()!=expected.sha256
            or _data_stat(os.fstat(fd))!=wanted):
        raise ValueError("held backup file changed")
    check()


@contextmanager
def _native_object(path, *, directory):
    """Open exactly one disposition-capable handle; all later proof uses it."""
    import msvcrt
    import win32api
    import win32con as c
    import win32file as f
    from ntsecuritycon import DELETE,FILE_LIST_DIRECTORY,FILE_READ_ATTRIBUTES,FILE_READ_DATA
    from .windows_manual_history_lease import _handle_id,_handle_acl
    from .windows_security import current_sid
    volume=win32api.GetVolumeInformation(path.anchor)[1]&0xffffffff
    handle=f.CreateFile(str(path),DELETE|c.READ_CONTROL|FILE_READ_ATTRIBUTES|
        (FILE_LIST_DIRECTORY if directory else FILE_READ_DATA),c.FILE_SHARE_READ,None,c.OPEN_EXISTING,
        f.FILE_FLAG_OPEN_REPARSE_POINT|(c.FILE_FLAG_BACKUP_SEMANTICS if directory else 0),None)
    try:
        _handle_id(handle,directory=directory,volume=volume)
        _handle_acl(handle,current_sid())
        process=win32api.GetCurrentProcess()
        duplicate=win32api.DuplicateHandle(process,handle,process,0,False,c.DUPLICATE_SAME_ACCESS)
        native=duplicate.Detach()
        try:
            fd=msvcrt.open_osfhandle(native,os.O_RDONLY|os.O_BINARY)
        except BaseException:
            win32api.CloseHandle(native)
            raise
        try:
            yield handle,fd
        finally:
            os.close(fd)
    finally:
        handle.Close()


def _quarantine_rename_packet(parent,leaf):
    """Only a fixed privately minted child name; no replace, no path fallback."""
    import re,struct
    if (type(parent) is not int or not 0<parent<2**64-1 or type(leaf) is not str
            or not re.fullmatch(re.escape(_PREFIX)+r"[0-9a-f]{48}",leaf)):
        raise ValueError("invalid quarantine destination")
    raw=leaf.encode("utf-16-le")
    # Win64 FILE_RENAME_INFORMATION: flags zero, aligned HANDLE, counted
    # UTF-16 leaf; trailing bytes account for native sizeof() padding.
    return struct.pack("<I4xQI",0,parent,len(raw))+raw+b"\0"*4


def _nt_relative_rename_status(handle,request):
    """Submit an already scope-validated, no-replace Win64 request."""
    import ctypes
    if ctypes.sizeof(ctypes.c_void_p)!=8:
        raise ValueError("held Win64 parent required")
    class IoStatusBlock(ctypes.Structure):
        _fields_=[("status_or_pointer",ctypes.c_void_p),("information",ctypes.c_size_t)]
    rename=ctypes.WinDLL("ntdll").NtSetInformationFile
    rename.argtypes=(ctypes.c_void_p,ctypes.POINTER(IoStatusBlock),
                     ctypes.c_void_p,ctypes.c_uint32,ctypes.c_int)
    rename.restype=ctypes.c_int32
    payload=ctypes.create_string_buffer(request,len(request))
    result=IoStatusBlock()
    return rename(int(handle),ctypes.byref(result),ctypes.byref(payload),len(request),10)&0xffffffff


def _rename_to_held_parent(handle,parent,leaf):
    """Native handle-relative no-replace rename, same pinned backup parent."""
    import ctypes
    if parent is None or ctypes.sizeof(ctypes.c_void_p)!=8:
        raise ValueError("held Win64 backup parent required")
    request=_quarantine_rename_packet(int(parent),leaf)
    status=_nt_relative_rename_status(handle,request)
    if status==0xC0000035:
        raise FileExistsError("backup quarantine destination already exists")
    if status!=0:
        # No retry, alternate pathname or replacement, even if pending.
        raise OSError(f"held backup quarantine rename not confirmed (NTSTATUS {status:#010x})")


@contextmanager
def _move_held_quarantine(original,quarantined,expected,parent,check):
    if sys.platform!="win32":
        # Production admission is Windows-only. The synthetic POSIX rename
        # has no handle-relative source primitive; even here deny a known
        # substitution before moving and revalidate the result afterwards.
        with _hold_quarantine(original,expected):
            check()
            if _directory(original)[1][-1]!=expected:
                raise ValueError("approval differs from the current directory")
            publish_new_directory(original,quarantined)
            with _hold_quarantine(quarantined,expected) as finish:
                yield finish
        return
    with _native_object(original,directory=True) as (handle,fd):
        def confirm():
            st=os.fstat(fd)
            if not stat.S_ISDIR(st.st_mode) or (st.st_dev,st.st_ino)!=expected:
                raise ValueError("held directory differs from approved object")
        confirm()
        check()
        _rename_to_held_parent(handle,parent,quarantined.name)
        def finish():
            confirm()
            _dispose_handle(handle)
        yield finish


def _dispose_handle(handle):
    import ctypes
    from ctypes import wintypes
    class _Disposition(ctypes.Structure):
        _fields_=[("remove",wintypes.BOOL)]
    disposition=_Disposition(True)
    delete=ctypes.WinDLL("kernel32",use_last_error=True).SetFileInformationByHandle
    delete.argtypes=(wintypes.HANDLE,ctypes.c_int,ctypes.c_void_p,wintypes.DWORD)
    delete.restype=wintypes.BOOL
    if not delete(int(handle),4,ctypes.byref(disposition),ctypes.sizeof(disposition)):
        raise ctypes.WinError(ctypes.get_last_error())


@contextmanager
def _hold_quarantine(path,expected):
    if sys.platform!="win32":
        # Stock Desktop route is gated to native Windows. The equivalent
        # synthetic fixture still checks a held directory identity.
        fd=os.open(path,os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW)
        try:
            st=os.fstat(fd)
            if not stat.S_ISDIR(st.st_mode) or (st.st_dev,st.st_ino)!=expected:
                raise ValueError
            def finish():
                if _directory(path)[1][-1]!=expected:
                    raise ValueError
                path.rmdir()
            yield finish
        finally:
            os.close(fd)
        return
    with _native_object(path,directory=True) as (handle,fd):
        def confirm():
            st=os.fstat(fd)
            if not stat.S_ISDIR(st.st_mode) or (st.st_dev,st.st_ino)!=expected:
                raise ValueError("quarantine directory differs from approved object")
        confirm()
        def finish():
            confirm()
            _dispose_handle(handle)
        yield finish


def _remove(path,expected,check):
    if sys.platform!="win32":
        fd=os.open(path,os.O_RDONLY|os.O_NOFOLLOW)
        try:
            _match_held_file(fd,expected,check)
            if _data_stat(path.lstat())!=(expected.identity,expected.size,expected.modified_ns):
                raise ValueError
            path.unlink()
        finally:
            os.close(fd)
        return
    with _native_object(path,directory=False) as (handle,fd):
        _match_held_file(fd,expected,check)
        _dispose_handle(handle)
