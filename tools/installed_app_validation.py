"""Exercise installed Windows shortcuts and the download on a disposable profile."""

import argparse
from contextlib import ExitStack, closing
from dataclasses import dataclass
import ctypes
import errno
import hashlib
import json
import os
from pathlib import Path
import subprocess
import re
import sqlite3
import secrets
import socket
import struct
import uuid
import sys
import tempfile
import time
from ctypes import wintypes
from urllib.error import HTTPError
from urllib.parse import urlsplit
from urllib.request import ProxyHandler, Request, build_opener
from urllib.parse import parse_qs


def wait_for(description, probe, timeout=45):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        value = probe()
        if value:
            return value
        time.sleep(0.2)
    raise TimeoutError(description)


def desktop_api(opener, base, token, *, stage=None, timeout=5):
    def call(data):
        request = Request(base + "/api/desktop/devices", method="POST",
                          data=json.dumps(data).encode(),
                          headers={"Origin": base, "X-AWQM-Settings": token, "Content-Type": "application/json"})
        if stage is not None:stage("waiting_headers")
        with opener.open(request, timeout=timeout) as response:
            if stage is not None:stage("waiting_body")
            value=json.load(response)
            if stage is not None:stage("body_received")
            return value
    return call


def _prior_seed_storage_state(db_path):
    """Failure-only, nonwaiting SQLite read; categories, never column values."""
    try:
        path=db_path.resolve(strict=True)
    except FileNotFoundError:
        return "db_missing"
    except OSError:
        return "db_unavailable"
    try:
        with closing(sqlite3.connect(path.as_uri()+"?mode=ro",uri=True,timeout=0)) as db:
            db.execute("BEGIN")
            tables={row[0] for row in db.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name IN ('profiles','shared_account')")}
            profiles="table_missing"
            shared="table_missing"
            if "profiles" in tables:
                count=db.execute("SELECT COUNT(*) FROM profiles").fetchone()[0]
                profiles="zero" if count==0 else "one" if count==1 else "many"
            if "shared_account" in tables:
                count,encrypted=db.execute("SELECT COUNT(*),COUNT(credential) FROM shared_account").fetchone()
                shared="none" if count==0 else "credential_present" if count==encrypted==1 else "credential_absent" if count==1 else "many"
            return "db_present profiles="+profiles+" shared="+shared
    except sqlite3.Error as exc:
        code=getattr(exc,"sqlite_errorcode",0)&0xff
        return "db_locked" if code in (sqlite3.SQLITE_BUSY,sqlite3.SQLITE_LOCKED) else "db_unavailable"
    except OSError:
        return "db_unavailable"


def check_live_dashboard(opener, base, token, expected_profile, *, progress=lambda _phase: None):
    call = desktop_api(opener, base, token)
    for path, method in (("/api/snapshot", "GET"), ("/api/history", "GET"),
                         ("/api/history.csv", "GET"), ("/api/history.html", "GET"),
                         ("/api/demo/jobs", "POST"), ("/api/demo/jobs/cancel", "POST")):
        progress("dashboard checking retired route "+path)
        request = Request(base + path, method=method, headers={"Origin": base})
        try:
            with opener.open(request, timeout=5):
                raise RuntimeError("Retired sample route still accessible: " + path)
        except HTTPError as exc:
            with exc:
                if exc.code != 404:
                    raise RuntimeError("Unexpected status for retired sample route: " + path) from None
    progress("dashboard checking initial device state")
    state = call({"action": "read", "id": "WLC-1", "table": "AP", "page": 0})
    if state["table"]["total"] or any(s["running"] or s["observed_at"] is not None for s in state["slots"]):
        raise RuntimeError("Unstarted dashboard presented observations")
    if state["account"]["has_password"] or state["account"]["remember"]:
        raise RuntimeError("Fresh or migrated installation provided an unexpected common credential")
    saved = [s["profile"] for s in state["slots"] if s["profile"]]
    if any("fingerprint" in profile or "known_hosts" in profile for profile in saved):
        raise RuntimeError("Desktop settings exposed private SSH trust configuration")
    if expected_profile is None:
        if saved:
            raise RuntimeError("Fresh settings contain unexpected devices")
        return
    identity_keys = ("id", "host")
    if len(saved) != 1 or any(saved[0][key] != expected_profile[key] for key in identity_keys):
        raise RuntimeError("Upgrade did not preserve the registered device address")
    call({"action": "configure", "username": "shared-upgrade", "password": secrets.token_urlsafe(24),
          "remember": False, "hosts": [expected_profile["host"]]})
    migrated = call({"action": "read", "id": "WLC-1", "table": "AP", "page": 0})
    if (not migrated["account"]["has_password"] or migrated["account"]["remember"]
            or migrated["account"]["username"] != "shared-upgrade"):
        raise RuntimeError("Could not select a common account after upgrade")
    item = next(s for s in migrated["slots"] if s["id"] == expected_profile["id"])
    if item["running"] or any(item["profile"][key] != expected_profile[key] for key in identity_keys):
        raise RuntimeError("Applying the common account changed device identity or started collection")


def pause_fixture_gui(kernel, stack, thread_id, pid, process):
    """Only the idle, pinned desktop launched in the disposable standard-user trial."""
    kernel.OpenThread.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    kernel.OpenThread.restype = wintypes.HANDLE
    kernel.GetProcessIdOfThread.argtypes = [wintypes.HANDLE]
    kernel.GetProcessIdOfThread.restype = wintypes.DWORD
    kernel.SuspendThread.argtypes = kernel.ResumeThread.argtypes = [wintypes.HANDLE]
    thread = kernel.OpenThread(0x0800 | 0x0002, False, thread_id)  # query limited, suspend/resume
    if not thread:
        raise ctypes.WinError(ctypes.get_last_error())
    stack.callback(kernel.CloseHandle, thread)
    if kernel.GetProcessIdOfThread(thread) != pid or kernel.WaitForSingleObject(process, 0) != 0x102:
        raise RuntimeError("Refusing to pause an unrelated GUI thread")

    def resume_on_failure():
        # If the installer fails, let the outer trial close its own app normally.
        if kernel.WaitForSingleObject(process, 0) == 0x102 and kernel.ResumeThread(thread) == -1:
            raise ctypes.WinError(ctypes.get_last_error())

    prior = kernel.SuspendThread(thread)
    if prior == -1:
        raise ctypes.WinError(ctypes.get_last_error())
    stack.callback(resume_on_failure)
    if prior:
        raise RuntimeError("Fixture GUI thread was already suspended")


def _answer_hung_update(user, setup, previous_intact, *, approve, title="AWQM 업데이트 · 강제 종료 확인"):
    """Click only the expected process's native Yes/No dialog on a disposable desktop."""
    user.GetDlgItem.argtypes = (wintypes.HWND, ctypes.c_int)
    user.GetDlgItem.restype = wintypes.HWND
    user.GetClassNameW.argtypes = (wintypes.HWND, wintypes.LPWSTR, ctypes.c_int)
    user.IsWindowEnabled.argtypes = (wintypes.HWND,)
    user.SendMessageTimeoutW.argtypes = (wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM,
                                         wintypes.UINT, wintypes.UINT, ctypes.POINTER(ctypes.c_size_t))
    user.SendMessageTimeoutW.restype = wintypes.LPARAM

    def owned(handle, kind):
        pid = wintypes.DWORD()
        name = ctypes.create_unicode_buffer(64)
        return (handle and user.GetWindowThreadProcessId(handle, ctypes.byref(pid)) and pid.value == setup.pid
                and user.GetClassNameW(handle, name, len(name)) and name.value == kind
                and user.IsWindowVisible(handle) and user.IsWindowEnabled(handle))

    def prompt():
        if setup.poll() is not None:
            raise RuntimeError("Installer exited without a force confirmation")
        dialog = user.FindWindowW("#32770", title)
        if not dialog or not user.IsWindowVisible(dialog):
            return None
        if not owned(dialog, "#32770"):
            raise RuntimeError("Unexpected update dialog owner")
        yes, no = user.GetDlgItem(dialog, 6), user.GetDlgItem(dialog, 7)
        if not owned(yes, "Button") or not owned(no, "Button") or yes == no:
            raise RuntimeError("Missing or unexpected update controls")
        # DM_GETDEFID must report DC_HASDEFID with IDNO. Do not depend on
        # the localized button caption, focus, keyboard layout or Enter key.
        default = ctypes.c_size_t()
        if (not user.SendMessageTimeoutW(dialog, 0x0400, 0, 0, 0x0002, 1000, ctypes.byref(default))
                or default.value != 0x534B0007):
            raise RuntimeError("Update confirmation did not default to No")
        return dialog, yes, no

    expected = wait_for("Missing installer force confirmation", prompt, timeout=90)
    previous_intact()
    if prompt() != expected or not user.PostMessageW(expected[1 if approve else 2], 0x00F5, 0, 0):  # BM_CLICK
        raise RuntimeError("Could not answer the verified installer confirmation")


def _check_update_refusal(entry, user, previous_intact, *, silent):
    """A silent setup and an explicit No must leave the same old process and files."""
    started = time.monotonic()
    setup = subprocess.Popen([entry, "/VERYSILENT", "/SUPPRESSMSGBOXES"] if silent else [entry])
    try:
        if not silent:
            _answer_hung_update(user, setup, previous_intact, approve=False)
        if setup.wait(timeout=90 if silent else 15) != 1 or time.monotonic()-started < 4.5:
            raise RuntimeError("Update did not abort after waiting for the unresponsive desktop")
        previous_intact()
    finally:
        if setup.poll() is None:
            setup.terminate()
            setup.wait(timeout=10)


def _close_recovery_result(user, helper):
    """Wait for the actual OK button on the helper's dialog, not just its HWND."""
    user.GetDlgItem.argtypes = (wintypes.HWND, ctypes.c_int)
    user.GetDlgItem.restype = wintypes.HWND
    user.GetClassNameW.argtypes = (wintypes.HWND, wintypes.LPWSTR, ctypes.c_int)
    user.IsWindowEnabled.argtypes = (wintypes.HWND,)

    def ready():
        if helper.poll() is not None:
            raise RuntimeError("Helper exited without confirming the recovery result")
        dialog = user.FindWindowW("#32770", "AWQM 종료 확인")
        if not dialog:
            return None
        button = user.GetDlgItem(dialog, 1)  # IDOK
        for handle in (dialog, button):
            if not handle or not user.IsWindowVisible(handle) or not user.IsWindowEnabled(handle):
                return None
            owner = wintypes.DWORD()
            if not user.GetWindowThreadProcessId(handle, ctypes.byref(owner)) or owner.value != helper.pid:
                raise RuntimeError("Unexpected recovery result owner")
        kind = ctypes.create_unicode_buffer(64)
        if not user.GetClassNameW(button, kind, len(kind)) or kind.value != "Button":
            raise RuntimeError("Unexpected recovery acknowledgment control")
        return dialog, button

    controls = wait_for("Missing visible recovery result button", ready, timeout=15)
    if ready() != controls or not user.PostMessageW(controls[1], 0x00F5, 0, 0):  # BM_CLICK
        raise RuntimeError("Could not acknowledge the verified recovery result")


def _exercise_candidate_recovery(application, process, pid, window, user, kernel):
    """Hang only the fixture UI thread and relaunch the exact installed image twice."""
    owner = wintypes.DWORD()
    hwnd = window()
    thread = user.GetWindowThreadProcessId(hwnd, ctypes.byref(owner))
    if not thread or owner.value != pid:
        raise RuntimeError("Lost the fixture application before the recovery trial")

    def intact():
        if window() != hwnd or kernel.WaitForSingleObject(process, 0) != 0x102:
            raise RuntimeError("Desktop exited before affirmative consent")

    with ExitStack() as stack:
        pause_fixture_gui(kernel, stack, thread, pid, process)
        for allow in (False, True):
            helper = subprocess.Popen([application])
            try:
                _answer_hung_update(user, helper, intact, approve=allow, title="AWQM 강제 종료 확인")
                if allow:
                    code = wintypes.DWORD()
                    if (kernel.WaitForSingleObject(process, 15000) != 0
                            or not kernel.GetExitCodeProcess(process, ctypes.byref(code)) or code.value != 105):
                        raise RuntimeError("The original process did not exit with the expected code")
                    _close_recovery_result(user, helper)
                try:
                    result = helper.wait(timeout=15)
                except subprocess.TimeoutExpired:
                    phase = "accepted-result" if allow else "decline"
                    visible = []
                    for title in ("AWQM 강제 종료 확인", "AWQM 종료 확인"):
                        dialog = user.FindWindowW("#32770", title)
                        if (dialog and user.GetWindowThreadProcessId(dialog, ctypes.byref(owner))
                                and owner.value == helper.pid and user.IsWindowVisible(dialog)):
                            visible.append(title)
                    raise RuntimeError(f"Recovery helper timeout at {phase}, dialogs={visible}") from None
                if result != 0:
                    raise RuntimeError("Recovery prompt did not close normally")
                if not allow:
                    intact()
            finally:
                if helper.poll() is None:
                    helper.terminate()
                    helper.wait(timeout=10)


def _desktop_mutex_present():
    kernel, _, _, token, _ = _probe_uninstall_native()
    name = "Local\\AWQM.Desktop." + token(kernel.GetCurrentProcess())["user"]
    ctypes.set_last_error(0)
    handle = kernel.OpenMutexW(0x00100000, False, name)
    if not handle:
        error = ctypes.get_last_error()
        if error == 2:  # ERROR_FILE_NOT_FOUND
            return False
        raise ctypes.WinError(error)
    kernel.CloseHandle(handle)
    return True


def _verify_closed_candidate(port, window):
    if window() or _desktop_mutex_present():
        raise RuntimeError("Installed candidate retained its desktop window or singleton")
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        probe.settimeout(5)
        if probe.connect_ex(("127.0.0.1", port)) not in (errno.ECONNREFUSED, 10061):
            raise RuntimeError("Loopback dashboard port closure not confirmed")


def _check_released_databases(*databases):
    """Check the exact existing settings/history files without writing any rows."""
    for path in databases:
        with closing(sqlite3.connect(path.resolve(strict=True).as_uri()+"?mode=rw", uri=True, timeout=0)) as db:
            db.execute("BEGIN IMMEDIATE")
            if db.execute("PRAGMA quick_check").fetchall() != [("ok",)]:
                raise RuntimeError("Installed candidate left an inconsistent database")
            db.rollback()


def close_validated_desktop(window,owner_of,post_exit,wait_process,*,owner,callback_can_exit,
                            window_error,clock=time.monotonic):
    """Close only a window freshly bound to the retained validated process."""
    deadline=clock()+20
    if wait_process(0)==0:
        if callback_can_exit:return
        raise RuntimeError("Installed application exited before the explicit close check")
    while True:
        hwnd=window()
        if hwnd and owner_of(hwnd)==owner:
            posted=post_exit(hwnd)
            if posted:
                if wait_process(max(0,int((deadline-clock())*1000)))!=0:
                    raise RuntimeError("Installed application did not exit when its window closed")
                return
            error=window_error()
            if getattr(error,"winerror",None)!=1400:raise error
        if wait_process(0)==0:
            if callback_can_exit:return
            raise RuntimeError("Installed application exited before the explicit close check")
        if clock()>=deadline:
            raise RuntimeError("Could not verify an owned Desktop window for explicit close")
        # A handle can disappear between discovery and PostMessage. Requery
        # and reauthenticate the owner without mailing a message to another PID.
        time.sleep(min(0.05,max(0,deadline-clock())))

def validate(entry, application, *, installer=False, repeat=False, expected_profile=None,
             legacy_baseline=False, progress=lambda phase: None, check_dashboard=check_live_dashboard,
             while_running=None, replacing=None, unresponsive=False, recovery_trial=False):
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    user32.FindWindowW.argtypes = [wintypes.LPCWSTR, wintypes.LPCWSTR]
    user32.FindWindowW.restype = wintypes.HWND
    user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
    user32.PostMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
    user32.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
    user32.IsIconic.argtypes = [wintypes.HWND]
    user32.IsWindowVisible.argtypes = [wintypes.HWND]
    kernel.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    kernel.OpenProcess.restype = wintypes.HANDLE
    kernel.QueryFullProcessImageNameW.argtypes = [
        wintypes.HANDLE, wintypes.DWORD, wintypes.LPWSTR, ctypes.POINTER(wintypes.DWORD)]
    kernel.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
    kernel.GetExitCodeProcess.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
    kernel.CloseHandle.argtypes = [wintypes.HANDLE]

    def window():
        return user32.FindWindowW("AWQM.Desktop", "Aruba Wireless Quality Monitor")

    def installed_snapshot():
        return tuple((p.stat().st_mtime_ns, hashlib.sha256(p.read_bytes()).hexdigest())
                     for p in (application, application.with_name("VERSION.txt")))
    before = installed_snapshot() if repeat or unresponsive else None
    if replacing:
        old_pid, old_process = replacing
        owner = wintypes.DWORD()
        old_hwnd = window()
        thread_id = user32.GetWindowThreadProcessId(old_hwnd, ctypes.byref(owner))
        if (not installer or not thread_id or owner.value != old_pid
                or kernel.WaitForSingleObject(old_process, 0) != 0x102):
            raise RuntimeError("Previous desktop was not running before the update")
    elif unresponsive:
        raise RuntimeError("Missing disposable desktop for suspended upgrade")
    elif window():
        raise RuntimeError("An existing dashboard window is open")
    with tempfile.TemporaryDirectory(prefix="awqm-first-launch-") as directory, ExitStack() as paused:
        captured = Path(directory) / "browser-url.txt"
        # webbrowser opens this harmless test handler instead of a real browser.
        os.environ["AWQM_CAPTURE_FILE"] = str(captured)
        os.environ["BROWSER"] = f'"{Path(sys.executable).as_posix()}" "{Path(__file__).resolve().as_posix()}" --capture %s'
        if installer:
            if replacing and unresponsive:
                origin = Path(__file__).resolve().parent
                if (not re.fullmatch(r"AWQM-CI-[0-9a-f]{32}", origin.name, re.I)
                        or not origin.parent.samefile(os.environ["ProgramData"])
                        or not re.fullmatch(r"AwqmDesk[0-9a-f]{8}", os.environ["USERNAME"], re.I)
                        or not Path(entry).samefile(origin / "AWQM.exe")):
                    raise RuntimeError("Force qualification requires the isolated hosted installer")

                def previous_intact():
                    found = wintypes.DWORD()
                    if (kernel.WaitForSingleObject(old_process, 0) != 0x102
                            or user32.GetWindowThreadProcessId(old_hwnd, ctypes.byref(found)) != thread_id
                            or found.value != old_pid or installed_snapshot() != before or captured.exists()):
                        raise RuntimeError("Upgrade changed the paused installation before explicit consent")

                pause_fixture_gui(kernel, paused, thread_id, old_pid, old_process)
                progress("checking silent refusal with the previous desktop paused")
                _check_update_refusal(entry, user32, previous_intact, silent=True)
                progress("checking explicit cancellation with the previous desktop paused")
                _check_update_refusal(entry, user32, previous_intact, silent=False)
            # Start the actual upgrade via an ordinary double-click launch.
            started = time.monotonic()
            setup = subprocess.Popen([entry])
            progress(f"installer process started, PID {setup.pid}")
            try:
                if replacing:
                    if unresponsive:
                        progress("checking explicit force consent on the verified installer")
                        _answer_hung_update(user32, setup, previous_intact, approve=True)
                    # Only the downloaded EXE may request shutdown. Do not mistake
                    # the previous window (or a hidden tray window) for a relaunch.
                    progress("waiting for the installer to close the previous desktop")
                    code = wintypes.DWORD()
                    if (kernel.WaitForSingleObject(old_process, 90000) != 0
                            or not kernel.GetExitCodeProcess(old_process, ctypes.byref(code))):
                        raise RuntimeError("Could not verify the previous desktop exit")
                    elapsed_ms = int((time.monotonic() - started) * 1000)
                    if code.value != (105 if unresponsive else 0) or (unresponsive and elapsed_ms < 4500):
                        raise RuntimeError(f"Unexpected previous desktop exit {code.value} after {elapsed_ms} ms")
                    paused.close()
                hwnd = wait_for("Default setup did not automatically open the dashboard", window, timeout=100)
                progress("application window observed")
                if setup.wait(timeout=15) != 0:
                    raise RuntimeError("Default installation reported an error")
            finally:
                if setup.poll() is None:
                    setup.terminate()
        else:
            os.startfile(entry)
            hwnd = wait_for("Shortcut did not open the application", window)
        pid = wintypes.DWORD()
        if not user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid)):
            raise ctypes.WinError(ctypes.get_last_error())
        if replacing and pid.value == old_pid:
            raise RuntimeError("The installed dashboard did not start in a new process")
        process = kernel.OpenProcess(0x00100000 | 0x1000, False, pid.value)
        if not process:
            raise ctypes.WinError(ctypes.get_last_error())
        try:
            size = wintypes.DWORD(32768)
            image = ctypes.create_unicode_buffer(size.value)
            if not kernel.QueryFullProcessImageNameW(process, 0, image, ctypes.byref(size)):
                raise ctypes.WinError(ctypes.get_last_error())
            if not Path(image.value).samefile(application):
                raise RuntimeError("Unexpected executable owns the dashboard")
            try:
                def read_url():
                    if captured.is_file():
                        return captured.read_text(encoding="utf-8").strip()
                address = wait_for("Default dashboard did not request a browser", read_url)
                progress("browser open request observed")
                url = urlsplit(address)
                if url.scheme != "http" or url.hostname != "127.0.0.1" or not url.port:
                    raise RuntimeError("Fresh installation opened an unexpected URL")
                base = f"http://127.0.0.1:{url.port}"
                local = build_opener(ProxyHandler({}))
                if url.path not in ("/", "/devices"):
                    raise RuntimeError("Unexpected local dashboard entry")
                progress("local dashboard document requested")
                progress("browser dashboard GET and body")
                with local.open(base + url.path, timeout=5) as page:
                    if page.status != 200 or "AWQM" not in page.read().decode("utf-8"):
                        raise RuntimeError("Dashboard page not available")
                progress("local dashboard document verified")
                if not legacy_baseline:
                    token = parse_qs(url.fragment)["settings"][0]
                    progress("browser dashboard response verified; checking installed callback")
                    check_dashboard(local, base, token, expected_profile)
                    progress("installed dashboard checks passed")
                    if replacing and not _desktop_mutex_present():
                        raise RuntimeError("Running candidate has no current-user desktop singleton")
                    if not user32.IsWindowVisible(hwnd):
                        # Tray icon succeeded and hid the window: verify SHOW then WM_CLOSE hides without exiting.
                        user32.PostMessageW(hwnd, 0x0111, 109, 0)  # WM_COMMAND: SHOW
                        wait_for("Management window did not open on SHOW", lambda: user32.IsWindowVisible(hwnd), timeout=10)
                        user32.PostMessageW(hwnd, 0x0010, 0, 0)  # WM_CLOSE -> hide to tray
                        wait_for("WM_CLOSE did not hide management window to tray",
                                 lambda: window() == hwnd and not user32.IsWindowVisible(hwnd), timeout=10)
                        with local.open(base + url.path, timeout=5) as page:
                            if page.status != 200:
                                raise RuntimeError("Local dashboard stopped after WM_CLOSE hide")
                        progress("window hide to tray verified")
                    else:
                        # No tray shell in this session (e.g. disposable secondary logon): verify accessible window + HIDE minimizes.
                        user32.PostMessageW(hwnd, 0x0111, 107, 0)  # WM_COMMAND: HIDE -> minimize fallback
                        wait_for("HIDE did not minimize fallback window",
                                 lambda: window() == hwnd and user32.IsIconic(hwnd), timeout=10)
                        user32.PostMessageW(hwnd, 0x0111, 109, 0)  # WM_COMMAND: SHOW
                        wait_for("SHOW did not restore minimized window",
                                 lambda: window() == hwnd and user32.IsWindowVisible(hwnd) and not user32.IsIconic(hwnd), timeout=10)
                        with local.open(base + url.path, timeout=5) as page:
                            if page.status != 200:
                                raise RuntimeError("Local dashboard stopped after HIDE fallback")
                        progress("window fallback accessibility verified")
                if repeat:
                    user32.ShowWindow(hwnd, 6)  # SW_MINIMIZE
                    duplicate = subprocess.Popen([entry])
                    try:
                        if duplicate.wait(timeout=20) != 0:
                            raise RuntimeError("Repeat download did not exit successfully")
                        wait_for("Existing dashboard was not restored",
                                 lambda: window() == hwnd and user32.IsWindowVisible(hwnd) and not user32.IsIconic(hwnd), timeout=15)
                        current_pid = wintypes.DWORD()
                        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(current_pid))
                        if current_pid.value != pid.value or installed_snapshot() != before:
                            raise RuntimeError("Repeat download replaced the app or opened another instance")
                    finally:
                        if duplicate.poll() is None:
                            duplicate.terminate()
                    progress("Existing window restored without reinstalling")
                print("Installed application opened its dashboard")
                if recovery_trial:
                    _exercise_candidate_recovery(application, process, pid.value, window, user32, kernel)
                    _verify_closed_candidate(url.port, window)
                    return
                if while_running:
                    # Keep the original process handle open throughout the upgrade.
                    return while_running((pid.value, process))
            finally:
                # Preserve the callback's original failure (for example its
                # failed reset assertion) if secondary cleanup also races.
                primary=sys.exc_info()[1]
                def owner_of(handle):
                    found=wintypes.DWORD()
                    if user32.GetWindowThreadProcessId(handle,ctypes.byref(found)):
                        return found.value
                try:
                    close_validated_desktop(window,owner_of,
                        lambda handle:user32.PostMessageW(handle,0x0111,105,0),
                        lambda ms:kernel.WaitForSingleObject(process,ms),
                        owner=pid.value,callback_can_exit=while_running is not None or recovery_trial,
                        window_error=lambda:ctypes.WinError(ctypes.get_last_error()))
                    if primary is None and while_running is None and not legacy_baseline and not recovery_trial:
                        candidate_code = wintypes.DWORD()
                        if not kernel.GetExitCodeProcess(process, ctypes.byref(candidate_code)) or candidate_code.value != 0:
                            raise RuntimeError("Installed desktop did not return a normal exit code")
                        if replacing:
                            _verify_closed_candidate(url.port, window)
                            progress("normal exit, closed loopback port and released desktop singleton verified")
                except Exception as cleanup:
                    if primary is None:raise
                    primary.add_note(f"Secondary Desktop cleanup also failed: {type(cleanup).__name__}")
        finally:
            kernel.CloseHandle(process)
    if repeat and installed_snapshot() != before:
        raise RuntimeError("Reopening the download modified the installed program")
    if replacing:
        proof = {"previous_pid": old_pid, "new_pid": pid.value, "previous_exit_code": code.value,
                 "exit_wait_ms": elapsed_ms, "automatic_clean_exit": code.value == 0,
                 "candidate_exit_code": candidate_code.value, "candidate_port_closed": True,
                 "candidate_singleton_released": True}
        if unresponsive:
            proof.update(silent_update_aborted=True, cancellation_preserved_desktop=True,
                         force_default_no=True, explicit_force_consent=True)
        return proof
    return pid.value


def current_profile():
    """Resolve the profile of the actual process token, not the runner's environment."""
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    advapi = ctypes.WinDLL("advapi32", use_last_error=True)
    userenv = ctypes.WinDLL("userenv", use_last_error=True)
    kernel.GetCurrentProcess.restype = wintypes.HANDLE
    kernel.CloseHandle.argtypes = [wintypes.HANDLE]
    advapi.OpenProcessToken.argtypes = [wintypes.HANDLE, wintypes.DWORD, ctypes.POINTER(wintypes.HANDLE)]
    advapi.OpenProcessToken.restype = wintypes.BOOL
    userenv.GetUserProfileDirectoryW.argtypes = [wintypes.HANDLE, wintypes.LPWSTR, ctypes.POINTER(wintypes.DWORD)]
    userenv.GetUserProfileDirectoryW.restype = wintypes.BOOL
    token = wintypes.HANDLE()
    if not advapi.OpenProcessToken(kernel.GetCurrentProcess(), 8, ctypes.byref(token)):
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        value = ctypes.create_unicode_buffer(32768)
        size = wintypes.DWORD(len(value))
        if not userenv.GetUserProfileDirectoryW(token, value, ctypes.byref(size)):
            raise ctypes.WinError(ctypes.get_last_error())
        return Path(value.value)
    finally:
        kernel.CloseHandle(token)


def known_folder(identifier, known_id):
    """Initialize real shell folders of a newly loaded test profile."""
    shell = ctypes.WinDLL("shell32", use_last_error=True)
    shell.SHGetFolderPathW.argtypes = [wintypes.HWND, ctypes.c_int, wintypes.HANDLE, wintypes.DWORD, wintypes.LPWSTR]
    shell.SHGetFolderPathW.restype = ctypes.c_long
    value = ctypes.create_unicode_buffer(260)
    code = shell.SHGetFolderPathW(None, identifier | 0x8000, None, 0, value)  # CSIDL_FLAG_CREATE
    if code == 0 and value.value:
        return Path(value.value)
    # Fresh users sometimes need the known-folder initialization flags.
    guid = (ctypes.c_ubyte * 16).from_buffer_copy(uuid.UUID(known_id).bytes_le)
    result = ctypes.c_void_p()
    shell.SHGetKnownFolderPath.argtypes = [ctypes.c_void_p, wintypes.DWORD, wintypes.HANDLE,
                                          ctypes.POINTER(ctypes.c_void_p)]
    shell.SHGetKnownFolderPath.restype = ctypes.c_long
    code2 = shell.SHGetKnownFolderPath(ctypes.byref(guid), 0x8000 | 0x0800, None, ctypes.byref(result))
    try:
        if code2 != 0 or not result.value:
            raise RuntimeError(f"Known folder 0x{identifier:x} failed: HRESULT 0x{code & 0xffffffff:08x}/0x{code2 & 0xffffffff:08x}")
        return Path(ctypes.wstring_at(result.value))
    finally:
        if result.value:
            ole = ctypes.WinDLL("ole32")
            ole.CoTaskMemFree.argtypes = [ctypes.c_void_p]
            ole.CoTaskMemFree(result)


def verify_desktop_shortcut(desktop, app, source_icon):
    """Read the actual Shell Link made by Inno under the installed user's token."""
    link = desktop / "Aruba Wireless Quality Monitor.lnk"
    if set(desktop.glob(link.stem + "*.lnk")) != {link} or not link.is_file():
        raise RuntimeError("Expected exactly one installed desktop shortcut")

    # The disposable user has stock Windows PowerShell and no pywin32 install.
    inspect = """
$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = [Text.UTF8Encoding]::new($false)
$shell = New-Object -ComObject Shell.Application
$folder = $shell.Namespace([IO.Path]::GetDirectoryName($env:AWQM_VERIFY_SHORTCUT))
$link = $folder.ParseName([IO.Path]::GetFileName($env:AWQM_VERIFY_SHORTCUT)).GetLink
$icon = ''
$index = $link.GetIconLocation([ref]$icon)
[pscustomobject]@{target=$link.Path; working=$link.WorkingDirectory; icon=$icon; index=$index} | ConvertTo-Json -Compress
"""
    powershell = Path(os.environ["SystemRoot"]) / "System32/WindowsPowerShell/v1.0/powershell.exe"
    read = subprocess.run([str(powershell), "-NoProfile", "-NonInteractive", "-Command", inspect],
                          env={**os.environ, "AWQM_VERIFY_SHORTCUT": str(link)}, capture_output=True,
                          encoding="utf-8-sig", timeout=30, creationflags=subprocess.CREATE_NO_WINDOW)
    if read.returncode:
        raise RuntimeError("Windows Shell could not read the installed desktop shortcut")
    fields = json.loads(read.stdout)
    if (not Path(fields["target"]).samefile(app)
            or not Path(fields["working"]).samefile(app.parent)):
        raise RuntimeError("Desktop shortcut target or working directory differs from the installed app")
    installed = app.parent / "_internal/awqm/assets/app.ico"
    icon = Path(fields["icon"] or "")
    if fields["index"] != 0 or not icon.is_file() or not icon.samefile(installed):
        raise RuntimeError("Desktop shortcut icon location is not the installed application ICO at index 0")
    data = icon.read_bytes()
    if data != source_icon.read_bytes():
        raise RuntimeError("Desktop shortcut icon does not match the source used to build the application")
    _, _, count = struct.unpack_from("<HHH", data)
    sizes = [data[6 + i * 16] or 256 for i in range(count)]
    return {"single_link": True, "target_and_working_dir_match": True, "icon_index": 0,
            "icon_sha256": hashlib.sha256(data).hexdigest(), "frame_sizes": sizes, "source_icon_verified": True}


def verified_uninstaller(registered, uninstaller, app, local):
    """Allow Inno Setup's numbered uninstaller only in the expected user directory."""
    expected_dir = local / "Programs" / "AWQM Setup" / "Uninstall"
    if (not registered.is_dir() or not registered.samefile(app.parent)
            or not uninstaller.is_absolute()
            or not re.fullmatch(r"unins[0-9]{3}\.exe", uninstaller.name, re.IGNORECASE)
            or not uninstaller.is_file()
            or not expected_dir.is_dir()
            or not uninstaller.parent.samefile(expected_dir)
            or uninstaller.resolve(strict=True).parent != expected_dir.resolve(strict=True)):
        raise RuntimeError("Unexpected or missing registered uninstaller; installation preserved")
    return uninstaller


def uninstall_transport_evidence(*, original_registered, clone_parent, same_token, clone_temporary,
                                 clone_content_matches, desktop_fence_before, desktop_fence_during,
                                 desktop_fence_after, cancelled_without_removal):
    """Categorical evidence is never permission to activate data removal."""
    return {
        "clone_chain": ("matched" if all(x is True for x in (
            original_registered, clone_parent, clone_temporary, clone_content_matches)) else "unverified"),
        "registered_original": original_registered is True,
        "direct_clone_parent": clone_parent is True,
        "clone_path_boundary": clone_temporary is True,
        "clone_bytes_equal": clone_content_matches is True,
        "current_user_token": "matched" if same_token is True else "unverified",
        "desktop_fence": (
            "observed_during_confirmation_only" if (desktop_fence_before, desktop_fence_during,
                                                     desktop_fence_after) == (False, True, False)
            else "missing_during_confirmation" if desktop_fence_during is False else "unverified"
        ),
        "cancelled_without_removal": cancelled_without_removal is True,
        "b_c_activation": "disabled",
    }


def _probe_uninstall_native():
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    security = ctypes.WinDLL("advapi32", use_last_error=True)
    user = ctypes.WinDLL("user32", use_last_error=True)
    for name, signature, output in (
        ("OpenProcess", (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD), wintypes.HANDLE),
        ("OpenMutexW", (wintypes.DWORD, wintypes.BOOL, wintypes.LPCWSTR), wintypes.HANDLE),
        ("CloseHandle", (wintypes.HANDLE,), wintypes.BOOL),
        ("GetCurrentProcess", (), wintypes.HANDLE),
        ("WaitForSingleObject", (wintypes.HANDLE,wintypes.DWORD), wintypes.DWORD),
        ("GetExitCodeProcess", (wintypes.HANDLE,ctypes.POINTER(wintypes.DWORD)),wintypes.BOOL),
        ("CreateToolhelp32Snapshot", (wintypes.DWORD, wintypes.DWORD), wintypes.HANDLE),
        ("QueryFullProcessImageNameW", (wintypes.HANDLE, wintypes.DWORD, wintypes.LPWSTR,
                                        ctypes.POINTER(wintypes.DWORD)), wintypes.BOOL),
    ):
        fn = getattr(kernel, name)
        fn.argtypes, fn.restype = signature, output
    security.OpenProcessToken.argtypes = (wintypes.HANDLE, wintypes.DWORD,
                                         ctypes.POINTER(wintypes.HANDLE))
    security.GetTokenInformation.argtypes = (wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p,
                                             wintypes.DWORD, ctypes.POINTER(wintypes.DWORD))
    security.ConvertSidToStringSidW.argtypes = (ctypes.c_void_p, ctypes.POINTER(wintypes.LPWSTR))
    kernel.LocalFree.argtypes = (ctypes.c_void_p,)
    kernel.LocalFree.restype = ctypes.c_void_p
    user.FindWindowW.argtypes = (wintypes.LPCWSTR, wintypes.LPCWSTR)
    user.FindWindowW.restype = wintypes.HWND
    user.GetWindowThreadProcessId.argtypes = (wintypes.HWND, ctypes.POINTER(wintypes.DWORD))
    user.PostMessageW.argtypes = (wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)

    class ProcessEntry(ctypes.Structure):
        _fields_ = [("size", wintypes.DWORD), ("usage", wintypes.DWORD), ("pid", wintypes.DWORD),
                    ("heap", ctypes.c_size_t), ("module", wintypes.DWORD), ("threads", wintypes.DWORD),
                    ("parent", wintypes.DWORD), ("priority", wintypes.LONG), ("flags", wintypes.DWORD),
                    ("executable", wintypes.WCHAR * 260)]

    for name in ("Process32FirstW", "Process32NextW"):
        getattr(kernel, name).argtypes = (wintypes.HANDLE, ctypes.POINTER(ProcessEntry))

    def parents():
        snap = kernel.CreateToolhelp32Snapshot(2, 0)
        if not snap or snap == ctypes.c_void_p(-1).value:
            raise OSError("process ancestry unavailable")
        try:
            row = ProcessEntry()
            row.size = ctypes.sizeof(row)
            ok, result = kernel.Process32FirstW(snap, ctypes.byref(row)), {}
            while ok:
                result[row.pid] = row.parent
                ok = kernel.Process32NextW(snap, ctypes.byref(row))
            return result
        finally:
            kernel.CloseHandle(snap)

    def token(handle):
        opened = wintypes.HANDLE()
        if not security.OpenProcessToken(handle, 8, ctypes.byref(opened)):
            raise OSError("process token unavailable")
        try:
            output = {}
            for name, code in (("user", 1), ("session", 12), ("elevated", 20)):
                required = wintypes.DWORD()
                security.GetTokenInformation(opened, code, None, 0, ctypes.byref(required))
                if not 1 <= required.value <= 4096:
                    raise OSError("token shape unavailable")
                data = ctypes.create_string_buffer(required.value)
                if not security.GetTokenInformation(opened, code, data, len(data), ctypes.byref(required)):
                    raise OSError("token metadata unavailable")
                if name == "user":
                    sid = ctypes.c_void_p.from_buffer(data)
                    buf = wintypes.LPWSTR()
                    if not security.ConvertSidToStringSidW(sid, ctypes.byref(buf)):
                        raise OSError("token owner unavailable")
                    try:
                        output[name] = buf.value
                    finally:
                        kernel.LocalFree(ctypes.cast(buf, ctypes.c_void_p))
                else:
                    output[name] = wintypes.DWORD.from_buffer(data).value
            return output
        finally:
            kernel.CloseHandle(opened)

    def inspect(pid):
        handle = kernel.OpenProcess(0x1000, False, pid)
        if not handle:
            raise OSError("process image unavailable")
        try:
            buf = ctypes.create_unicode_buffer(32768)
            n = wintypes.DWORD(len(buf))
            if not kernel.QueryFullProcessImageNameW(handle, 0, buf, ctypes.byref(n)):
                raise OSError("process image unavailable")
            return Path(buf.value), token(handle)
        finally:
            kernel.CloseHandle(handle)

    return kernel, user, parents, token, inspect


def _owned_uninstall_attestation_code(hwnd,owner):
    """Read only the fixed candidate transport status from its own native dialog."""
    user=ctypes.WinDLL("user32",use_last_error=True)
    visit=ctypes.WINFUNCTYPE(wintypes.BOOL,wintypes.HWND,wintypes.LPARAM)
    user.GetWindowThreadProcessId.argtypes=(wintypes.HWND,ctypes.POINTER(wintypes.DWORD))
    user.SendMessageTimeoutW.argtypes=(wintypes.HWND,wintypes.UINT,wintypes.WPARAM,wintypes.LPARAM,
                                      wintypes.UINT,wintypes.UINT,ctypes.POINTER(ctypes.c_size_t))
    user.SendMessageTimeoutW.restype=wintypes.LPARAM
    user.EnumChildWindows.argtypes=(wintypes.HWND,visit,wintypes.LPARAM)
    matches=[];seen=[0]
    @visit
    def child(control,_):
        seen[0]+=1
        if seen[0]>32:return False
        pid=wintypes.DWORD();buf=ctypes.create_unicode_buffer(256);got=ctypes.c_size_t()
        if (user.GetWindowThreadProcessId(control,ctypes.byref(pid)) and pid.value==owner
                and user.SendMessageTimeoutW(control,0x000D,len(buf),ctypes.addressof(buf),
                    0x0002,60,ctypes.byref(got))):
            m=re.search(r"\[AWQM transport: (0|2[1-8]|3[1-9]|4[0-2])\]$",buf.value)
            if m:matches.append(int(m[1]))
        return True
    user.EnumChildWindows(hwnd,child,0)
    return matches[0] if len(matches)==1 else None


def _native_selector_role(text, kind, style):
    """Map observed native button semantics, not internal dialog-manager IDs.

    Hosted Windows exposed all three exact radio labels as BS_AUTORADIOBUTTON
    children but assigned different GetDlgCtrlID values. TaskDialog's public
    result IDs are not guaranteed to be the child HWND's IDs. Only visible
    same-process exact text and native button type qualify a logical role.
    """
    if kind != "button":
        return None
    if style in (4,9):  # BS_RADIOBUTTON / BS_AUTORADIOBUTTON
        return {
            "A. 프로그램만 제거 (장비·설정·수집 이력 보존)":1101,
            "B. 프로그램과 수집 이력 제거 (장비·설정 보존)":1102,
            "C. 현재 사용자의 프로그램과 앱 내부 데이터 삭제":1103,
        }.get(text)
    if style in (0,1):  # BS_PUSHBUTTON / BS_DEFPUSHBUTTON
        if text=="선택한 범위로 계속":
            return 1001
        if text in ("Cancel","취소"):
            return 2
    return None


_REVIEW_REJECTION_TEXT = {
    12:"제거 범위 또는 안전 조건을 확인하지 못했습니다. 프로그램 제거를 중단합니다. [AWQM review: 12]",
    13:"현재 사용자 확인 또는 제거 권한을 검증하지 못했습니다. 프로그램 제거를 중단합니다. [AWQM review: 13]",
    14:"데이터 삭제 범위를 검토하지 못했습니다. 삭제를 시작하지 않았으며 프로그램은 유지합니다. [AWQM review: 14]",
}


def _review_rejection_control(rows):
    """Recognize only the exact Inno read-only error and its sole OK control.

    The test driver may dismiss a known rejection, never select affirmative
    data confirmation, and never act on a similar arbitrary dialog.
    """
    normalize=lambda value:" ".join(value.split())
    messages={normalize(text) for _,_,kind,text in rows if kind!="button"}
    codes=[code for code,text in _REVIEW_REJECTION_TEXT.items() if text in messages]
    buttons=[(handle,ident,text.replace("&","").strip().casefold())
             for handle,ident,kind,text in rows if kind=="button"]
    if len(codes)!=1 or len(buttons)!=1:
        return None
    handle,ident,label=buttons[0]
    if ident not in (1,2) or label not in ("ok","확인"):
        return None
    return codes[0],handle


def _uninstall_success_control(title, rows):
    """Dismiss only a verified clone's final informational success dialog.

    TaskDialog/Inno control IDs can differ on Windows. Never infer a
    confirmation from an ID; require the sole native OK/확인 label and the
    known app success message. The caller additionally verifies process
    identity, completed program removal and all other terminal evidence.
    """
    if type(title) is not str or len(rows)>64:return None
    app="Aruba Wireless Quality Monitor"
    texts=[" ".join(text.split()) for _,_,kind,text in rows if kind!="button" and text.strip()]
    text=" ".join(texts)
    if (app not in title+" "+text or not ("successfully removed" in text.casefold() or "성공적으로 제거" in text)
            or any(word in text.casefold() for word in ("restart","reboot","confirm deletion","do you want","다시 시작","재부팅","삭제할까요"))):
        return None
    buttons=[(handle,text.replace("&","").strip().casefold()) for handle,_,kind,text in rows if kind=="button"]
    if len(buttons)!=1 or buttons[0][1] not in ("ok","확인"):return None
    return buttons[0][0]


def _selector_radio_evidence(rows):
    """Interpret only three exact, visible native state readbacks by logical role."""
    if (len(rows)!=3 or {ident for ident,_,_ in rows}!={1101,1102,1103}
            or any(ok is not True or type(value) is not int or value not in (0,1)
                   for _,ok,value in rows)):
        return None
    selected=[ident for ident,_,value in rows if value==1]
    if selected!=[1101]:
        return None
    return {"default":"A","checked":selected,"radio_ids":[1101,1102,1103]}


@dataclass(frozen=True)
class DisposableUninstallProof:
    root: Path
    external: Path
    history: str
    settings: str
    unknown: str
    outside: str


def _fixture_digest(path):
    import stat
    info=path.lstat()
    if (not stat.S_ISREG(info.st_mode) or info.st_nlink!=1
            or getattr(info,"st_file_attributes",0)&stat.FILE_ATTRIBUTE_REPARSE_POINT):
        raise RuntimeError("Disposable fixture member is not direct and regular")
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _check_disposable_fixture(proof,local):
    if (type(proof) is not DisposableUninstallProof or proof.root!=local/"AWQM"/"desktop"
            or proof.external!=local/"awqm-fixture-external-preserve.txt"
            or proof.root.resolve(strict=True)!=proof.root
            or os.path.lexists(proof.root/".awqm-reset-pending.json")):
        raise RuntimeError("Exact disposable fixture scope unavailable")
    for path,stamp in ((proof.root/"data/radio_20000101.db",proof.history),
                       (proof.root/"config/collection.json",proof.settings),
                       (proof.root/"fixture-unclassified-preserve.txt",proof.unknown),
                       (proof.external,proof.outside)):
        if _fixture_digest(path)!=stamp:raise RuntimeError("Disposable before-state changed")


def verify_positive_uninstall_fixture(proof,choice,*,program_removed,registration_removed):
    """Observe the actual result; never delete or change any fixture member."""
    if (type(proof) is not DisposableUninstallProof or choice not in ("A","B","C")
            or program_removed is not True or registration_removed is not True):
        raise RuntimeError("Program and registration removal not verified")
    root=proof.root
    if os.path.lexists(root/".awqm-reset-pending.json"):
        raise RuntimeError("Terminal closeout not verified")
    history=root/"data/radio_20000101.db"
    if choice=="A":
        if _fixture_digest(history)!=proof.history:
            raise RuntimeError("Program-only removal changed history")
    elif os.path.lexists(history):
        raise RuntimeError("History removal or terminal closeout not verified")
    settings=root/"config/collection.json"
    if choice in ("A","B"):
        if _fixture_digest(settings)!=proof.settings:
            raise RuntimeError("History-only removal changed settings")
    elif os.path.lexists(settings):
        raise RuntimeError("Full removal did not remove settings")
    if (_fixture_digest(root/"fixture-unclassified-preserve.txt")!=proof.unknown
            or _fixture_digest(proof.external)!=proof.outside):
        raise RuntimeError("Unclassified or outside fixture changed")
    return dict(choice=choice,history_removed=choice!="A",history_preserved=choice=="A",settings_preserved=choice in ("A","B"),
                settings_removed=choice=="C",unknown_preserved=True,outside_preserved=True,
                program_removed=True,registration_removed=True)


def _native_uninstall_exit_ready(original_exited,clone_wait,helper_wait):
    """The original launcher can exit before its Inno clone and helper."""
    return (original_exited is True and type(clone_wait) is int and clone_wait==0
            and type(helper_wait) is int and helper_wait==0)


def _verify_positive_lifecycle(observed,before,actual,choice,fence_visible,*,wait=wait_for):
    # The verified Inno clone holds the transferred singleton through
    # program removal. Self-removal can precede final native handle teardown.
    # Never accept an unknown or present mutex, or synthesize a confirmation.
    evidence={"exact_chain":all(value is True for value in observed[:4]),
              "fence_absent_before":before is False,
              "fence_present_during":observed[4] is True,
              "exact_choice_confirmed":actual.get("data_preview_confirmed")==choice,
              "relaunch_blocked":actual.get("status")=="relaunch_blocked_during_verified_helper"}
    if not all(evidence.values()):
        raise RuntimeError("Native positive current-user lifecycle unavailable: "+json.dumps(evidence,sort_keys=True))
    final={"fence_after":"unknown"}
    def released():
        state=fence_visible()
        final["fence_after"]={True:"present",False:"absent",None:"unknown"}[state]
        return state is False
    try:
        result=wait("Native clone lifetime did not release the Desktop singleton",released,timeout=20)
    except TimeoutError:
        result=False
    if result is not True:
        raise RuntimeError("Native positive current-user lifecycle unavailable: "+json.dumps({**evidence,**final},sort_keys=True))


def seed_disposable_uninstall_preview(local, username, *, positive=False):
    """Create only new, valid synthetic history and configuration in the hosted user."""
    import stat
    if os.name != "nt" or not re.fullmatch(r"AwqmDesk[0-9a-f]{8}", username, re.I):
        raise RuntimeError("Hosted disposable Windows account required")
    buf=ctypes.create_unicode_buffer(257); size=wintypes.DWORD(len(buf))
    if (not ctypes.windll.advapi32.GetUserNameW(buf,ctypes.byref(size))
            or buf.value.casefold()!=username.casefold()
            or ctypes.windll.shell32.IsUserAnAdmin()
            or username.casefold()!=os.environ.get("USERNAME","").casefold()
            or not local.samefile(os.environ["LOCALAPPDATA"])):
        raise RuntimeError("Current disposable owner not verified")
    root=local/"AWQM"/"desktop"
    if not root.is_dir() or root.resolve(strict=True)!=root or (root/".awqm-reset-pending.json").exists():
        raise RuntimeError("Unexpected synthetic profile scope")
    for folder in (root, root/"data", root/"config"):
        if folder!=root and not folder.exists():
            folder.mkdir()
        if not folder.is_dir() or folder.resolve(strict=True)!=folder:
            raise RuntimeError("Fixture parent changed")
        for parent in (*folder.parents,folder):
            info=parent.lstat()
            if stat.S_ISLNK(info.st_mode) or getattr(info,"st_file_attributes",0)&stat.FILE_ATTRIBUTE_REPARSE_POINT:
                raise RuntimeError("Fixture parent is a link")
    targets=(root/"data/radio_20000101.db",root/"config/collection.json",
             root/"fixture-unclassified-preserve.txt")
    if any(os.path.lexists(p) for p in targets):
        raise RuntimeError("Synthetic fixture requires fresh exact filenames")
    with targets[0].open("xb"): pass
    with closing(sqlite3.connect(targets[0])) as db, db:
        db.execute("CREATE TABLE radio_raw(radio_id TEXT NOT NULL, observed_at INTEGER NOT NULL, payload TEXT NOT NULL, PRIMARY KEY(radio_id,observed_at))")
        payload=dict(radio_id="fixture-radio",ap_id="fixture:02:00:00:00:00:01",ap_name="fixture",
            controller="WLC-1",band="5GHz",channel=44,observed_at=946684800,utilization=20.0,
            interference=2.0,noise=-95.0,clients=2,source="aos8-cli-unvalidated",epoch="fixture",complete=True)
        db.execute("INSERT INTO radio_raw VALUES(?,?,?)",("fixture-radio",946684800,json.dumps(payload,sort_keys=True)))
    for path,content in zip(targets[1:],(b'{}\n',b'synthetic unclassified\n')):
        with path.open("xb") as out: out.write(content)
    if positive:
        external=local/"awqm-fixture-external-preserve.txt"
        with external.open("xb") as out:out.write(b"synthetic outside root\n")
        proof=DisposableUninstallProof(root,external,*(_fixture_digest(p) for p in (*targets,external)))
        _check_disposable_fixture(proof,local)
        return proof
    return {"history_present":True,"settings_present":True,"unclassified_present":True}


def probe_registered_uninstaller_cancel(app, local, shortcut, username, *, data_choice=None,
                                        positive_fixture=None, empty_history=False):
    """Observe installed chain; affirmative B/C is restricted to seeded hosted data."""
    positive=positive_fixture is not None
    if (data_choice not in (None,"A","B","C") or positive and data_choice not in ("A","B","C") or data_choice=="A" and not positive
            or type(empty_history) is not bool or empty_history and (positive or data_choice!="B")):
        raise ValueError("unsupported disposable preview choice")
    import winreg

    if not re.fullmatch(r"AwqmDesk[0-9a-f]{8}", username, re.IGNORECASE):
        raise RuntimeError("Uninstaller identity probe requires a disposable account")
    registration = r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall\{39E547C5-189F-47E5-AC56-0881E132A87D}_is1"
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, registration) as key:
        registered = Path(winreg.QueryValueEx(key, "InstallLocation")[0])
        uninstaller = verified_uninstaller(registered,
            Path(winreg.QueryValueEx(key, "UninstallString")[0].strip('"')), app, local)
    if app.resolve(strict=True) != (local / "Programs" / "AWQM" / "AWQM.exe"):
        raise RuntimeError("Uninstaller identity probe expected the exact current-user member")
    kernel, user, parents, token, inspect = _probe_uninstall_native()
    own = token(kernel.GetCurrentProcess())
    if positive:
        origin=Path(__file__).resolve().parent
        if (os.name!="nt" or not re.fullmatch(r"AWQM-CI-[0-9a-f]{32}",origin.name,re.I) or
                not origin.parent.samefile(os.environ["ProgramData"]) or
                username.casefold()!=os.environ.get("USERNAME","").casefold() or
                not local.samefile(os.environ["LOCALAPPDATA"])):
            raise RuntimeError("Affirmation requires the exact hosted disposable standard-user fixture")
        _check_disposable_fixture(positive_fixture,local)
    if own["session"] <= 0 or own["elevated"] != 0:
        raise RuntimeError("Uninstaller identity probe needs non-elevated Windows session")
    fence = "Local\\AWQM.Desktop." + own["user"]

    def fence_visible():
        ctypes.set_last_error(0)
        handle = kernel.OpenMutexW(0x00100000, False, fence)
        if not handle:
            return False if ctypes.get_last_error() == 2 else None
        kernel.CloseHandle(handle)
        return True

    # Observe native HWNDs only inside the independently verified disposable
    # original/clone/helper tree. Approve the ordinary Inno startup warning,
    # then cancel the separate A/B/C selector without selecting removal.
    user.GetDlgCtrlID.argtypes=(wintypes.HWND,)
    user.GetDlgCtrlID.restype=ctypes.c_int
    user.IsWindowVisible.argtypes=(wintypes.HWND,)
    user.GetWindowTextW.argtypes=(wintypes.HWND,wintypes.LPWSTR,ctypes.c_int)
    user.GetClassNameW.argtypes=(wintypes.HWND,wintypes.LPWSTR,ctypes.c_int)
    user.GetWindowLongW.argtypes=(wintypes.HWND,ctypes.c_int)
    user.GetWindowLongW.restype=ctypes.c_long
    user.SendMessageTimeoutW.argtypes=(wintypes.HWND,wintypes.UINT,wintypes.WPARAM,wintypes.LPARAM,
                                      wintypes.UINT,wintypes.UINT,ctypes.POINTER(ctypes.c_size_t))
    user.SendMessageTimeoutW.restype=wintypes.LPARAM
    visitor=ctypes.WINFUNCTYPE(wintypes.BOOL,wintypes.HWND,wintypes.LPARAM)
    user.EnumWindows.argtypes=(visitor,wintypes.LPARAM)
    user.EnumChildWindows.argtypes=(wintypes.HWND,visitor,wintypes.LPARAM)

    def owner_pid(hwnd):
        value=wintypes.DWORD()
        user.GetWindowThreadProcessId(hwnd,ctypes.byref(value))
        return value.value

    def children(hwnd,pid):
        rows=[]
        @visitor
        def visit(control,_):
            if len(rows)>=64:return False
            if owner_pid(control)==pid and user.IsWindowVisible(control):
                buf=ctypes.create_unicode_buffer(1024);count=ctypes.c_size_t()
                if user.SendMessageTimeoutW(control,0x000D,len(buf),ctypes.addressof(buf),
                                            2,80,ctypes.byref(count)):
                    rows.append((control,user.GetDlgCtrlID(control),buf.value))
            return True
        user.EnumChildWindows(hwnd,visit,0)
        return rows

    def clone_evidence(pid):
        original_file,original_token=inspect(tree.pid)
        clone_file,clone_token=inspect(pid)
        canonical_clone=clone_file.resolve(strict=True)
        temp=Path(tempfile.gettempdir()).resolve(strict=True)
        import stat
        def no_links(path):
            return all(not stat.S_ISLNK(p.lstat().st_mode) and
                       not getattr(p.lstat(),"st_file_attributes",0)&stat.FILE_ATTRIBUTE_REPARSE_POINT
                       for p in (*path.parents,path))
        facts={"temp_below_local":temp.is_relative_to(local.resolve(strict=True)),
               "clone_canonical":clone_file.samefile(canonical_clone)
                    and no_links(clone_file) and no_links(canonical_clone),
               "clone_below_temp":canonical_clone.is_relative_to(temp),
               "clone_distinct":not clone_file.samefile(uninstaller)}
        safe=all(facts.values())
        facts["clone_alias"]=clone_file!=canonical_clone
        equal=(safe and clone_file.stat().st_size==uninstaller.stat().st_size<=16*1024*1024
               and hashlib.sha256(clone_file.read_bytes()).digest()==hashlib.sha256(uninstaller.read_bytes()).digest())
        return (original_file.samefile(uninstaller),safe,equal,original_token==clone_token==own),facts

    def startup_confirmation():
        ancestry=parents()
        found=[]
        @visitor
        def visit(hwnd,_):
            pid=owner_pid(hwnd)
            if not user.IsWindowVisible(hwnd) or ancestry.get(pid)!=tree.pid:
                return True
            try:
                observed,_=clone_evidence(pid)
                if not all(observed):return True
                title=ctypes.create_unicode_buffer(512)
                user.GetWindowTextW(hwnd,title,len(title))
                rows=children(hwnd,pid)
                if "Aruba Wireless Quality Monitor" not in " ".join([title.value,*[r[2] for r in rows]]):
                    return True
                yes=[r[0] for r in rows if r[1]==6]
                no=[r[0] for r in rows if r[1]==7]
                if len(yes)==len(no)==1:
                    found.append((hwnd,pid,yes[0]))
            except (OSError,ValueError):
                pass
            return True
        user.EnumWindows(visit,0)
        return found[0] if len(found)==1 else None

    def modal():
        hwnd=user.FindWindowW(None,"AWQM 제거 범위 선택")
        helper=owner_pid(hwnd) if hwnd else None
        if not helper or not user.IsWindowVisible(hwnd) or tree.poll() is not None:
            return None
        try:
            ancestry=parents()
            image,tok=inspect(helper)
            if tok!=own or not image.samefile(app):
                return None
            clone=ancestry.get(helper)
            if ancestry.get(clone)!=tree.pid:
                bootstrap,btok=inspect(clone)
                if btok!=own or not bootstrap.samefile(app):
                    return None
                clone=ancestry.get(clone)
            if ancestry.get(clone)!=tree.pid:
                return None
            verified,_=clone_evidence(clone)
            return (hwnd,clone,helper) if all(verified) else None
        except (OSError,TypeError,ValueError):
            return None

    second_observed={"state":"not_seen"}
    def second_confirmation(helper):
        if data_choice is None:
            return None
        title={"B":"수집 이력 삭제 후 제거","C":"현재 사용자의 앱 내부 데이터 삭제 후 제거"}[data_choice]
        h=user.FindWindowW(None,title)
        if not h:
            return None
        if owner_pid(h)!=helper or not user.IsWindowVisible(h):
            second_observed.update(state="unverified_window")
            return None
        rows=children(h,helper)
        contents=" ".join(item[2] for item in rows)
        expected=str(local/"AWQM"/"desktop")
        fields={"scope_label":"현재 사용자 데이터 폴더:" in contents,
                "exact_scope":expected.casefold() in contents.casefold(),
                "target_count":"삭제 대상 파일:" in contents,
                "unclassified_count":"분류하지 못한 항목" in contents}
        buttons={ident:[item[0] for item in rows if item[1]==ident] for ident in (2,6,7)}
        second_observed.update(state="window_seen",fields=fields,buttons={ident:len(values) for ident,values in buttons.items()})
        if not all(fields.values()) or any(len(v)!=1 for v in buttons.values()):
            return None
        return h,buttons[6 if positive else 2][0]

    def bounded_review_failure(clone,helper):
        # No arbitrary window interaction. Read only fixed known support
        # outcomes within the verified original/clone/helper process chain.
        found=[]; categories=[]
        @visitor
        def visit(hwnd,_):
            pid=owner_pid(hwnd)
            if pid not in (clone,helper) or not user.IsWindowVisible(hwnd):
                return True
            try:
                if pid==clone:
                    verified,_=clone_evidence(pid)
                    if not all(verified):return True
                else:
                    image,tok=inspect(pid)
                    if tok!=own or not image.samefile(app):return True
                caption=ctypes.create_unicode_buffer(512)
                user.GetWindowTextW(hwnd,caption,len(caption))
                label={"AWQM 제거 범위 선택":"selector","수집 이력 삭제 후 제거":"history",
                       "현재 사용자의 앱 내부 데이터 삭제 후 제거":"full"}.get(caption.value,"other")
                rows=children(hwnd,pid)
                code=None; controls=[]; classification=[]
                for control,ident,value in rows:
                    match=re.search(r"\[AWQM review: (12|13|14)\]\s*$",value)
                    if match:code=int(match[1])
                    cls=ctypes.create_unicode_buffer(64)
                    user.GetClassNameW(control,cls,len(cls))
                    kind="button" if cls.value.casefold() in ("button","tbutton","tnewbutton") else "static"
                    classification.append((control,ident,kind,value))
                    if kind=="button":
                        controls.append({"id":ident if -65535<=ident<=65535 else "other",
                            "known_ok":value.replace("&","").strip().casefold() in ("ok","확인")})
                categories.append({"owner":"clone" if pid==clone else "helper","window":label,
                                   "support":code,"controls":controls})
                if pid==clone and (rejection:=_review_rejection_control(classification)):
                    found.append((hwnd,rejection[1],rejection[0]))
            except (OSError,ValueError,TypeError):
                pass
            return len(categories)<8
        user.EnumWindows(visit,0)
        return categories,found[0] if len(found)==1 else None

    def disposable_data_snapshot():
        import stat
        root=local/"AWQM"/"desktop"
        if (username.casefold()!=os.environ.get("USERNAME","").casefold()
                or local.resolve(strict=True)!=Path(os.environ.get("LOCALAPPDATA","")).resolve(strict=True)
                or not root.is_dir() or root.resolve(strict=True)!=root):
            raise RuntimeError("Disposable profile scope unavailable")
        paths={}
        for folder,dirs,files in os.walk(root,followlinks=False):
            for name in (*dirs,*files):
                path=Path(folder)/name
                st=path.lstat()
                if (stat.S_ISLNK(st.st_mode) or getattr(st,"st_file_attributes",0)&stat.FILE_ATTRIBUTE_REPARSE_POINT):
                    raise RuntimeError("Disposable profile contains an unreviewed path")
                if name in files:
                    if not stat.S_ISREG(st.st_mode) or st.st_size>32*1024*1024 or len(paths)>=512:
                        raise RuntimeError("Disposable profile snapshot exceeds fixture bounds")
                    paths[str(path.relative_to(root))]=hashlib.sha256(path.read_bytes()).digest()
        return paths

    before_data=disposable_data_snapshot() if data_choice else None
    before=fence_visible()
    before_hash=hashlib.sha256(app.read_bytes()).digest()
    tree=subprocess.Popen([str(uninstaller)])
    observed=None
    positive_process_handles=[]
    actual={"status":"not_observed","code":None}
    relaunch={"owner":"not_used","state":"not_attempted","relaunch":"not_attempted"}
    try:
        confirmation=wait_for("Disposable registered Inno clone did not show startup confirmation",
                              startup_confirmation,timeout=20)
        if startup_confirmation()!=confirmation or not user.PostMessageW(confirmation[2],0x00F5,0,0):
            raise RuntimeError("Could not confirm only the ordinary disposable uninstall startup")
        hwnd,clone_pid,helper_pid=wait_for("Verified native A/B/C selector not observed",
                                            modal,timeout=25)
        verified,clone_facts=clone_evidence(clone_pid)
        observed=(*verified,fence_visible())
        # A title HWND may be published before TaskDialog has created
        # children or applied the default selection. Observe its exact live
        # tree until the three native check results are readable. Do not
        # programmatically choose A to manufacture a default.
        last={"controls":[],"radio_count":0,"state":"not_ready"}
        selectors={}
        def selector_ready():
            nonlocal last
            if modal()!=(hwnd,clone_pid,helper_pid):
                last={"controls":[],"radio_count":0,"state":"modal_changed"}
                return None
            states=[]; details=[]; handles={}
            @visitor
            def visit(control,_):
                if len(details)>=64:return False
                if owner_pid(control)!=helper_pid or not user.IsWindowVisible(control):
                    return True
                ident=user.GetDlgCtrlID(control)
                cls=ctypes.create_unicode_buffer(64)
                user.GetClassNameW(control,cls,len(cls))
                kind={"button":"button","static":"static","#32770":"dialog"}.get(cls.value.casefold(),"custom")
                style=int(user.GetWindowLongW(control,-16))&0xF
                text=ctypes.create_unicode_buffer(1024);n=ctypes.c_size_t()
                readable=bool(user.SendMessageTimeoutW(control,0x000D,len(text),
                    ctypes.addressof(text),2,80,ctypes.byref(n)))
                role=_native_selector_role(text.value,kind,style) if readable else None
                item={"native_id":ident if -65535<=ident<=65535 else "other",
                      "class":kind,"button_style":style,
                      "logical_role":role}
                if role is not None:
                    handles.setdefault(role,[]).append(control)
                if role in (1101,1102,1103):
                    value=ctypes.c_size_t()
                    got=bool(user.SendMessageTimeoutW(control,0x00F0,0,0,2,80,ctypes.byref(value)))
                    item["check"]=int(value.value) if got and value.value<=2 else None
                    states.append((role,got,int(value.value)))
                details.append(item)
                return True
            user.EnumChildWindows(hwnd,visit,0)
            proof=_selector_radio_evidence(states)
            last={"controls":details,"radio_count":len(states),
                  "state":"ready" if proof else "not_ready"}
            if proof and all(len(handles.get(key,()))==1 for key in (2,1001,1101,1102,1103)) and modal()==(hwnd,clone_pid,helper_pid):
                default_buttons=[item["logical_role"] for item in details
                                 if item["class"]=="button" and item["button_style"]==1]
                if default_buttons!=[2]:
                    last["state"]="default_action_not_cancel"
                    return None
                selectors.update({key:values[0] for key,values in handles.items()})
                return proof
            return None
        try:
            default_proof=wait_for("Native selector default has not settled",selector_ready,timeout=7)
        except TimeoutError:
            raise RuntimeError("Native selector did not expose all options with default A: "
                               +json.dumps(last,sort_keys=True)) from None
        if all(observed[:4]) and before is False and observed[4] is True:
            entrant=subprocess.Popen([str(app),"--start-in-tray"],cwd=app.parent,
                         stdin=subprocess.DEVNULL,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
            try:
                status=entrant.wait(timeout=12)
            except subprocess.TimeoutExpired:
                entrant.kill();entrant.wait(timeout=5);status=-1
            if (status==0 and not user.FindWindowW("AWQM.Desktop",None)
                    and modal()==(hwnd,clone_pid,helper_pid) and fence_visible() is True):
                actual={"status":"relaunch_blocked_during_verified_helper","code":0,
                        "selector_default":"A","all_three_choices":True}
        def arm_positive():
            _check_disposable_fixture(positive_fixture,local)
            clone_path,clone_token=inspect(clone_pid)
            clone_path=clone_path.resolve(strict=True)
            st=clone_path.stat()
            clone_identity=(st.st_dev,st.st_ino,st.st_size,_fixture_digest(clone_path))
            if clone_token!=own or not all(clone_evidence(clone_pid)[0]):
                raise RuntimeError("Positive native clone identity changed")
            # Keep synchronization-only process handles tied to
            # both already verified PIDs before any affirmative click.
            # Unlike the original launcher, the native clone owns the
            # transferred Desktop mutex through its final dialog.
            for pid in (clone_pid,helper_pid):
                process_handle=kernel.OpenProcess(0x100000|0x1000,False,pid)
                if not process_handle:
                    raise RuntimeError("Exact native clone/helper exit cannot be observed")
                positive_process_handles.append(process_handle)
                if token(process_handle)!=own or kernel.WaitForSingleObject(process_handle,0)!=258:
                    raise RuntimeError("Native clone/helper no longer matches live identity")
            return clone_path,clone_identity

        def complete_positive(clone_path,clone_identity):
            # Inno interactive success may require closing one final
            # information dialog. Only its already verified clone,
            # exact current token, program-absent state and successful
            # localized text permit clicking the single OK control.
            completion_state={"original_exited":False,"clone_wait":"unknown","helper_wait":"unknown","matched_ok":False,"clone_window_seen":False,"verified_window":False,"known_success_text":False}
            dismissed=set()
            def complete():
                original_exited=tree.poll() is not None
                clone_wait,helper_wait=[kernel.WaitForSingleObject(handle,0) for handle in positive_process_handles]
                wait_names={0:"exited",258:"running"}
                completion_state.update(original_exited=original_exited,
                    clone_wait=wait_names.get(clone_wait,"unknown"),helper_wait=wait_names.get(helper_wait,"unknown"))
                if _native_uninstall_exit_ready(original_exited,clone_wait,helper_wait):return True
                if clone_wait!=258 or app.exists() or shortcut.exists():return False
                found=[]
                @visitor
                def visit(hwnd,_):
                    if owner_pid(hwnd)!=clone_pid or not user.IsWindowVisible(hwnd):return True
                    completion_state["clone_window_seen"]=True
                    try:
                        image,tok=inspect(clone_pid);info=image.stat()
                        if (tok!=own or not image.samefile(clone_path) or
                                (info.st_dev,info.st_ino,info.st_size,_fixture_digest(image))!=clone_identity):
                            return True
                        completion_state["verified_window"]=True
                        rows=children(hwnd,clone_pid);label=" ".join(r[2] for r in rows)
                        title=ctypes.create_unicode_buffer(512);user.GetWindowTextW(hwnd,title,len(title))
                        classified=[];controls=[]
                        for control,ident,value in rows:
                            cls=ctypes.create_unicode_buffer(64)
                            user.GetClassNameW(control,cls,len(cls))
                            kind="button" if cls.value.casefold() in ("button","tbutton","tnewbutton") else "static"
                            classified.append((control,ident,kind,value))
                            if kind=="button":
                                controls.append({"id":ident if -65535<=ident<=65535 else "other",
                                    "known_ok":value.replace("&","").strip().casefold() in ("ok","확인")})
                        success=("Aruba Wireless Quality Monitor" in title.value+" "+label
                                 and ("successfully removed" in label.lower() or "성공적으로 제거" in label))
                        completion_state["known_success_text"]|=success
                        if success:completion_state["success_button_categories"]=controls
                        if (ok:=_uninstall_success_control(title.value,classified)) is not None:
                            found.append((hwnd,ok))
                    except (OSError,ValueError,RuntimeError):pass
                    return True
                user.EnumWindows(visit,0)
                completion_state["matched_ok"]=len(found)==1
                if len(found)==1 and found[0] not in dismissed:
                    if user.PostMessageW(found[0][1],0x00F5,0,0):dismissed.add(found[0])
                return False
            try:
                wait_for("Native uninstaller did not complete after affirmative fixture review",complete,timeout=120)
            except TimeoutError:
                raise RuntimeError("Exact native clone/helper completion unavailable: "+json.dumps(completion_state,sort_keys=True)) from None
            if tree.returncode!=0:
                raise RuntimeError("Native data uninstall returned failure")
            exit_codes=[]
            for handle in positive_process_handles:
                code=wintypes.DWORD()
                if not kernel.GetExitCodeProcess(handle,ctypes.byref(code)):
                    raise RuntimeError("Native clone/helper exit result unverified")
                exit_codes.append(code.value)
            # The installed review helper communicates verified B/C
            # success to Inno using code 10; selector A uses 0 only.
            if exit_codes[0]!=0 or exit_codes[1] not in ((0,) if data_choice=="A" else (0,10)):
                raise RuntimeError("Native clone/helper returned unexpected completion code")
            actual["data_preview_confirmed"]=data_choice
            actual["clone_helper_exit_verified"]=True

        if data_choice and actual["status"]=="relaunch_blocked_during_verified_helper":
            chosen={"A":1101,"B":1102,"C":1103}[data_choice]
            if modal()!=(hwnd,clone_pid,helper_pid) or (data_choice!="A" and not user.PostMessageW(selectors[chosen],0x00F5,0,0)):
                raise RuntimeError("Could not choose the disposable data review")
            def selected_choice():
                if modal()!=(hwnd,clone_pid,helper_pid):
                    return False
                values={}
                for ident in (1101,1102,1103):
                    got=ctypes.c_size_t()
                    if not user.SendMessageTimeoutW(selectors[ident],0x00F0,0,0,2,80,ctypes.byref(got)):
                        return False
                    values[ident]=got.value
                return values=={ident:int(ident==chosen) for ident in (1101,1102,1103)}
            wait_for("Selected data review did not settle",selected_choice,timeout=5)
            if data_choice=="A":
                clone_path,clone_identity=arm_positive()
            if not selected_choice() or not user.PostMessageW(selectors[1001],0x00F5,0,0):
                raise RuntimeError("Could not enter only the exact second review")
            if data_choice=="A":
                complete_positive(clone_path,clone_identity)
            elif empty_history:
                if (any(re.fullmatch(r"data[\\/]radio_(?:[0-9]{8}|(?:5m|1h)_[0-9]{6})\.db",name)
                        for name in before_data) or any(name.replace("\\","/") in
                        ("devices.sqlite3","data/core.db","data/ap-focus.db","data/hang-investigations.sqlite3") for name in before_data)):
                    raise RuntimeError("No-history negative case is not empty")
                try:
                    block=wait_for("Empty B was not blocked before affirmative confirmation",
                        lambda:bounded_review_failure(clone_pid,helper_pid)[1],timeout=20)
                except TimeoutError:
                    categories,block=bounded_review_failure(clone_pid,helper_pid)
                    evidence={"choice":"B","second":second_observed,"windows":categories,
                              "fence_live":fence_visible(),"profile_files":len(before_data),
                              "clone_exited":tree.poll() is not None}
                    if block and bounded_review_failure(clone_pid,helper_pid)[1]==block:
                        user.PostMessageW(block[1],0x00F5,0,0)
                        tree.wait(timeout=20)
                    raise RuntimeError("Exact empty B rejection unavailable: "+json.dumps(evidence,sort_keys=True)) from None
                # The Inno error is shown after the AWQM review helper has
                # returned; its fence may already be released. The earlier
                # selector/relaunch proof must still show the held mutex.
                if (block[2]!=14 or second_confirmation(helper_pid) is not None
                        or bounded_review_failure(clone_pid,helper_pid)[1]!=block):
                    raise RuntimeError("Empty B did not fail closed")
                if not user.PostMessageW(block[1],0x00F5,0,0):
                    raise RuntimeError("Could not dismiss exact review rejection")
                tree.wait(timeout=20)
                actual["data_preview_cancelled"]=data_choice
                actual["empty_history_blocked"]=True
            else:
                try:
                    confirm=wait_for("Exact disposable second confirmation was not observed",
                                     lambda:second_confirmation(helper_pid),timeout=20)
                except TimeoutError:
                    categories,block=bounded_review_failure(clone_pid,helper_pid)
                    evidence={"choice":data_choice,"second":second_observed,"windows":categories,
                              "fence_live":fence_visible(),"profile_files":len(before_data or {}),
                              "raw_history_present":bool(before_data and any(re.fullmatch(
                                  r"data[\\/]radio_(?:[0-9]{8}|(?:5m|1h)_[0-9]{6})\.db",name) for name in before_data)),
                              "mixed_database_present":bool(before_data and any(name.replace("\\","/") in
                                  ("devices.sqlite3","data/core.db","data/ap-focus.db","data/hang-investigations.sqlite3")
                                  for name in before_data))}
                    if block and bounded_review_failure(clone_pid,helper_pid)[1]==block:
                        user.PostMessageW(block[1],0x00F5,0,0) # dismiss only known fail-closed result
                        tree.wait(timeout=20)
                    raise RuntimeError("Exact disposable second confirmation not observed: "+json.dumps(evidence,sort_keys=True)) from None
                if second_confirmation(helper_pid)!=confirm or fence_visible() is not True:
                    raise RuntimeError("Second confirmation no longer belongs to the held helper")
                if positive:
                    clone_path,clone_identity=arm_positive()
                if not user.PostMessageW(confirm[1],0x00F5,0,0):
                    raise RuntimeError("Could not choose the exact second confirmation")
                if not positive:
                    tree.wait(timeout=20)
                    actual["data_preview_cancelled"]=data_choice
                else:
                    complete_positive(clone_path,clone_identity)
    finally:
        for process_handle in positive_process_handles:
            kernel.CloseHandle(process_handle)
        pair=modal()
        if pair:
            if not user.PostMessageW(pair[0],0x0010,0,0):
                raise RuntimeError("Could not safely cancel the exact native selector")
            tree.wait(timeout=20)
        else:
            secondary=second_confirmation(locals().get("helper_pid")) if tree.poll() is None and data_choice else None
            if secondary:
                user.PostMessageW(secondary[0],0x0010,0,0)
                tree.wait(timeout=20)
            confirmation=startup_confirmation() if tree.poll() is None else None
            if confirmation:
                user.PostMessageW(confirmation[0],0x0010,0,0)
                tree.wait(timeout=20)
    if observed is None:
        raise RuntimeError("Disposable uninstaller identity was not observed")
    if positive:
        wait_for("Actual program and shortcut were not removed",
                 lambda:not app.exists() and not shortcut.exists(),timeout=20)
        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER,registration):
                raise RuntimeError("Uninstall registration remains")
        except FileNotFoundError:pass
        wait_for("Uninstaller self-removal not verified",
                 lambda:not uninstaller.exists() and not uninstaller.with_suffix(".dat").exists(),timeout=30)
        _verify_positive_lifecycle(observed,before,actual,data_choice,fence_visible)
        return verify_positive_uninstall_fixture(positive_fixture,data_choice,
                   program_removed=True,registration_removed=True)
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, registration):
        still_installed = (app.is_file() and shortcut.is_file() and uninstaller.is_file()
                           and hashlib.sha256(app.read_bytes()).digest() == before_hash)
    if not still_installed:
        raise RuntimeError("Cancelling the disposable uninstaller changed the installation")
    if data_choice:
        if disposable_data_snapshot()!=before_data:
            raise RuntimeError("Cancelling the disposable data review changed the synthetic profile")
        actual["profile_byte_exact"]=True
    exact, clone_safe, contents, matches_token, during = observed
    evidence = uninstall_transport_evidence(
        original_registered=exact, clone_parent=True, same_token=matches_token, clone_temporary=clone_safe,
        clone_content_matches=contents, desktop_fence_before=before, desktop_fence_during=during,
        desktop_fence_after=fence_visible(), cancelled_without_removal=still_installed)
    evidence["simulated_singleton_relaunch"] = relaunch
    evidence["actual_clone_lifetime"] = actual
    evidence["b_c_activation"]="native_selector_cancel_verified"
    if (actual["status"]!="relaunch_blocked_during_verified_helper" or fence_visible() is not False
            or (data_choice and actual.get("data_preview_cancelled")!=data_choice)):
        # Cancellation already verified; no destructive operation executed.
        raise RuntimeError("Native uninstall lifetime not qualified: "
                           f"stage={actual['code']}, result={actual['status']}, "
                           f"chain={evidence['clone_chain']}, fence={evidence['desktop_fence']}, "
                           f"checks={json.dumps({**clone_facts, 'registered':exact, 'same_bytes':contents, 'same_token':matches_token, 'cancelled':still_installed},sort_keys=True)}")
    return evidence


def uninstall_current_user(app, local, shortcut):
    import winreg
    registration = r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall\{39E547C5-189F-47E5-AC56-0881E132A87D}_is1"
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, registration) as key:
        registered = Path(winreg.QueryValueEx(key, "InstallLocation")[0])
        uninstaller = Path(winreg.QueryValueEx(key, "UninstallString")[0].strip('"'))
    # Inno Setup can allocate unins001.exe or later when the earlier
    # numbered files still exist. Follow the validated registry entry,
    # never a guessed basename or an arbitrary executable.
    uninstaller = verified_uninstaller(registered, uninstaller, app, local)
    completed = subprocess.run([str(uninstaller), "/VERYSILENT", "/SUPPRESSMSGBOXES", "/NORESTART"], timeout=90)
    if completed.returncode:
        raise RuntimeError("Uninstall returned a failure")
    wait_for("Uninstall did not remove the app and shortcut",
             lambda: not app.exists() and not shortcut.exists(), timeout=20)
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, registration):
            raise RuntimeError("Uninstall registration remains")
    except FileNotFoundError:
        pass
    # Inno's final self-delete can outlive the launching process.
    # Finish cleanup before reinstalling into the same directory.
    wait_for("Registered uninstaller did not finish removing itself",
             lambda: not uninstaller.exists() and not uninstaller.with_suffix(".dat").exists(), timeout=30)


def seed_legacy_profile(local):
    """Use the v0.47 database contract and a real current-user DPAPI blob.

    Only synthetic values; no network connection or real credential.
    """
    try:
        from fixture_dpapi import protect  # Hosted standalone copy in a disposable account.
    except ModuleNotFoundError:
        sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
        from awqm.dpapi import protect
    profile = {"id":"WLC-1","host":"192.0.2.5","username":"fixture-upgrade",
               "fingerprint":"SHA256:" + "A" * 43,"known_hosts":str(local / "fixture_known_hosts")}
    password = secrets.token_urlsafe(24)
    credential = protect(json.dumps({"profile":profile,"password":password}).encode("utf-8"))
    db_path = local / "AWQM" / "desktop" / "devices.sqlite3"
    if db_path.exists():
        raise RuntimeError("Upgrade fixture requires a fresh device database")
    db_path.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(db_path)) as db, db:
        db.execute("CREATE TABLE profiles (id TEXT PRIMARY KEY, host TEXT NOT NULL UNIQUE, username TEXT NOT NULL, fingerprint TEXT NOT NULL, known_hosts TEXT NOT NULL, revision BLOB NOT NULL, credential BLOB)")
        db.execute("CREATE TABLE default_account (id INTEGER PRIMARY KEY CHECK(id=1), username TEXT NOT NULL)")
        db.execute("CREATE TABLE ssh_host_keys (host TEXT NOT NULL, port INTEGER NOT NULL, fingerprint TEXT NOT NULL, PRIMARY KEY(host,port))")
        db.execute("INSERT INTO profiles VALUES (?,?,?,?,?,?,?)",
                   (profile["id"],profile["host"],profile["username"],profile["fingerprint"],profile["known_hosts"],secrets.token_bytes(16),credential))
        db.execute("INSERT INTO default_account VALUES (1,?)",(profile["username"],))
        db.execute("INSERT INTO ssh_host_keys VALUES (?,22,?)",(profile["host"],profile["fingerprint"]))
    return db_path, profile


def legacy_rows(db_path):
    with closing(sqlite3.connect(db_path.resolve(strict=True).as_uri()+"?mode=ro", uri=True)) as db:
        return tuple(db.execute(query).fetchall() for query in (
            "SELECT id,host,fingerprint,known_hosts FROM profiles ORDER BY id",
            "SELECT * FROM ssh_host_keys ORDER BY host,port"))


def verify_migrated_storage(db_path, identity):
    if legacy_rows(db_path) != identity:
        raise RuntimeError("Upgrade modified an existing device address or SSH trust setting")
    with closing(sqlite3.connect(db_path.resolve(strict=True).as_uri() + "?mode=ro", uri=True)) as db:
        if db.execute("SELECT COUNT(credential) FROM profiles").fetchone()[0]:
            raise RuntimeError("A superseded per-device credential remains after configuring the common account")


def verify_previous_rc_upgrade(previous, installer, application, db_path, candidate_version, progress, desktop,
                               *, unresponsive=False):
    """Use normal user launches on both releases, with settings written by the prior RC."""
    if db_path.exists():
        raise RuntimeError("RC upgrade requires a fresh standard-user database")
    profile = {"id": "WLC-1", "host": "192.0.2.5"}
    pinned_releases = {
        "8b8f967a81a36c160591c0813dcd1f2580290f015ba1c8236faf11a3752704ba": "1.0.74",
        "4afab1b0944a615bac593538bbc150e81e2f73b0af306aeb49a093569eb772d1": "1.0.70",
        "aa723e027924192907fe374626fb7674a4b9acee7a24aef7a61f1c9cc2520d91": "1.0.63",
        "5ccd3688f575e797979d60a9578fcdb51789341134ffaaa0e9fb2938893721a5": "1.0.62",
        "49d3f00085406e3bc1f23ffc3e731e3ed41c07c82e539deb4ad46a26a4e07bec": "1.0.52",
        "2e20342a72072d7f8cec26308787fb103fc228c300c62e8217dd288af29d09a6": "1.0.50",
        "c5fc85b2761035e2b57d11d25637a474af6b8ff04a214665ab4b06a43c1790cb": "1.0.29",
        "d8ef3bf614b6e7d3d79398134c6ae43035683832a0968d4e2227aed9b8f10eb1": "1.0.12",
        "dce1923b7f00c8a283af4868bc4cd3ed690ce3408f0110ae6fb80ca243279a6c": "1.0.13",
        "5fa501d8645d2652db66264bdfabee84ad51603a284f54d7cef828f9fb65a35b": "1.0.18",
        "91a4bf2706131982444d78a8dea4350085d2b1cdb1086d8839e84cd5165ffc2e": "1.0.20",
    }
    prior_digest = hashlib.sha256(previous.read_bytes()).hexdigest()
    prior_version = pinned_releases.get(prior_digest)
    if unresponsive and prior_version != "1.0.50":
        raise RuntimeError("Only the pinned v1.0.50 disposable desktop may exercise an unresponsive GUI")
    if prior_version is None:
        raise RuntimeError("Previous release installer digest differs from pinned baselines")
    if tuple(map(int, candidate_version.split("."))) <= tuple(map(int, prior_version.split("."))):
        raise RuntimeError("Candidate must be newer than the previous release")

    live = prior_version in ("1.0.50", "1.0.52", "1.0.62", "1.0.63", "1.0.70", "1.0.74")
    ui3 = prior_version == "1.0.29"
    hosts = [profile["host"], "192.0.2.6"] if ui3 else [profile["host"]]
    groups = [{"id": "ha-preview", "name": "Preview HA", "type": "ha",
               "members": [{"controller": "WLC-1", "role": "Active"},
                           {"controller": "WLC-2", "role": "Standby"}]}]

    def check_settings(opener, base, token, expected, *, seed=False):
        stage="waiting_headers"
        def record_stage(value):
            nonlocal stage
            stage=value
        raw_api = desktop_api(opener, base, token, stage=record_stage)
        # Record only the fixed fixture action, never URL, token, account,
        # device identity or response. A failed HTTP call retains its phase.
        phase = "prior " + prior_version if seed else "candidate " + candidate_version
        live_prior = seed and live
        def api(data):
            nonlocal stage
            stage="waiting_headers"
            progress(phase + " settings " + data["action"] + " requested")
            started=time.monotonic()
            old_seed = live_prior and data["action"] == "configure"
            try:
                # The pinned old browser waits for one save response without a
                # five-second abort; this fixture is a migration proof, not a
                # latency gate. The old SQLite busy limit alone is five seconds.
                # Keep every other call, including candidate calls, at 5 seconds.
                if old_seed:
                    result = desktop_api(opener, base, token, stage=record_stage, timeout=15)(data)
                    if not isinstance(result, dict) or result.get("ok") is not True:
                        raise RuntimeError("Pinned prior settings seed was not acknowledged")
                    elapsed=round((time.monotonic()-started)*1000)
                    if elapsed>5000:
                        progress(phase+" settings configure slow prior seed elapsed_ms="+str(elapsed))
                else:
                    result = raw_api(data)
            except TimeoutError as exc:
                if live_prior and data["action"] in ("read","configure"):
                    # Snapshot categories immediately, with no wait/retry of
                    # the ambiguous write. Preserve the original failure.
                    elapsed=round((time.monotonic()-started)*1000)
                    try:
                        evidence=_prior_seed_storage_state(db_path)
                        progress(phase+" settings "+data["action"]+" timeout "+stage+
                                 " elapsed_ms="+str(elapsed)+" "+evidence)
                    except Exception:
                        pass
                raise
            progress(phase + " settings " + data["action"] + " received")
            return result
        if seed:
            if live_prior:
                # Static HTML availability is not authenticated settings
                # readiness. Open the same read-only view as the settings UI
                # once, before the first genuine remembered-account write.
                initial=api({"action":"read","id":None,"table":"AP","page":0})
                if (initial["collector_version"]!=prior_version
                        or initial["account"]["has_password"] or initial["account"]["remember"]
                        or any(slot.get("profile") is not None or slot.get("running") for slot in initial["slots"])):
                    raise RuntimeError("Pinned prior fresh settings readiness differs")
            api({"action": "configure", "username": "fixture-rc-upgrade", "password": secrets.token_urlsafe(24),
                 "remember": True, "hosts": hosts})
            api({"action": "interval", "seconds": 137})
            api({"action": "alerts", "enabled": True})
            if ui3:
                api({"action": "set_display_groups", "revision": api({"action": "display_groups"})["revision"],
                     "groups": groups})
                api({"action": "set_display_preferences", "preferences": {"theme": "light", "collapsed": True}})
        if ui3 and (api({"action": "display_groups"})["groups"] != groups or
                    api({"action": "display_preferences"}) != {"theme": "light", "collapsed": True}):
            raise RuntimeError("Installed UI 3 preview lost its HA group or display preferences")
        state = api({"action": "read", "id": expected["id"], "table": "AP", "page": 0})
        if (state["collector_version"] != (prior_version if seed else candidate_version)
                or state["interval"] != 137 or state["alerts_enabled"] is not True
                or state["account"] != {"username": "fixture-rc-upgrade", "remember": True, "has_password": True}
                or [slot["profile"]["host"] for slot in state["slots"]] != hosts
                or any(slot["running"] for slot in state["slots"])):
            raise RuntimeError("Installed release identity or saved user settings differ")

    def upgrade(replacing=None):
        if prior_version == "1.0.20" and not (desktop / "Aruba Wireless Quality Monitor.lnk").is_file():
            raise RuntimeError("Previous candidate did not create the expected desktop shortcut before upgrade")
        # Only seed the simulated peer pin. The public prior release creates its own schema,
        # device row, preferences, and current-user encrypted shared credentials.
        with closing(sqlite3.connect(db_path.resolve(strict=True).as_uri() + "?mode=rw", uri=True)) as db, db:
            db.execute("INSERT INTO ssh_host_keys(host,port,fingerprint) VALUES(?,22,?)",
                       (profile["host"], "SHA256:" + "A" * 43))
        identity = legacy_rows(db_path)

        def saved_account():
            with closing(sqlite3.connect(db_path.resolve(strict=True).as_uri() + "?mode=ro", uri=True)) as db:
                row = db.execute("SELECT revision, credential FROM shared_account WHERE id=1").fetchone()
                if row is None or not all(row):
                    raise RuntimeError("Previous release did not save a protected account")
                return row

        original_account = saved_account()
        if replacing:
            # Seed one historical partition in the disposable user's data directory.
            # No collection or external equipment is needed for this preservation check.
            history = db_path.parent / "data" / "radio_20261101.db"
            history.parent.mkdir(exist_ok=True)
            radio = dict(radio_id="fixture:0", ap_id="fixture", ap_name="fixture", controller=profile["id"],
                         band="5GHz", channel=44, observed_at=1793491200, utilization=55, interference=2,
                         noise=-94, clients=3, source="aos8-cli-unvalidated")
            with closing(sqlite3.connect(history)) as db, db:
                db.execute("CREATE TABLE radio_raw(radio_id TEXT NOT NULL, observed_at INTEGER NOT NULL, "
                           "payload TEXT NOT NULL, PRIMARY KEY(radio_id,observed_at))")
                db.execute("INSERT INTO radio_raw VALUES(?,?,?)",
                           (radio["radio_id"], radio["observed_at"], json.dumps(radio)))
            history_digest = hashlib.sha256(history.read_bytes()).digest()
        progress(f"updating prior release {prior_version} from the downloaded candidate")
        exit_proof = validate(installer, application, installer=True, expected_profile=profile,
                              progress=lambda phase:progress("candidate " + candidate_version + ": " + phase),
                              check_dashboard=check_settings, replacing=replacing, unresponsive=unresponsive)
        if (legacy_rows(db_path) != identity or saved_account() != original_account
                or subprocess.check_output([application, "--version"], text=True).strip() != candidate_version):
            raise RuntimeError("Prior release upgrade changed device trust or installed an unexpected version")
        result = {"from_version": prior_version, "to_version": candidate_version, "baseline_sha256": prior_digest,
                  "settings_preserved": True, "host_keys_preserved": True, "ui3_ha_and_display_checked": ui3}
        if replacing:
            _check_released_databases(db_path, history)
            if hashlib.sha256(history.read_bytes()).digest() != history_digest:
                raise RuntimeError("Historical radio data changed during the live upgrade")
            result.update(exit_proof, history_preserved=True, database_writers_released=True,
                          unresponsive_fixture=unresponsive)
            if prior_version == "1.0.74":
                progress("verifying independent relaunch, declined force and confirmed force")
                for trial in (True, False):
                    validate(application, application, expected_profile=profile, progress=progress,
                             check_dashboard=check_settings, recovery_trial=trial)
                    _check_released_databases(db_path, history)
                    if (legacy_rows(db_path) != identity or saved_account() != original_account
                            or hashlib.sha256(history.read_bytes()).digest() != history_digest):
                        raise RuntimeError("Desktop recovery changed preserved settings or measurements")
                result.update(independent_exit_confirmed=True, recovery_relaunch_verified=True)
        return result

    progress(f"opening prior release {prior_version} and saving settings")
    proof = validate(previous, application, installer=True, expected_profile=profile,
                     progress=lambda phase:progress("prior " + prior_version + ": " + phase),
                     check_dashboard=lambda *args: check_settings(*args, seed=True),
                     while_running=upgrade if live else None)
    return proof if live else upgrade()


_RESET_NOTICE_CODES = {
    "초기화를 시작하지 않았습니다. AWQM에서 다시 미리보기를 확인하세요.": "not_started",
    "초기화를 시작하지 않았습니다. 제어 기록의 진행 중이거나 복구가 필요한 작업을 확인한 뒤 AWQM을 정상 종료하고 다시 미리보기를 확인하세요.": "control_pending",
    "초기화 결과를 확인하지 못했습니다.": "completion_unconfirmed",
    "이전 초기화의 완료를 확인할 수 없습니다. 수집을 시작하지 않았습니다.": "recovery_required",
    ("초기화 처리는 완료됐지만 AWQM을 자동으로 다시 열지 못했습니다. "
     "초기화를 반복하지 말고 AWQM만 다시 실행하세요."): "relaunch_aborted",
}
# The clone UI is not a trusted diagnostic channel. Match only the exact
# product text and bounded pre-marker category syntax, and publish no raw text.
_RESET_ADMISSION_NOTICE = re.compile(
    r"이전 초기화의 완료를 확인할 수 없습니다\. 수집을 시작하지 않았습니다\.\n"
    r"\[AWQM reset: ((?:capture_(?:root|parent|file|identity|read|revalidate)|"
    r"prepare_(?:root|plan|marker)|guard_(?:acquire|owner|revalidate|release))\."
    r"(?:missing|access_denied|sharing|already_exists|attestation|stale_inventory|stale_scope|stale_confirmation|"
    r"acl_owner|acl_grant|acl_null|acl_shape|acl_unprotected|object_identity|metadata_fields|metadata_shape|path_volume)"
    r"(?:\.(?:root|config|control|data|logs|secrets|backup))?)\]"
)


def _reset_notice_code(text):
    if support := re.fullmatch(r"AWQM 초기화 \["
            r"(fence|journal|guard|full|history|plan|terminal|native|handoff):([1-9][0-9]{0,3})"
            r"(?::(missing|access_denied|sharing|already_exists|ntstatus-[0-9a-f]{8}|"
            r"acl-(?:owner_rights|creator_owner|everyone|builtin_users|authenticated_users|application_packages|other)"
            r"-[0-9a-f]{2}-(?:protected|existing)-(?:held_file|held_dir|proof|live|unknown)))?\]", text):
        return f"support.{support[1]}.{support[2]}" + (f".{support[3]}" if support[3] else "")
    if match := _RESET_ADMISSION_NOTICE.fullmatch(text.replace("\r\n", "\n")):
        return match[1]
    return _RESET_NOTICE_CODES.get(text)


_RESET_PROOF_NAMES = re.compile(
    r"\.awqm-reset-(original-plan|full-purge|full-custody|terminal|closeout)-[0-9a-f]{32}"
)


def packaged_reset_exit_evidence(root, windows, owner):
    """For hosted synthetic trial only. Read categories, not contents of receipts."""
    notices, main = set(), False
    for pid, kind, texts in windows:
        if pid != owner:
            continue
        main |= kind == "AWQM.Desktop"
        if kind == "#32770":
            notices.update({code for text in texts if (code := _reset_notice_code(text)) is not None}
                           or {"other_dialog"})
    proofs = set()
    try:
        for entry in root.iterdir():
            if match := _RESET_PROOF_NAMES.fullmatch(entry.name):
                proofs.add(match[1].replace("-", "_"))
    except OSError:
        proofs.add("unavailable")
    return {"main_window": main, "notices": sorted(notices),
            "pending": os.path.lexists(root / ".awqm-reset-pending.json"), "proofs": sorted(proofs)}


_ACL_EVIDENCE_FIELDS = {
    "group": {"root", "config", "control", "data", "logs", "secrets"},
    "owner": {"current", "system_or_admin", "other"},
    "principal": {"everyone", "builtin_users", "authenticated_users", "creator_owner",
                  "application_packages", "local_service", "network_service", "owner_rights", "other"},
    "origin": {"inherited", "explicit", "inherit_only"},
    "rights": {"read_or_metadata", "write_or_control"},
}


def _bounded_reset_acl_evidence(rows):
    """Return only finite synthetic qualification categories, never identity or path."""
    if type(rows) is not list or len(rows) > 128:
        return []
    result = []
    for row in rows:
        if (type(row) is not dict or set(row) != set(_ACL_EVIDENCE_FIELDS)
                or any(type(value) is not str or value not in _ACL_EVIDENCE_FIELDS[key]
                       for key,value in row.items())):
            return []
        if row not in result:
            result.append(dict(row))
    return result


def _disposable_reset_acl_evidence(root, username):
    """Read ACL metadata only in the exact disposable hosted user's profile.

    This is evidence for diagnosing a rejected gate, not approval to relax
    it or change permissions. PowerShell is stock on the trial machine.
    """
    if (sys.platform != "win32" or not re.fullmatch(r"AwqmDesk[0-9a-f]{8}", username,re.I)
            or username.casefold() != os.environ.get("USERNAME","").casefold()
            or root != Path(os.environ.get("LOCALAPPDATA","")) / "AWQM" / "desktop"):
        return {"status":"scope_unverified","grants":[]}
    inspect = r"""
$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = [Text.UTF8Encoding]::new($false)
$root = Get-Item -LiteralPath $env:AWQM_ACL_FIXTURE_ROOT -Force
if (($root.Attributes -band [IO.FileAttributes]::ReparsePoint) -ne 0) { throw 'fixture reparse' }
$sidType = [System.Security.Principal.SecurityIdentifier]
$current = [System.Security.Principal.WindowsIdentity]::GetCurrent().User.Value
$trusted = @($current, 'S-1-5-18', 'S-1-5-32-544')
$principals = @{
  'S-1-1-0'='everyone'; 'S-1-5-32-545'='builtin_users'; 'S-1-5-11'='authenticated_users';
  'S-1-3-0'='creator_owner'; 'S-1-3-4'='owner_rights'; 'S-1-15-2-1'='application_packages';
  'S-1-15-2-2'='application_packages'; 'S-1-5-19'='local_service'; 'S-1-5-20'='network_service'
}
$rows = @()
foreach ($group in @('root','config','control','data','logs','secrets')) {
    $folder = if ($group -eq 'root') { $root } else {
        Get-Item -LiteralPath (Join-Path $root.FullName $group) -Force -ErrorAction SilentlyContinue
    }
    if (!$folder) { continue }
    if (!$folder.PSIsContainer -or ($folder.Attributes -band [IO.FileAttributes]::ReparsePoint)) { continue }
    $items = @(Get-ChildItem -LiteralPath $folder.FullName -File -Force | Select-Object -First 129)
    if ($items.Count -gt 128) { throw 'fixture inventory bound' }
    foreach ($item in $items) {
        if ($item.Attributes -band [IO.FileAttributes]::ReparsePoint) { continue }
        $acl = Get-Acl -LiteralPath $item.FullName
        $owner = $acl.GetOwner($sidType).Value
        $ownerKind = if ($owner -eq $current) {'current'} elseif ($owner -in $trusted) {'system_or_admin'} else {'other'}
        foreach ($ace in $acl.GetAccessRules($true,$true,$sidType)) {
            $principal = $ace.IdentityReference.Value
            if ($ace.AccessControlType -ne [Security.AccessControl.AccessControlType]::Allow -or $principal -in $trusted) { continue }
            $kind = if ($principals.ContainsKey($principal)) {$principals[$principal]} else {'other'}
            $origin = if ($ace.PropagationFlags -band [Security.AccessControl.PropagationFlags]::InheritOnly) {'inherit_only'} elseif ($ace.IsInherited) {'inherited'} else {'explicit'}
            # Same write/delete/control mask as the conservative program ACL check.
            $rights = if ([long]$ace.FileSystemRights -band 0x520D0156) {'write_or_control'} else {'read_or_metadata'}
            $candidate=[pscustomobject]@{group=$group; owner=$ownerKind; principal=$kind; origin=$origin; rights=$rights}
            if ($rows.Count -ge 128) { throw 'fixture ACL bound' }
            $rows += $candidate
        }
    }
}
ConvertTo-Json -InputObject @($rows) -Compress
"""
    powershell = Path(os.environ["SystemRoot"]) / "System32/WindowsPowerShell/v1.0/powershell.exe"
    try:
        result = subprocess.run([str(powershell), "-NoProfile", "-NonInteractive", "-Command", inspect],
            env={**os.environ, "AWQM_ACL_FIXTURE_ROOT": str(root)}, capture_output=True,
            encoding="utf-8-sig", timeout=15, creationflags=subprocess.CREATE_NO_WINDOW)
        if result.returncode:
            return {"status":"unavailable","grants":[]}
        rows=json.loads(result.stdout)
        grants=_bounded_reset_acl_evidence(rows)
        if not grants and rows != []:
            return {"status":"unavailable","grants":[]}
        return {"status":"read","grants":grants}
    except (OSError, ValueError, subprocess.SubprocessError):
        return {"status":"unavailable","grants":[]}


def _owned_reset_windows(owner):
    """Read bounded same-PID native status text, never post or dismiss dialogs."""
    user = ctypes.WinDLL("user32", use_last_error=True)
    visitor = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    user.GetWindowThreadProcessId.argtypes = (wintypes.HWND, ctypes.POINTER(wintypes.DWORD))
    user.GetClassNameW.argtypes = (wintypes.HWND, wintypes.LPWSTR, ctypes.c_int)
    user.GetWindowTextW.argtypes = (wintypes.HWND, wintypes.LPWSTR, ctypes.c_int)
    user.EnumWindows.argtypes = (visitor, wintypes.LPARAM)
    user.EnumChildWindows.argtypes = (wintypes.HWND, visitor, wintypes.LPARAM)
    user.IsWindowVisible.argtypes = (wintypes.HWND,)
    user.SendMessageTimeoutW.argtypes = (
        wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM,
        wintypes.UINT, wintypes.UINT, ctypes.POINTER(ctypes.c_size_t),
    )
    user.SendMessageTimeoutW.restype = wintypes.LPARAM
    rows = []
    def identity(hwnd):
        pid = wintypes.DWORD()
        name = ctypes.create_unicode_buffer(64)
        if (user.GetWindowThreadProcessId(hwnd, ctypes.byref(pid)) and pid.value == owner
                and user.GetClassNameW(hwnd, name, len(name))):
            return name.value
        return None

    @visitor
    def top(hwnd, _):
        kind = identity(hwnd)
        if kind not in ("AWQM.Desktop", "#32770") or (kind == "#32770" and not user.IsWindowVisible(hwnd)):
            return True
        texts, children = [], 0
        if kind == "#32770":
            caption = ctypes.create_unicode_buffer(128)
            if user.GetWindowTextW(hwnd, caption, len(caption)) and _reset_notice_code(caption.value):
                texts.append(caption.value)
            @visitor
            def child(control, _):
                nonlocal children
                children += 1
                if children > 16:
                    return False
                if identity(control) == "Static":
                    value = ctypes.create_unicode_buffer(256)
                    count = ctypes.c_size_t()
                    if user.SendMessageTimeoutW(control, 0x000D, len(value), ctypes.addressof(value),
                                                0x0002, 40, ctypes.byref(count)):
                        if _reset_notice_code(value.value) is not None:
                            texts.append(value.value)
                return True
            user.EnumChildWindows(hwnd, child, 0)
        rows.append((owner, kind, tuple(texts)))
        return len(rows) < 8
    user.EnumWindows(top, 0)
    return rows


def _matches_reset_reconfirmation(caption,body,*,mode="full"):
    """Bind the affirmative native action to the exact requested fixture mode."""
    if mode not in ("full","history"):return False
    label={"full":"전체 초기화","history":"수집 이력 초기화"}[mode]
    return (caption=="AWQM 초기화 범위 재확인" and isinstance(body,str) and
            re.fullmatch(
                r"수집 종료 후 초기화 대상이 변경되었습니다\. 아직 삭제하지 않았습니다\.\n"
                rf"현재 Windows 사용자 · {re.escape(label)} · 백업 없이\n"
                r"대상 파일: [0-9]+개 → [0-9]+개\n"
                r"예정 용량: [0-9,]+ → [0-9,]+바이트\n"
                r"공유 DB: [0-9]+개 → [0-9]+개\n"
                r"미분류 보존: [0-9]+개\n\n변경된 범위로 초기화를 진행할까요\?",
                body.replace("\r\n","\n")) is not None)


def _approve_disposable_reset_reconfirmation(owner,root,username,*,mode="full"):
    """Hosted synthetic standard-user fixture only; never a product route."""
    if not re.fullmatch(r"AwqmDesk[0-9a-f]{8}",username,re.I):
        raise RuntimeError("Reset reconfirmation requires a disposable standard-user scope")
    user=ctypes.WinDLL("user32",use_last_error=True)
    user.FindWindowW.argtypes=(wintypes.LPCWSTR,wintypes.LPCWSTR)
    user.FindWindowW.restype=wintypes.HWND
    user.GetWindowThreadProcessId.argtypes=(wintypes.HWND,ctypes.POINTER(wintypes.DWORD))
    user.GetClassNameW.argtypes=(wintypes.HWND,wintypes.LPWSTR,ctypes.c_int)
    user.GetDlgItem.argtypes=(wintypes.HWND,ctypes.c_int)
    user.GetDlgItem.restype=wintypes.HWND
    user.IsWindowVisible.argtypes=(wintypes.HWND,)
    user.SendMessageTimeoutW.argtypes=(wintypes.HWND,wintypes.UINT,wintypes.WPARAM,wintypes.LPARAM,
        wintypes.UINT,wintypes.UINT,ctypes.POINTER(ctypes.c_size_t))
    user.SendMessageTimeoutW.restype=wintypes.LPARAM
    user.PostMessageW.argtypes=(wintypes.HWND,wintypes.UINT,wintypes.WPARAM,wintypes.LPARAM)
    visitor=ctypes.WINFUNCTYPE(wintypes.BOOL,wintypes.HWND,wintypes.LPARAM)
    user.EnumChildWindows.argtypes=(wintypes.HWND,visitor,wintypes.LPARAM)
    title="AWQM 초기화 범위 재확인"
    dialog=user.FindWindowW("#32770",title)
    if not dialog or not user.IsWindowVisible(dialog):
        return False
    def owned(handle,kind):
        pid=wintypes.DWORD();name=ctypes.create_unicode_buffer(64)
        return bool(handle and user.GetWindowThreadProcessId(handle,ctypes.byref(pid))
            and pid.value==owner and user.GetClassNameW(handle,name,len(name)) and name.value==kind)
    if not owned(dialog,"#32770"):
        return False
    if os.path.lexists(root/".awqm-reset-pending.json"):
        raise RuntimeError("Reset reconfirmation appeared after the startup fence")
    matched=[]
    @visitor
    def child(handle,_):
        if owned(handle,"Static"):
            buf=ctypes.create_unicode_buffer(1024);count=ctypes.c_size_t()
            if user.SendMessageTimeoutW(handle,0x000D,len(buf),ctypes.addressof(buf),
                    0x0002,60,ctypes.byref(count)) and _matches_reset_reconfirmation(title,buf.value,mode=mode):
                matched.append(handle)
        return True
    user.EnumChildWindows(dialog,child,0)
    yes=user.GetDlgItem(dialog,6)  # IDYES, not a guessed key/default.
    if (len(matched)!=1 or not owned(yes,"Button") or not owned(dialog,"#32770")
            or user.FindWindowW("#32770",title)!=dialog
            or os.path.lexists(root/".awqm-reset-pending.json")):
        raise RuntimeError("Unrecognized or changed disposable reset scope review")
    if not user.PostMessageW(yes,0x00F5,0,0): # BM_CLICK exact Yes button
        raise RuntimeError("Could not explicitly approve exact disposable reset review")
    return True


def _validated_reset_entry(address, mode):
    """Exact fresh setup for FULL; normal dashboard for retained HISTORY registration."""
    expected = {"full": "/devices", "history": "/"}.get(mode)
    url = urlsplit(address)
    if (expected is None or url.scheme != "http" or url.hostname != "127.0.0.1"
            or url.username is not None or url.password is not None or not url.port
            or url.path != expected or url.query):
        raise RuntimeError("Reset did not reopen the expected local setup/dashboard")
    # DesktopBrowser appends its per-window 12-character random marker to
    # every normal browser launch. The setup URL is otherwise identical;
    # do not confuse this known marker with an extra settings capability.
    tokens = parse_qs(url.fragment, keep_blank_values=True)
    marker = tokens.get("awqm_window")
    if (set(tokens) not in ({"settings"}, {"settings", "awqm_window"})
            or len(tokens.get("settings", ())) != 1 or not tokens["settings"][0]
            or (marker is not None and (len(marker)!=1 or not re.fullmatch(r"[a-f0-9]{12}",marker[0])))):
        raise RuntimeError("Reset dashboard did not provide an exact local settings token")
    return f"http://127.0.0.1:{url.port}", url.path, tokens["settings"][0]


def _installed_reset_identity(app,local):
    """Exact current-user native install evidence; never emit paths or registry values."""
    import winreg
    registration=r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall\{39E547C5-189F-47E5-AC56-0881E132A87D}_is1"
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER,registration) as key:
        registered=Path(winreg.QueryValueEx(key,"InstallLocation")[0])
        uninstaller=verified_uninstaller(registered,Path(winreg.QueryValueEx(key,"UninstallString")[0].strip('"')),app,local)
        version=winreg.QueryValueEx(key,"DisplayVersion")
        values=tuple(sorted(winreg.EnumValue(key,i) for i in range(winreg.QueryInfoKey(key)[1])))
    desktop=known_folder(0x10,"B4BFCC3A-DB2C-424C-B029-7FE99A87C641")
    programs=known_folder(0x02,"A77F5D77-2E2B-44C3-A6A2-ABA601054A51")
    return {"exe":_fixture_digest(app),"version_file":_fixture_digest(app.with_name("VERSION.txt")),
            "display_version":version,"registration":values,"uninstaller":_fixture_digest(uninstaller),
            "desktop_shortcut":_fixture_digest(desktop/"Aruba Wireless Quality Monitor.lnk"),
            "start_shortcut":_fixture_digest(programs/"Aruba Wireless Quality Monitor.lnk")}


def _import_hosted_rich_fixture(local,username):
    """No operational contact or credentials; exact disposable idle Windows account only."""
    from hosted_reset_rich_observation import import_fixture,observe
    origin=Path(__file__).resolve().parent
    root=local/"AWQM"/"desktop"
    buf=ctypes.create_unicode_buffer(257);size=wintypes.DWORD(len(buf))
    if (os.name!="nt" or not re.fullmatch(r"AWQM-CI-[0-9a-f]{32}",origin.name,re.I)
            or not origin.parent.samefile(os.environ["ProgramData"])
            or not re.fullmatch(r"AwqmDesk[0-9a-f]{8}",username,re.I)
            or not ctypes.windll.advapi32.GetUserNameW(buf,ctypes.byref(size))
            or buf.value.casefold()!=username.casefold()
            or username.casefold()!=os.environ.get("USERNAME","").casefold()
            or ctypes.windll.shell32.IsUserAnAdmin()
            or not local.samefile(os.environ["LOCALAPPDATA"])
            or root.resolve(strict=True)!=root
            or os.path.lexists(root/".awqm-reset-pending.json")
            or ctypes.windll.user32.FindWindowW("AWQM.Desktop",None)):
        raise RuntimeError("Rich fixture requires verified idle disposable hosted profile")
    manifest=import_fixture(origin/"rich-fixture",root)
    observe(root,"A",manifest)
    return manifest


def verify_packaged_partial_recovery_startup(app,local,username,progress,*,mode,rich_manifest,registered):
    """Actual installed startup after authentic native partial fixture interruption.

    The private fixture creates only synthetic custody under the same unique
    standard user's real known-folder root, with no scope/token mocks.
    """
    from hosted_reset_rich_observation import observe
    from awqm import data_reset_quiescence as native
    from awqm.data_reset import Mode,preview
    from awqm.reset_backup_logical import review_reset_backup_coverage
    from awqm.windows_reset_backup import review_windows_desktop_reset_backup,create_windows_desktop_reset_backup
    from awqm.windows_reset_prepare import _private_security
    from awqm.windows_security import current_sid
    from awqm.windows_partial_reset_seal import bind_partial_reset_consent,PartialResetPreparation
    from awqm.windows_partial_reset_prearm import arm_partial_reset_candidate
    from awqm.windows_partial_reset_coordinator import prepare_partial_reset_custody_candidate
    import win32file,win32gui as g,win32con as c,win32process
    root=local/"AWQM"/"desktop"
    fixture=Path(__file__).resolve().parent
    if (not re.fullmatch(r"AWQM-CI-[0-9a-f]{32}",fixture.name,re.I)
            or not fixture.parent.samefile(os.environ["ProgramData"])
            or not re.fullmatch(r"AwqmDesk[0-9a-f]{8}",username,re.I)
            or username.casefold()!=os.environ.get("USERNAME","").casefold()
            or ctypes.windll.shell32.IsUserAnAdmin() or native._native_scope_root("desktop")!=root
            or native._desktop_scm_state()!="missing" or g.FindWindow("AWQM.Desktop",None)
            or not app.samefile(local/"Programs/AWQM/AWQM.exe")):
        raise RuntimeError("Packaged recovery fixture scope not admitted")
    mark=root/".awqm-reset-pending.json"
    if mark.exists():raise RuntimeError("Unexpected existing marker")
    allow=lambda:True
    sid=current_sid()
    external=local/("AWQM-CI-Backup-"+uuid.uuid4().hex)/"approved"
    external.parent.mkdir()
    win32file.CreateDirectory(str(external),_private_security(sid,descendants=True))
    before_registration=_synthetic_registration_snapshot(root,seed_pin=True)
    plan=preview(root,"desktop",Mode(mode)); coverage=review_reset_backup_coverage(plan)
    if not coverage.selected or not coverage.omissions:raise RuntimeError("Partial fixture has no explicit omissions")
    originals={name:_fixture_digest(root/name) for name in plan.purge_files+plan.mixed_databases}
    before_install=_installed_reset_identity(app,local)
    review=review_windows_desktop_reset_backup(plan,external,authorized=allow,partial_coverage=coverage)
    receipt=create_windows_desktop_reset_backup(plan,review,authorized=allow)
    snapshot=external/("AWQM-reset-"+review.snapshot_id)
    external_hashes={p.name:_fixture_digest(p) for p in snapshot.iterdir()}
    approval=bind_partial_reset_consent(plan,receipt,owner_session="synthetic-hosted-startup",reset_receipt="r"*32,job="j"*32,
        partial_acknowledged=True,final_confirmed=True)
    armed=arm_partial_reset_candidate(plan,PartialResetPreparation(receipt,approval),authorized=allow)
    intent=armed.intent
    prepare_partial_reset_custody_candidate(plan,intent,authorized=allow)
    if mode=="history":
        # Actual interrupted transfer: one selected original moved; exact
        # authenticated sealed rollback is the only recoverable disposition.
        native.advance_windows_desktop_history_custody(plan,intent,rollback=False,authorized=allow)
        if plan.mixed_databases:native.advance_windows_desktop_mixed_recovery(plan,intent,rollback=False,authorized=allow)
        phase,disposition="sealed","rollback"
    else:
        from awqm.windows_full_reset import inspect_windows_desktop_full_custody,advance_windows_desktop_full_custody
        state=inspect_windows_desktop_full_custody(plan,intent,authorized=allow)
        for _ in plan.purge_files:
            state=advance_windows_desktop_full_custody(plan,intent,state,rollback=False,authorized=allow)
        if state!=("held",)*len(plan.purge_files):raise RuntimeError("Native fixture incomplete")
        native.persist_windows_desktop_terminal(plan,intent,disposition="commit",authorized=allow)
        from awqm.windows_history_reset import _cleanup
        # Leave a true final-closeout marker (crash immediately before
        # retiring control proofs). Do not fabricate a marker or erase data.
        _cleanup(plan,intent,"commit",allow,len(plan.purge_files),0)
        phase,disposition="closeout","commit"
    from awqm.desktop_reset_recovery import inspect_finalizing_reset
    actual=inspect_finalizing_reset(allow_partial=True)
    if (actual.operation_id,actual.phase,actual.disposition)!=(intent.id,phase,disposition):raise RuntimeError("Authentic fixture phase mismatch")
    before_marker=mark.read_bytes()
    # Snapshot current live original presence/digests (some are now held).
    interrupted={name:_fixture_digest(root/name) if (root/name).exists() else None for name in originals}
    def unchanged():
        return mark.read_bytes()==before_marker and all((_fixture_digest(root/name) if (root/name).exists() else None)==digest for name,digest in interrupted.items()) and all(_fixture_digest(snapshot/leaf)==digest for leaf,digest in external_hashes.items())
    def dialog_for(proc):
        hwnd=g.FindWindow("#32770","AWQM 초기화 복구")
        if hwnd and g.IsWindowVisible(hwnd) and win32process.GetWindowThreadProcessId(hwnd)[1]==proc.pid:return hwnd
        return None
    mode_label="수집 이력 초기화" if mode=="history" else "전체 초기화"
    phase_label="보관된 원본 원복" if phase=="sealed" else "최종 정리"
    outcome="기존 원복 완료 처리" if disposition=="rollback" else "기존 초기화 완료 처리"
    def approve_dialog(proc,approve):
        hwnd=wait_for("Installed exact recovery prompt absent",lambda:dialog_for(proc),timeout=30)
        texts=[]
        g.EnumChildWindows(hwnd,lambda h,_:texts.append(g.GetWindowText(h)) or True,None)
        matches=sum(all(token in text for token in (intent.id,mode_label,phase_label,outcome)) for text in texts)==1
        if not matches:raise RuntimeError("Packaged prompt did not disclose exact phase/disposition")
        if g.FindWindow("AWQM.Desktop",None):raise RuntimeError("Dashboard appeared before recovery consent")
        button=g.GetDlgItem(hwnd,c.IDYES if approve else c.IDNO)
        if not button or win32process.GetWindowThreadProcessId(button)[1]!=proc.pid:raise RuntimeError("Wrong recovery control")
        g.PostMessage(button,0x00F5,0,0) # BM_CLICK
    with tempfile.TemporaryDirectory(prefix="awqm-recovery-browser-") as temp:
        captured=Path(temp)/"url.txt"
        os.environ["AWQM_CAPTURE_FILE"]=str(captured)
        os.environ["BROWSER"]=f'"{Path(sys.executable).as_posix()}" "{Path(__file__).resolve().as_posix()}" --capture %s'
        progress("actual packaged recovery: background denied")
        proc=subprocess.Popen([str(app),"--start-in-tray"],cwd=app.parent)
        try:
            if proc.wait(timeout=30)!=0 or captured.exists() or not unchanged() or g.FindWindow("AWQM.Desktop",None):raise RuntimeError("Background startup bypassed fence")
        finally:
            # Test-only process hygiene: on an unexpected blocked background
            # prompt terminate only this exact disposable candidate process.
            if proc.poll() is None:proc.terminate();proc.wait(timeout=10)
        progress("actual packaged recovery: separate user decline")
        proc=subprocess.Popen([str(app)],cwd=app.parent)
        try:
            approve_dialog(proc,False)
            if proc.wait(timeout=30)!=0 or captured.exists() or not unchanged() or g.FindWindow("AWQM.Desktop",None):raise RuntimeError("Declined startup changed protected state")
        finally:
            if proc.poll() is None:proc.terminate();proc.wait(timeout=10)
        progress("actual packaged recovery: affirmative exact disposition")
        proc=subprocess.Popen([str(app)],cwd=app.parent);recovery_pid=proc.pid
        approved=False
        try:
            approve_dialog(proc,True);approved=True
            if proc.wait(timeout=60)!=0:raise RuntimeError("Recovery process failed")
        finally:
            if not approved and proc.poll() is None:proc.terminate();proc.wait(timeout=10)
        hwnd=wait_for("A fresh dashboard did not auto-relaunch",lambda:g.FindWindow("AWQM.Desktop",None),timeout=30)
        pid=win32process.GetWindowThreadProcessId(hwnd)[1]
        kernel=ctypes.WinDLL("kernel32",use_last_error=True)
        kernel.OpenProcess.argtypes=(wintypes.DWORD,wintypes.BOOL,wintypes.DWORD);kernel.OpenProcess.restype=wintypes.HANDLE
        kernel.QueryFullProcessImageNameW.argtypes=(wintypes.HANDLE,wintypes.DWORD,wintypes.LPWSTR,ctypes.POINTER(wintypes.DWORD))
        kernel.WaitForSingleObject.argtypes=(wintypes.HANDLE,wintypes.DWORD)
        kernel.CloseHandle.argtypes=(wintypes.HANDLE,)
        handle=kernel.OpenProcess(0x101000,False,pid)
        if not handle or pid==recovery_pid:raise RuntimeError("New exact installed process unavailable")
        try:
            image=ctypes.create_unicode_buffer(32768);length=wintypes.DWORD(len(image))
            if not kernel.QueryFullProcessImageNameW(handle,0,image,ctypes.byref(length)) or not Path(image.value).samefile(app):raise RuntimeError("Unexpected relaunched executable")
            if mark.exists():raise RuntimeError("Startup fence remains after recovery")
            address=wait_for("Relaunched dashboard did not request browser",lambda:captured.read_text(encoding="utf-8").strip() if captured.exists() else None)
            base,path,token=_validated_reset_entry(address,mode)
            opener=build_opener(ProxyHandler({}))
            with opener.open(base+path,timeout=5) as reply:
                if reply.status!=200:raise RuntimeError("Recovery dashboard unavailable")
            # The restarted app can legitimately recreate empty DBs. Verify
            # original raw aggregate bytes on rollback; semantic removal on commit.
            if mode=="history":
                for name,digest in originals.items():
                    if name in plan.purge_files and _fixture_digest(root/name)!=digest:raise RuntimeError("Rollback failed exact raw byte retention")
                result=observe(root,"A",rich_manifest,restarted=True)
                _check_retained_registered_account(opener,base,token,registered)
                if _synthetic_registration_snapshot(root)!=before_registration:raise RuntimeError("Rollback changed remembered account or trust")
            else:
                check_live_dashboard(opener,base,token,None)
                result=observe(root,"FULL",rich_manifest,restarted=True)
            if any(_fixture_digest(snapshot/leaf)!=digest for leaf,digest in external_hashes.items()) or _installed_reset_identity(app,local)!=before_install:raise RuntimeError("External backup or exact install changed")
            return {"background_fenced":True,"decline_unchanged":True,"actual_prompt":True,"exact_disposition":disposition,
                    "phase":phase,"marker_retired":True,"fresh_exact_relaunch":True,"external_preserved":True,"rich_fixture":result}
        finally:
            if g.FindWindow("AWQM.Desktop",None)==hwnd:
                g.PostMessage(hwnd,c.WM_COMMAND,105,0)
                if kernel.WaitForSingleObject(handle,20000)!=0:raise RuntimeError("Fresh disposable dashboard did not close")
            kernel.CloseHandle(handle)


def verify_packaged_reset_restart(app, local, username, progress, *, history_fixture=None, rich_manifest=None, backed=False):
    """Exercise the requested reset only in a disposable hosted user's profile."""
    mode="history" if history_fixture is not None else "full"
    label="수집 이력 초기화" if mode=="history" else "전체 초기화"
    if mode=="history":
        _check_disposable_fixture(history_fixture,local)
        if not re.fullmatch(r"AWQM-CI-[0-9a-f]{32}",Path(__file__).resolve().parent.name,re.I):
            raise RuntimeError("History confirmation requires hosted fixture")
    if not re.fullmatch(r"AwqmDesk[0-9a-f]{8}", username, re.IGNORECASE):
        raise RuntimeError("Reset qualification requires the disposable hosted user")
    root = local / "AWQM" / "desktop"
    marker = root / ".awqm-reset-pending.json"
    if marker.exists() or not root.resolve().is_relative_to(local.resolve()):
        raise RuntimeError("Unexpected preexisting reset state or profile scope")
    before_install = _installed_reset_identity(app,local)
    proof = {}
    prior_closeouts=set(root.glob(".awqm-reset-closeout-*"))

    def check(opener, base, token, _):
        progress("packaged "+mode+" initial dashboard checks")
        check_live_dashboard(opener, base, token, None, progress=lambda phase: progress("packaged "+mode+" "+phase))
        progress("packaged "+mode+" synthetic configuration request")
        desktop_api(opener, base, token)({"action": "configure", "username": "ci-reset-only",
            "password": secrets.token_urlsafe(18), "remember": True, "hosts": ["192.0.2.11"]})
        progress("packaged "+mode+" synthetic registration readback")
        selected=desktop_api(opener,base,token)({"action":"read","id":"WLC-1","table":"AP","page":0})
        saved=[s["profile"] for s in selected["slots"] if s["profile"]]
        if len(saved)!=1 or saved[0]["host"]!="192.0.2.11":
            raise RuntimeError("Disposable configured device missing before reset")
        if selected["account"]!={"username":"ci-reset-only","remember":True,"has_password":True}:
            raise RuntimeError("Synthetic native reset remembered account unavailable")
        progress("packaged "+mode+" native registration and trust evidence")
        proof.update(opener=opener, base=base, token=token,configured_id=saved[0]["id"],
                     registration=_synthetic_registration_snapshot(root,seed_pin=True))

    def run_reset(running):
        old_pid, process = running
        user32 = ctypes.windll.user32
        kernel = ctypes.windll.kernel32
        user32.FindWindowW.restype = wintypes.HWND
        kernel.OpenProcess.restype = wintypes.HANDLE
        opener, base, token = (proof[key] for key in ("opener", "base", "token"))
        captured = Path(os.environ["AWQM_CAPTURE_FILE"])
        captured.unlink()
        def request(fields):
            body = {"source": "/api/operations/data-reset-review", "fields": {"payload": json.dumps(fields)}}
            req = Request(base + "/api/desktop/analysis", data=json.dumps(body).encode(), method="POST",
                          headers={"Origin": base, "X-AWQM-Settings": token, "Content-Type": "application/json"})
            try:
                with opener.open(req, timeout=10) as reply:
                    return reply.status, json.load(reply)
            except HTTPError as error:
                with error:
                    return error.code,json.load(error)

        # Read the original actual standard-user profile before any reset
        # changes its objects. The bounded categorical evidence is useful
        # even when all following stages pass.
        progress("packaged "+mode+" original ACL categories " +
                 json.dumps(_disposable_reset_acl_evidence(root,username),sort_keys=True))
        progress("packaged "+mode+" requesting exact preview")
        backup_proofs=[]
        if backed:
            # This fixture can only run in the unique hosted standard-user
            # profile provisioned by the existing sealed test transport.
            if not re.fullmatch(r"AWQM-CI-[0-9a-f]{32}",Path(__file__).resolve().parent.name,re.I):
                raise RuntimeError("Backed reset requires hosted fixture")
            external=local/("AWQM-CI-Backup-"+uuid.uuid4().hex)/"approved"
            external.mkdir(parents=True,exist_ok=False)
            who=subprocess.check_output(["whoami.exe","/user","/fo","csv","/nh"])
            sids=re.findall(rb"S-1-5-21-[0-9-]+",who)
            if len(sids)!=1:raise RuntimeError("Disposable standard user SID unavailable")
            sid=sids[0].decode("ascii")
            subprocess.run(["icacls.exe",str(external),"/inheritance:r","/grant:r","*"+sid+":(OI)(CI)F","*S-1-5-18:(OI)(CI)F","*S-1-5-32-544:(OI)(CI)F"],check=True,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
            members=tuple(p for p in root.rglob("radio_5m_*.db") if p.is_file())
            if not members:raise RuntimeError("Actual synthetic aggregate missing")
            original={p:_fixture_digest(p) for p in members}
            def unchanged():
                return all(p.is_file() and _fixture_digest(p)==digest for p,digest in original.items()) and not marker.exists()
            def create_and_review():
                status, preview=request({"action":"preview","mode":mode,"backup":True})
                cov=preview.get("backup_coverage",{})
                count=sum(cov.get(k,0) for k in ("excluded_credentials","excluded_unsupported","review_only_projections"))
                if status!=200 or preview.get("can_queue_verified_partial_backup") is not True or preview.get("can_queue_verified_backup") is True or count<1:
                    raise RuntimeError("Packaged backed partial preview not admitted: "+json.dumps({"status":status,"partial":preview.get("can_queue_verified_partial_backup"),"complete":preview.get("can_queue_verified_backup"),"omissions":count}))
                if not Path(preview["local_folder"]).samefile(root):raise RuntimeError("Wrong scope")
                common={"mode":mode,"receipt":preview["receipt"]}
                old=set(external.iterdir())
                review={**common,"action":"backup_destination_review","destination":str(external)}
                if request(review)[1].get("destination_verified") is not False:raise RuntimeError("Partial silently downgraded")
                code,dst=request({**review,"partial":True})
                if code!=200 or dst.get("destination_verified") is not True or set(external.iterdir())!=old or not unchanged():
                    raise RuntimeError("Native destination review failed without copy: "+json.dumps({"status":code,"verified":dst.get("destination_verified"),"error":dst.get("error")}))
                create={**common,"action":"backup_create_only","backup_receipt":dst["backup_receipt"],"acknowledged":True}
                if request(create)[0]!=409 or set(external.iterdir())!=old:raise RuntimeError("Missing omission consent accepted")
                code,job=request({**create,"partial_acknowledged":True})
                if code!=202 or job.get("reset_queued") is not False:raise RuntimeError("Native backup job denied")
                def terminal():
                    status,result=request({"action":"backup_only_status","job":job["job"]})
                    if status!=200:raise RuntimeError("Backup status unavailable")
                    return result if result.get("state")!="running" else None
                result=wait_for("Native backup did not finish",terminal,timeout=60)
                if result.get("state")!="verified_partial" or result.get("reset_queued") is not False or not unchanged():raise RuntimeError("Backup copy unverified or original changed: "+str(result.get("state")))
                name=result.get("snapshot_folder","")
                if not re.fullmatch(r"AWQM-reset-[0-9a-f]{32}",name):raise RuntimeError("Wrong synthetic backup directory")
                folder=external/name
                if set(external.iterdir())-old!={folder}:raise RuntimeError("Unreviewed backup output")
                manifest=json.loads((folder/"snapshot.json").read_bytes())
                if manifest.get("format")!="awqm-reset-logical-partial-snapshot-1" or not manifest.get("files"):raise RuntimeError("Unexpected manifest format")
                hashes={"snapshot.json":_fixture_digest(folder/"snapshot.json")}
                for row in manifest["files"]:
                    leaf=row[1]
                    if not re.fullmatch(r"[0-9]{4}\.(?:db|policy.json|continuity.json|focus.json|core-timing.json|hang-timing.json)",leaf):raise RuntimeError("Unexpected snapshot member")
                    if _fixture_digest(folder/leaf)!=row[5]:raise RuntimeError("Backup digest mismatch")
                    hashes[leaf]=row[5]
                if {p.name for p in folder.iterdir()}!=set(hashes):raise RuntimeError("Unexpected external backup files")
                backup_proofs.append((folder,hashes))
                final={**common,"action":"execute_partial","backup_job":job["job"],"confirmation":label,"final_omissions_confirmed":True,"omitted_count":count}
                if request({**final,"final_omissions_confirmed":False})[0]!=400 or request({**final,"omitted_count":count+1})[0]!=409 or not unchanged():raise RuntimeError("Invalid final consent accepted")
                return final
            final=create_and_review()
            code,queued=request(final)
            if code!=202 or request({"action":"cancel_pending","receipt":final["receipt"]})[0]!=200 or not unchanged():raise RuntimeError("Backed reset cancellation failed")
            if request(final)[0]!=409:raise RuntimeError("Cancelled receipt replay accepted")
            final=create_and_review()
            code,queued=request(final)
        else:
            code, preview = request({"action": "preview", "mode": mode, "backup": False})
            if code != 200 or preview.get("can_queue") is not True or not Path(preview["local_folder"]).samefile(root):
                raise RuntimeError("Packaged reset not admitted for the synthetic standard-user data")
            code, queued = request({"action": "execute", "mode": mode, "backup": False,
                                    "receipt": preview["receipt"], "confirmation": label})
        if code != 202 or queued.get("status") != "queued_for_explicit_exit":
            raise RuntimeError("Packaged reset did not queue for explicit exit")
        progress("packaged "+mode+" approved and queued; requesting exact old process exit")
        def get_window():
            handle = user32.FindWindowW("AWQM.Desktop", "Aruba Wireless Quality Monitor")
            pid = wintypes.DWORD()
            if handle and user32.GetWindowThreadProcessId(wintypes.HWND(handle), ctypes.byref(pid)):
                return handle, pid.value
            return (0, 0)
        hwnd, pid = get_window()
        if pid != old_pid or not user32.PostMessageW(wintypes.HWND(hwnd), 0x0111, 105, 0):
            raise RuntimeError("Could not ask the exact old Desktop to exit")
        new_handle = None
        try:
            deadline=time.monotonic()+60
            reconfirmed=False
            wait_status=258
            while time.monotonic()<deadline:
                wait_status=kernel.WaitForSingleObject(wintypes.HANDLE(process),150)
                if wait_status!=258:
                    break
                if not reconfirmed and _approve_disposable_reset_reconfirmation(old_pid,root,username,mode=mode):
                    reconfirmed=True
                    progress("packaged "+mode+" exact changed post-drain scope explicitly reapproved")
            if wait_status != 0:
                try:
                    evidence = packaged_reset_exit_evidence(root, _owned_reset_windows(old_pid), old_pid)
                except (OSError, ValueError, AttributeError):
                    evidence = {"diagnostic": "unavailable"}
                # The packaged process supplied a bounded denial. This
                # independent read never modifies ACLs or confirms a reset.
                if any(".acl_grant." in code for code in evidence.get("notices", ())):
                    evidence["acl_categories"] = _disposable_reset_acl_evidence(root, username)
                raise RuntimeError("The pre-reset Desktop did not exit; "
                                   + json.dumps({"wait": wait_status, **evidence}, sort_keys=True))
            code = wintypes.DWORD()
            if not kernel.GetExitCodeProcess(wintypes.HANDLE(process), ctypes.byref(code)) or code.value:
                raise RuntimeError("The pre-reset Desktop did not exit cleanly")
            progress("packaged "+mode+" old process exit verified; waiting for relaunch")
            def fresh_window():
                pair = get_window()
                return pair if pair[1] not in (0, old_pid) else None
            new_hwnd, new_pid = wait_for("A new Desktop did not relaunch by itself", fresh_window)
            progress("packaged "+mode+" new dashboard window observed")
            new_handle = kernel.OpenProcess(0x00101000, False, new_pid)
            if not new_handle:
                raise ctypes.WinError()
            image = ctypes.create_unicode_buffer(32768)
            size = wintypes.DWORD(len(image))
            if (not kernel.QueryFullProcessImageNameW(wintypes.HANDLE(new_handle), 0, image, ctypes.byref(size))
                    or not Path(image.value).samefile(app)):
                raise RuntimeError("Reset relaunched an unexpected executable")
            address = wait_for("Relaunched Desktop never requested its first screen",
                               lambda: captured.read_text(encoding="utf-8").strip() if captured.exists() else None)
            restored_base, restored_path, restored_token = _validated_reset_entry(address, mode)
            with opener.open(restored_base + restored_path, timeout=5) as page:
                if page.status != 200 or "AWQM" not in page.read().decode("utf-8"):
                    raise RuntimeError("Relaunched dashboard page not available")
            progress("packaged "+mode+" exact local entry verified")
            if mode=="full":
                check_live_dashboard(opener,restored_base,restored_token,None)
            else:
                snapshot=desktop_api(opener,restored_base,restored_token)({"action":"read","id":proof["configured_id"],"table":"AP","page":0})
                saved=[s["profile"] for s in snapshot["slots"] if s["profile"]]
                if (len(saved)!=1 or saved[0]["id"]!=proof["configured_id"] or saved[0]["host"]!="192.0.2.11"
                        or snapshot["table"]["total"] or any(s["running"] or s["observed_at"] is not None for s in snapshot["slots"])):
                    raise RuntimeError("HISTORY failed to preserve the exact registered device or clear observations")
                if (snapshot["account"]!={"username":"ci-reset-only","remember":True,"has_password":True}
                        or _synthetic_registration_snapshot(root)!=proof["registration"]):
                    raise RuntimeError("HISTORY failed to preserve protected account and trust")
                if (root/"data/radio_20000101.db").exists():
                    raise RuntimeError("HISTORY did not retire the selected raw shard")
                if (_fixture_digest(root/"config/collection.json")!=history_fixture.settings
                        or _fixture_digest(root/"fixture-unclassified-preserve.txt")!=history_fixture.unknown
                        or _fixture_digest(history_fixture.external)!=history_fixture.outside):
                    raise RuntimeError("HISTORY did not preserve settings and unrelated fixtures")
            rich_evidence={}
            if rich_manifest is not None:
                from hosted_reset_rich_observation import observe
                rich_evidence=observe(root,mode.upper(),rich_manifest,restarted=True)
            closeouts = tuple(set(root.glob(".awqm-reset-closeout-*"))-prior_closeouts)
            if marker.exists() or len(closeouts) != 1 or json.loads(closeouts[0].read_bytes())["disposition"] != "commit":
                raise RuntimeError("Reset did not retire the marker after a committed closeout")
            if backed:
                for folder,hashes in backup_proofs:
                    if {p.name for p in folder.iterdir()}!=set(hashes) or any(_fixture_digest(folder/leaf)!=digest for leaf,digest in hashes.items()):
                        raise RuntimeError("External backup changed or removed by reset")
            after_install=_installed_reset_identity(app,local)
            unchanged={key:after_install[key]==value for key,value in before_install.items()}
            if not all(unchanged.values()):
                raise RuntimeError("Reset changed installed identity: "+",".join(key for key,ok in unchanged.items() if not ok))
            time.sleep(1.5)
            if get_window() != (new_hwnd,new_pid):
                raise RuntimeError("The restarted Desktop instance was not stable")
            return {"old_pid": old_pid, "new_pid": new_pid, "first_run": mode=="full","history_removed":mode=="history",
                    "registered_devices_preserved":mode=="history","settings_preserved":mode=="history",
                    "collection_idle": True, "marker_retired": True, "exe_unchanged": True,
                    "post_drain_reconfirmed":reconfirmed,"installed_identity_unchanged":unchanged,
                    "remembered_account_preserved":mode=="history","remembered_account_cleared":mode=="full",
                    "rich_fixture":rich_evidence,"backed_partial_verified":backed,
                    "backed_cancellation_unchanged":backed,"external_backups_preserved":len(backup_proofs)}
        finally:
            if new_handle:
                if get_window() == (new_hwnd,new_pid):
                    user32.PostMessageW(wintypes.HWND(new_hwnd), 0x0111, 105, 0)
                    if kernel.WaitForSingleObject(wintypes.HANDLE(new_handle), 20000) != 0:
                        raise RuntimeError("Could not close the disposable relaunched Desktop")
                kernel.CloseHandle(wintypes.HANDLE(new_handle))

    progress("qualifying installed "+mode+" reset, exact process exit and automatic relaunch")
    return validate(app, app, progress=progress, check_dashboard=check, while_running=run_reset)


def _reinstall_expected_profile(choice, profile):
    """Only preserve the exact synthetic registration for history-only B."""
    if (choice not in ("A","B","C") or type(profile) is not dict
            or set(profile)!={"id","host"} or not isinstance(profile["id"],str)
            or not re.fullmatch(r"(?:WLC|MM)-[1-9][0-9]*",profile["id"])
            or profile["host"]!="192.0.2.11"):
        raise RuntimeError("Exact disposable registration proof required")
    return dict(profile) if choice in ("A","B") else None


def _synthetic_registration_snapshot(root, *, seed_pin=False):
    """Logical proof of exact persisted credential and simulated trust; never expose either."""
    path=root/"devices.sqlite3"
    pin="SHA256:"+"A"*43
    with closing(sqlite3.connect(path.resolve(strict=True).as_uri()+("?mode=rw" if seed_pin else "?mode=ro"),uri=True)) as db,db:
        if seed_pin:
            db.execute("INSERT INTO ssh_host_keys(host,port,fingerprint) VALUES(?,22,?)",("192.0.2.11",pin))
        profile=db.execute("SELECT id,host FROM profiles ORDER BY id").fetchall()
        keys=db.execute("SELECT host,port,fingerprint FROM ssh_host_keys").fetchall()
        account=db.execute("SELECT revision,credential FROM shared_account WHERE id=1").fetchone()
        if (len(profile)!=1 or profile[0][1]!="192.0.2.11" or keys!=[("192.0.2.11",22,pin)]
                or account is None or not all(account)):
            raise RuntimeError("Synthetic persisted account and trust evidence missing")
        return profile,keys,account


def _check_retained_registered_account(opener,base,token,expected):
    state=desktop_api(opener,base,token)({"action":"read","id":expected["id"],"table":"AP","page":0})
    saved=[slot["profile"] for slot in state["slots"] if slot["profile"]]
    if (len(saved)!=1 or any(saved[0][k]!=expected[k] for k in ("id","host"))
            or state["account"]!={"username":"ci-reinstall-only","remember":True,"has_password":True}
            or state["table"]["total"] or any(slot["running"] or slot["observed_at"] is not None for slot in state["slots"])):
        raise RuntimeError("Reinstalled native fixture did not preserve exact remembered account and idle device")
    if any("fingerprint" in profile or "known_hosts" in profile for profile in saved):
        raise RuntimeError("Native fixture exposed private trust configuration")


def _seed_registered_uninstall_device(app,local,username,progress):
    """Use the actual installed app API to register one RFC 5737 test endpoint.

    Registration does not start or attempt a device connection. The fixture
    must be the actual disposable current Windows user, as independently
    verified by standard_user_trial and the native affirmative selector.
    """
    if (os.name!="nt" or not re.fullmatch(r"AwqmDesk[0-9a-f]{8}",username,re.I)
            or username.casefold()!=os.environ.get("USERNAME","").casefold()
            or not local.samefile(os.environ["LOCALAPPDATA"])):
        raise RuntimeError("Disposable exact registration required")
    result={}
    def check(opener,base,token,_):
        check_live_dashboard(opener,base,token,None)
        call=desktop_api(opener,base,token)
        call({"action":"configure","username":"ci-reinstall-only",
              "password":secrets.token_urlsafe(18),"remember":True,"hosts":["192.0.2.11"]})
        state=call({"action":"read","id":"WLC-1","table":"AP","page":0})
        saved=[r["profile"] for r in state["slots"] if r["profile"]]
        if (len(saved)!=1 or saved[0]["host"]!="192.0.2.11"
                or state["table"]["total"] or any(r["running"] or r["observed_at"] is not None for r in state["slots"])):
            raise RuntimeError("Synthetic registration must be unstarted and exact")
        if state["account"]!={"username":"ci-reinstall-only","remember":True,"has_password":True}:
            raise RuntimeError("Synthetic Windows remembered account not available")
        result.update(id=saved[0]["id"],host=saved[0]["host"])
    validate(app,app,progress=progress,check_dashboard=check)
    _reinstall_expected_profile("B",result)
    return result


def standard_user_trial(installer, receipt, username, *, full=False, previous=None, prior_rc=None, candidate_version=None, legacy_baseline=False,
                        operations_manifest=None, unresponsive=False, positive_choice=None):
    record = {"passed": False}
    def progress(phase):
        temporary = receipt.with_suffix(".phase.tmp")
        temporary.write_text(phase, encoding="utf-8")
        temporary.replace(receipt.with_suffix(".phase"))
    try:
        progress("standard-user Python started")
        token_user = ctypes.create_unicode_buffer(257)
        size = wintypes.DWORD(len(token_user))
        if not ctypes.windll.advapi32.GetUserNameW(token_user, ctypes.byref(size)):
            raise ctypes.WinError()
        if token_user.value.casefold() != username.casefold() or ctypes.windll.shell32.IsUserAnAdmin():
            raise RuntimeError("Expected the fresh standard-user token")
        profile = current_profile()
        progress("standard-user token profile resolved")
        if (not profile.is_dir() or os.environ.get("USERNAME", "").casefold() != username.casefold()
                or not os.environ.get("USERPROFILE") or not profile.samefile(os.environ["USERPROFILE"])):
            raise RuntimeError("Windows-created process environment does not match the actual user token")
        progress("standard-user environment identity verified")
        local = known_folder(0x1C, "F1B32785-6FBA-4FCF-9D55-7B8E7F157091")
        roaming = known_folder(0x1A, "3EB685DB-65F9-4CF6-A03A-E3EF65729F3D")
        programs = known_folder(0x02, "A77F5D77-2E2B-44C3-A6A2-ABA601054A51")
        if (not profile.is_dir() or any(not x.is_dir() or not x.resolve().is_relative_to(profile.resolve())
                                         for x in (local, roaming, programs))):
            raise RuntimeError("Expected shell folders in the actual standard user's profile")
        # Do not repair the environment inside a qualification trial: the
        # installer and child processes must receive the real user's paths.
        for key, value in (("LOCALAPPDATA", local), ("APPDATA", roaming)):
            supplied = os.environ.get(key, "")
            if not supplied or not value.samefile(supplied):
                raise RuntimeError("Process environment does not match loaded shell folder: " + key)
        progress("standard-user shell folders and environment verified")
        record["profile_from_token"] = True
        record["shell_folders_initialized"] = True
        app = local / "Programs" / "AWQM" / "AWQM.exe"
        if app.exists():
            raise RuntimeError("Existing current-user application detected")
        progress("standard-user identity and fresh application directory verified")
        if prior_rc is not None or full or positive_choice is not None:
            desktop = known_folder(0x10, "B4BFCC3A-DB2C-424C-B029-7FE99A87C641")
            source_icon = Path(__file__).with_name("expected-app.ico")
        if prior_rc is not None:
            record["previous_rc_upgrade"] = verify_previous_rc_upgrade(
                prior_rc, installer, app, local / "AWQM/desktop/devices.sqlite3", candidate_version, progress, desktop,
                unresponsive=unresponsive)
            record["desktop_shortcut_icon"] = verify_desktop_shortcut(desktop, app, source_icon)
            if operations_manifest:
                from unified_installed_trial import verify
                def rollback(check_previous):
                    progress("opening the previous release after removing only the candidate application")
                    uninstall_current_user(app, local, programs / "Aruba Wireless Quality Monitor.lnk")
                    validate(prior_rc, app, installer=True, progress=progress, check_dashboard=check_previous)
                record["unified_operations"] = verify(app, validate, desktop_api, wait_for, operations_manifest, progress,
                                                      rollback=(rollback, installer))
            uninstall_current_user(app, local, programs / "Aruba Wireless Quality Monitor.lnk")
            record.update(installer_sha256=hashlib.sha256(installer.read_bytes()).hexdigest(), passed=True)
            return
        validate(installer.resolve(strict=True), app, installer=True, legacy_baseline=legacy_baseline, progress=progress)
        progress("application exited cleanly")
        record["first_install"] = True
        if positive_choice is not None:
            if positive_choice not in ("A","B","C","HISTORY","BACKED_HISTORY","BACKED_FULL","RECOVERY_HISTORY","RECOVERY_FULL") or full or prior_rc is not None:
                raise RuntimeError("Invalid positive hosted uninstall trial")
            record["desktop_shortcut_icon"]=verify_desktop_shortcut(desktop,app,source_icon)
            # The real prior FULL trial supplies a clean disposable app data
            # root and closes all resources before seeding a known raw shard.
            registered=(_seed_registered_uninstall_device(app,local,username,progress)
                        if positive_choice in ("RECOVERY_HISTORY","RECOVERY_FULL") else None)
            rich=_import_hosted_rich_fixture(local,username)
            if positive_choice in ("RECOVERY_HISTORY","RECOVERY_FULL"):
                sys.dont_write_bytecode=True
                record["packaged_partial_recovery"]=verify_packaged_partial_recovery_startup(app,local,username,progress,
                    mode="history" if positive_choice=="RECOVERY_HISTORY" else "full",rich_manifest=rich,registered=registered)
                record.update(installer_sha256=hashlib.sha256(installer.read_bytes()).hexdigest(),passed=True)
                return
            record["packaged_full_reset_restart"]=verify_packaged_reset_restart(app,local,username,progress,rich_manifest=rich,backed=positive_choice=="BACKED_FULL")
            if positive_choice=="BACKED_FULL":
                record.update(installer_sha256=hashlib.sha256(installer.read_bytes()).hexdigest(),passed=True)
                return
            progress("seeding exact disposable positive history and preservation fixtures")
            expected=seed_disposable_uninstall_preview(local,username,positive=True)
            rich=_import_hosted_rich_fixture(local,username)
            if positive_choice in ("HISTORY","BACKED_HISTORY"):
                progress("qualifying actual packaged HISTORY reset and preserved registration")
                record["packaged_history_reset_restart"]=verify_packaged_reset_restart(app,local,username,progress,history_fixture=expected,rich_manifest=rich,backed=positive_choice=="BACKED_HISTORY")
                uninstall_current_user(app,local,programs/"Aruba Wireless Quality Monitor.lnk")
            else:
                progress("registering one exact synthetic unstarted device before uninstall")
                profile=_seed_registered_uninstall_device(app,local,username,progress)
                account_before=_synthetic_registration_snapshot(expected.root,seed_pin=True)
                _check_disposable_fixture(expected,local)
                progress("qualifying actual native data uninstall "+positive_choice)
                record["native_data_uninstall"]=probe_registered_uninstaller_cancel(app,local,
                    programs/"Aruba Wireless Quality Monitor.lnk",username,data_choice=positive_choice,positive_fixture=expected)
                from hosted_reset_rich_observation import observe
                record["native_data_uninstall"]["rich_fixture"]=observe(expected.root,positive_choice,rich)
                if positive_choice=="C":
                    if os.path.lexists(expected.root/"devices.sqlite3"):
                        raise RuntimeError("Full uninstall left the synthetic account database")
                elif _synthetic_registration_snapshot(expected.root)!=account_before:
                    raise RuntimeError("Native restricted uninstall changed protected account or trust")
                # Only after the original, clone, helper and singleton release
                # are independently proven, reinstall the same candidate.
                progress("reinstalling exact candidate after native "+positive_choice)
                retained=_reinstall_expected_profile(positive_choice,profile)
                validate(installer.resolve(strict=True),app,installer=True,
                         expected_profile=retained,progress=progress,
                         check_dashboard=_check_retained_registered_account if retained else check_live_dashboard)
                if retained and _synthetic_registration_snapshot(expected.root)!=account_before:
                    raise RuntimeError("Reinstall changed protected account or trust")
                if positive_choice=="A":
                    _check_disposable_fixture(expected,local)
                record["native_reinstall"]={"same_candidate":True,"fresh_launch":True,
                    "registered_device_preserved":positive_choice in ("A","B"),
                    "history_preserved":positive_choice=="A",
                    "registered_device_absent":positive_choice=="C",
                    "no_observations":True,"retained_account_and_trust_verified":bool(retained),
                    "full_account_removed":positive_choice=="C",
                    "rich_fixture":observe(expected.root,positive_choice,rich,restarted=True)}
                uninstall_current_user(app,local,programs/"Aruba Wireless Quality Monitor.lnk")
            record.update(passed=True,installer_sha256=hashlib.sha256(installer.read_bytes()).hexdigest())
            return
        if full:
            progress("observing candidate uninstaller clone and cancelling without removal")
            record["uninstall_transport_observation"] = probe_registered_uninstaller_cancel(
                app, local, programs / "Aruba Wireless Quality Monitor.lnk", username)
            record["packaged_full_reset_restart"] = verify_packaged_reset_restart(app, local, username, progress)
            progress("verifying empty history B is blocked before data confirmation")
            record["uninstall_empty_history"]=probe_registered_uninstaller_cancel(app,local,
                programs/"Aruba Wireless Quality Monitor.lnk",username,data_choice="B",empty_history=True)
            progress("seeding fresh synthetic collected history after packaged FULL")
            record["uninstall_preview_fixture"]=seed_disposable_uninstall_preview(local,username)
            progress("verifying both disposable native data-removal previews cancel without removal")
            record["uninstall_data_preview_cancel"]={
                mode:probe_registered_uninstaller_cancel(app,local,
                    programs/"Aruba Wireless Quality Monitor.lnk",username,data_choice=mode)
                for mode in ("B","C")}
            # Exercise the exact public EXE twice after the initial install,
            # including the duplicate-process/window restoration assertion.
            validate(installer.resolve(strict=True), app, installer=True, repeat=True, progress=progress)
            record["same_download_no_reinstall"] = True
            record["duplicate_window_restored"] = True
            record["desktop_shortcut_icon"] = verify_desktop_shortcut(desktop, app, source_icon)
            validate(desktop / "Aruba Wireless Quality Monitor.lnk", app, progress=progress)
            record["desktop_shortcut_relaunch"] = True
            shortcut = programs / "Aruba Wireless Quality Monitor.lnk"
            if not shortcut.is_file():
                raise RuntimeError("Current-user Start menu entry missing")
            validate(shortcut, app, progress=progress)
            record["start_menu_relaunch"] = True
            candidate_version = app.with_name("VERSION.txt").read_text(encoding="utf-8").strip()
            progress("removing fresh candidate installation")
            uninstall_current_user(app, local, shortcut)
            record["uninstall_verified"] = True
            if previous is not None:
                progress("installing pinned v0.47.0 baseline")
                if hashlib.sha256(previous.read_bytes()).hexdigest() != "15732fb9827aa7ebae58d36f26d545ca257fa5a9e99ea6974d3ecb100afe75ec":
                    raise RuntimeError("Legacy public installer SHA-256 mismatch")
                result = subprocess.run([str(previous), "/VERYSILENT", "/SUPPRESSMSGBOXES", "/NORESTART", "/CURRENTUSER"], timeout=120)
                if result.returncode or app.with_name("VERSION.txt").read_text(encoding="utf-8").strip() != "0.47.0":
                    raise RuntimeError("Pinned baseline installation failed")
                db_path, profile = seed_legacy_profile(local)
                rows = legacy_rows(db_path)
                validate(installer.resolve(strict=True), app, installer=True, expected_profile=profile, progress=progress)
                if app.with_name("VERSION.txt").read_text(encoding="utf-8").strip() != candidate_version:
                    raise RuntimeError("Candidate did not update the old installation")
                verify_migrated_storage(db_path, rows)
                record["v047_upgrade_preserves_settings"] = True
                progress("removing upgraded installation and checking settings")
                uninstall_current_user(app, local, shortcut)
                if legacy_rows(db_path) != rows:
                    raise RuntimeError("Uninstall removed or changed the user's saved settings")
                record["uninstall_preserves_user_settings"] = True
            record["installer_sha256"] = hashlib.sha256(installer.read_bytes()).hexdigest()
            record["windows_build"] = sys.getwindowsversion().build
            record["windows_product_type"] = sys.getwindowsversion().product_type
        record["passed"] = True
    except Exception as error:
        record["error"] = f"{type(error).__name__}: {error}"
        raise
    finally:
        temporary = receipt.with_suffix(".tmp")
        temporary.write_text(json.dumps(record), encoding="utf-8")
        temporary.replace(receipt)


if __name__ == "__main__":
    if len(sys.argv) == 3 and sys.argv[1] == "--capture":
        path = Path(os.environ["AWQM_CAPTURE_FILE"])
        pending = path.with_suffix(".tmp")
        pending.write_text(sys.argv[2], encoding="utf-8")
        pending.replace(path)
    elif len(sys.argv) == 5 and sys.argv[1] == "--install-defaults":
        standard_user_trial(Path(sys.argv[2]), Path(sys.argv[3]), sys.argv[4])
    elif len(sys.argv) == 5 and sys.argv[1] == "--install-baseline":
        standard_user_trial(Path(sys.argv[2]), Path(sys.argv[3]), sys.argv[4], legacy_baseline=True)
    elif len(sys.argv) == 6 and sys.argv[1] == "--hosted-standard-user":
        standard_user_trial(Path(sys.argv[2]), Path(sys.argv[3]), sys.argv[4], full=True, previous=Path(sys.argv[5]))
    elif len(sys.argv) == 7 and sys.argv[1] == "--hosted-data-uninstall":
        standard_user_trial(Path(sys.argv[2]),Path(sys.argv[3]),sys.argv[4],positive_choice=sys.argv[6])
    elif len(sys.argv) == 7 and sys.argv[1] == "--hosted-unresponsive-upgrade":
        standard_user_trial(Path(sys.argv[2]), Path(sys.argv[3]), sys.argv[4],
                            prior_rc=Path(sys.argv[5]), candidate_version=sys.argv[6], unresponsive=True)
    elif len(sys.argv) in (7, 8) and sys.argv[1] == "--hosted-rc-upgrade":
        standard_user_trial(Path(sys.argv[2]), Path(sys.argv[3]), sys.argv[4],
                            prior_rc=Path(sys.argv[5]), candidate_version=sys.argv[6],
                            operations_manifest=Path(sys.argv[7]) if len(sys.argv)==8 else None)
    elif len(sys.argv) == 4 and sys.argv[1] == "--repeat-download":
        validate(Path(sys.argv[2]).resolve(strict=True), Path(sys.argv[3]).resolve(strict=True),
                 installer=True, repeat=True)
    elif len(sys.argv) == 4 and sys.argv[1] == "--upgrade-download":
        # The real installer resolves the Windows known folder for Programs.
        # The desktop profile store reads LOCALAPPDATA, so fixture settings can
        # accompany the upgrade without writing private data to the actual user profile.
        with tempfile.TemporaryDirectory(prefix="awqm-upgrade-profile-") as isolated:
            os.environ["LOCALAPPDATA"] = isolated
            db, profile = seed_legacy_profile(Path(isolated))
            identity = legacy_rows(db)
            validate(Path(sys.argv[2]).resolve(strict=True), Path(sys.argv[3]).resolve(strict=True),
                     installer=True, expected_profile=profile)
            verify_migrated_storage(db, identity)
    else:
        parser = argparse.ArgumentParser(description=__doc__)
        parser.add_argument("shortcut", type=Path)
        parser.add_argument("application", type=Path)
        args = parser.parse_args()
        validate(args.shortcut.resolve(strict=True), args.application.resolve(strict=True))
