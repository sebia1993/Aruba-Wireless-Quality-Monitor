"""Strict observation inventory boundaries for stopped Windows Service storage."""
from contextlib import ExitStack,contextmanager
from pathlib import Path
import re

from .storage_locations import _collection_leaf,_data_stat,_directory

_FIXED_COLLECTION = frozenset(("controller-roles.sqlite3","observed-history.dpapi"))
_SNAPSHOT = re.compile(r"(?:manual-[0-9a-f]{32}|scheduled-[0-9]{1,12}-[0-9a-f]{12}|aggregate-[0-9]{1,12}-[0-9a-f]{8})")


def _inventory(root):
    root,identity=_directory(root)
    members={}
    for entry in root.iterdir():
        if len(members)>=10000 or entry.name.casefold() in members:
            raise ValueError("Service storage inventory exceeds verified bounds")
        members[entry.name.casefold()]=entry
    if _directory(root)[1]!=identity:
        raise ValueError("Service storage directory changed")
    return root,members.values()


def service_collection_members(state,root,*,check_acl):
    """Do not even open fixed role/DPAPI contents or allow sidecars to be omitted."""
    root,entries=_inventory(root)
    fixed=root==Path(state)/"data"
    names=[]
    for entry in entries:
        if fixed and entry.name in _FIXED_COLLECTION:
            _data_stat(entry.lstat())
            check_acl(entry)
            continue
        if not _collection_leaf(entry.name):
            raise ValueError("unverified Service collection member or SQLite sidecar")
        _data_stat(entry.lstat())
        check_acl(entry)
        names.append(entry.name)
    if "core.db" not in names:
        raise ValueError("Service collection database missing")
    return tuple(sorted(names))


def fixed_service_private_proof(state,root,*,check_acl):
    """Only metadata for two fixed, never-copied, separately scoped leaves."""
    root,entries=_inventory(root)
    if root!=Path(state)/"data":
        raise ValueError("fixed Service private scope requires canonical data root")
    proof=[]
    for entry in entries:
        if entry.name in _FIXED_COLLECTION:
            stamp=_data_stat(entry.lstat())
            check_acl(entry)
            proof.append((entry.name,*stamp))
    return tuple(sorted(proof))


def service_backup_members(state,root,*,check_acl):
    """Keep ProgramData/AWQM/backup/updates fixed; do not treat it as a point."""
    root,entries=_inventory(root)
    names=[]
    for entry in entries:
        _directory(entry)
        check_acl(entry)
        if root==Path(state)/"backup" and entry.name=="updates":
            continue
        if not _SNAPSHOT.fullmatch(entry.name):
            raise ValueError("unverified Service backup snapshot")
        names.append(entry.name)
    return tuple(sorted(names))


@contextmanager
def hold_service_target(target, service_sid, allowed):
    """Pin a private fixed NTFS target with an explicit inheritable service grant."""
    import win32api
    import win32con
    import win32file
    import win32security
    from .windows_manual_history_lease import _handle_id,_pin
    from .windows_security import check_acl
    from ntsecuritycon import FILE_ALL_ACCESS

    target,stamp=_directory(target)
    volume=win32api.GetVolumeInformation(target.anchor)
    if (allowed() is not True or win32file.GetDriveType(target.anchor)!=win32con.DRIVE_FIXED
            or len(volume)!=5 or volume[4]!="NTFS"):
        raise PermissionError("protected fixed NTFS Service destination required")
    serial=volume[1]&0xffffffff
    with ExitStack() as stack:
        objects=[stack.enter_context(_pin(path,directory=True,volume=serial,
                    owner=service_sid if path==target else None))
                 for path in (*reversed(target.parents),target)]
        def active():
            if (allowed() is not True or _directory(target)[1]!=stamp
                    or any(_handle_id(handle,directory=True,volume=serial)!=identity
                           for handle,identity in objects)):
                return False
            check_acl(target,service_sid)
            descriptor=win32security.GetSecurityInfo(objects[-1][0],win32security.SE_FILE_OBJECT,
                win32security.OWNER_SECURITY_INFORMATION|win32security.DACL_SECURITY_INFORMATION)
            acl=descriptor.GetSecurityDescriptorDacl()
            trusted={service_sid,"S-1-5-18","S-1-5-32-544"}
            if (acl is None or win32security.ConvertSidToStringSid(descriptor.GetSecurityDescriptorOwner()) not in trusted
                    or not descriptor.GetSecurityDescriptorControl()[0]&win32security.SE_DACL_PROTECTED):
                return False
            explicit_full_access=False
            for i in range(acl.GetAceCount()):
                ace=acl.GetAce(i)
                if len(ace)!=3 or ace[0][0]!=0:
                    return False
                principal=win32security.ConvertSidToStringSid(ace[2])
                if principal not in trusted:
                    return False
                if (principal==service_sid and not ace[0][1]&8 and ace[0][1]&3==3
                        and ace[1]&FILE_ALL_ACCESS==FILE_ALL_ACCESS):
                    explicit_full_access=True
            return explicit_full_access
        if not active():
            raise PermissionError("Service destination ACL not verified")
        yield active


# Dedicated-account Windows SCM qualification: run 51435577552 passed
# selected collection + backup restore, retained-original reactivation,
# fixed collection + selected backup restore, and native HTTPS control
# ledger initialization/reopen. These gates enable only the separately
# guarded stopped Manager operations below; no unattended restore or legacy
# selected-layout program rollback is enabled.
SERVICE_STORAGE_SELECTION_ENABLED = True
SERVICE_STORAGE_RESTORE_ENABLED = True
SERVICE_STORAGE_ROLLBACK_ENABLED = True
SERVICE_STORAGE_FIXED_RESTORE_ENABLED = True


def _protected_user_profiles():
    import winreg
    from .service_config import fixed_local
    from os.path import expandvars
    from .storage_locations import _system_protected_roots
    with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE,
                        r"SOFTWARE\Microsoft\Windows NT\CurrentVersion\ProfileList",
                        0, winreg.KEY_READ|winreg.KEY_WOW64_64KEY) as key:
        path,kind=winreg.QueryValueEx(key,"ProfilesDirectory")
    if kind not in (winreg.REG_SZ,winreg.REG_EXPAND_SZ) or type(path) is not str:
        raise PermissionError("Windows profile scope could not be confirmed")
    # Include separately relocated registered user profiles, not only the
    # default profiles directory. Unknown nonempty registered paths fail closed.
    profiles=[fixed_local(Path(expandvars(path)))]
    with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE,
                        r"SOFTWARE\Microsoft\Windows NT\CurrentVersion\ProfileList",
                        0, winreg.KEY_READ|winreg.KEY_WOW64_64KEY) as key:
        n=winreg.QueryInfoKey(key)[0]
        if n>512:
            raise PermissionError("Windows profile scope exceeds bounds")
        for i in range(n):
            name=winreg.EnumKey(key,i)
            with winreg.OpenKey(key,name) as user:
                path,kind=winreg.QueryValueEx(user,"ProfileImagePath")
                if kind not in (winreg.REG_SZ,winreg.REG_EXPAND_SZ) or type(path) is not str:
                    raise PermissionError("registered Windows profile scope could not be confirmed")
                candidate=Path(expandvars(path))
                if not candidate.is_absolute() or '..' in candidate.parts:
                    raise PermissionError("unverified registered Windows profile")
                profiles.append(candidate.resolve(strict=False))
    return (*_system_protected_roots(),*profiles)


def _service_reset_recovery_clear(root):
    # Shared reset marker contract; do not parse, adopt or remove it here.
    # Any present object (including an invalid journal/link) or an ambiguous
    # stat fails closed until the separate reset owner completes recovery.
    try:
        (root/".awqm-reset-pending.json").lstat()
    except FileNotFoundError:
        return True
    except OSError:
        return False
    return False


@contextmanager
def _stopped_storage_authority(state, authorized, *, owns_control_fence=False):
    from contextlib import nullcontext
    from .collection_owner import collection_lease
    from .control_ledger import settings_restore_guard
    from .service_runtime import exclusive
    from .service_storage_binding import stopped_service_storage_owner
    from .storage_locations import _owner_state_directory
    from .windows_security import check_acl

    if not callable(authorized) or authorized() is not True:
        raise PermissionError("Service storage owner authorization required")
    root,_=_owner_state_directory(state)
    control=nullcontext() if owns_control_fence else settings_restore_guard(root,strict_global=True)
    with (exclusive(root),collection_lease(),control,
          stopped_service_storage_owner(root) as owner):
        if not _service_reset_recovery_clear(root):
            raise PermissionError("Service reset recovery pending; resolve it before storage changes")
        exact=owner.binding()
        profiles=_protected_user_profiles()
        def allowed():
            return (_service_reset_recovery_clear(root)
                    and authorized() is True and owner.binding()==exact)
        def acl(path):
            if allowed() is not True:
                raise PermissionError("Service storage owner authorization changed")
            check_acl(path,exact[1])
        if allowed() is not True:
            raise PermissionError("Service storage owner authorization changed")
        yield root,owner,exact,profiles,allowed,acl


from dataclasses import dataclass
from time import monotonic
from threading import Lock


@dataclass(frozen=True,slots=True,repr=False)
class _ReviewedServiceStorage:
    binding: tuple
    owner: object
    previous: object
    manifest: object
    profiles: tuple
    expiry: float
    disclosure: tuple | None = None


class StoppedServiceStorage:
    """Exact private review/copy backend, not a production Manager route."""
    def __init__(self,state,*,authority=_stopped_storage_authority,target_hold=hold_service_target,
                 usage=None,clock=monotonic):
        import shutil
        self.state,self._authority,self._hold=state,authority,target_hold
        self._usage,self._clock=usage or shutil.disk_usage,clock
        self._lock,self._offer=Lock(),None

    @staticmethod
    def _review(registry,expected,kind,target,profiles,allowed,acl,usage):
        from .storage_locations import (capture_closed_backup,capture_closed_collection,
                                       preview_location, _backup_inventory)
        if kind not in ("collection","backup") or allowed() is not True:
            raise PermissionError("Service storage review unavailable")
        from functools import partial
        inventory=partial(service_collection_members if kind=="collection" else service_backup_members,
                          registry.root,check_acl=acl)
        source=expected.collection if kind=="collection" else expected.backup
        acl(source)
        if kind=="collection":
            total=sum(_data_stat((source/name).lstat())[1] for name in inventory(source))
            capture=capture_closed_collection
        else:
            total=sum(f.size for snap in _backup_inventory(source,allowed,
                service_source_inventory=inventory) for f in snap.files)
            capture=capture_closed_backup
        loc=preview_location(kind,expected.collection,expected.backup,target,state_root=registry.root,
                             copy_bytes=total,usage=usage,protected_roots=profiles)
        return capture(loc,quiescent=allowed,service_source_inventory=inventory),inventory

    def preview(self,target,kind,*,operator,authorized):
        from .storage_locations import LocationSelectionStore
        if not operator:
            raise PermissionError("exact Service storage operator required")
        with self._lock:
            self._offer=None
            with self._authority(self.state,authorized) as (state, owner, binding,profiles,allowed,acl):
                registry=LocationSelectionStore(state,owner="service",stopped_service_owner=owner)
                expected=registry.read()
                with self._hold(target,binding[1],allowed) as held:
                    manifest,_=self._review(registry,expected,kind,target,profiles,held,acl,self._usage)
                    if held() is not True or registry.read()!=expected:
                        raise PermissionError("Service storage review changed")
                    offer=_ReviewedServiceStorage(binding,operator,expected,manifest,profiles,self._clock()+120)
                    self._offer=offer
                    return offer

    def apply(self,review,*,operator,approved,authorized):
        from .storage_locations import LocationSelectionStore,stage_closed_backup,stage_closed_collection
        if not SERVICE_STORAGE_SELECTION_ENABLED:
            raise PermissionError("selected Service storage remains unqualified")
        with self._lock:
            offer=self._offer
            if (approved is not True or not operator or offer is None or review is not offer
                    or offer.owner!=operator or offer.expiry<=self._clock()):
                raise PermissionError("exact unexpired Service storage approval required")
            self._offer=None
            with self._authority(self.state,authorized) as (state,owner,binding,profiles,allowed,acl):
                registry=LocationSelectionStore(state,owner="service",stopped_service_owner=owner)
                if binding!=offer.binding or profiles!=offer.profiles or registry.read()!=offer.previous:
                    raise PermissionError("reviewed Service selection changed")
                loc=offer.manifest.location
                with self._hold(loc.target,binding[1],allowed) as held:
                    manifest,inventory=self._review(registry,offer.previous,loc.kind,loc.target,
                                                    profiles,held,acl,self._usage)
                    # Free space can fluctuate; exact authority, roots, capacity,
                    # bytes, filesystem and contents cannot.
                    from dataclasses import replace
                    if replace(manifest,location=replace(manifest.location,target_free=loc.target_free,
                        after_copy_free=loc.after_copy_free))!=offer.manifest or held() is not True:
                        raise PermissionError("reviewed Service inventory changed")
                    collection=loc.kind=="collection"
                    stage=(stage_closed_collection if collection else stage_closed_backup)(manifest,
                        state_root=state,authorized=held,quiescent=held,usage=self._usage,
                        protected_roots=profiles,service_source_inventory=inventory,service_sid=binding[1])
                    select=registry.select_collection if collection else registry.select_backup
                    updated=select(offer.previous,stage,authorized=held,quiescent=held,
                                   usage=self._usage,service_source_inventory=inventory,
                                   verify_destination=lambda dst:_closed_acl_tree(dst,acl))
                    acl(registry._path())
                    if held() is not True or registry.read()!=updated:
                        raise PermissionError("Service location publication not verified")
                    return updated


def _closed_acl_tree(root,acl):
    visited=0
    stack=[(root,True)]
    while stack:
        path,directory=stack.pop()
        if directory:
            _directory(path)
        else:
            _data_stat(path.lstat())
        acl(path)
        visited+=1
        if visited>20000:
            raise ValueError("Service ACL traversal exceeds verified bounds")
        if directory:
            for child in path.iterdir():
                if visited+len(stack)>=20000:
                    raise ValueError("Service ACL traversal exceeds verified bounds")
                import stat
                stack.append((child,stat.S_ISDIR(child.lstat().st_mode)))


def service_backup_binding(storage_owner):
    """Derive a distinct point scope from an independently verified storage binding."""
    from hashlib import sha256
    import json
    if (type(storage_owner) is not tuple or len(storage_owner)!=3 or storage_owner[0]!="service"
            or type(storage_owner[1]) is not str or not storage_owner[1]
            or type(storage_owner[2]) is not tuple or not storage_owner[2]
            or any(type(pair) is not tuple or len(pair)!=2
                   or any(type(value) is not int or value<0 for value in pair)
                   for pair in storage_owner[2])):
        raise PermissionError("unverified Service backup owner")
    return "service-v1:"+sha256(json.dumps(storage_owner,separators=(",",":")).encode()).hexdigest()


def valid_service_backup_binding(value):
    return type(value) is str and bool(re.fullmatch(r"service-v1:[0-9a-f]{64}",value))


@contextmanager
def _stopped_restore_authority(state, authorized):
    from .control_ledger import cross_session_mutex
    # Keep the actual strict global mutex for the complete stopped restore;
    # the operation ledger's own reentrant transaction acquires the same
    # mutex. A local-session fallback cannot substitute for this guard.
    with _stopped_storage_authority(state,authorized,owns_control_fence=True) as proof:
        with cross_session_mutex(proof[0],strict_global=True):
            if proof[4]() is not True:
                raise PermissionError("Service storage owner authorization changed or reset recovery pending")
            yield proof


class StoppedServicePointRestore:
    """Owner-bound point restore through the shared durable pointer transaction."""
    def __init__(self,state,*,authority=_stopped_restore_authority,target_hold=hold_service_target,
                 usage=None,clock=monotonic):
        import shutil
        self.state,self._authority,self._hold=state,authority,target_hold
        self._usage,self._clock=usage or shutil.disk_usage,clock
        self._lock,self._offer=Lock(),None

    def _review(self,registry,selected,target,at,binding,profiles,allowed,acl):
        from .desktop_restore_review import review_restore_point
        from .observation_restore_pointer import _observation,preview_observation_restore
        from .storage_locations import preview_location
        if selected.revision<1 or selected.binding!=binding:
            raise PermissionError("exact selected Service storage required")
        acl(selected.collection)
        acl(selected.backup)
        summary,point=review_restore_point(registry.read,at,authorized=allowed,service_owner=binding,internal=True)
        if point is None or summary["activation_available"] is not True:
            raise PermissionError("no complete point with current Service owner")
        _closed_acl_tree(selected.backup/point[0],acl)
        collection=service_collection_members(registry.root,selected.collection,check_acl=acl)
        preserved=tuple(name for name in collection if not _observation(name))
        expected=(sum(f.size for f in point[2] if _observation(f.name))
                  +sum(_data_stat((selected.collection/name).lstat())[1] for name in preserved))
        location=preview_location("collection",selected.collection,selected.backup,target,
            state_root=registry.root,copy_bytes=expected,usage=self._usage,protected_roots=profiles)
        exact=preview_observation_restore(location,point[0],selected,quiescent=allowed,
                                          service_owner=binding,service_state=registry.root,service_acl=acl)
        if (exact.snapshot.identity!=point[1][0]
                or exact.snapshot.files!=tuple(sorted(point[2],key=lambda f:f.name))):
            raise PermissionError("reviewed Service restore point changed")
        history=summary["candidate"]
        projection=history.get("historical_projection")
        disclosure=(history["created_at"],history["investigation_history"],
                    None if projection is None else projection["incidents"],
                    None if projection is None else projection["terminal_jobs"],
                    any(f.name=="hourly-rf-v2.db" for f in point[2]),exact.fixed_source)
        return exact,disclosure

    def preview(self,target,at,*,operator,authorized):
        from .storage_locations import LocationSelectionStore
        if not operator:
            raise PermissionError("exact Service restore operator required")
        with self._lock:
            self._offer=None
            with self._authority(self.state,authorized) as (state,owner,binding,profiles,allowed,acl):
                registry=LocationSelectionStore(state,owner="service",stopped_service_owner=owner)
                current=registry.read()
                with self._hold(target,binding[1],allowed) as held:
                    exact,disclosure=self._review(registry,current,target,at,binding,profiles,held,acl)
                offer=_ReviewedServiceStorage(binding,operator,current,exact,profiles,self._clock()+120,disclosure)
                self._offer=offer,at
                return offer

    def apply(self,review,*,operator,approved,authorized):
        from .observation_restore_pointer import apply_observation_restore
        from .storage_locations import LocationSelectionStore
        if not SERVICE_STORAGE_SELECTION_ENABLED or not SERVICE_STORAGE_RESTORE_ENABLED:
            raise PermissionError("selected Service restoration remains unqualified")
        with self._lock:
            if self._offer is None:
                raise PermissionError("Service restore review no longer applies")
            offer,at=self._offer
            if (approved is not True or not operator or review is not offer
                    or offer.owner!=operator or offer.expiry<=self._clock()):
                raise PermissionError("exact Service restore approval required")
            if offer.manifest.fixed_source and not SERVICE_STORAGE_FIXED_RESTORE_ENABLED:
                raise PermissionError("fixed collection Service restore remains unqualified")
            self._offer=None
            with self._authority(self.state,authorized) as (state,owner,binding,profiles,allowed,acl):
                registry=LocationSelectionStore(state,owner="service",stopped_service_owner=owner)
                if binding!=offer.binding or profiles!=offer.profiles or registry.read()!=offer.previous:
                    raise PermissionError("reviewed Service restore authority changed")
                loc=offer.manifest.location
                with self._hold(loc.target,binding[1],allowed) as held:
                    exact,disclosure=self._review(registry,offer.previous,loc.target,at,binding,profiles,held,acl)
                    from dataclasses import replace
                    if (replace(exact,location=replace(exact.location,target_free=loc.target_free,
                        after_copy_free=loc.after_copy_free))!=offer.manifest or disclosure!=offer.disclosure
                            or held() is not True):
                        raise PermissionError("reviewed Service restore inventory changed")
                    result=apply_observation_restore(registry,exact,authorized=lambda approved:
                        approved is exact and held() is True,quiescent=held,usage=self._usage,
                        protected_roots=profiles,verify_destination=lambda dst:_closed_acl_tree(dst,acl))
                    acl(registry._path())
                    if held() is not True or registry.read()!=result:
                        raise PermissionError("Service restore publication not verified")
                    return result

@dataclass(frozen=True,slots=True,repr=False)
class _ReviewedServiceRollback:
    binding: tuple
    owner: str
    retained: object
    current_members: tuple
    original_members: tuple
    profiles: tuple
    expiry: float


class StoppedServiceOriginalRestore:
    """Explicit no-copy reactivation of a verified retained external source."""
    def __init__(self,state,*,authority=_stopped_restore_authority,usage=None,clock=monotonic):
        import shutil
        self.state,self._authority=state,authority
        self._usage,self._clock=usage or shutil.disk_usage,clock
        self._lock,self._offer=Lock(),None

    def _review(self,registry,profiles,allowed,acl):
        from .observation_restore_pointer import inspect_retained_observation,_review_retained_equivalence
        retained=inspect_retained_observation(registry,quiescent=allowed,usage=self._usage,protected_roots=profiles)
        # Verify both independent roots and all closed app-owned members.
        for root in (retained.current.collection,retained.original):
            acl(root.parent);_closed_acl_tree(root,acl)
        current,original=_review_retained_equivalence(retained,allowed,service=True)
        if allowed() is not True:
            raise PermissionError("Service rollback authority changed")
        return retained,current,original

    def preview(self,*,operator,authorized):
        from .storage_locations import LocationSelectionStore
        if not operator:raise PermissionError("exact Service rollback operator required")
        with self._lock:
            self._offer=None
            with self._authority(self.state,authorized) as (state,owner,binding,profiles,allowed,acl):
                registry=LocationSelectionStore(state,owner="service",stopped_service_owner=owner)
                retained,current,original=self._review(registry,profiles,allowed,acl)
                offer=_ReviewedServiceRollback(binding,operator,retained,current,original,profiles,self._clock()+120)
                self._offer=offer
                return offer

    def apply(self,review,*,operator,approved,authorized):
        from .observation_restore_pointer import reactivate_retained_observation
        from .storage_locations import LocationSelectionStore
        if not (SERVICE_STORAGE_SELECTION_ENABLED and SERVICE_STORAGE_RESTORE_ENABLED
                and SERVICE_STORAGE_ROLLBACK_ENABLED):
            raise PermissionError("Service original reactivation remains unqualified")
        with self._lock:
            offer=self._offer
            if (approved is not True or offer is None or review is not offer
                    or offer.owner!=operator or offer.expiry<=self._clock()):
                raise PermissionError("exact unexpired Service rollback approval required")
            self._offer=None
            with self._authority(self.state,authorized) as (state,owner,binding,profiles,allowed,acl):
                registry=LocationSelectionStore(state,owner="service",stopped_service_owner=owner)
                if binding!=offer.binding or profiles!=offer.profiles:
                    raise PermissionError("reviewed Service rollback authority changed")
                exact=self._review(registry,profiles,allowed,acl)
                if exact!=(offer.retained,offer.current_members,offer.original_members):
                    raise PermissionError("reviewed Service rollback evidence changed")
                updated=reactivate_retained_observation(registry,offer.retained,
                    authorized=lambda token:token is offer.retained and allowed() is True,
                    quiescent=allowed,usage=self._usage,protected_roots=profiles)
                acl(registry._path())
                if registry.read()!=updated or allowed() is not True:
                    raise PermissionError("Service original reactivation not verified")
                return updated
