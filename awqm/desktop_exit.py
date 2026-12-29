"""Native recovery for a desktop that cannot pump messages.

Only the active packaged desktop publishes a PID, never the launcher or a
recovery/reset process. A second launch uses the current logon session's
mapping, checks the token and image and holds the same handle throughout.
"""
from contextlib import contextmanager
import ctypes
from ctypes import wintypes
import mmap
import os
import struct
import sys

FORCED_EXIT = 105
_WAIT_TIMEOUT = 258
_active = None


def _mapping(sid):
    return mmap.mmap(-1, 4, tagname="Local\\AWQM.Desktop.Active." + sid)


def _pid(mapping):
    return struct.unpack("<I", mapping[:4])[0]


def _gate(sid, pid):
    import win32event
    return win32event.CreateMutex(None, False, f"Local\\AWQM.Desktop.Safety.{sid}.{pid}")


@contextmanager
def _acquire(handle, *, wait=False):
    import win32event
    status = win32event.WaitForSingleObject(handle, win32event.INFINITE if wait else 0)
    acquired = status in (0, 128)  # acquired normally or after owner exit
    try:
        yield acquired
    finally:
        if acquired:
            win32event.ReleaseMutex(handle)


@contextmanager
def desktop_active(sid):
    """Keep recovery available through GUI teardown and the actual writer drain."""
    global _active
    if not getattr(sys, "frozen", False):
        yield
        return
    gate = _gate(sid, os.getpid())
    try:
        with _mapping(sid) as shared:
            _active = gate
            shared[:4] = struct.pack("<I", os.getpid())
            try:
                yield
            finally:
                with _acquire(gate, wait=True):
                    shared[:4] = bytes(4)
                    _active = None
    finally:
        gate.Close()


@contextmanager
def protected_storage():
    """Exclude a force request from destructive relocation and restore commits."""
    gate = _active
    if gate is None:
        yield
        return
    with _acquire(gate, wait=True) as acquired:
        if not acquired:
            raise RuntimeError("저장소 작업을 보호할 수 없습니다.")
        yield


def confirm_loss(hwnd):
    import win32con as c
    import win32gui as g
    return g.MessageBox(hwnd,
        "저장 중인 측정값이나 설정이 유실될 수 있습니다. 다시 실행한 뒤 저장 결과를 확인하세요.\n\n"
        "이 PC의 AWQM을 지금 강제 종료할까요?\n‘아니요’를 선택하면 계속 기다립니다.",
        "AWQM 강제 종료 확인", c.MB_YESNO | c.MB_DEFBUTTON2 | c.MB_ICONWARNING) == c.IDYES


def force_current(shutdown, remove_tray):
    gate = _active
    if gate is None:
        return False
    with _acquire(gate) as acquired:
        if not acquired or shutdown.completed or not (shutdown.failed or shutdown.timed_out):
            return False
        try:
            remove_tray()
        finally:
            if not shutdown.completed:
                os._exit(FORCED_EXIT)
    return False


def responsive(hwnd):
    if not hwnd:
        return False
    result = ctypes.c_size_t()
    return bool(ctypes.windll.user32.SendMessageTimeoutW(
        wintypes.HWND(hwnd), 0, 0, 0, 0x0001 | 0x0002, 1500, ctypes.byref(result)))


def _matches(handle, owner):
    import win32api
    import win32security as security
    token = security.OpenProcessToken(handle, 8)
    current = security.OpenProcessToken(win32api.GetCurrentProcess(), 8)
    try:
        sid = security.GetTokenInformation(token, security.TokenUser)[0]
        if (security.ConvertSidToStringSid(sid) != owner
                or security.GetTokenInformation(token, security.TokenSessionId)
                != security.GetTokenInformation(current, security.TokenSessionId)):
            return False
    finally:
        current.Close()
        token.Close()
    size = wintypes.DWORD(32768)
    path = ctypes.create_unicode_buffer(size.value)
    if not ctypes.windll.kernel32.QueryFullProcessImageNameW(
            wintypes.HANDLE(int(handle)), 0, path, ctypes.byref(size)):
        return False
    return os.path.normcase(path.value) == os.path.normcase(sys.executable)


def _confirm_target(valid, confirm, gate, terminate):
    # A normal exit, a newly opened desktop or revoked consent at any stage
    # must not turn an old prompt into authority over a different process.
    if not valid() or not confirm():
        return False
    with _acquire(gate) as acquired:
        if not acquired:
            raise RuntimeError("storage transition busy")
        if not valid():
            return False
        terminate()
        return True


def offer_recovery(owner, window_pid=None, *, original_window=None):
    import win32api
    import win32con as c
    import win32event
    import win32gui as g
    import win32process
    from .desktop_app import WINDOW_CLASS, TITLE
    from .internal_diagnostics import record_suppressed_exception
    title = "AWQM 종료 확인"
    if not getattr(sys, "frozen", False):
        return
    try:
        with _mapping(owner) as shared:
            pid = _pid(shared)
            if not pid or pid == os.getpid() or window_pid not in (None, pid):
                g.MessageBox(0, "AWQM이 시작 또는 종료 중입니다. 잠시 후 다시 실행하세요.", title, c.MB_OK)
                return
            handle = win32api.OpenProcess(0x00100000 | 0x1000 | 1, False, pid)
            try:
                def valid():
                    return (_pid(shared) == pid and win32event.WaitForSingleObject(handle, 0) == _WAIT_TIMEOUT
                            and _matches(handle, owner))

                def confirm():
                    if not confirm_loss(0):
                        return False
                    current = g.FindWindow(WINDOW_CLASS, TITLE) or None
                    if current != original_window or (current and (
                            win32process.GetWindowThreadProcessId(current)[1] != pid or responsive(current))):
                        g.MessageBox(0, "AWQM 창 상태가 바뀌어 강제 종료하지 않았습니다. 다시 실행해 상태를 확인하세요.",
                                     title, c.MB_OK)
                        return False
                    return True

                gate = _gate(owner, pid)
                try:
                    if _confirm_target(valid, confirm, gate,
                                       lambda: win32process.TerminateProcess(handle, FORCED_EXIT)):
                        if win32event.WaitForSingleObject(handle, 10000) != 0:
                            raise RuntimeError("desktop exit unconfirmed")
                        # Release the singleton immediately. The pre-exit prompt already
                        # explains how to check for unsaved work on the next launch.
                        return
                finally:
                    gate.Close()
            finally:
                handle.Close()
    except Exception as exc:
        record_suppressed_exception("desktop_app.recovery", exc)
        g.MessageBox(0, "실행 중인 AWQM의 권한 또는 종료 결과를 확인할 수 없습니다. 다시 확인하세요.",
                     title, c.MB_ICONWARNING)
