"""Observation-only installed Desktop singleton proof for disposable hosted users.

This is not an uninstaller helper. It neither grants B/C authority nor calls
any reset runner; the fixture, not Inno, owns its temporary mutex.
"""
import ctypes
from ctypes import wintypes
import os
from pathlib import Path
import re
import subprocess
import sys


def desktop_mutex_name(sid):
    if type(sid) is not str or not re.fullmatch(r"S-1-(?:[0-9]{1,14}-){1,14}[0-9]{1,10}",sid):
        raise ValueError("Unverified Desktop SID")
    return "Local\\AWQM.Desktop." + sid


def observe_singleton_relaunch(app, local, *, sid, username, still_reviewing):
    """Hold the production mutex name, not the machine collection owner.

    This call is permitted only while a live, original-owned uninstaller
    confirmation is observed in an isolated hosted test. Never close a
    pre-existing Desktop or use credentials, endpoints, or reset options.
    """
    result = {"owner":"fixture_only", "state":"not_observed",
              "relaunch":"not_attempted", "b_c_activation":"disabled"}
    if (sys.platform != "win32"
            or type(username) is not str or not re.fullmatch(r"AwqmDesk[0-9a-f]{8}",username,re.IGNORECASE)
            or not callable(still_reviewing) or still_reviewing() is not True):
        return result
    # The hosted parent enforces RUNNER_ENVIRONMENT before native profile
    # logon. Its environment is deliberately not inherited by this user.
    security=ctypes.WinDLL("advapi32",use_last_error=True)
    get_user=security.GetUserNameW
    get_user.argtypes=(wintypes.LPWSTR,ctypes.POINTER(wintypes.DWORD))
    get_user.restype=wintypes.BOOL
    buf=ctypes.create_unicode_buffer(257)
    size=wintypes.DWORD(len(buf))
    user_local=os.environ.get("LOCALAPPDATA")
    if (not get_user(buf,ctypes.byref(size)) or buf.value.casefold()!=username.casefold()
            or not user_local or Path(user_local).resolve(strict=True)!=Path(local).resolve(strict=True)):
        return {**result,"state":"disposable_profile_unverified"}
    exact = (Path(local)/"Programs"/"AWQM"/"AWQM.exe").resolve(strict=True)
    if Path(app).resolve(strict=True) != exact or not exact.is_file():
        return {**result,"state":"installed_image_unverified"}

    kernel=ctypes.WinDLL("kernel32",use_last_error=True)
    user=ctypes.WinDLL("user32",use_last_error=True)
    create=kernel.CreateMutexW
    create.argtypes=(wintypes.LPVOID,wintypes.BOOL,wintypes.LPCWSTR)
    create.restype=wintypes.HANDLE
    close=kernel.CloseHandle
    close.argtypes=(wintypes.HANDLE,)
    close.restype=wintypes.BOOL
    find=user.FindWindowW
    find.argtypes=(wintypes.LPCWSTR,wintypes.LPCWSTR)
    find.restype=wintypes.HWND
    name=desktop_mutex_name(sid)
    if find("AWQM.Desktop",None):
        return {**result,"state":"desktop_already_present"}

    ctypes.set_last_error(0)
    holder=create(None,False,name)
    error=ctypes.get_last_error()
    if not holder:
        return {**result,"state":"fixture_mutex_unavailable"}
    try:
        if error==183:
            return {**result,"state":"preexisting_mutex_not_adopted"}
        if error:
            return {**result,"state":"fixture_mutex_unverified"}
        if still_reviewing() is not True or find("AWQM.Desktop",None):
            return {**result,"state":"review_or_desktop_changed"}
        entrant=subprocess.Popen([str(exact),"--start-in-tray"],cwd=exact.parent,
                                 stdin=subprocess.DEVNULL,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
        try:
            status=entrant.wait(timeout=12)
        except subprocess.TimeoutExpired:
            entrant.kill()
            entrant.wait(timeout=5)
            return {**result,"state":"fixture_mutex_held","relaunch":"did_not_exit"}
        if status!=0 or find("AWQM.Desktop",None) or still_reviewing() is not True:
            return {**result,"state":"fixture_mutex_held","relaunch":"not_proven"}
        return {**result,"state":"fixture_mutex_held","relaunch":"exited_without_desktop"}
    finally:
        if not close(holder):
            raise RuntimeError("Fixture Desktop singleton release unconfirmed")
