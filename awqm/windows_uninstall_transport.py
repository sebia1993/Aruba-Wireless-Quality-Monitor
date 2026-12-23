"""Read-only uninstall transport predicates; no launch, consent or removal API.

The candidate adapter derives snapshots from held live process and image
handles and the registered current-user uninstaller. These predicates are only
a necessary condition; they cannot grant B/C or prove the Desktop singleton
is held. In particular, a matching path or digest alone is insufficient.
"""
from dataclasses import dataclass,replace
from pathlib import PureWindowsPath
import re


@dataclass(frozen=True,slots=True,repr=False)
class ProcessSnapshot:
    pid: int
    parent_pid: int
    created: int
    image: PureWindowsPath
    token: tuple


@dataclass(frozen=True,slots=True,repr=False)
class TransportSnapshot:
    local: PureWindowsPath
    registered: PureWindowsPath
    original: ProcessSnapshot
    clone: ProcessSnapshot
    helper: ProcessSnapshot
    bootstrap: ProcessSnapshot | None = None
    program: PureWindowsPath | None = None


_SID=re.compile(r"S-1-(?:[0-9]{1,14}-){1,14}[0-9]{1,10}", re.ASCII)
_UNINSTALLER=re.compile(r"unins[0-9]{3}\.exe",re.IGNORECASE|re.ASCII)
_DIGEST=re.compile(r"[a-f0-9]{64}",re.ASCII)


def _path(value):
    if not isinstance(value,PureWindowsPath) or not re.fullmatch(r"[A-Za-z]:\\",value.anchor):
        return False
    for part in value.parts[1:]:
        if (part in (".","..") or not part or part[-1] in (" ",".")
                or any(c in '<>:"|?*' or ord(c)<32 for c in part)
                or re.fullmatch(r"(?:CON|PRN|AUX|NUL|COM[1-9¹²³]|LPT[1-9¹²³])",part.partition(".")[0],re.I)):
            return False
    return True


def _registered_member(base, install_location, uninstall_string):
    """Parse only an exact scope-bound Inno record; never execute a supplied command.

    A native adapter must read this value from the fixed HKCU or HKLM
    application registration, check path ACLs and hold live image handles.
    No arguments, alternate data scope, UNC or normalized traversal accepted.
    """
    if (not _path(base) or type(install_location) is not str
            or type(uninstall_string) is not str or len(uninstall_string)>32768
            or len(install_location)>32768 or len(uninstall_string)<3
            or uninstall_string[0]!='"' or uninstall_string[-1]!='"'):
        raise ValueError("unverified current-user uninstall registration")
    location=PureWindowsPath(install_location)
    command=uninstall_string[1:-1]
    registered=PureWindowsPath(command)
    if (not _path(location) or not _path(registered)
            or str(location)!=install_location.rstrip(chr(92))
            or str(registered)!=command
            or location!=base/"AWQM"
            or registered.parent!=base/"AWQM Setup"/"Uninstall"
            or not _UNINSTALLER.fullmatch(registered.name)):
        raise ValueError("unverified current-user uninstall registration")
    return registered


def registered_member(local, install_location, uninstall_string):
    if not _path(local):
        raise ValueError("unverified current-user uninstall root")
    return _registered_member(local/"Programs",install_location,uninstall_string)


def registered_service_member(program, install_location, uninstall_string):
    """Machine registration only: exact native Program Files scope."""
    if not _path(program):
        raise ValueError("unverified machine uninstall root")
    return _registered_member(program,install_location,uninstall_string)


def read_registered_member():
    """Read current token known LocalAppData and exact HKCU registration only."""
    import sys
    if sys.platform!="win32":
        raise ValueError("native uninstall registration unavailable")
    from win32com.shell import shell,shellcon
    import winreg
    local=PureWindowsPath(shell.SHGetFolderPath(0,shellcon.CSIDL_LOCAL_APPDATA,0,0))
    key=r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall\{39E547C5-189F-47E5-AC56-0881E132A87D}_is1"
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER,key,0,winreg.KEY_READ|winreg.KEY_WOW64_64KEY) as record:
        location,lt=winreg.QueryValueEx(record,"InstallLocation")
        uninstall,ut=winreg.QueryValueEx(record,"UninstallString")
    if lt!=winreg.REG_SZ or ut!=winreg.REG_SZ:
        raise ValueError("unverified current-user uninstall registration type")
    return local,registered_member(local,location,uninstall)


def read_registered_service_member():
    """Read only native known folders and the machine-wide exact Inno record."""
    import sys
    if sys.platform!="win32":
        raise ValueError("native Service uninstall registration unavailable")
    from win32com.shell import shell,shellcon
    import winreg
    local=PureWindowsPath(shell.SHGetFolderPath(0,shellcon.CSIDL_LOCAL_APPDATA,0,0))
    program=PureWindowsPath(shell.SHGetFolderPath(0,shellcon.CSIDL_PROGRAM_FILES,0,0))
    key=r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall\{39E547C5-189F-47E5-AC56-0881E132A87D}_is1"
    with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE,key,0,winreg.KEY_READ|winreg.KEY_WOW64_64KEY) as record:
        location,lt=winreg.QueryValueEx(record,"InstallLocation")
        uninstall,ut=winreg.QueryValueEx(record,"UninstallString")
    if lt!=winreg.REG_SZ or ut!=winreg.REG_SZ:
        raise ValueError("unverified machine uninstall registration type")
    return local,registered_service_member(program,location,uninstall),program


def _process(row, *, expected_elevation=False):
    if (type(row) is not ProcessSnapshot or not _path(row.image)
            or any(type(x) is not int or x<=0 for x in (row.pid,row.parent_pid,row.created))
            or type(row.token) is not tuple or len(row.token)!=3):
        return False
    sid,session,elevated=row.token
    return (type(sid) is str and _SID.fullmatch(sid) is not None
            and type(session) is int and session>0 and elevated is expected_elevation)


def _transport_rejection_code(snapshot, *, service=False):
    """Fixed categories only, with no process ID, path, token or digest output."""
    if (type(snapshot) is not TransportSnapshot or not _path(snapshot.local)
            or not _path(snapshot.registered) or type(service) is not bool
            or (service and not _path(snapshot.program)) or (not service and snapshot.program is not None)):
        return 36
    original,clone,helper=snapshot.original,snapshot.clone,snapshot.helper
    bootstrap=snapshot.bootstrap
    chain=(original,clone,helper) if bootstrap is None else (original,clone,bootstrap,helper)
    if not all(_process(row,expected_elevation=service) for row in chain):
        return 36
    if bootstrap is not None and bootstrap.image!=helper.image:
        return 37
    local=snapshot.local
    program=snapshot.program if service else local/"Programs"
    if not (snapshot.registered.parent==program/"AWQM Setup"/"Uninstall"
            and _UNINSTALLER.fullmatch(snapshot.registered.name)
            and original.image==snapshot.registered):
        return 38
    if not (clone.image.is_relative_to(local/"Temp") and clone.image!=local/"Temp"
            and clone.image.suffix.casefold() in (".tmp",".exe")
            and clone.image!=original.image):
        return 39
    if helper.image!=program/"AWQM"/"AWQM.exe":
        return 40
    if not (len({row.pid for row in chain})==len(chain)
            and original.parent_pid not in {row.pid for row in chain}
            and all(child.parent_pid==parent.pid and parent.created<child.created
                    and parent.token==child.token for parent,child in zip(chain,chain[1:]))):
        return 41
    return 0


def matches_uninstall_transport(snapshot, *, service=False):
    """Check immutable shape and chain before reading any image content."""
    return _transport_rejection_code(snapshot,service=service)==0


def verify_held_uninstall_transport(read_live, image_digests, handles_held, *, service=False):
    """Require exact registered chain while the native caller holds both images.

    Only fixed hexadecimal digests are compared. No arbitrary bytes, paths,
    flags, or even a successful result establishes user deletion authorization.
    The caller must hold the real process and file handles against replacement,
    including the current packaged executable; this is not the holder itself.
    """
    if not all(callable(x) for x in (read_live,image_digests,handles_held)):
        return False
    try:
        if handles_held() is not True:
            return False
        before=read_live()
        if not matches_uninstall_transport(before,service=service):
            return False
        pair=image_digests(before)
        if (type(pair) is not tuple or len(pair)!=2
                or any(type(value) is not str or not _DIGEST.fullmatch(value) for value in pair)
                or pair[0]!=pair[1] or handles_held() is not True):
            return False
        after=read_live()
        return after==before and matches_uninstall_transport(after,service=service) and handles_held() is True
    except (OSError,ValueError,TypeError,RuntimeError):
        return False


def _query_process_token(handle):
    """PyHANDLE is not a context manager on every supported pywin32 build."""
    import win32security as security
    token=security.OpenProcessToken(handle,8)
    try:
        sid=security.ConvertSidToStringSid(security.GetTokenInformation(token,security.TokenUser)[0])
        session=security.GetTokenInformation(token,security.TokenSessionId)
        elevation=security.GetTokenInformation(token,security.TokenElevation)
        if elevation not in (0,1):
            raise ValueError("native token elevation unavailable")
        return sid,session,bool(elevation)
    finally:
        token.Close()


def _native_process_api():
    """Limited query-only process custody. No injection, signals or escalation."""
    import ctypes
    from ctypes import wintypes as w
    kernel=ctypes.WinDLL("kernel32",use_last_error=True)
    class Entry(ctypes.Structure):
        _fields_=[("size",w.DWORD),("usage",w.DWORD),("pid",w.DWORD),
                  ("heap",ctypes.c_size_t),("module",w.DWORD),("threads",w.DWORD),
                  ("parent",w.DWORD),("priority",w.LONG),("flags",w.DWORD),
                  ("executable",w.WCHAR*260)]
    for name,args,result in (
        ("OpenProcess",(w.DWORD,w.BOOL,w.DWORD),w.HANDLE),
        ("CloseHandle",(w.HANDLE,),w.BOOL),
        ("WaitForSingleObject",(w.HANDLE,w.DWORD),w.DWORD),
        ("CreateToolhelp32Snapshot",(w.DWORD,w.DWORD),w.HANDLE),
        ("Process32FirstW",(w.HANDLE,ctypes.POINTER(Entry)),w.BOOL),
        ("Process32NextW",(w.HANDLE,ctypes.POINTER(Entry)),w.BOOL),
        ("QueryFullProcessImageNameW",(w.HANDLE,w.DWORD,w.LPWSTR,ctypes.POINTER(w.DWORD)),w.BOOL),
        ("GetProcessTimes",(w.HANDLE,)+ (ctypes.POINTER(w.FILETIME),)*4,w.BOOL)):
        func=getattr(kernel,name);func.argtypes=args;func.restype=result
    def parents():
        handle=kernel.CreateToolhelp32Snapshot(2,0)
        if not handle or handle==ctypes.c_void_p(-1).value:
            raise ValueError("native ancestry unavailable")
        try:
            row=Entry();row.size=ctypes.sizeof(row)
            ctypes.set_last_error(0)
            ok=kernel.Process32FirstW(handle,ctypes.byref(row))
            rows={}
            while ok:
                rows[int(row.pid)]=int(row.parent)
                ok=kernel.Process32NextW(handle,ctypes.byref(row))
            if not rows or ctypes.get_last_error()!=18:
                raise ValueError("native ancestry incomplete")
            return rows
        finally:
            kernel.CloseHandle(handle)
    def read(handle,pid,ancestry):
        if kernel.WaitForSingleObject(handle,0)!=258 or pid not in ancestry:
            raise ValueError("native process no longer live")
        name=ctypes.create_unicode_buffer(32768);length=w.DWORD(len(name))
        times=[w.FILETIME() for _ in range(4)]
        if (not kernel.QueryFullProcessImageNameW(handle,0,name,ctypes.byref(length))
                or not kernel.GetProcessTimes(handle,*(ctypes.byref(item) for item in times))):
            raise ValueError("native process identity unavailable")
        token=_query_process_token(handle)
        first=times[0]
        return ProcessSnapshot(pid,ancestry[pid],(first.dwHighDateTime<<32)|first.dwLowDateTime,
                               PureWindowsPath(name.value),token)
    return kernel,parents,read


def bind_held_clone_path(raw,canonical,opened,reopened, *, service=False):
    """Only normalize an already pinned object to the same independently pinned object."""
    if (not _process(raw,expected_elevation=service) or not _path(canonical)
            or canonical.anchor.casefold()!=raw.image.anchor.casefold()
            or (opened.identity,opened.size,opened.modified)!=
               (reopened.identity,reopened.size,reopened.modified)):
        raise ValueError("native clone path identity mismatch")
    return replace(raw,image=canonical)


def _normalized_dos_image(handle):
    """Win32 handle-derived normalized DOS path; no UNC, device or caller path."""
    import ctypes
    from ctypes import wintypes as w
    api=ctypes.WinDLL("kernel32",use_last_error=True).GetFinalPathNameByHandleW
    api.argtypes=(w.HANDLE,w.LPWSTR,w.DWORD,w.DWORD)
    api.restype=w.DWORD
    buf=ctypes.create_unicode_buffer(32768)
    count=api(int(handle),buf,len(buf),0)
    prefix=chr(92)*2+"?"+chr(92)
    if not 0<count<len(buf) or not buf.value.startswith(prefix):
        raise ValueError("normalized native clone image unavailable")
    canonical=PureWindowsPath(buf.value[len(prefix):])
    if not _path(canonical):
        raise ValueError("normalized native clone image not fixed DOS path")
    return canonical


def _read_held_digest(obj):
    from hashlib import sha256
    import win32file
    if not 0<obj.size<=16*1024*1024:
        raise ValueError("unverified registered uninstaller size")
    digest=sha256();remaining=obj.size
    while remaining:
        status,data=win32file.ReadFile(obj.handle,min(remaining,1024*1024))
        if status!=0 or not data or len(data)>remaining:
            raise ValueError("unverified held image read")
        digest.update(data);remaining-=len(data)
    return digest.hexdigest()


from contextlib import contextmanager, ExitStack


class _NativeTransportUnavailable(ValueError):
    def __init__(self,code):
        self.code=code
        super().__init__("native uninstall transport unavailable")


@contextmanager
def hold_native_uninstall_transport(*, service=False):
    """Hold exact current packaged process chain and file handles during review.

    Native read-only candidate capability. A matching chain is not a consent,
    a data-deletion admission or a Desktop singleton reservation. No public
    command line entry point. All handles are released on any failure.
    """
    import os,sys
    if sys.platform!="win32" or getattr(sys,"frozen",False) is not True:
        raise _NativeTransportUnavailable(21)
    from .windows_uninstall_prompt import _interactive_standard_token,_interactive_service_admin_token
    from .windows_security import (_hold_approved_reset_root,_hold_reset_handle,
                                   _reset_handle_metadata,check_program_acl,current_sid)
    import win32api,win32file
    if type(service) is not bool:
        raise _NativeTransportUnavailable(21)
    interact=_interactive_service_admin_token if service else _interactive_standard_token
    def scope():
        if service:
            from .data_reset_quiescence import _desktop_scm_state
            if _desktop_scm_state()!="missing":
                raise ValueError("Service registration is present or unknown")
            return read_registered_service_member()
        return (*read_registered_member(),None)
    if not interact():
        raise _NativeTransportUnavailable(21)
    stage=22
    try:
        local,registered,program=scope()
        stage=31
        kernel,parents,read=_native_process_api()
        own=os.getpid()
        with ExitStack() as held:
            handles={}
            def open_process(pid):
                if type(pid) is not int or pid<=0 or pid in handles:
                    raise ValueError("native process identity invalid")
                handle=kernel.OpenProcess(0x100000|0x1000,False,pid)
                if not handle:
                    raise ValueError("native process not accessible")
                held.callback(kernel.CloseHandle,handle)
                handles[pid]=handle
                return read(handle,pid,parents())
            stage=32
            helper=open_process(own)
            stage=33
            parent=open_process(helper.parent_pid)
            bootstrap=None
            if parent.image==helper.image:
                bootstrap=parent
                stage=34
                clone=open_process(parent.parent_pid)
            else:
                clone=parent
            stage=35
            original=open_process(clone.parent_pid)
            # QueryFullProcessImageName can report an 8.3 spelling (the
            # actual hosted trace rejected the clone before digest read).
            # Pin every raw ancestor and the raw image first; independently
            # pin every normalized ancestor and image to prove both names
            # are the same non-reparse single-link object. The immutable
            # product policy still requires normalized local/Temp below.
            raw_clone=clone
            stage=26
            if not _process(raw_clone,expected_elevation=service):
                raise ValueError("unverified raw uninstall clone")
            held.enter_context(_hold_approved_reset_root(raw_clone.image.parent))
            raw_volume=win32api.GetVolumeInformation(raw_clone.image.anchor)[1]&0xffffffff
            raw_object=held.enter_context(_hold_reset_handle(raw_clone.image,directory=False,
                volume=raw_volume,acl_owner=None,read_content=True))
            canonical=_normalized_dos_image(raw_object.handle)
            held.enter_context(_hold_approved_reset_root(canonical.parent))
            normal_volume=win32api.GetVolumeInformation(canonical.anchor)[1]&0xffffffff
            canonical_object=held.enter_context(_hold_reset_handle(canonical,directory=False,
                volume=normal_volume,acl_owner=None,read_content=True))
            clone=bind_held_clone_path(raw_clone,canonical,raw_object,canonical_object,service=service)
            snap=TransportSnapshot(local,registered,original,clone,helper,bootstrap,program)
            stage=_transport_rejection_code(snap,service=service)
            if stage!=0:
                raise ValueError("unverified native uninstall chain")
            stage=42
            if helper.token[0]!=current_sid():
                raise ValueError("unverified native uninstall token owner")
            stage=26
            check_program_acl(clone.image)
            image_objects={clone.image:(canonical_object,normal_volume)}
            for path in (registered,helper.image):
                # Exact NTFS path, no replaceable ancestors, no write/delete
                # sharing on the held image itself. No path supplied by CLI.
                held.enter_context(_hold_approved_reset_root(path.parent))
                serial=win32api.GetVolumeInformation(path.anchor)[1]&0xffffffff
                obj=held.enter_context(_hold_reset_handle(path,directory=False,
                         volume=serial,acl_owner=None,read_content=True))
                check_program_acl(path,trust_current_owner=not service)
                if service:
                    for folder in path.parents:
                        if not folder.is_relative_to(program):
                            break
                        check_program_acl(folder,trust_current_owner=False)
                        if folder==program:
                            break
                image_objects[path]=(obj,serial)
            if len({obj.identity for obj,_ in image_objects.values()})!=3:
                raise ValueError("unverified distinct installed images")
            stage=27
            first=image_objects[registered][0]
            second=image_objects[clone.image][0]
            digests=(_read_held_digest(first),_read_held_digest(second))
            active=True
            def live():
                if not active or not interact() or scope()!=(local,registered,program):
                    raise ValueError("native uninstall scope changed")
                ancestry=parents()
                instances={pid:read(handle,pid,ancestry) for pid,handle in handles.items()}
                if instances[clone.pid]!=raw_clone or _normalized_dos_image(raw_object.handle)!=clone.image:
                    raise ValueError("native clone image spelling or process changed")
                current_raw=_reset_handle_metadata(raw_object.handle,directory=False,volume=raw_volume)
                current_normal=_reset_handle_metadata(canonical_object.handle,directory=False,volume=normal_volume)
                current_clone=bind_held_clone_path(instances[clone.pid],clone.image,current_raw,current_normal,service=service)
                return TransportSnapshot(local,registered,instances[original.pid],
                       current_clone,instances[own],
                       instances[bootstrap.pid] if bootstrap is not None else None,program)
            def intact():
                if not active:
                    return False
                for old,serial in (*image_objects.values(),(raw_object,raw_volume)):
                    now=_reset_handle_metadata(old.handle,directory=False,volume=serial)
                    if (now.identity,now.size,now.modified)!=(old.identity,old.size,old.modified):
                        return False
                return True
            def verified():
                try:
                    return live()==snap and verify_held_uninstall_transport(live,lambda _:digests,intact,service=service)
                except Exception:
                    return False
            stage=24
            if not verified():
                raise ValueError("native uninstall transport attestation failed")
            if service:
                # The machine scope must never borrow or reserve a user's
                # local Desktop singleton. This is read-only proof only.
                try:
                    yield verified
                finally:
                    active=False
                return
            @contextmanager
            def hold_for_review():
                # Native handle value obtained only from DuplicateHandle into
                # the verified clone, never supplied by command line or UI.
                from .windows_uninstall_desktop_fence import _hold_fresh_desktop_fence_handle
                import ctypes
                from ctypes import wintypes as w
                if not verified():
                    raise ValueError("native uninstall chain no longer verified")
                process=kernel.OpenProcess(0x100000|0x1000|0x40,False,clone.pid)
                if not process:
                    raise ValueError("native clone is unavailable")
                try:
                    if read(process,clone.pid,parents())!=raw_clone:
                        raise ValueError("native clone changed")
                    kernel.GetCurrentProcess.argtypes=()
                    kernel.GetCurrentProcess.restype=w.HANDLE
                    kernel.DuplicateHandle.argtypes=(w.HANDLE,w.HANDLE,w.HANDLE,
                                  ctypes.POINTER(w.HANDLE),w.DWORD,w.BOOL,w.DWORD)
                    kernel.DuplicateHandle.restype=w.BOOL
                    compare=ctypes.WinDLL("kernelbase",use_last_error=True).CompareObjectHandles
                    compare.argtypes=(w.HANDLE,w.HANDLE)
                    compare.restype=w.BOOL
                    own_process=kernel.GetCurrentProcess()
                    with _hold_fresh_desktop_fence_handle() as (mutex,held_mutex):
                        if not held_mutex() or not verified() or read(process,clone.pid,parents())!=raw_clone:
                            raise ValueError("native clone fence changed")
                        remote=w.HANDLE()
                        if not kernel.DuplicateHandle(own_process,int(mutex),
                                      process,ctypes.byref(remote),0,False,2) or not remote.value:
                            raise ValueError("native clone fence transfer unavailable")
                        running=True
                        def still_held():
                            nonlocal running
                            if not running:
                                return False
                            try:
                                if not held_mutex() or not verified() or read(process,clone.pid,parents())!=raw_clone:
                                    running=False
                                    return False
                                # Duplicate a readback reference into this
                                # helper; never close the clone's handle.
                                back=w.HANDLE()
                                if (not kernel.DuplicateHandle(process,remote,own_process,
                                                  ctypes.byref(back),0,False,2) or not back.value):
                                    running=False
                                    return False
                                try:
                                    running=bool(compare(int(mutex),back))
                                    return running
                                finally:
                                    kernel.CloseHandle(back)
                            except Exception:
                                running=False
                                return False
                        try:
                            if not still_held():
                                raise ValueError("native clone fence readback unverified")
                            yield still_held
                        finally:
                            running=False
                finally:
                    kernel.CloseHandle(process)

            def reserve():
                try:
                    with hold_for_review() as held_review:
                        return held_review() is True
                except Exception:
                    return False

            verified.reserve_desktop_for_clone=reserve
            verified.hold_desktop_for_clone=hold_for_review
            try:
                yield verified
            finally:
                active=False
    except _NativeTransportUnavailable:
        raise
    except Exception:
        raise _NativeTransportUnavailable(stage) from None


def probe_current_uninstall_lifetime():
    """Read-only identity/one mutex lifetime attestation; no reset or removal."""
    try:
        with hold_native_uninstall_transport() as checked:
            if not checked():
                return 24
            return 0 if checked.reserve_desktop_for_clone() is True else 25
    except _NativeTransportUnavailable as exc:
        return exc.code
    except Exception:
        return 25



@contextmanager
def hold_verified_uninstall_review():
    """Candidate only: keep transport and exact singleton custody throughout consent.

    A completed probe returned after its helper exits is not a live review.
    This function cannot be invoked from a public command or HTTP route.
    """
    from inspect import getattr_static
    with hold_native_uninstall_transport() as checked:
        hold=getattr_static(checked,"hold_desktop_for_clone",None)
        if not callable(checked) or checked() is not True or not callable(hold):
            raise ValueError("held native uninstall review unavailable")
        with hold() as fence:
            active=True
            def authorized():
                nonlocal active
                if not active:
                    return False
                try:
                    active=checked() is True and fence() is True
                except Exception:
                    active=False
                return active
            try:
                if not authorized():
                    raise ValueError("held native uninstall review changed")
                yield authorized
            finally:
                active=False
