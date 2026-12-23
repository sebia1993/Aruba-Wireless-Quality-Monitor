"""Fail-closed Windows identity and conservative protected-directory checks.

The installer does not change ACLs or grant Log on as a service. The operator
must provision a dedicated non-admin account and protected directories.
"""
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass, field
from hashlib import sha256
from itertools import islice
import os
from pathlib import Path, PureWindowsPath
import re


def account_sid(name):
    import win32security
    if name.startswith(".\\"):
        # SCM can return a local service identity as .\user. LookupAccountName
        # requires the local computer name in place of the dot.
        import win32api
        name = win32api.GetComputerName() + name[1:]
    sid,_,kind=win32security.LookupAccountName(None,name)
    # SID type User = 1; reject group and built-in service accounts.
    value=win32security.ConvertSidToStringSid(sid)
    if kind!=1 or value in {"S-1-5-18","S-1-5-19","S-1-5-20"}:
        raise ValueError("dedicated user account required")
    return value

def current_sid():
    import win32api,win32con,win32security
    token=win32security.OpenProcessToken(win32api.GetCurrentProcess(),win32con.TOKEN_QUERY)
    try:return win32security.ConvertSidToStringSid(win32security.GetTokenInformation(token,win32security.TokenUser)[0])
    finally:token.Close()

def check_identity(account):
    expected=account_sid(account)
    if current_sid()!=expected:raise ValueError("run under designated service identity")
    import win32security
    admin=win32security.ConvertStringSidToSid("S-1-5-32-544")
    if win32security.CheckTokenMembership(None,admin):raise ValueError("service identity must not run as administrator")
    return expected

def check_acl(path,account):
    """Reject broad or unfamiliar grants, null DACLs and unexpected owners.

    Conservative check, not a complete Windows effective-permissions proof.
    Inherited ACEs must be limited to the approved owner/service/admin principals.
    """
    import win32security
    allowed={account,"S-1-5-18","S-1-5-32-544"}
    sd=win32security.GetNamedSecurityInfo(str(path),win32security.SE_FILE_OBJECT,
        win32security.OWNER_SECURITY_INFORMATION|win32security.DACL_SECURITY_INFORMATION)
    owner=win32security.ConvertSidToStringSid(sd.GetSecurityDescriptorOwner())
    if owner not in allowed:raise ValueError("unexpected protected path owner")
    dacl=sd.GetSecurityDescriptorDacl()
    if dacl is None:raise ValueError("null DACL")
    for i in range(dacl.GetAceCount()):
        ace=dacl.GetAce(i)
        typ,flags=ace[0]
        if len(ace)!=3 or typ not in (0,1):raise ValueError("unverified ACL entry")
        sid=win32security.ConvertSidToStringSid(ace[2])
        if typ==0 and sid not in allowed and not (sid=="S-1-3-0" and flags&8):
            raise ValueError("unexpected ACL grant")

def check_layout(cfg,require_credentials=True):
    from .service_config import safe_path
    sid=account_sid(cfg.account)
    paths=[cfg.root,safe_path(cfg.root,"config"),safe_path(cfg.root,"secrets"),
           safe_path(cfg.root,"config/service.json"),cfg.known_hosts]
    for p in ("data","backup","logs"):
        path=safe_path(cfg.root,p)
        if not path.is_dir():raise ValueError("protected data/backup/logs directories must exist")
        paths.append(path)
    for target in cfg.targets:
        paths.append(target.credential.parent)
        if require_credentials or target.credential.exists():paths.append(target.credential)
    # Reject old files with explicit broad grants as well as directories.
    stack=[safe_path(cfg.root,name) for name in ("config","secrets","data","backup","logs")]
    checked=set(paths)
    count=0
    while stack:
        folder=stack.pop()
        for child in folder.iterdir():
            p=safe_path(cfg.root,child.relative_to(cfg.root).as_posix())
            checked.add(p);count+=1
            if count>20000:raise ValueError("protected layout exceeds preflight bound")
            if p.is_dir():stack.append(p)
    for p in checked:check_acl(p,sid)
    return sid


def check_program_acl(path, *, trust_current_owner=True):
    """Conservative administrator-owned executable tree check.

    Read/execute grants are permitted to other principals; grants of write,
    ownership or deletion rights are not. This is not a full Windows effective
    permissions evaluator. Unknown ACE types are rejected.
    """
    import win32security
    sd=win32security.GetNamedSecurityInfo(str(path),win32security.SE_FILE_OBJECT,
        win32security.OWNER_SECURITY_INFORMATION|win32security.DACL_SECURITY_INFORMATION)
    trusted={"S-1-5-18","S-1-5-32-544"}
    if trust_current_owner:
        trusted.add(current_sid())
    try:
        sid,_,_=win32security.LookupAccountName(None,"NT SERVICE\\TrustedInstaller")
        trusted.add(win32security.ConvertSidToStringSid(sid))
    except Exception:
        # Do not trust an unknown owner on a host without this principal.
        pass
    if win32security.ConvertSidToStringSid(sd.GetSecurityDescriptorOwner()) not in trusted:
        raise ValueError("unexpected program owner")
    dacl=sd.GetSecurityDescriptorDacl()
    if dacl is None:raise ValueError("null program DACL")
    # FILE_WRITE_DATA/APPEND_DATA/WRITE_EA/DELETE_CHILD/WRITE_ATTRIBUTES,
    # DELETE/WRITE_DAC/WRITE_OWNER/GENERIC_WRITE/GENERIC_ALL/MAXIMUM_ALLOWED.
    write_mask=0x2|0x4|0x10|0x40|0x100|0x10000|0x40000|0x80000|0x40000000|0x10000000|0x02000000
    for i in range(dacl.GetAceCount()):
        ace=dacl.GetAce(i)
        if len(ace)!=3 or ace[0][0] not in (0,1):raise ValueError("unverified program ACL entry")
        typ,flags=ace[0]
        principal=win32security.ConvertSidToStringSid(ace[2])
        if typ==0 and ace[1]&write_mask and principal not in trusted:
            if principal=="S-1-3-0" and flags&8:continue
            raise ValueError("unexpected program write grant")


def check_reset_stage_handle_acl(handle, owner_sid, *, require_protected=True):
    """Verify reset stage security on the held object rather than its pathname.

    Caller must hold the directory and candidate handles against replacement
    and mutation, prove native file identity, and establish the expected owner
    SID from the authorized reset scope. This is one predicate, not Windows
    reset support; it never changes the ACL or authorizes destructive action.
    """
    import win32security as security

    if type(owner_sid) is not str or not owner_sid or type(require_protected) is not bool:
        raise ValueError("unverified reset stage owner")
    sd = security.GetSecurityInfo(handle, security.SE_FILE_OBJECT,
        security.OWNER_SECURITY_INFORMATION | security.DACL_SECURITY_INFORMATION)
    if security.ConvertSidToStringSid(sd.GetSecurityDescriptorOwner()) != owner_sid:
        raise ValueError("unexpected reset stage owner")
    if require_protected and not sd.GetSecurityDescriptorControl()[0] & security.SE_DACL_PROTECTED:
        raise ValueError("reset stage DACL must be protected")
    acl = sd.GetSecurityDescriptorDacl()
    if acl is None:
        raise ValueError("null reset stage DACL")
    allowed = {owner_sid, "S-1-5-18", "S-1-5-32-544"}
    for index in range(acl.GetAceCount()):
        ace = acl.GetAce(index)
        if (not isinstance(ace, tuple) or len(ace) != 3
                or not isinstance(ace[0], tuple) or len(ace[0]) != 2
                or ace[0][0] not in (0, 1)):
            raise ValueError("unverified reset stage ACL entry")
        if ace[0][0] == 0:
            principal=security.ConvertSidToStringSid(ace[2])
            if principal in allowed:
                continue
            # CPython's private mkdir(0700) on Windows creates inheritable
            # OWNER RIGHTS, SYSTEM and Administrators entries. OWNER RIGHTS
            # denotes the exact owner we already verified above, not another
            # user or group. NTFS can retain the same ACE without its
            # inherited flag after the original enters protected custody
            # (observed under the actual disposable standard user).
            # Admit only those two existing-file forms. Protected staging
            # directories and evidence still require explicit known grants.
            if (not require_protected and principal=="S-1-3-4"
                    and ace[0][1] in (0,0x10)):
                continue
            error=ValueError("unexpected reset stage ACL grant")
            kind={"S-1-3-4":"owner_rights","S-1-3-0":"creator_owner","S-1-1-0":"everyone",
                  "S-1-5-32-545":"builtin_users","S-1-5-11":"authenticated_users",
                  "S-1-15-2-1":"application_packages"}.get(principal,"other")
            error.reset_acl_kind=kind
            flags=ace[0][1]
            error.reset_acl_flags=flags if type(flags) is int and 0<=flags<=255 else None
            error.reset_acl_scope="protected" if require_protected else "existing"
            raise error



@dataclass(frozen=True, slots=True)
class ResetStageObject:
    handle: object = field(repr=False)
    identity: tuple[int, int] = field(repr=False)
    size: int
    modified: object = field(repr=False)


@contextmanager
def hold_reset_stage_object(path, owner_sid, *, directory, volume):
    """Read native identity and ACL from one handle, without moving any files.

    This is not a path-authorization API. A caller must prove the approved
    local volume, hold/verify every ancestor, handle reparse points in all
    ancestors, and retain these handles throughout any validated operation.
    The helper only holds the final object and rejects final-component links.
    """
    if not isinstance(owner_sid,str) or not owner_sid:
        raise ValueError("unverified reset stage owner")
    with _hold_reset_handle(path,directory=directory,volume=volume,acl_owner=owner_sid) as found:
        yield found


@contextmanager
def _hold_reset_handle(path, *, directory, volume, acl_owner, move=None, read_content=False):
    from ntsecuritycon import DELETE, FILE_LIST_DIRECTORY, FILE_READ_ATTRIBUTES, FILE_READ_DATA, FILE_TRAVERSE
    import win32con as const
    import win32file as files

    path = path if isinstance(path,PureWindowsPath) else Path(path)
    if (not path.is_absolute() or ".." in path.parts or type(directory) is not bool
            or type(volume) is not int or not 0 <= volume < 2**32):
        raise ValueError("unverified reset staging path or volume")
    flags = files.FILE_FLAG_OPEN_REPARSE_POINT
    if directory:
        flags |= const.FILE_FLAG_BACKUP_SEMANTICS
    # Metadata-only opens do not enter Windows share bookkeeping and would
    # not prevent renaming an ancestor or a metadata-only observed file.
    # Use only a share-participating read and attributes when ACL verification
    # is not requested; retain the exact same HANDLE for identity checking.
    pin_read = FILE_LIST_DIRECTORY if directory else FILE_READ_DATA
    access = ((const.GENERIC_READ | const.READ_CONTROL) if acl_owner is not None
              else FILE_READ_ATTRIBUTES | pin_read)
    if read_content and not directory:
        access |= const.GENERIC_READ
    share = const.FILE_SHARE_READ
    if move == "source" and not directory:
        access |= const.GENERIC_READ | DELETE
    elif move == "dispose-directory" and directory and acl_owner is not None:
        access |= DELETE
    elif move == "destination" and directory:
        access |= FILE_TRAVERSE
        # The NTFS target insertion opens the held directory for a write.
        # Permit that directory share only; no FILE_SHARE_DELETE, and the
        # source file still refuses write sharing. The target neither acquires
        # nor shares DELETE.
        share |= const.FILE_SHARE_WRITE
    elif move is not None:
        raise ValueError("invalid reset move access")
    handle = files.CreateFile(str(path), access, share, None,
                              const.OPEN_EXISTING, flags, None)
    try:
        found = _reset_handle_metadata(handle, directory=directory, volume=volume)
        if acl_owner is not None:
            try:
                check_reset_stage_handle_acl(handle, acl_owner, require_protected=directory)
            except ValueError as exc:
                if getattr(exc,"reset_acl_kind",None) is not None:
                    import re
                    internal=r"\.awqm-reset-full-originals-[0-9a-f]{32}"
                    if re.fullmatch(internal,path.parent.name):
                        region="held_file"
                    elif re.fullmatch(internal,path.name):
                        region="held_dir"
                    elif path.name.startswith(".awqm-reset-"):
                        region="proof"
                    else:
                        region="live"
                    exc.reset_acl_location=region
                raise
        yield found
    finally:
        handle.Close()


@contextmanager
def _hold_reset_move_endpoint(path, *, expected_identity, directory, owner_sid):
    """Open an exact move endpoint while the caller holds its approved ancestors.

    A file receives DELETE access, a directory traversal in addition to its
    verification rights. Only the destination directory shares writes for
    native insertion; neither endpoint shares deletion. This helper does
    not prove the scope, grant consent, or move a file.
    """
    if (type(directory) is not bool or type(expected_identity) is not tuple
            or len(expected_identity) != 2
            or any(type(value) is not int for value in expected_identity)
            or not 0 <= expected_identity[0] < 2**32
            or not 0 < expected_identity[1] < 2**64
            or (owner_sid is not None and (type(owner_sid) is not str or not owner_sid))):
        raise ValueError("invalid reset move endpoint proof")
    with _hold_reset_handle(path, directory=directory, volume=expected_identity[0],
                            acl_owner=owner_sid, move="destination" if directory else "source") as found:
        if found.identity != expected_identity:
            raise ValueError("reset move endpoint identity changed")
        yield found


def _reset_handle_metadata(handle, *, directory, volume):
    import win32con as const
    import win32file as files

    info = files.GetFileInformationByHandle(handle)
    if len(info) != 10:
        raise ValueError("unverified reset stage handle information")
    attrs, _, _, modified, serial, size_hi, size_lo, links, index_hi, index_lo = info
    unsigned = (attrs, serial, size_hi, size_lo, links, index_hi, index_lo)
    if any(type(n) is not int or not 0 <= n < 2**32 for n in unsigned):
        raise ValueError("unverified reset stage identity fields")
    forbidden = (const.FILE_ATTRIBUTE_REPARSE_POINT | const.FILE_ATTRIBUTE_DEVICE
                 | const.FILE_ATTRIBUTE_OFFLINE)
    if (attrs & forbidden or bool(attrs & const.FILE_ATTRIBUTE_DIRECTORY) != directory
            or serial != volume or not (index_hi or index_lo)
            or (not directory and links != 1)):
        raise ValueError("unexpected reset stage object")
    return ResetStageObject(handle, (serial, (index_hi << 32) | index_lo),
                            (size_hi << 32) | size_lo, modified)



@dataclass(frozen=True, slots=True, repr=False)
class ResetStageChain:
    root: ResetStageObject
    stage: ResetStageObject


@contextmanager
def _hold_approved_reset_root(approved_root, *, inserting_child=False, acl_owner=None):
    """Hold every directory to the pre-authorized fixed NTFS root."""
    import win32api
    import win32con
    import win32file

    root = PureWindowsPath(approved_root)
    if (not re.fullmatch(r"[A-Za-z]:\\",root.anchor)
            or not 3<=len(root.parts)<=32):
        raise ValueError("invalid Windows reset staging path")
    for part in root.parts[1:]:
        base = part.partition(".")[0].upper()
        if (part in (".","..") or part[-1] in (" ",".")
                or any(c in '<>:"|?*' or ord(c)<32 for c in part)
                or re.fullmatch(r"(?:CON|PRN|AUX|NUL|COM[1-9¹²³]|LPT[1-9¹²³])",base)):
            raise ValueError("ambiguous Windows reset staging path")
    if win32file.GetDriveType(root.anchor) != win32con.DRIVE_FIXED:
        raise ValueError("reset staging requires an approved fixed drive")
    volume = win32api.GetVolumeInformation(root.anchor)
    if len(volume) != 5 or type(volume[1]) is not int or volume[4] != "NTFS":
        raise ValueError("reset staging requires verified NTFS volume information")
    serial = volume[1] & 0xFFFFFFFF
    with ExitStack() as held:
        for ancestor in reversed(root.parents):
            held.enter_context(_hold_reset_handle(ancestor,directory=True,volume=serial,acl_owner=None))
        root_object = held.enter_context(_hold_reset_handle(root,directory=True,volume=serial,acl_owner=acl_owner,
            move="destination" if inserting_child else None))
        yield root, root_object


@contextmanager
def hold_reset_stage_chain(approved_root, stage_name, owner_sid):
    """Hold protected staging beneath the exact approved Windows reset root."""
    if (type(stage_name) is not str or not re.fullmatch(r"\.awqm-reset-stage-[0-9a-f]{32}",stage_name)
            or type(owner_sid) is not str or not owner_sid):
        raise ValueError("invalid Windows reset staging path")
    with _hold_approved_reset_root(approved_root) as (root, root_object):
        with _hold_reset_handle(root/stage_name,directory=True,volume=root_object.identity[0],
                                acl_owner=owner_sid) as stage_object:
            if root_object.identity == stage_object.identity:
                raise ValueError("reset stage cannot alias approved root")
            yield ResetStageChain(root_object,stage_object)


@contextmanager
def hold_windows_mixed_recovery_dirs(approved_root, intent_id, owner_sid, *,
                                     root_identity, stage_identity, holding_identity,
                                     data_identity=None, inserting_child=False):
    """Hold the exact NTFS directory topology of a reviewed Desktop recovery.

    Only bound directories are opened: root, intent's stage and holding,
    optionally the single supported live data subdirectory. The caller must
    hold quiescence and validate the prior journal; this makes no mutations.
    """
    from .data_reset_fence import RecoveryRequired

    root = PureWindowsPath(approved_root)
    identities = (root_identity,stage_identity,holding_identity)
    if data_identity is not None:
        identities += (data_identity,)
    if (tuple(part.casefold() for part in root.parts[-2:]) != ("awqm","desktop")
            or type(intent_id) is not str or not re.fullmatch(r"[0-9a-f]{32}",intent_id)
            or type(owner_sid) is not str
            or not re.fullmatch(r"S-1-(?:[0-9]{1,14}-){1,14}[0-9]{1,10}",owner_sid)
            or any(type(item) is not tuple or len(item)!=2
                   or any(type(n) is not int for n in item)
                   or not 0<=item[0]<2**32 or not 0<item[1]<2**64 for item in identities)
            or any(item[0]!=root_identity[0] for item in identities)
            or len(set(identities)) != len(identities)):
        raise RecoveryRequired()
    try:
        with ExitStack() as stack:
            if type(inserting_child) is not bool:
                raise RecoveryRequired()
            root, approved = stack.enter_context(_hold_approved_reset_root(root, **({"inserting_child":True} if inserting_child else {})))
            if approved.identity != root_identity:
                raise RecoveryRequired()
            entries = ((root/(".awqm-reset-stage-" + intent_id),stage_identity,owner_sid),
                       (root/(".awqm-reset-originals-" + intent_id),holding_identity,owner_sid))
            if data_identity is not None:
                entries += ((root/"data",data_identity,None),)
            held = [approved]
            for path, expected, owner in entries:
                obj = stack.enter_context(_hold_reset_handle(
                    path,directory=True,volume=root_identity[0],acl_owner=owner,
                    **({"move":"destination"} if inserting_child else {})))
                if obj.identity != expected:
                    raise RecoveryRequired()
                held.append(obj)
            yield tuple(held)
    except (OSError,ValueError):
        raise RecoveryRequired() from None
    except Exception as exc:
        if type(getattr(exc,"winerror",None)) is not int:
            raise
        raise RecoveryRequired() from None


def _reset_evidence_limit(leaf):
    from .uninstall_scope import RESET_MARKER
    if type(leaf) is not str:
        raise ValueError("invalid native reset evidence name")
    if leaf==RESET_MARKER or re.fullmatch(r"\.awqm-reset-(?:transfer|history-custody|full-custody|terminal|backup-arm|service-seal|service-terminal)-[0-9a-f]{32}",leaf):
        return 4096
    if re.fullmatch(r"\.awqm-reset-service-closeout-[0-9a-f]{32}",leaf):
        return 24*1024*1024
    if re.fullmatch(r"\.awqm-reset-service-(?:transaction|transfer)-[0-9a-f]{32}",leaf):
        return 8*1024*1024
    if re.fullmatch(r"\.awqm-reset-backup-seal-[0-9a-f]{32}",leaf):
        from .windows_reset_backup_seal import MAX_SEAL_BYTES
        return MAX_SEAL_BYTES
    if re.fullmatch(r"\.awqm-reset-original-plan-[0-9a-f]{32}",leaf):
        from .windows_reset_plan import MAX_PLAN_BYTES
        return MAX_PLAN_BYTES
    if re.fullmatch(r"\.awqm-reset-closeout-[0-9a-f]{32}",leaf):
        from .windows_reset_terminal import _CLOSEOUT_MAX
        return _CLOSEOUT_MAX
    if re.fullmatch(r"\.awqm-reset-(?:history|full)-purge-[0-9a-f]{32}",leaf):
        return 4*1024*1024
    raise ValueError("invalid native reset evidence name")


@contextmanager
def _hold_windows_reset_evidence(approved_root, leaf, expected_root, owner_sid, *,
                                 inserting_child=False, include_identity=False,
                                 delete_access=False):
    """Keep one caller-selected private journal file immutable during inspection."""
    import win32file

    limit = _reset_evidence_limit(leaf)
    if (type(expected_root) is not tuple or len(expected_root) != 2
            or any(type(value) is not int for value in expected_root)
            or not 0 <= expected_root[0] < 2**32 or not 0 < expected_root[1] < 2**64
            or type(owner_sid) is not str or not owner_sid):
        raise ValueError("unverified native reset evidence root")
    with _hold_approved_reset_root(approved_root, **({"inserting_child":True} if inserting_child else {})) as (root, root_object):
        if root_object.identity != expected_root:
            raise ValueError("native reset evidence root changed")
        with _hold_reset_handle(root/leaf,directory=False,volume=expected_root[0],
                               acl_owner=owner_sid,**({"move":"source"} if delete_access else {})) as marker:
            check_reset_stage_handle_acl(marker.handle,owner_sid,require_protected=True)
            if not 0 < marker.size <= limit or marker.identity == root_object.identity:
                raise ValueError("invalid reset evidence size or identity")
            result, data = win32file.ReadFile(marker.handle,marker.size)
            if result != 0 or type(data) is not bytes or len(data) != marker.size:
                raise ValueError("incomplete reset evidence read")
            if (include_identity or delete_access) and _reset_handle_metadata(marker.handle,directory=False,volume=expected_root[0])!=marker:
                raise ValueError("reset evidence changed during read")
            yield (marker,data) if delete_access else ((marker.identity,data) if include_identity else data)


def read_held_windows_reset_marker(approved_root, expected_root, owner_sid):
    """Read bytes for the strict startup marker decoder; make no changes."""
    from .uninstall_scope import RESET_MARKER

    with _hold_windows_reset_evidence(approved_root,RESET_MARKER,expected_root,owner_sid) as data:
        return data


@contextmanager
def hold_windows_reset_transfer_manifest(approved_root, intent_id, expected_root, owner_sid, *, inserting_child=False):
    """Hold the one manifest assigned to the current Desktop reset intent."""
    if (type(intent_id) is not str or not re.fullmatch(r"[0-9a-f]{32}",intent_id)
            or type(owner_sid) is not str
            or not re.fullmatch(r"S-1-(?:[0-9]{1,14}-){1,14}[0-9]{1,10}",owner_sid)
            or tuple(p.casefold() for p in PureWindowsPath(approved_root).parts[-2:])!=("awqm","desktop")):
        raise ValueError("unverified native transfer manifest")
    with _hold_windows_reset_evidence(approved_root,".awqm-reset-transfer-"+intent_id,
                                     expected_root,owner_sid,**({"inserting_child":True} if inserting_child else {})) as data:
        yield data


def _write_held_desktop_reset_evidence(approved_root, leaf, expected_root, owner_sid, data, *, authorized):
    """Desktop-only authority wrapper for the shared native evidence writer."""
    if (tuple(part.casefold() for part in PureWindowsPath(approved_root).parts[-2:]) != ("awqm","desktop")
            or (type(leaf) is str and leaf.startswith(".awqm-reset-service-"))):
        raise ValueError("unverified Desktop reset scope")
    return _write_private_reset_evidence(approved_root,leaf,expected_root,owner_sid,data,authorized=authorized)


def _write_private_reset_evidence(approved_root, leaf, expected_root, owner_sid, data, *, authorized):
    """Shared low-level CREATE_NEW, ACL, flush and exact native readback.

    Caller must establish the protected scope and exact expected root. It
    never overwrites, moves or deletes data. No route calls this directly.
    """
    import pywintypes
    import win32con
    import win32file
    import win32security
    from .uninstall_scope import RESET_MARKER

    path = PureWindowsPath(approved_root)
    limit = _reset_evidence_limit(leaf)
    if (type(expected_root) is not tuple or len(expected_root) != 2
            or any(type(value) is not int for value in expected_root)
            or not 0 <= expected_root[0] < 2**32 or not 0 < expected_root[1] < 2**64
            or type(owner_sid) is not str or not re.fullmatch(r"S-1-(?:[0-9]{1,14}-){1,14}[0-9]{1,10}",owner_sid)
            or type(data) is not bytes or not 0 < len(data) <= limit
            or not callable(authorized) or authorized() is not True
            or current_sid() != owner_sid):
        raise ValueError("unverified Windows reset marker intent")
    security = pywintypes.SECURITY_ATTRIBUTES()
    security.bInheritHandle = False
    security.SECURITY_DESCRIPTOR = win32security.ConvertStringSecurityDescriptorToSecurityDescriptor(
        f"O:{owner_sid}D:P(A;;FA;;;{owner_sid})(A;;FA;;;SY)(A;;FA;;;BA)",win32security.SDDL_REVISION_1)
    access = win32con.GENERIC_READ | win32con.GENERIC_WRITE | win32con.READ_CONTROL
    flags = win32con.FILE_ATTRIBUTE_NORMAL | win32con.FILE_FLAG_WRITE_THROUGH | win32file.FILE_FLAG_OPEN_REPARSE_POINT
    with _hold_approved_reset_root(path,inserting_child=True) as (root,held):
        if held.identity != expected_root or authorized() is not True:
            raise ValueError("native reset marker root or authorization changed")
        handle = win32file.CreateFile(str(root/leaf),access,0,security,win32con.CREATE_NEW,flags,None)
        try:
            initial = _reset_handle_metadata(handle,directory=False,volume=expected_root[0])
            check_reset_stage_handle_acl(handle,owner_sid,require_protected=True)
            if initial.size != 0 or initial.identity == held.identity:
                raise ValueError("invalid new reset marker")
            result, written = win32file.WriteFile(handle,data)
            if result != 0 or written != len(data):
                raise ValueError("incomplete reset marker write")
            win32file.FlushFileBuffers(handle)
            win32file.SetFilePointer(handle,0,win32con.FILE_BEGIN)
            result, readback = win32file.ReadFile(handle,len(data))
            final = _reset_handle_metadata(handle,directory=False,volume=expected_root[0])
            if (result != 0 or readback != data or final.identity != initial.identity
                    or final.size != len(data)):
                raise ValueError("reset marker readback changed")
            return final.identity
        finally:
            handle.Close()



def _write_held_desktop_reset_marker(approved_root, expected_root, owner_sid, data, *, authorized):
    from .uninstall_scope import RESET_MARKER
    return _write_held_desktop_reset_evidence(approved_root,RESET_MARKER,expected_root,owner_sid,data,
                                               authorized=authorized)


def write_held_windows_reset_transfer_manifest(approved_root, intent_id, expected_root, owner_sid, data, *, authorized):
    """Write the current intent's private transfer proof once, without replacement.

    The calling recovery guard must independently validate the marker, initial
    file receipts and owner consent. This primitive never authorizes transfer.
    """
    if type(intent_id) is not str or not re.fullmatch(r"[0-9a-f]{32}",intent_id):
        raise ValueError("unverified native transfer manifest")
    return _write_held_desktop_reset_evidence(approved_root,".awqm-reset-transfer-"+intent_id,
                                               expected_root,owner_sid,data,authorized=authorized)

@contextmanager
def hold_windows_history_purge_proof(approved_root,intent_id,expected_root,owner_sid,*,inserting_child=False):
    """Read only the private history proof fixed to one exact reset intent."""
    if (type(intent_id) is not str or not re.fullmatch(r"[a-f0-9]{32}",intent_id)
            or type(owner_sid) is not str
            or not re.fullmatch(r"S-1-(?:[0-9]{1,14}-){1,14}[0-9]{1,10}",owner_sid)
            or tuple(p.casefold() for p in PureWindowsPath(approved_root).parts[-2:])!=("awqm","desktop")):
        raise ValueError("unverified native history proof")
    with _hold_windows_reset_evidence(approved_root,".awqm-reset-history-purge-"+intent_id,
                                      expected_root,owner_sid,inserting_child=inserting_child) as payload:
        yield payload


def write_held_windows_history_purge_proof(approved_root,intent_id,expected_root,owner_sid,data,*,authorized):
    """Create a private native evidence file once, not permission to purge."""
    if type(intent_id) is not str or not re.fullmatch(r"[a-f0-9]{32}",intent_id):
        raise ValueError("unverified native history proof")
    return _write_held_desktop_reset_evidence(approved_root,".awqm-reset-history-purge-"+intent_id,
                                               expected_root,owner_sid,data,authorized=authorized)


def create_private_windows_reset_holding(approved_root, expected_root, owner_sid, intent_id, *, authorized, history=False, full=False):
    """Create just the empty private directory for originals; never adopt one.

    The caller must keep both reset gates held and validate the active marker.
    On a partial failure, leave the directory and marker for explicit recovery.
    """
    import pywintypes
    import win32file
    import win32security

    path = PureWindowsPath(approved_root)
    if (tuple(part.casefold() for part in path.parts[-2:]) != ("awqm", "desktop")
            or type(expected_root) is not tuple or len(expected_root) != 2
            or any(type(value) is not int for value in expected_root)
            or not 0 <= expected_root[0] < 2**32 or not 0 < expected_root[1] < 2**64
            or type(owner_sid) is not str or not re.fullmatch(r"S-1-(?:[0-9]{1,14}-){1,14}[0-9]{1,10}",owner_sid)
            or type(intent_id) is not str or not re.fullmatch(r"[0-9a-f]{32}", intent_id)
            or type(history) is not bool or type(full) is not bool or (history and full) or not callable(authorized) or authorized() is not True
            or current_sid() != owner_sid):
        raise ValueError("unverified Windows reset holding intent")
    security = pywintypes.SECURITY_ATTRIBUTES()
    security.bInheritHandle = False
    security.SECURITY_DESCRIPTOR = win32security.ConvertStringSecurityDescriptorToSecurityDescriptor(
        f"O:{owner_sid}D:P(A;;FA;;;{owner_sid})(A;;FA;;;SY)(A;;FA;;;BA)",win32security.SDDL_REVISION_1)
    with _hold_approved_reset_root(path, inserting_child=True) as (root, held):
        if held.identity != expected_root or authorized() is not True:
            raise ValueError("native reset holding root or authorization changed")
        prefix = ".awqm-reset-history-originals-" if history else (
            ".awqm-reset-full-originals-" if full else ".awqm-reset-originals-")
        target = root / (prefix + intent_id)
        win32file.CreateDirectory(str(target), security)
        with _hold_reset_handle(target, directory=True, volume=expected_root[0], acl_owner=owner_sid) as opened:
            if opened.identity == held.identity or _reset_stage_names(target, 1):
                raise ValueError("new reset holding is not an independent empty directory")
            return opened.identity


def _reset_stage_names(path, limit):
    with os.scandir(path) as entries:
        return tuple(sorted(item.name for item in islice(entries, limit)))


def _read_reset_content_receipt(obj, *, volume):
    """Read from a freshly opened, still-held file handle, starting at byte 0."""
    import win32file as files

    if (type(obj) is not ResetStageObject or obj.identity[0] != volume
            or type(obj.size) is not int or not 0 <= obj.size < 2**63):
        raise ValueError("unverified reset file receipt")
    remaining = obj.size
    digest = sha256()
    while remaining:
        count = min(remaining, 1024 * 1024)
        status, data = files.ReadFile(obj.handle,count)
        if status != 0 or type(data) is not bytes or len(data) != count:
            raise ValueError("incomplete read from held reset file")
        digest.update(data)
        remaining -= count
    if _reset_handle_metadata(obj.handle,directory=False,volume=volume) != obj:
        raise ValueError("held reset file metadata changed")
    return (obj.identity,obj.size,obj.modified,digest.hexdigest())


@contextmanager
def _hold_reset_file_slot(directory, leaf, *, volume, owner_sid=None):
    """Observe one allowed basename inside an already held exact directory.

    A missing file is distinct from access denied, a vanished parent or
    malformed content. This primitive neither creates nor mutates anything.
    """
    import pywintypes
    from winerror import ERROR_FILE_NOT_FOUND
    from .data_reset import _MIXED_DATABASES

    allowed = {PureWindowsPath(path).name for path in _MIXED_DATABASES}
    if (type(leaf) is not str or (leaf not in allowed
            and not re.fullmatch(r"00(?:0[1-9]|1[0-9]|20)\.(?:original|sqlite)",leaf))):
        raise ValueError("unknown reset file slot")
    with ExitStack() as stack:
        try:
            obj = stack.enter_context(_hold_reset_handle(
                directory/leaf,directory=False,volume=volume,acl_owner=owner_sid,read_content=True))
        except pywintypes.error as error:
            if error.winerror != ERROR_FILE_NOT_FOUND:
                raise
            yield None
        else:
            yield _read_reset_content_receipt(obj,volume=volume)


def _require_no_windows_reset_companions(live, *, volume):
    """Reject SQLite sidecars without reading their contents.

    The parent directory and the collection/control gates are held by the
    caller. Only Win32 FILE_NOT_FOUND proves that a sidecar is absent.
    """
    import pywintypes
    from winerror import ERROR_FILE_NOT_FOUND
    from .data_reset import _MIXED_DATABASES
    from .data_reset_fence import RecoveryRequired

    if live.name not in {PureWindowsPath(path).name for path in _MIXED_DATABASES}:
        raise RecoveryRequired()
    for suffix in ("-wal", "-shm", "-journal"):
        candidate = live.with_name(live.name + suffix)
        try:
            with _hold_reset_handle(candidate, directory=False, volume=volume, acl_owner=None):
                raise RecoveryRequired()
        except pywintypes.error as exc:
            if exc.winerror != ERROR_FILE_NOT_FOUND:
                raise RecoveryRequired() from None
        except (OSError, ValueError):
            raise RecoveryRequired() from None


def inspect_locked_windows_reset_file(root, intent_id, relative, index, *,
                                      original, replacement, volume, owner_sid):
    """Read the exact three slots while the caller holds their parent directories.

    Caller owns quiescence, verified directory/ancestor handles and proof. This observation does not authorize a move or
    change the journal/startup fence.
    """
    from .data_reset import _MIXED_DATABASES
    from .data_reset_journal import classify_mixed_transfer

    if (type(intent_id) is not str or not re.fullmatch(r"[0-9a-f]{32}",intent_id)
            or type(relative) is not str or relative not in _MIXED_DATABASES
            or type(index) is not int or not 1 <= index <= len(_MIXED_DATABASES)
            or type(volume) is not int or not 0 <= volume < 2**32
            or type(owner_sid) is not str or not owner_sid):
        raise ValueError("unverified Windows reset slots")
    identities = []
    for receipt in (original,replacement):
        if (type(receipt) is not tuple or len(receipt) != 4
                or type(receipt[0]) is not tuple or len(receipt[0]) != 2
                or type(receipt[0][0]) is not int or receipt[0][0] != volume
                or type(receipt[0][1]) is not int or not 0 < receipt[0][1] < 2**64
                or type(receipt[1]) is not int or not 0 <= receipt[1] < 2**63
                or type(receipt[3]) is not str or not re.fullmatch(r"[0-9a-f]{64}",receipt[3])):
            raise ValueError("unverified Windows reset receipt")
        identities.append(receipt[0])
    if identities[0] == identities[1]:
        raise ValueError("Windows reset receipts alias the same file")

    live = root / relative
    holding = root / (".awqm-reset-originals-" + intent_id)
    stage = root / (".awqm-reset-stage-" + intent_id)
    _require_no_windows_reset_companions(live, volume=volume)
    with ExitStack() as stack:
        observed = (
            stack.enter_context(_hold_reset_file_slot(live.parent,live.name,volume=volume)),
            stack.enter_context(_hold_reset_file_slot(holding,f"{index:04d}.original",volume=volume,owner_sid=owner_sid)),
            stack.enter_context(_hold_reset_file_slot(stage,f"{index:04d}.sqlite",volume=volume,owner_sid=owner_sid)),
        )
        phase = classify_mixed_transfer(original,replacement,observed)
        _require_no_windows_reset_companions(live, volume=volume)
        return phase


def observe_windows_mixed_reset_group(root, intent_id, owner_sid, records, *,
                                       root_identity, stage_identity, holding_identity):
    """Read all approved mixed slots using a prevalidated recovery manifest.

    The caller must hold the approved owner gates and verify the manifest,
    original plan and startup fence. No recovery action is taken here.
    """
    from .data_reset import _MIXED_DATABASES
    from .data_reset_fence import RecoveryRequired
    from .data_reset_journal import _transfer_progress

    if (type(records) is not tuple or not 1 <= len(records) <= len(_MIXED_DATABASES)
            or type(root_identity) is not tuple or len(root_identity) != 2):
        raise RecoveryRequired()
    directories = (root_identity,stage_identity,holding_identity)
    volume = root_identity[0]
    data_identity = None
    paths, file_identities = [], []
    for record in records:
        if type(record) is not tuple or len(record) != 4:
            raise RecoveryRequired()
        relative, parent, original, replacement = record
        if type(relative) is not str or relative not in _MIXED_DATABASES:
            raise RecoveryRequired()
        if relative.startswith("data/"):
            if type(parent) is not tuple or len(parent) != 2:
                raise RecoveryRequired()
            if data_identity is None:
                data_identity = parent
            elif data_identity != parent:
                raise RecoveryRequired()
        elif parent != root_identity:
            raise RecoveryRequired()
        for receipt in (original,replacement):
            if (type(receipt) is not tuple or len(receipt) != 4
                    or type(receipt[0]) is not tuple or len(receipt[0]) != 2
                    or type(receipt[0][0]) is not int or receipt[0][0] != volume
                    or type(receipt[0][1]) is not int or not 0 < receipt[0][1] < 2**64):
                raise RecoveryRequired()
            identity = receipt[0]
            if identity in directories or identity in file_identities:
                raise RecoveryRequired()
            file_identities.append(identity)
        paths.append(relative)
    if paths != sorted(set(paths)) or data_identity in file_identities:
        raise RecoveryRequired()

    root = PureWindowsPath(root)
    with hold_windows_mixed_recovery_dirs(root,intent_id,owner_sid,
            root_identity=root_identity,stage_identity=stage_identity,
            holding_identity=holding_identity,data_identity=data_identity):
        phases = tuple(inspect_locked_windows_reset_file(root,intent_id,relative,index,
                        original=original,replacement=replacement,volume=volume,owner_sid=owner_sid)
                       for index,(relative,_,original,replacement) in enumerate(records,1))
        _transfer_progress(phases)
        staged = tuple(f"{i:04d}.sqlite" for i,phase in enumerate(phases,1)
                       if phase != "replacement_present")
        held = tuple(f"{i:04d}.original" for i,phase in enumerate(phases,1)
                     if phase != "untouched")
        limit = len(records)+1
        if (_reset_stage_names(root/(".awqm-reset-stage-"+intent_id),limit) != staged
                or _reset_stage_names(root/(".awqm-reset-originals-"+intent_id),limit) != held):
            raise RecoveryRequired()
        return phases


def capture_windows_mixed_reset_group(root, intent_id, owner_sid, paths, expected_stage, *,
                                      root_identity, stage_identity, holding_identity, data_identity=None):
    """Capture initial native transfer receipts while all exact files are held.

    The caller must hold quiescence, validate the original reviewed plan and
    intent and supply hashes from verified staged copies. Never moves or
    deletes files; does not persist or authorize a transfer.
    """
    from .data_reset import _MIXED_DATABASES
    from .data_reset_fence import RecoveryRequired

    if (type(paths) is not tuple or not 1 <= len(paths) <= len(_MIXED_DATABASES)
            or any(type(path) is not str or path not in _MIXED_DATABASES for path in paths)
            or paths != tuple(sorted(set(paths)))
            or bool(data_identity is not None) != any(path.startswith("data/") for path in paths)
            or type(expected_stage) is not tuple or len(expected_stage)!=len(paths)
            or any(type(entry) is not tuple or len(entry)!=2 or type(entry[0]) is not int
                   or not 0<=entry[0]<2**63 or type(entry[1]) is not str
                   or not re.fullmatch(r"[0-9a-f]{64}",entry[1]) for entry in expected_stage)):
        raise RecoveryRequired()
    root=PureWindowsPath(root)
    with hold_windows_mixed_recovery_dirs(root,intent_id,owner_sid,root_identity=root_identity,
            stage_identity=stage_identity,holding_identity=holding_identity,data_identity=data_identity), ExitStack() as opened:
        volume=root_identity[0]
        stage=root/(".awqm-reset-stage-"+intent_id)
        holding=root/(".awqm-reset-originals-"+intent_id)
        expected_names=tuple(f"{i:04d}.sqlite" for i in range(1,len(paths)+1))
        limit=len(paths)+1
        def inventories_match():
            return (_reset_stage_names(stage,limit)==expected_names
                    and not _reset_stage_names(holding,limit))
        if not inventories_match():
            raise RecoveryRequired()
        seen={root_identity,stage_identity,holding_identity,data_identity}
        records=[]
        for index,(relative,signature) in enumerate(zip(paths,expected_stage,strict=True),1):
            live=root/relative
            _require_no_windows_reset_companions(live,volume=volume)
            original=opened.enter_context(_hold_reset_file_slot(live.parent,live.name,volume=volume))
            replacement=opened.enter_context(_hold_reset_file_slot(stage,expected_names[index-1],volume=volume,owner_sid=owner_sid))
            for receipt in (original,replacement):
                if type(receipt) is not tuple or len(receipt)!=4 or receipt[0] in seen:
                    raise RecoveryRequired()
                seen.add(receipt[0])
            if (replacement[1],replacement[3])!=signature:
                raise RecoveryRequired()
            parent=data_identity if relative.startswith("data/") else root_identity
            records.append((relative,parent,original,replacement))
        for relative in paths:
            _require_no_windows_reset_companions(root/relative,volume=volume)
        if not inventories_match():
            raise RecoveryRequired()
        return tuple(records)


@contextmanager
def hold_verified_reset_stage(approved_root, stage_name, owner_sid, manifest):
    """Read only the numbered, expected bytes from held private NTFS files.

    The caller must supply a trusted manifest from an approved reset, and
    hold application quiescence. All returned file handles and the chain stay
    open only within this context. This does not move files, persist receipts,
    authorize destructive actions, or certify native durability.
    """
    if type(manifest) is not tuple or not 1 <= len(manifest) <= 20:
        raise ValueError("unverified reset staging manifest")
    for entry in manifest:
        if (type(entry) is not tuple or len(entry) != 2 or type(entry[0]) is not int
                or not 0 <= entry[0] < 2**63 or type(entry[1]) is not str
                or not re.fullmatch(r"[0-9a-f]{64}", entry[1])):
            raise ValueError("unverified reset staging manifest")

    root = PureWindowsPath(approved_root)
    with hold_reset_stage_chain(root, stage_name, owner_sid) as chain, ExitStack() as stack:
        path = root / stage_name
        expected_names = tuple(f"{number:04d}.sqlite" for number in range(1, len(manifest) + 1))
        limit = len(expected_names) + 1
        if _reset_stage_names(path, limit) != expected_names:
            raise ValueError("unexpected reset staging inventory")
        seen = {chain.root.identity, chain.stage.identity}
        verified = []
        for name, (size, expected_digest) in zip(expected_names, manifest, strict=True):
            volume = chain.stage.identity[0]
            obj = stack.enter_context(
                hold_reset_stage_object(path / name, owner_sid, directory=False, volume=volume))
            if obj.identity in seen or obj.size != size:
                raise ValueError("unexpected reset staging file identity or size")
            seen.add(obj.identity)
            receipt = _read_reset_content_receipt(obj,volume=volume)
            if receipt[-1] != expected_digest:
                raise ValueError("held reset stage content does not match the manifest")
            verified.append(obj)
        if _reset_stage_names(path, limit) != expected_names:
            raise ValueError("unexpected reset staging inventory")
        yield tuple(verified)


def _reset_rename_request(directory_handle, leaf, *, full_target=None, backed_arm=False, service_target=None):
    """Build only the Win64 FILE_RENAME_INFORMATION no-overwrite request.

    RootDirectory binds the target to an already held folder. The caller
    must independently prove both handles and the exact operation plan.
    This packs the ABI only: it neither performs nor authorizes a move.
    """
    import struct

    from .data_reset import _MIXED_DATABASES

    if (type(directory_handle) is not int or not 0 < directory_handle < (2**64 - 1)
            or type(leaf) is not str):
        raise ValueError("invalid Windows reset move descriptor")
    live_names = {file.rsplit("/",1)[-1] for file in _MIXED_DATABASES}
    from .windows_history_purge import is_history_leaf
    history_slot=re.fullmatch(r"(?:0[0-9]{4}|10000)\.history-original",leaf)
    if service_target is not None:
        from .service_reset_transfer import native_target_leaf
        if (full_target is not None or backed_arm is not False or type(service_target) is not tuple
                or len(service_target)!=2 or native_target_leaf(*service_target)!=leaf):
            raise ValueError("unverified Service reset move target")
    elif backed_arm is True:
        from .uninstall_scope import RESET_MARKER
        if full_target is not None or leaf!=RESET_MARKER:
            raise ValueError("unsupported reset fence publication target")
    elif backed_arm is not False:
        raise ValueError("unsupported reset fence publication request")
    elif full_target is not None:
        from .windows_full_reset import _full_transfer_leaf
        if _full_transfer_leaf(full_target) != leaf:
            raise ValueError("unsupported FULL reset move target")
    elif (leaf not in live_names and re.fullmatch(r"00(?:0[1-9]|1[0-9]|20)\.(?:sqlite|original)", leaf) is None
            and not is_history_leaf(leaf) and (history_slot is None or leaf.startswith("00000."))):
        raise ValueError("unsupported Windows reset move target")
    name = leaf.encode("utf-16-le")
    # FILE_RENAME_INFORMATION on Win64: clear all flags, align the HANDLE
    # at byte 8 and place the counted name at byte 20. The native API
    # requires at least sizeof(FILE_RENAME_INFORMATION) + FileNameLength;
    # sizeof is 24, so leave four zero bytes outside the counted data.
    return struct.pack("<I4xQI", 0, directory_handle, len(name)) + name + b"\0"*4


def _nt_reset_rename(source_handle, request):
    """Submit a synchronous native rename request; return its exact status."""
    import ctypes

    if ctypes.sizeof(ctypes.c_void_p) != 8:
        raise ValueError("reset move requires a Win64 process")

    class IoStatusBlock(ctypes.Structure):
        # Native union { NTSTATUS Status; PVOID Pointer; }, followed by ULONG_PTR.
        _fields_ = [("status_or_pointer", ctypes.c_void_p), ("information", ctypes.c_size_t)]

    rename = ctypes.WinDLL("ntdll").NtSetInformationFile
    rename.argtypes = (ctypes.c_void_p, ctypes.POINTER(IoStatusBlock),
                       ctypes.c_void_p, ctypes.c_uint32, ctypes.c_int)
    rename.restype = ctypes.c_int32
    payload = ctypes.create_string_buffer(request, len(request))
    iosb = IoStatusBlock()
    # FileRenameInformation, not Win32's FileRenameInfo information class.
    return rename(source_handle,ctypes.byref(iosb),ctypes.byref(payload),len(request),10) & 0xffffffff


def rename_held_reset_object(source, target_directory, leaf, *, full_target=None, service_target=None):
    """Move one approved held file without overwriting any existing target.

    The caller owns the trusted plan, quiescence, move-enabled handles and
    durable fence. A failure never retries with a path; the caller must
    retain the fence and inspect the resulting journal state before recovery.
    """
    if (type(source) is not ResetStageObject or type(target_directory) is not ResetStageObject
            or source.identity[0]!=target_directory.identity[0] or source.identity==target_directory.identity):
        raise ValueError("unverified held reset move endpoints")
    volume=source.identity[0]
    request=_reset_rename_request(int(target_directory.handle),leaf, **(
        {"full_target": full_target} if full_target is not None else {}), **(
        {"service_target":service_target} if service_target is not None else {}))
    def check_file():
        if _reset_handle_metadata(source.handle,directory=False,volume=volume)!=source:
            raise ValueError("held reset move source changed")
    def check_directory():
        actual=_reset_handle_metadata(target_directory.handle,directory=True,volume=volume)
        # Directory timestamps may legitimately change when a child is moved.
        if actual.identity!=target_directory.identity:
            raise ValueError("held reset move destination changed")
    check_file()
    check_directory()
    status=_nt_reset_rename(int(source.handle),request)
    if status==0xC0000035:  # STATUS_OBJECT_NAME_COLLISION
        raise FileExistsError("reset destination already exists")
    if status!=0:  # Includes STATUS_PENDING; do not assume or repeat a move.
        error=OSError(f"held reset move not confirmed (NTSTATUS {status:#010x})")
        error.reset_native_status=status
        raise error
    check_file()
    check_directory()



def promote_windows_backed_reset_marker(approved_root,intent,staged_identity,owner,*,authorized):
    """Publish one exact, flushed backed marker via held no-replace NTFS rename.

    Caller holds the reset locks and both verified control/source proofs.
    Neither failed nor uncertain operations fall back to writing the marker
    by path. The private unarmed file alone is never a startup fence.
    """
    from .data_reset_fence import RecoveryRequired, require_startup_clear
    from .data_reset_journal import PendingReset
    from .uninstall_scope import RESET_MARKER
    from .windows_reset_backup_seal import _arm_leaf_for

    if (type(intent) is not PendingReset or intent.backup is not True or intent.native is not True
            or intent.scope!="desktop" or not callable(authorized) or authorized() is not True
            or current_sid()!=owner):
        raise RecoveryRequired()
    with _hold_approved_reset_root(approved_root,inserting_child=True) as (root,target):
        if target.identity!=intent.root_identity:
            raise RecoveryRequired()
        leaf=_arm_leaf_for(intent)
        with _hold_reset_move_endpoint(root/leaf,expected_identity=staged_identity,directory=False,
                                       owner_sid=owner) as source:
            check_reset_stage_handle_acl(source.handle,owner,require_protected=True)
            raw=intent.bytes()
            _, size, _, digest = _read_reset_content_receipt(source,volume=target.identity[0])
            if (size,digest)!= (
                    len(raw),sha256(raw).hexdigest()):
                raise RecoveryRequired()
            require_startup_clear(Path(root))
            if authorized() is not True or current_sid()!=owner:
                raise RecoveryRequired()
            request=_reset_rename_request(int(target.handle),RESET_MARKER,backed_arm=True)
            status=_nt_reset_rename(int(source.handle),request)
            if status!=0:
                # No path fallback or retry: preserve the exact native status
                # for diagnosis, never report the source or destination path.
                raise RecoveryRequired() from OSError(f"backed marker native rename status {status:#010x}")
            if (_reset_handle_metadata(source.handle,directory=False,volume=target.identity[0])!=source
                    or _reset_handle_metadata(target.handle,directory=True,volume=target.identity[0]).identity!=target.identity):
                raise RecoveryRequired()
    if current_sid()!=owner or read_held_windows_reset_marker(approved_root,intent.root_identity,owner)!=intent.bytes():
        raise RecoveryRequired()

def move_windows_mixed_reset_step(plan,intent,owner,payload,phases,*,rollback,authorized):
    """Move one proven file atomically under the caller's durable owner gates.

    The marker/manifest remain untouched even on completion or failure.
    The entire observed group must match before and after this one move.
    """
    from .windows_reset_manifest import decode_windows_transfer,plan_windows_mixed_move
    from .data_reset_fence import RecoveryRequired

    if not callable(authorized) or authorized() is not True:
        raise RecoveryRequired()
    manifest=decode_windows_transfer(payload,plan,intent,owner)
    step=plan_windows_mixed_move(plan,intent,owner,payload,phases,rollback=rollback)
    topology=dict(root_identity=intent.root_identity,stage_identity=manifest.stage,
                  holding_identity=manifest.holding)
    def observe():
        return observe_windows_mixed_reset_group(plan.root,intent.id,owner,manifest.records,**topology)
    if observe()!=phases or authorized() is not True:
        raise RecoveryRequired()
    if step is None:
        return phases
    data_parent=next((row[1] for row in manifest.records if row[0].startswith("data/")),None)
    volume=intent.root_identity[0]
    live=PureWindowsPath(plan.root)/manifest.records[step.original_index][0]
    try:
        with hold_windows_mixed_recovery_dirs(plan.root,intent.id,owner,**topology,
                data_identity=data_parent,inserting_child=True), ExitStack() as stack:
            source=stack.enter_context(_hold_reset_move_endpoint(step.source,
                expected_identity=step.receipt[0],directory=False,owner_sid=step.source_owner))
            destination=stack.enter_context(_hold_reset_move_endpoint(step.target.parent,
                expected_identity=step.destination_parent,directory=True,owner_sid=step.destination_owner))
            if _read_reset_content_receipt(source,volume=volume)!=step.receipt:
                raise RecoveryRequired()
            with _hold_reset_file_slot(step.target.parent,step.target.name,volume=volume,
                                       owner_sid=step.destination_owner) as existing:
                if existing is not None:
                    raise RecoveryRequired()
            _require_no_windows_reset_companions(live,volume=volume)
            if authorized() is not True:
                raise RecoveryRequired()
            rename_held_reset_object(source,destination,step.target.name)
        if observe()!=step.after or authorized() is not True:
            raise RecoveryRequired()
        return step.after
    except (OSError,ValueError):
        raise RecoveryRequired() from None
    except Exception as exc:
        if type(getattr(exc,"winerror",None)) is not int:
            raise
        raise RecoveryRequired() from None


def capture_windows_history_purge_group(plan, intent, owner_sid):
    """Read exact approved history files while holding root/data ancestry.

    Read-only. No caller-supplied paths independent of the reviewed plan,
    no traversal of unclassified directories, and no mutation on success.
    """
    from .windows_history_purge import history_purge_paths
    from .data_reset_fence import RecoveryRequired

    paths=history_purge_paths(plan)
    with _hold_approved_reset_root(plan.root) as (root,root_object):
        if root_object.identity!=intent.root_identity:
            raise RecoveryRequired()
        if not paths:
            return ()
        volume=root_object.identity[0]
        with _hold_reset_handle(root/"data",directory=True,volume=volume,acl_owner=None) as folder:
            receipts=[]
            for path in paths:
                leaf=PureWindowsPath(path).name
                with _hold_reset_handle(root/"data"/leaf,directory=False,volume=volume,
                                        acl_owner=owner_sid,read_content=True) as obj:
                    receipts.append((path,folder.identity,_read_reset_content_receipt(obj,volume=volume)))
            if (_reset_handle_metadata(folder.handle,directory=True,volume=volume).identity!=folder.identity
                    or _reset_handle_metadata(root_object.handle,directory=True,volume=volume).identity!=root_object.identity):
                raise RecoveryRequired()
        return tuple(receipts)


@contextmanager
def hold_windows_history_custody(approved_root,intent_id,expected_root,owner_sid,*,inserting_child=False):
    if type(intent_id) is not str or not re.fullmatch(r"[a-f0-9]{32}",intent_id):
        raise ValueError("invalid custody intent")
    with _hold_windows_reset_evidence(approved_root,".awqm-reset-history-custody-"+intent_id,
                                      expected_root,owner_sid,inserting_child=inserting_child) as payload:
        yield payload


def write_held_windows_history_custody(approved_root,intent_id,expected_root,owner_sid,payload,*,authorized):
    if type(intent_id) is not str or not re.fullmatch(r"[a-f0-9]{32}",intent_id):
        raise ValueError("invalid custody intent")
    return _write_held_desktop_reset_evidence(approved_root,".awqm-reset-history-custody-"+intent_id,
                            expected_root,owner_sid,payload,authorized=authorized)


def _terminal_leaf(intent_id):
    if type(intent_id) is not str or not re.fullmatch(r"[0-9a-f]{32}",intent_id):
        raise ValueError("invalid terminal reset intent")
    return ".awqm-reset-terminal-"+intent_id


def require_windows_reset_terminal_absent(approved_root,intent_id,expected_root,owner_sid):
    """Any terminal file, incomplete or invalid, fences all reversible moves.

    Only the native FILE_NOT_FOUND result beneath the anchored exact root is
    absence. Denied access, invalid ACL, aliases and vanished root all fail.
    """
    import pywintypes
    from winerror import ERROR_FILE_NOT_FOUND
    from .data_reset_fence import RecoveryRequired
    leaves=(_terminal_leaf(intent_id),".awqm-reset-closeout-"+intent_id)
    if current_sid()!=owner_sid:raise RecoveryRequired()
    with _hold_approved_reset_root(approved_root,inserting_child=True) as (root,held):
        if held.identity!=expected_root:raise RecoveryRequired()
        for leaf in leaves:
            try:
                with _hold_reset_handle(root/leaf,directory=False,volume=expected_root[0],acl_owner=owner_sid):
                    raise RecoveryRequired()
            except pywintypes.error as exc:
                if exc.winerror!=ERROR_FILE_NOT_FOUND:raise
    return True


@contextmanager
def hold_windows_reset_terminal(approved_root,intent_id,expected_root,owner_sid,*,inserting_child=False):
    with _hold_windows_reset_evidence(approved_root,_terminal_leaf(intent_id),expected_root,owner_sid,
                                     inserting_child=inserting_child) as payload:
        yield payload


def write_held_windows_reset_terminal(approved_root,intent_id,expected_root,owner_sid,payload,*,authorized):
    """Write/flush/readback exactly one terminal disposition; never overwrite."""
    return _write_held_desktop_reset_evidence(approved_root,_terminal_leaf(intent_id),expected_root,owner_sid,
                                             payload,authorized=authorized)


def observe_windows_history_custody(plan,intent,owner,seal):
    """Observe exactly the approved original receipts and numbered custody slots."""
    from .windows_history_purge import (decode_history_custody,history_purge_paths,
        classify_history_custody,history_custody_phases)
    from .data_reset_fence import RecoveryRequired
    import pywintypes
    from winerror import ERROR_FILE_NOT_FOUND

    if (seal.proof.intent!=intent or seal.proof.owner!=owner
            or decode_history_custody(seal.bytes(),seal.proof)!=seal
            or tuple(r[0] for r in seal.proof.records)!=history_purge_paths(plan)):
        raise RecoveryRequired()
    def receipt(path,volume):
        try:
            with _hold_reset_handle(path,directory=False,volume=volume,
                                     acl_owner=owner,read_content=True) as obj:
                return _read_reset_content_receipt(obj,volume=volume)
        except pywintypes.error as exc:
            if exc.winerror==ERROR_FILE_NOT_FOUND:return None
            raise
    with _hold_approved_reset_root(plan.root) as (root,root_object):
        if root_object.identity!=intent.root_identity:raise RecoveryRequired()
        volume=intent.root_identity[0]
        folder=root/"data";holding=root/(".awqm-reset-history-originals-"+intent.id)
        with _hold_reset_handle(folder,directory=True,volume=volume,acl_owner=None) as data, \
             _hold_reset_handle(holding,directory=True,volume=volume,acl_owner=owner) as held:
            if held.identity!=seal.holding:raise RecoveryRequired()
            result=[]
            for i,(relative,parent,original) in enumerate(seal.proof.records,1):
                if data.identity!=parent:raise RecoveryRequired()
                live=receipt(folder/PureWindowsPath(relative).name,volume)
                stored=receipt(holding/f"{i:05d}.history-original",volume)
                result.append(classify_history_custody(original,live,stored))
            phases=tuple(result)
            count=history_custody_phases(phases,len(seal.proof.records))
            expected=tuple(f"{i:05d}.history-original" for i in range(1,count+1))
            if _reset_stage_names(holding,len(seal.proof.records)+1)!=expected:
                raise RecoveryRequired()
            return phases


def move_windows_history_custody_step(plan,intent,owner,seal,phases,*,rollback,authorized):
    """Move exactly one approved native original, or reverse it; never delete.

    The caller holds the bound immutable receipts and both writer gates.
    Any failed or uncertain move retains the startup fence and must be
    re-observed, not retried by path.
    """
    from .windows_history_purge import plan_history_custody_move
    from .data_reset_fence import RecoveryRequired
    from winerror import ERROR_FILE_NOT_FOUND
    import pywintypes

    if not callable(authorized) or authorized() is not True:raise RecoveryRequired()
    step=plan_history_custody_move(phases,len(seal.proof.records),rollback=rollback)
    def observe():return observe_windows_history_custody(plan,intent,owner,seal)
    if observe()!=phases or authorized() is not True:raise RecoveryRequired()
    if step is None:return phases
    relative,parent,original=seal.proof.records[step.index-1]
    try:
        with _hold_approved_reset_root(plan.root) as (root,root_object):
            if root_object.identity!=intent.root_identity:raise RecoveryRequired()
            volume=intent.root_identity[0]
            data=root/"data"
            holding=root/(".awqm-reset-history-originals-"+intent.id)
            live=data/PureWindowsPath(relative).name
            stored=holding/f"{step.index:05d}.history-original"
            source,target=(stored,live) if rollback else (live,stored)
            with _hold_reset_handle(data,directory=True,volume=volume,acl_owner=None,
                                    move="destination" if rollback else None) as data_obj, \
                 _hold_reset_handle(holding,directory=True,volume=volume,acl_owner=owner,
                                    move=None if rollback else "destination") as holding_obj:
                if data_obj.identity!=parent or holding_obj.identity!=seal.holding:
                    raise RecoveryRequired()
                destination=data_obj if rollback else holding_obj
                with _hold_reset_move_endpoint(source,expected_identity=original[0],
                            directory=False,owner_sid=owner) as file:
                    if _read_reset_content_receipt(file,volume=volume)!=original:raise RecoveryRequired()
                    try:
                        with _hold_reset_handle(target,directory=False,volume=volume,acl_owner=owner):
                            raise RecoveryRequired()
                    except pywintypes.error as exc:
                        if exc.winerror!=ERROR_FILE_NOT_FOUND:raise
                    if authorized() is not True:raise RecoveryRequired()
                    rename_held_reset_object(file,destination,target.name)
        if observe()!=step.after or authorized() is not True:raise RecoveryRequired()
        return step.after
    except (OSError,ValueError):raise RecoveryRequired() from None
    except Exception as exc:
        if type(getattr(exc,"winerror",None)) is not int:raise
        raise RecoveryRequired() from None


def _delete_held_terminal_receipt(obj):
    """Request regular Windows disposition on the already verified handle."""
    import ctypes
    from ctypes import wintypes

    # winbase.h declares DeleteFile as BOOLEAN, not the Win32 BOOL return type.
    class FileDispositionInfo(ctypes.Structure):
        _fields_ = [("DeleteFile", ctypes.c_ubyte)]

    disposition = FileDispositionInfo(1)
    apply = ctypes.WinDLL("kernel32", use_last_error=True).SetFileInformationByHandle
    apply.argtypes = (wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD)
    apply.restype = wintypes.BOOL
    if not apply(int(obj.handle), 4, ctypes.byref(disposition), ctypes.sizeof(disposition)):
        from .data_reset_fence import RecoveryRequired
        raise RecoveryRequired()


def observe_windows_terminal_cleanup(plan, intent, owner, inventory, *, delete=None,
                                     authorized=None, directories=False, classify=False):
    """Prove the exact prefix, optionally disposing one matching held receipt."""

    from contextlib import ExitStack
    import pywintypes
    from winerror import ERROR_FILE_NOT_FOUND
    from .data_reset_fence import RecoveryRequired
    from .windows_reset_terminal import next_terminal_cleanup, next_terminal_directory_cleanup
    from .data_reset import Mode,_MIXED_DATABASES

    if (type(classify) is not bool or classify and (directories or delete is not None)
            or type(directories) is not bool) or (delete is not None and (
            delete not in (inventory.directories if directories else inventory.targets)
            or not callable(authorized))):
        raise RecoveryRequired()
    deleting = None
    full = plan.mode is Mode.FULL
    if full:
        from .windows_full_reset import _full_reset_sources_for_intent,_intent_leaves
        from .windows_reset_terminal import TerminalCleanupInventory
        # A backed FULL intent uses the same strict approved-source policy as
        # custody and backup validation. The unbacked helper rejects backup=True.
        source_paths = tuple(name for name,_ in _full_reset_sources_for_intent(plan, intent))
        _,_,holding_leaf = _intent_leaves(intent)
        if (type(inventory) is not TerminalCleanupInventory or inventory.evidence.intent != intent
                or inventory.evidence.owner != owner or len(inventory.directories) != 1
                or inventory.directories[0][0] != holding_leaf
                or tuple(name for name,_ in inventory.live_parents) != source_paths
                or tuple(name for name,_ in inventory.live) != source_paths):
            raise RecoveryRequired()
        live_proofs = dict(inventory.live)
        if inventory.evidence.disposition == "commit":
            expected_private = tuple((holding_leaf,f"{i:05d}.full-original")
                                     for i in range(1,len(source_paths)+1))
            if (tuple((target.folder,target.leaf) for target in inventory.targets) != expected_private
                    or any(value is not None for value in live_proofs.values())):
                raise RecoveryRequired()
        elif (inventory.evidence.disposition != "rollback" or inventory.targets
                or any(value is None for value in live_proofs.values())):
            raise RecoveryRequired()

    def receipt(path, volume, *, deleting_target=False, expected=None):
        nonlocal deleting
        try:
            obj = stack.enter_context(_hold_reset_handle(path,directory=False,volume=volume,
                          acl_owner=owner,read_content=True,move="source" if deleting_target else None))
            if full and (expected is None or (obj.identity,obj.size,obj.modified)!=expected[:3]):
                raise RecoveryRequired()
            value = _read_reset_content_receipt(obj,volume=volume)
            if deleting_target:
                deleting = obj
            return value
        except pywintypes.error as exc:
            if exc.winerror == ERROR_FILE_NOT_FOUND:
                return None
            raise

    with _hold_approved_reset_root(plan.root) as (root,root_object), ExitStack() as stack:
        if root_object.identity != intent.root_identity:
            raise RecoveryRequired()
        volume = intent.root_identity[0]
        parents = {}
        live = {}
        for relative, identity in inventory.live_parents:
            path = PureWindowsPath(relative)
            if full and len(path.parts) in (2,3):
                from .windows_full_reset import _allowed_source
                if not _allowed_source(relative):raise RecoveryRequired()
                for i in range(1,len(path.parts)):
                    parent=root.joinpath(*path.parts[:i])
                    obj=parents.get(parent)
                    if obj is None:
                        obj=stack.enter_context(_hold_reset_handle(parent,directory=True,volume=volume,acl_owner=None))
                        if obj.identity==root_object.identity or obj.identity in {p.identity for p in parents.values()}:
                            raise RecoveryRequired()
                        parents[parent]=obj
            elif len(path.parts) == 1 and (full or relative in _MIXED_DATABASES):
                parent, obj = root, root_object
            elif len(path.parts) == 2 and path.parts[0] == "data" and relative == f"data/{path.name}":
                parent = root / "data"
                obj = parents.get(parent)
                if obj is None:
                    obj = stack.enter_context(_hold_reset_handle(parent,directory=True,volume=volume,acl_owner=None))
                    parents[parent] = obj
            else:
                raise RecoveryRequired()
            if obj.identity != identity:
                raise RecoveryRequired()
            live[relative] = receipt(parent / path.name, volume,
                                     expected=live_proofs[relative] if full else None)
        expected = {folder:{} for folder,_ in inventory.directories}
        for target in inventory.targets:
            expected[target.folder][target.leaf] = target.receipt
        folders = {}
        for folder, identity in inventory.directories:
            path = root / folder
            deleting_directory = directories and delete == (folder,identity)
            try:
                held = stack.enter_context(_hold_reset_handle(path,directory=True,volume=volume,
                            acl_owner=owner,move="dispose-directory" if deleting_directory else None))
            except pywintypes.error as exc:
                if not (directories or classify) or exc.winerror != ERROR_FILE_NOT_FOUND:
                    raise
                folders[folder] = None
                continue
            if held.identity != identity:
                raise RecoveryRequired()
            names = _reset_stage_names(path,len(expected[folder])+1)
            if deleting_directory:
                deleting = held
            if (directories and names) or not set(names) <= expected[folder].keys():
                raise RecoveryRequired()
            observed = {name:receipt(path / name, volume, expected=expected[folder][name], deleting_target=(
                not directories and delete is not None
                and (folder,name)==(delete.folder,delete.leaf))) for name in names}
            if _reset_stage_names(path,len(expected[folder])+1) != names:
                raise RecoveryRequired()
            folders[folder] = (identity,observed)
        if classify:
            if any(row is None for row in folders.values()):
                next_terminal_directory_cleanup(inventory,live,folders)
                return "directories"
            return "files" if next_terminal_cleanup(inventory,live,folders) is not None else "directories"
        planner = next_terminal_directory_cleanup if directories else next_terminal_cleanup
        current = planner(inventory,live,folders)
        if delete is not None:
            if current != delete or deleting is None or authorized() is not True:
                raise RecoveryRequired()
            # The verified target never shared write/delete access. Check
            # metadata/ACL again without rereading from the now-EOF handle.
            if _reset_handle_metadata(deleting.handle,directory=directories,volume=volume) != deleting:
                raise RecoveryRequired()
            check_reset_stage_handle_acl(deleting.handle,owner,require_protected=directories)
            for folder,row in folders.items():
                if row is None:
                    try:
                        with _hold_reset_handle(root/folder,directory=True,volume=volume,acl_owner=owner):
                            raise RecoveryRequired()
                    except pywintypes.error as exc:
                        if exc.winerror != ERROR_FILE_NOT_FOUND:
                            raise
                    continue
                if set(_reset_stage_names(root/folder,len(expected[folder])+1)) != row[1].keys():
                    raise RecoveryRequired()
            _delete_held_terminal_receipt(deleting)
        return current


def observe_windows_terminal_control_cleanup(plan,intent,owner,controls,*,delete=None,authorized=None):
    """Recheck all exact control receipts, optionally disposing one held proof."""
    from contextlib import ExitStack
    import pywintypes
    from winerror import ERROR_FILE_NOT_FOUND
    from .data_reset_fence import RecoveryRequired
    from .windows_reset_terminal import next_terminal_control_cleanup,terminal_control_leaves

    leaves=terminal_control_leaves(plan,intent)
    if tuple(row[0] for row in controls)!=leaves or (
            delete is not None and (delete not in leaves[:-1] or not callable(authorized))):
        raise RecoveryRequired()
    with ExitStack() as stack:
        observed={}
        target=None
        for leaf in leaves:
            try:
                obj,raw=stack.enter_context(_hold_windows_reset_evidence(
                    plan.root,leaf,intent.root_identity,owner,include_identity=True,
                    delete_access=leaf==delete))
            except pywintypes.error as exc:
                if exc.winerror!=ERROR_FILE_NOT_FOUND:
                    raise
                observed[leaf]=None
            else:
                if leaf==delete:
                    target=obj
                    obj=obj.identity
                observed[leaf]=(obj,raw)
        current=next_terminal_control_cleanup(controls,observed)
        if delete is not None:
            if current!=delete or target is None or authorized() is not True:
                raise RecoveryRequired()
            if _reset_handle_metadata(target.handle,directory=False,volume=intent.root_identity[0])!=target:
                raise RecoveryRequired()
            check_reset_stage_handle_acl(target.handle,owner,require_protected=True)
            _delete_held_terminal_receipt(target)
        return current


def observe_windows_terminal_marker_completion(plan,intent,owner,controls,*,finish=False,authorized=None):
    """Check the marker without requiring an incompatible second handle."""
    from contextlib import ExitStack
    import pywintypes
    from winerror import ERROR_FILE_NOT_FOUND
    from .data_reset_fence import RecoveryRequired
    from .uninstall_scope import RESET_MARKER
    from .windows_reset_terminal import terminal_control_leaves,terminal_marker_state

    leaves=terminal_control_leaves(plan,intent)
    if (type(finish) is not bool or (finish and not callable(authorized))
            or tuple(row[0] for row in controls)!=leaves):
        raise RecoveryRequired()
    def open_leaf(leaf,*,delete_access=False):
        return _hold_windows_reset_evidence(plan.root,leaf,intent.root_identity,owner,
                                           include_identity=True,delete_access=delete_access)
    def absent(leaf):
        try:
            with open_leaf(leaf):
                raise RecoveryRequired()
        except pywintypes.error as exc:
            if exc.winerror!=ERROR_FILE_NOT_FOUND:
                raise
        return None

    with _hold_approved_reset_root(plan.root) as (_,held), ExitStack() as stack:
        if held.identity!=intent.root_identity:
            raise RecoveryRequired()
        try:
            slot=stack.enter_context(open_leaf(RESET_MARKER,delete_access=finish))
        except pywintypes.error as exc:
            if exc.winerror!=ERROR_FILE_NOT_FOUND:
                raise
            slot=None
        marker=slot[0] if slot is not None and finish else None
        observed={leaf:absent(leaf) for leaf in leaves[:-1]}
        observed[RESET_MARKER]=(marker.identity,slot[1]) if marker is not None else slot
        state=terminal_marker_state(controls,observed)
        if finish:
            if authorized() is not True:
                raise RecoveryRequired()
            for leaf in leaves[:-1]:
                absent(leaf)
            if state=="ready":
                if _reset_handle_metadata(marker.handle,directory=False,volume=intent.root_identity[0])!=marker:
                    raise RecoveryRequired()
                check_reset_stage_handle_acl(marker.handle,owner,require_protected=True)
                _delete_held_terminal_receipt(marker)
            else:
                absent(RESET_MARKER)
        return state
