"""Read-only uninstall transport predicates; no launch, consent or removal API.

A future native adapter must derive all snapshots from held live process and
image handles and use the registered current-user uninstaller. These predicates
are only a necessary condition; they cannot grant B/C or prove the Desktop
singleton is held. In particular, a matching path or digest alone is insufficient.
"""
from dataclasses import dataclass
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


def _process(row):
    if (type(row) is not ProcessSnapshot or not _path(row.image)
            or any(type(x) is not int or x<=0 for x in (row.pid,row.parent_pid,row.created))
            or type(row.token) is not tuple or len(row.token)!=3):
        return False
    sid,session,elevated=row.token
    return (type(sid) is str and _SID.fullmatch(sid) is not None
            and type(session) is int and session>0 and elevated is False)


def matches_uninstall_transport(snapshot):
    """Check immutable shape and chain before reading any image content."""
    if (type(snapshot) is not TransportSnapshot or not _path(snapshot.local)
            or not _path(snapshot.registered)):
        return False
    original,clone,helper=snapshot.original,snapshot.clone,snapshot.helper
    if not all(_process(row) for row in (original,clone,helper)):
        return False
    local=snapshot.local
    return bool(
        snapshot.registered.parent==local/"Programs"/"AWQM Setup"/"Uninstall"
        and _UNINSTALLER.fullmatch(snapshot.registered.name)
        and original.image==snapshot.registered
        and clone.image.is_relative_to(local/"Temp") and clone.image!=local/"Temp"
        and clone.image.suffix.casefold() in (".tmp",".exe")
        and clone.image!=original.image
        and helper.image==local/"Programs"/"AWQM"/"AWQM.exe"
        and len({row.pid for row in (original,clone,helper)})==3
        and original.parent_pid not in {row.pid for row in (original,clone,helper)}
        and clone.parent_pid==original.pid and helper.parent_pid==clone.pid
        and original.created<clone.created<helper.created
        and original.token==clone.token==helper.token)


def verify_held_uninstall_transport(read_live, image_digests, handles_held):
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
        if not matches_uninstall_transport(before):
            return False
        pair=image_digests(before)
        if (type(pair) is not tuple or len(pair)!=2
                or any(type(value) is not str or not _DIGEST.fullmatch(value) for value in pair)
                or pair[0]!=pair[1] or handles_held() is not True):
            return False
        after=read_live()
        return after==before and matches_uninstall_transport(after) and handles_held() is True
    except (OSError,ValueError,TypeError,RuntimeError):
        return False
