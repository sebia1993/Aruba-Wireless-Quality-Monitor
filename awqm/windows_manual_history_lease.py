"""Windows owner/NTFS path pinning for the manual aggregate executor.

No route calls this module. File/directory handles deny delete-sharing for
the whole edit, while allowing SQLite to acquire its own rollback-journal
writer lock. Current SCM, owner, and quiescence are part of the same lease.
"""
from contextlib import ExitStack, closing, contextmanager
from datetime import date
from pathlib import Path
import re
import sqlite3
import sys

from .collection_owner import local_collection_lease
from .control_ledger import settings_restore_guard
from .manual_history_plan import PlanRejected, _canonical_root, _date, _stamp
from .storage_locations import resolve_runtime_storage_locations
from .windows_security import current_sid

def _reset_recovery_clear(state):
    from .data_reset_fence import require_startup_clear,RecoveryRequired
    try:
        require_startup_clear(state)
        return True
    except (RecoveryRequired,OSError):
        return False


_MONTH = re.compile(r"radio_(?:1h|5m)_([0-9]{4})([0-9]{2})\.db\Z")


def _member_names(value):
    if type(value) is not tuple or not 1<=len(value)<=62 or any(type(name) is not str for name in value):
        raise PlanRejected("unverified monthly writer membership")
    if len(set(value))!=len(value):
        raise PlanRejected("duplicate monthly writer member")
    try:
        for name in value:
            token=_MONTH.fullmatch(name)
            if token is None or not 1970<date(int(token[1]),int(token[2]),1).year<9999:
                raise PlanRejected("unknown monthly writer member")
    except ValueError:
        raise PlanRejected("unknown monthly writer member") from None
    return tuple(sorted(value))


def _handle_id(handle, *, directory, volume):
    import win32con
    import win32file
    fields=win32file.GetFileInformationByHandle(handle)
    attrs, drive=fields[0],fields[4]&0xffffffff
    index=((fields[8]&0xffffffff)<<32)|(fields[9]&0xffffffff)
    if (attrs&win32con.FILE_ATTRIBUTE_REPARSE_POINT or bool(attrs&win32con.FILE_ATTRIBUTE_DIRECTORY)!=directory
            or drive!=volume or not index or not directory and fields[7]!=1):
        raise PlanRejected("unverified native history object")
    return drive,index


def _handle_acl(handle, sid):
    import win32security as sec
    allowed={sid,"S-1-5-18","S-1-5-32-544"}
    descriptor=sec.GetSecurityInfo(handle,sec.SE_FILE_OBJECT,
        sec.OWNER_SECURITY_INFORMATION|sec.DACL_SECURITY_INFORMATION)
    dacl=descriptor.GetSecurityDescriptorDacl()
    if sec.ConvertSidToStringSid(descriptor.GetSecurityDescriptorOwner()) not in allowed or dacl is None:
        raise PlanRejected("history file ACL unverified")
    for i in range(dacl.GetAceCount()):
        ace=dacl.GetAce(i)
        kind,flags=ace[0]
        if len(ace)!=3 or kind not in (0,1):
            raise PlanRejected("history ACL entry unverified")
        principal=sec.ConvertSidToStringSid(ace[2])
        if kind==0 and principal not in allowed and not (principal=="S-1-3-0" and flags&8):
            raise PlanRejected("history file has an unexpected grant")


@contextmanager
def _pin(path, *, directory, volume, owner, share_write=True):
    from ntsecuritycon import FILE_LIST_DIRECTORY, FILE_READ_ATTRIBUTES, FILE_READ_DATA
    import win32con as c
    import win32file as f

    # Metadata-only access is not included in the I/O manager's share
    # bookkeeping. Request a share-participating read (directory listing
    # or file data) without ever requesting or sharing DELETE. SQLite still
    # takes its own byte-range locks independently of this passive handle.
    read_access=FILE_LIST_DIRECTORY if directory else FILE_READ_DATA
    if type(share_write) is not bool:
        raise PlanRejected("invalid native history sharing mode")
    handle=f.CreateFile(str(path),FILE_READ_ATTRIBUTES|read_access|(c.READ_CONTROL if owner else 0),
        c.FILE_SHARE_READ|(c.FILE_SHARE_WRITE if share_write else 0),None,c.OPEN_EXISTING,
        f.FILE_FLAG_OPEN_REPARSE_POINT|(c.FILE_FLAG_BACKUP_SEMANTICS if directory else 0),None)
    try:
        identity=_handle_id(handle,directory=directory,volume=volume)
        if owner:
            _handle_acl(handle,owner)
        yield handle,identity
    finally:
        handle.Close()


class _PinnedWriters:
    def __init__(self, root, records, volume, allowed):
        self.root,self._records,self._volume,self._allowed=root,records,volume,allowed
        self._closed=False
        self._busy=False

    def active(self):
        if self._closed or self._allowed() is not True:
            return False
        try:
            return all(_handle_id(handle,directory=isdir,volume=self._volume)==identity
                       and _stamp(path,directory=isdir)[:2]==slot
                       for path,isdir,handle,identity,slot in self._records)
        except (OSError,ValueError,TypeError):
            return False
        except Exception as exc:
            if type(getattr(exc,"winerror",None)) is int:
                return False
            raise

    @contextmanager
    def connect(self, root, name, *, day):
        parsed=_date(day)
        if (self._busy or name not in _member_names((name,))
                or f"{parsed.year:04d}{parsed.month:02d}" not in name or not self.active()
                or Path(root).resolve(strict=True)!=self.root):
            raise PlanRejected("history writer no longer pinned")
        path=self.root/name
        if not any(path==entry[0] and not entry[1] for entry in self._records):
            raise PlanRejected("unreviewed history writer")
        if any(_stamp(path.with_name(path.name+suffix)) is not None
               for suffix in ("-wal","-shm","-journal")):
            raise PlanRejected("pending SQLite recovery is not a manual writer")
        self._busy=True
        try:
            with closing(sqlite3.connect(path.as_uri()+"?mode=rw",uri=True,timeout=0)) as db:
                if not self.active():
                    raise PlanRejected("history writer no longer pinned")
                # The path can have a native short alias; bind to the actual
                # native pinned file after SQLite resolves its MAIN filename.
                main=db.execute("PRAGMA database_list").fetchall()
                if (len(main)!=1 or main[0][1]!="main"
                        or Path(main[0][2]).resolve(strict=True)!=path):
                    raise PlanRejected("SQLite writer is outside its exact slot")
                yield db
                if not self.active():
                    raise PlanRejected("history writer no longer pinned")
        finally:
            self._busy=False


def _raw_member_names(days):
    # Raw candidate is explicitly limited to nine dates plus the central
    # manifest database. No caller supplies an arbitrary filename.
    if type(days) is not tuple or not 1<=len(days)<=9:
        raise PlanRejected("unverified raw writer membership")
    for day in days:
        _date(day)
    if len(set(days))!=len(days):
        raise PlanRejected("duplicate raw writer member")
    return ("core.db",*(f"radio_{day}.db" for day in sorted(days)))


@contextmanager
def _native_session(root,names,allowed,*,acl_owner):
    with _pin_native_members(root,_member_names(names),allowed,acl_owner=acl_owner) as pinned:
        yield pinned


@contextmanager
def _native_raw_session(root,days,allowed,*,acl_owner):
    # Expose only the live attestation, not an aggregate writer or arbitrary
    # file handles. A separate protected native phase store is still required.
    with _pin_native_members(root,_raw_member_names(days),allowed,acl_owner=acl_owner) as pinned:
        yield pinned.active


@contextmanager
def _pin_native_members(root,leaves,allowed,*,acl_owner):
    import win32api
    import win32con
    import win32file

    canonical,root_slot=_canonical_root(root)
    if win32file.GetDriveType(canonical.anchor)!=win32con.DRIVE_FIXED:
        raise PlanRejected("history writer requires fixed NTFS")
    info=win32api.GetVolumeInformation(canonical.anchor)
    if len(info)!=5 or info[4]!="NTFS":
        raise PlanRejected("history writer requires fixed NTFS")
    volume=info[1]&0xffffffff
    with ExitStack() as stack:
        records=[];seen=set()
        for path,directory in [*((part,True) for part in (*reversed(canonical.parents),canonical)),
                               *((canonical/name,False) for name in leaves)]:
            if allowed() is not True:
                raise PlanRejected("history approval or owner changed")
            before=_stamp(path,directory=directory)
            if before is None:
                raise PlanRejected("approved history slot missing")
            owner=acl_owner if not directory or path==canonical else None
            handle,identity=stack.enter_context(_pin(path,directory=directory,volume=volume,owner=owner))
            current=_stamp(path,directory=directory)
            if (current!=before or identity in seen or current[1]!=identity[1]
                    or path==canonical and current!=root_slot):
                raise PlanRejected("native history file identity changed")
            seen.add(identity)
            records.append((path,directory,handle,identity,current[:2]))
        pinned=_PinnedWriters(canonical,tuple(records),volume,allowed)
        try:
            if not pinned.active():
                raise PlanRejected("history writer no longer pinned")
            yield pinned
        finally:
            pinned._closed=True


def _native_desktop_state():
    from win32com.shell import shell,shellcon
    return Path(shell.SHGetFolderPath(0,shellcon.CSIDL_LOCAL_APPDATA,0,0))/"AWQM"/"desktop"


@contextmanager
def windows_desktop_aggregate_lease(state, collection, expected_sid, *, file_names,
                                    authorized, quiescent):
    """Require current-owner standard Desktop roots and global exclusion."""
    if (sys.platform!="win32" or not callable(authorized) or not callable(quiescent)
            or type(expected_sid) is not str or current_sid()!=expected_sid):
        raise PlanRejected("native Desktop writer unavailable")
    try:
        state,identity=_canonical_root(Path(state))
        collection,collection_id=_canonical_root(Path(collection))
        if _canonical_root(_native_desktop_state())!=(state,identity):
            raise PlanRejected("not the current native Desktop state root")
        # The initialized WAL control ledger is now a pinned proof member.
        # Ordinary mode=ro can create WAL/SHM on a clean closed database.
        # Use the same strict non-mutating global exclusion as raw dates.
        with local_collection_lease(),settings_restore_guard(state,strict_global=True):
            def allowed():
                from .reset_storage_scope import reset_storage_recovery_clear
                if not reset_storage_recovery_clear(state):return False
                if (authorized() is not True or quiescent() is not True
                        or current_sid()!=expected_sid or not _reset_recovery_clear(state)):
                    return False
                from .desktop_app import service_state
                current=resolve_runtime_storage_locations(state,owner="desktop")
                return (service_state() in ("stopped","missing") and current.revision==0
                        and _canonical_root(state)==(state,identity)
                        and _canonical_root(current.collection)==(collection,collection_id))
            with _native_session(collection,file_names,allowed,acl_owner=expected_sid) as pinned:
                yield pinned
    except PlanRejected:
        raise
    except Exception as exc:
        if not isinstance(exc,(OSError,ValueError,RuntimeError,sqlite3.Error)) and type(getattr(exc,"winerror",None)) is not int:
            raise
        raise PlanRejected("native Desktop writer unavailable") from None

@contextmanager
def windows_desktop_raw_lease(state,collection,expected_sid,*,days,authorized,quiescent):
    """Candidate-only current-owner raw scope; no data mutation or phase authority."""
    _raw_member_names(days)
    if (sys.platform!="win32" or not callable(authorized) or not callable(quiescent)
            or type(expected_sid) is not str or current_sid()!=expected_sid):
        raise PlanRejected("native raw Desktop writer unavailable")
    try:
        state,identity=_canonical_root(Path(state))
        collection,collection_id=_canonical_root(Path(collection))
        if _canonical_root(_native_desktop_state())!=(state,identity):
            raise PlanRejected("not the current native Desktop state root")
        with local_collection_lease(),settings_restore_guard(state,strict_global=True):
            def allowed():
                if (authorized() is not True or quiescent() is not True
                        or current_sid()!=expected_sid or not _reset_recovery_clear(state)):
                    return False
                from .desktop_app import service_state
                current=resolve_runtime_storage_locations(state,owner="desktop")
                return (service_state() in ("stopped","missing") and current.revision==0
                        and _canonical_root(state)==(state,identity)
                        and _canonical_root(current.collection)==(collection,collection_id))
            with _native_raw_session(collection,days,allowed,acl_owner=expected_sid) as held:
                if held() is not True:
                    raise PlanRejected("native raw writer no longer pinned")
                yield held
    except PlanRejected:
        raise
    except Exception as exc:
        if not isinstance(exc,(OSError,ValueError,RuntimeError,sqlite3.Error)) and type(getattr(exc,"winerror",None)) is not int:
            raise
        raise PlanRejected("native raw Desktop writer unavailable") from None

@contextmanager
def windows_desktop_modern_rf_lease(state,collection,expected_sid,*,authorized,quiescent):
    """Exact single modern RF candidate; never accepts an arbitrary basename."""
    with _desktop_modern_mixed_lease(state,collection,expected_sid,legacy_names=(),
            authorized=authorized,quiescent=quiescent) as pinned:
        yield pinned

@contextmanager
def windows_desktop_mixed_rf_lease(state,collection,expected_sid,*,legacy_names,authorized,quiescent):
    """Private candidate: pin modern and exactly the reviewed legacy members."""
    members=_member_names(legacy_names)
    if len(members)>9:raise PlanRejected("mixed writer limit exceeded")
    with _desktop_modern_mixed_lease(state,collection,expected_sid,legacy_names=members,
            authorized=authorized,quiescent=quiescent) as pinned:
        yield pinned

@contextmanager
def _desktop_modern_mixed_lease(state,collection,expected_sid,*,legacy_names,authorized,quiescent):
    if (sys.platform!="win32" or not callable(authorized) or not callable(quiescent)
            or type(expected_sid) is not str or current_sid()!=expected_sid):
        raise PlanRejected("native modern RF writer unavailable")
    from .manual_history_modern_evidence import _FILE
    try:
        state,identity=_canonical_root(Path(state))
        collection,collection_id=_canonical_root(Path(collection))
        if _canonical_root(_native_desktop_state())!=(state,identity):
            raise PlanRejected("not the current native Desktop state root")
        with local_collection_lease(),settings_restore_guard(state,strict_global=True):
            def allowed():
                from .reset_storage_scope import reset_storage_recovery_clear
                if not reset_storage_recovery_clear(state):return False
                if (authorized() is not True or quiescent() is not True or current_sid()!=expected_sid
                        or not _reset_recovery_clear(state)):
                    return False
                from .desktop_app import service_state
                current=resolve_runtime_storage_locations(state,owner="desktop")
                return (service_state() in ("stopped","missing") and current.revision==0
                        and _canonical_root(state)==(state,identity)
                        and _canonical_root(current.collection)==(collection,collection_id))
            with _pin_native_members(collection,(_FILE,*legacy_names),allowed,acl_owner=expected_sid) as pinned:
                @contextmanager
                def connect(name=_FILE):
                    from .manual_history_evidence import _closed_file
                    if name not in (_FILE,*legacy_names):raise PlanRejected("unreviewed mixed writer")
                    path=collection/name
                    if pinned.active() is not True or _closed_file(path) is None or pinned._busy:
                        raise PlanRejected("modern RF writer no longer exclusively pinned")
                    pinned._busy=True
                    try:
                        with closing(sqlite3.connect(path.as_uri()+"?mode=rw",uri=True,timeout=0)) as db:
                            if pinned.active() is not True:
                                raise PlanRejected("modern RF writer identity changed")
                            main=db.execute("PRAGMA database_list").fetchall()
                            if len(main)!=1 or main[0][1]!="main" or Path(main[0][2]).resolve(strict=True)!=path:
                                raise PlanRejected("modern RF writer is outside exact slot")
                            yield db
                            if pinned.active() is not True:
                                raise PlanRejected("modern RF writer no longer pinned")
                    finally:
                        pinned._busy=False
                yield type("ModernNativeLease",(),{"active":staticmethod(pinned.active),
                                                    "connect":staticmethod(connect)})()
    except PlanRejected:
        raise
    except Exception as exc:
        if not isinstance(exc,(OSError,ValueError,RuntimeError,sqlite3.Error)) and type(getattr(exc,"winerror",None)) is not int:
            raise
        raise PlanRejected("native modern RF writer unavailable") from None
