"""Service-only protected new output and pointer publication on fixed NTFS.

An elevated interactive operator is not the dedicated Service principal.
Never inherit the caller's default owner/DACL on new external stages or
the active selection pointer. Existing files' ACLs are never repaired.
"""
from pathlib import Path
from contextlib import contextmanager
import os,re,sys
from uuid import uuid4

_ADMIN="S-1-5-32-544"
_SYSTEM="S-1-5-18"


def _attributes(sid,*,directory):
    import pywintypes,win32security
    if (type(sid) is not str or not re.fullmatch(r"S-1-(?:[0-9]{1,14}-){1,14}[0-9]{1,10}",sid)
            or sid in (_ADMIN,_SYSTEM)):
        raise PermissionError("dedicated Service principal required")
    inherit="OICI" if directory else ""
    attrs=pywintypes.SECURITY_ATTRIBUTES()
    attrs.bInheritHandle=False
    # Elevated Administrators group is the explicit owner; the verified
    # dedicated Service SID has full access without inheriting caller SID.
    attrs.SECURITY_DESCRIPTOR=win32security.ConvertStringSecurityDescriptorToSecurityDescriptor(
        f"O:BAD:P(A;{inherit};FA;;;{sid})(A;{inherit};FA;;;SY)(A;{inherit};FA;;;BA)",
        win32security.SDDL_REVISION_1)
    return attrs


def _check_created(handle,sid,*,directory):
    import win32security as sec
    from ntsecuritycon import FILE_ALL_ACCESS
    descriptor=sec.GetSecurityInfo(handle,sec.SE_FILE_OBJECT,
        sec.OWNER_SECURITY_INFORMATION|sec.DACL_SECURITY_INFORMATION)
    if (sec.ConvertSidToStringSid(descriptor.GetSecurityDescriptorOwner())!=_ADMIN
            or not descriptor.GetSecurityDescriptorControl()[0]&sec.SE_DACL_PROTECTED):
        raise PermissionError("new Service object owner/ACL not verified")
    acl=descriptor.GetSecurityDescriptorDacl()
    if acl is None or acl.GetAceCount()!=3:raise PermissionError("new Service object ACL not verified")
    principals=set()
    for i in range(acl.GetAceCount()):
        ace=acl.GetAce(i)
        if (len(ace)!=3 or ace[0][0]!=0 or ace[0][1]!=(3 if directory else 0)
                or ace[1]&FILE_ALL_ACCESS!=FILE_ALL_ACCESS):
            raise PermissionError("new Service object ACL not verified")
        principal=sec.ConvertSidToStringSid(ace[2]);principals.add(principal)
    if principals!={sid,_SYSTEM,_ADMIN}:raise PermissionError("new Service object ACL not verified")


def mkdir_service_stage(path,sid):
    import win32api,win32con,win32file
    from .windows_manual_history_lease import _pin
    path=Path(path)
    info=win32api.GetVolumeInformation(path.anchor)
    if win32file.GetDriveType(path.anchor)!=win32con.DRIVE_FIXED or len(info)!=5 or info[4]!="NTFS":
        raise PermissionError("Service stage requires fixed NTFS")
    win32file.CreateDirectory(str(path),_attributes(sid,directory=True))
    with _pin(path,directory=True,volume=info[1]&0xffffffff,owner=sid) as (handle,_):
        _check_created(handle,sid,directory=True)


@contextmanager
def open_service_stage_file(path,sid):
    """Exclusive create, explicit Service ACL before any content is written."""
    import msvcrt,win32file,win32con
    from .storage_locations import _data_stat
    path=Path(path)
    attrs=_attributes(sid,directory=False)
    handle=win32file.CreateFile(str(path),win32con.GENERIC_WRITE|win32con.READ_CONTROL,0,attrs,
        win32con.CREATE_NEW,win32file.FILE_FLAG_OPEN_REPARSE_POINT|win32con.FILE_FLAG_WRITE_THROUGH,None)
    fd=None
    try:
        _check_created(handle,sid,directory=False)
        raw=handle.Detach()
        handle=None
        try:fd=msvcrt.open_osfhandle(raw,os.O_WRONLY|getattr(os,"O_BINARY",0))
        except BaseException:
            win32file.CloseHandle(raw);raise
        with os.fdopen(fd,"wb") as output:
            fd=None
            _data_stat(os.fstat(output.fileno()))
            yield output
    finally:
        if fd is not None:os.close(fd)
        if handle is not None:handle.Close()


def publish_service_selection(path,payload,sid,*,authorized,current_expected):
    """Verify private staged pointer *before* atomic replacement.

    Existing selection ACL and current exact plan/owner are checked. A
    failure before replace leaves the prior pointer untouched; after
    uncertainty never switch back by guess or silently select the old root.
    """
    from .windows_security import check_acl
    from .storage_locations import _data_stat,_directory
    if not callable(authorized) or not callable(current_expected) or authorized() is not True or current_expected() is not True:raise PermissionError("Service authority changed")
    path=Path(path)
    parent,identity=_directory(path.parent)
    if parent!=path.parent:raise PermissionError("Service pointer parent changed")
    check_acl(parent,sid)
    try:
        expected=_data_stat(path.lstat())
        check_acl(path,sid)
    except FileNotFoundError:expected=None
    temp=parent/(".awqm-"+uuid4().hex+".awqm.tmp")
    with open_service_stage_file(temp,sid) as output:
        if output.write(payload)!=len(payload):raise OSError("incomplete Service selection")
        output.flush();os.fsync(output.fileno())
        proof=_data_stat(os.fstat(output.fileno()))
    check_acl(temp,sid)
    if temp.read_bytes()!=payload or _data_stat(temp.lstat())!=proof:raise ValueError("staged Service selection changed")
    try:before=_data_stat(path.lstat())
    except FileNotFoundError:before=None
    if (before!=expected or _directory(parent)[1]!=identity or authorized() is not True
            or current_expected() is not True or _data_stat(temp.lstat())!=proof):
        raise PermissionError("Service selection changed before publication")
    os.replace(temp,path)
    check_acl(path,sid)
    if (_data_stat(path.lstat())!=proof or path.read_bytes()!=payload or authorized() is not True):
        raise ValueError("Service selection publication not verified")
