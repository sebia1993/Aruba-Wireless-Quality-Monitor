"""Candidate-only Windows Desktop singleton reservation for uninstall review.

This capability is not B/C admission, does not launch or terminate anything,
and has no data-reset or Inno entry point. The eventual transport must keep
the exact same mutex alive through program removal, not merely the helper.
"""
from contextlib import contextmanager
import re
import sys

from .windows_security import current_sid

_SID=re.compile(r"S-1-(?:[0-9]{1,14}-){1,14}[0-9]{1,10}", re.ASCII)


def desktop_fence_name(sid):
    if type(sid) is not str or not _SID.fullmatch(sid):
        raise ValueError("unverified Desktop singleton owner")
    return "Local\\AWQM.Desktop."+sid


@contextmanager
def _hold_fresh_desktop_fence_handle():
    """Create the same per-session/current-SID name used by normal Desktop.

    Reject an existing mutex; do not adopt, wait on or release another
    process's object. The returned closure is valid only while our original
    handle remains held. No caller-supplied SID/path or operation parameters.
    """
    if sys.platform!="win32":
        raise ValueError("native Desktop singleton unavailable")
    import win32api, win32event
    owner=current_sid()
    name=desktop_fence_name(owner)
    try:
        handle=win32event.CreateMutex(None,False,name)
        status=win32api.GetLastError()
    except Exception:
        raise ValueError("native Desktop singleton creation unconfirmed") from None
    active=False
    try:
        if status!=0:
            raise ValueError("Desktop singleton already present or unconfirmed")
        active=True
        def held():
            try:
                return active and current_sid()==owner
            except Exception:
                return False
        if held() is not True:
            raise ValueError("Desktop singleton owner changed")
        yield handle,held
    finally:
        active=False
        handle.Close()


@contextmanager
def hold_fresh_desktop_fence():
    with _hold_fresh_desktop_fence_handle() as (_,held):
        yield held
