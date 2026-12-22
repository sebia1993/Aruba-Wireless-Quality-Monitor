"""Desktop-only verified backup path relocation, distinct from restore/data relocation."""
from contextlib import ExitStack,contextmanager
from dataclasses import dataclass
from pathlib import Path,PureWindowsPath
import re
from secrets import token_urlsafe
from threading import Lock,Thread
from time import monotonic
import shutil
import sys

from .collection_owner import local_collection_lease
from .control_ledger import settings_restore_guard
from .storage_locations import (
    LocationSelectionStore,_data_stat,_directory,preview_location,
    capture_closed_backup,stage_closed_backup,resolve_runtime_storage_locations,
)

_MAX_FILES=256
_MAX_COPY=256*1024**2


class LocationRejected(ValueError):
    def __init__(self):
        super().__init__("backup location review unavailable")


def parse_windows_backup_target(raw):
    if (type(raw) is not str or len(raw)>220 or raw!=raw.strip()
            or not re.match(r"^[A-Za-z]:\\",raw)):
        raise LocationRejected()
    parts=raw[3:].split("\\")
    if not 1<=len(parts)<=24 or any(not part or part in (".","..") or part.endswith((" ","."))
        or re.fullmatch(r"(?i)(?:con|prn|aux|nul|com[1-9¹²³]|lpt[1-9¹²³])(?:\..*)?",part)
        or any(ord(ch)<32 or ch in '/<>:"|?*' for ch in part) for part in parts):
        raise LocationRejected()
    return Path(str(PureWindowsPath(raw)))


def _bound_source_bytes(root):
    size=0
    entries=0
    for folder in root.iterdir():
        entries+=1
        if entries>_MAX_FILES:
            raise LocationRejected()
        directory,_=_directory(folder)
        for item in directory.iterdir():
            entries+=1
            if entries>_MAX_FILES:
                raise LocationRejected()
            size+=_data_stat(item.lstat())[1]
            if size>_MAX_COPY:
                raise LocationRejected()
    return size


@contextmanager
def _native_guard(state,authorized,quiescent):
    if sys.platform!="win32":
        raise LocationRejected()
    from .desktop_app import service_state
    from .windows_manual_history_lease import _native_desktop_state
    from .windows_security import current_sid
    from win32com.shell import shell,shellcon

    try:
        sid=current_sid()
        if _directory(_native_desktop_state())!=_directory(state):
            raise LocationRejected()
        common=Path(shell.SHGetFolderPath(0,shellcon.CSIDL_COMMON_APPDATA,0,0))/"AWQM"
        with local_collection_lease(),settings_restore_guard(state):
            def allowed():
                return (authorized() is True and quiescent() is True and sid==current_sid()
                        and service_state() in ("missing","stopped")
                        and _directory(_native_desktop_state())==_directory(state))
            if not allowed():
                raise LocationRejected()
            yield allowed,(common,)
    except (OSError,ValueError,RuntimeError):
        raise LocationRejected() from None
    except Exception as exc:
        if type(getattr(exc,"winerror",None)) is not int:
            raise
        raise LocationRejected() from None


@contextmanager
def _hold_native_target(target,allowed):
    """Pin the chosen private folder and its ancestry across writes."""
    import win32api
    import win32con as c
    import win32file as f
    import win32security as sec
    from .windows_manual_history_lease import _handle_id,_pin
    from .windows_security import current_sid
    target,stamp=_directory(target)
    if f.GetDriveType(target.anchor)!=c.DRIVE_FIXED:
        raise LocationRejected()
    volume=win32api.GetVolumeInformation(target.anchor)
    if len(volume)!=5 or volume[4]!="NTFS":
        raise LocationRejected()
    volume_id=volume[1]&0xffffffff
    sid=current_sid()
    with ExitStack() as stack:
        objects=[]
        for path in (*reversed(target.parents),target):
            handle,identity=stack.enter_context(_pin(path,directory=True,volume=volume_id,
                owner=sid if path==target else None))
            objects.append((handle,identity))
        descriptor=sec.GetSecurityInfo(objects[-1][0],sec.SE_FILE_OBJECT,
            sec.OWNER_SECURITY_INFORMATION|sec.DACL_SECURITY_INFORMATION)
        if sec.ConvertSidToStringSid(descriptor.GetSecurityDescriptorOwner())!=sid:
            raise LocationRejected()
        acl=descriptor.GetSecurityDescriptorDacl()
        # For a user-created empty target, require a private inheritable DACL;
        # the new staging tree must never momentarily inherit wider grants.
        if not descriptor.GetSecurityDescriptorControl()[0]&sec.SE_DACL_PROTECTED:
            raise LocationRejected()
        inherited_owner=False
        for idx in range(acl.GetAceCount()):
            ace=acl.GetAce(idx)
            if len(ace)!=3 or ace[0][0]!=0:
                raise LocationRejected()
            who=sec.ConvertSidToStringSid(ace[2])
            if who not in (sid,"S-1-5-18","S-1-5-32-544"):
                raise LocationRejected()
            if who==sid and ace[0][1]&3==3:
                inherited_owner=True
        if not inherited_owner:
            raise LocationRejected()

        def active():
            return (allowed() is True and current_sid()==sid and _directory(target)[1]==stamp
                and all(_handle_id(h,directory=True,volume=volume_id)==identity for h,identity in objects))
        if not active():
            raise LocationRejected()
        yield active


@dataclass(frozen=True,slots=True,repr=False)
class _Offer:
    owner: str
    receipt: str
    expires: float
    expected: object
    reviewed: object


class DesktopBackupLocation:
    def __init__(self,state,*,guard=_native_guard,target_guard=_hold_native_target,
                 usage=shutil.disk_usage,clock=monotonic):
        self.state=Path(state)
        self._guard,self._usage,self._clock=guard,usage,clock
        self._target_guard=target_guard
        self._lock=Lock()
        self._offer=self._job=self._job_thread=None

    def current(self):
        try:
            live=resolve_runtime_storage_locations(self.state,owner="desktop")
            return {"collection":str(live.collection),"backup":str(live.backup),
                    "backup_available":live.backup_available,"collection_change_available":False}
        except (OSError,ValueError):
            raise LocationRejected() from None

    def _gate(self,guard):
        if type(guard) is tuple:
            return guard
        return guard,()

    def preview(self,target,*,owner,authorized,quiescent):
        if type(owner) is not str or not owner or authorized() is not True or quiescent() is not True:
            raise LocationRejected()
        try:
            with self._lock:
                self._offer=None
                if self._job and self._job[2]["state"]=="running":
                    raise LocationRejected()
                with self._guard(self.state,authorized,quiescent) as access:
                    allowed,protected=self._gate(access)
                    if allowed() is not True:
                        raise LocationRejected()
                    active=resolve_runtime_storage_locations(self.state,owner="desktop")
                    if active.collection!=active.state/"data" or not active.backup_available:
                        raise LocationRejected()
                    current=LocationSelectionStore(self.state,owner="desktop")
                    selected=current.read()
                    amount=_bound_source_bytes(selected.backup)
                    review=preview_location("backup",selected.collection,selected.backup,target,
                        state_root=self.state,copy_bytes=amount,usage=self._usage,protected_roots=protected)
                    with self._target_guard(review.target,allowed) as pinned:
                        manifest=capture_closed_backup(review,quiescent=pinned)
                        if current.read()!=selected or pinned() is not True:
                            raise LocationRejected()
                    token=token_urlsafe(24)
                    self._offer=_Offer(owner,token,self._clock()+120,selected,manifest)
                    return {"receipt":token,"source":str(review.source),
                            "destination":str(review.target/"AWQM-backup"),
                            "copy_bytes":manifest.total_bytes,"snapshots":len(manifest.snapshots),
                            "available_after_copy":review.after_copy_free,"source_retained":True}
        except (OSError,ValueError,RuntimeError,TypeError):
            raise LocationRejected() from None

    def cancel(self,owner,receipt):
        with self._lock:
            if self._offer is None or (self._offer.owner,self._offer.receipt)!=(owner,receipt):
                return False
            self._offer=None
            return True

    def apply(self,owner,receipt,*,approved,authorized,quiescent):
        if approved is not True or authorized() is not True or quiescent() is not True:
            raise LocationRejected()
        with self._lock:
            offer=self._offer
            if (offer is None or (offer.owner,offer.receipt)!=(owner,receipt) or offer.expires<=self._clock()
                    or self._job and self._job[2]["state"]=="running"):
                raise LocationRejected()
            self._offer=None
            job=token_urlsafe(24)
            self._job=(owner,job,{"state":"running"})

            def work():
                outcome={"state":"failed","source_retained":True}
                publishing=False
                try:
                    with self._guard(self.state,authorized,quiescent) as access:
                        allowed,protected=self._gate(access)
                        registry=LocationSelectionStore(self.state,owner="desktop")
                        if allowed() is not True or registry.read()!=offer.expected:
                            raise LocationRejected()
                        with self._target_guard(offer.reviewed.location.target,allowed) as pinned:
                            stage=stage_closed_backup(offer.reviewed,state_root=self.state,
                                authorized=pinned,quiescent=quiescent,usage=self._usage,protected_roots=protected)
                            if pinned() is not True:
                                raise LocationRejected()
                            publishing=True
                            selected=registry.select_backup(offer.expected,stage,authorized=pinned,
                                                           quiescent=quiescent,usage=self._usage)
                            actual=resolve_runtime_storage_locations(self.state,owner="desktop")
                            if (selected.backup!=actual.backup or selected.collection!=offer.expected.collection
                                    or actual.collection!=selected.collection or not actual.backup_available
                                    or registry.read()!=selected or pinned() is not True):
                                raise LocationRejected()
                            outcome={"state":"verified","source_retained":True,"backup":str(selected.backup),
                                     "collection":str(selected.collection)}
                except Exception:
                    if publishing:
                        outcome={"state":"unconfirmed","source_retained":True}
                finally:
                    with self._lock:
                        self._job=(owner,job,outcome)
            worker=Thread(target=work,daemon=True,name="awqm-backup-location")
            self._job_thread=worker
            try:
                worker.start()
            except RuntimeError:
                self._job=(owner,job,{"state":"failed","source_retained":True})
                raise LocationRejected() from None
            return {"state":"running","job":job}

    def status(self,owner,job):
        with self._lock:
            if self._job is None or self._job[:2]!=(owner,job):
                raise LocationRejected()
            return dict(self._job[2])
