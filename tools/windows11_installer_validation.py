"""Qualify the actual no-argument installer on a clean, non-elevated Windows 11 profile."""
import argparse
import ctypes
import hashlib
import json
from pathlib import Path
import subprocess
import sys
import time
import uuid
import winreg
from ctypes import wintypes

import win32api
import win32con
import win32event
import win32process
from win32com.shell import shell, shellcon

if __package__:
    from .installed_app_validation import verified_uninstaller
else:
    from installed_app_validation import verified_uninstaller

REGISTRATION = r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall\{39E547C5-189F-47E5-AC56-0881E132A87D}_is1"
SHORTCUT_NAME = "Aruba Wireless Quality Monitor.lnk"
V0501_SHA256 = "8d8b1af6012fa97b73c946c7a0dd24118283e96a4e1e3589e356dcdc9311515f"
V0507_SHA256 = "9346451424593f500375c6639236c770b14c4bdf0f1b2771dd38426f4bae39fa"
V0506_SHA256 = "26860144220210db7b3eaf53ced6782e8cfeda5c0be45f87f586c561a12514a2"
V0505_SHA256 = "21a4ff41bfbeedd680f7cd84d2cdb71748ccfc9638feca150a848d92c3df3c48"
V0504_SHA256 = "91a10a4770f769cb99f95379f1d2150a5d398524319d13e8df36905904bd6358"
V0503_SHA256 = "24b38da6bd0edea79d5178f30724d57f246e5dd1f06c6d7cc6c3d06bdd91b396"
V0502_SHA256 = "049a9f2e97ea14ca448a19e5edf194d247be22e62cdfae74c792ef38180490b9"


def registration():
    try:
        key = winreg.OpenKey(winreg.HKEY_CURRENT_USER, REGISTRATION)
    except FileNotFoundError:
        return None
    with key:
        return {name: winreg.QueryValueEx(key, name)[0]
                for name in ("DisplayName", "InstallLocation", "UninstallString")}


def run_on_desktop(name, command, directory, timeout):
    startup = win32process.STARTUPINFO()
    startup.lpDesktop = "WinSta0\\" + name
    process, thread, _, _ = win32process.CreateProcess(
        str(command[0]), subprocess.list2cmdline(list(map(str, command))), None, None,
        False, win32con.CREATE_NO_WINDOW, None, str(directory), startup)
    thread.Close()
    try:
        if win32event.WaitForSingleObject(process, timeout * 1000) != win32event.WAIT_OBJECT_0:
            win32process.TerminateProcess(process, 1)
            raise TimeoutError("Verification process did not exit within its time limit")
        if win32process.GetExitCodeProcess(process) != 0:
            raise RuntimeError("Verification process failed; inspect the first-launch report")
    finally:
        process.Close()


def verify(installer, expected_digest, output, device_settings=False, upgrade_from_v0501=None, upgrade_from_v0502=None, upgrade_from_v0503=None,
           upgrade_from_v0504=None, upgrade_from_v0505=None, upgrade_from_v0506=None, upgrade_from_v0507=None):
    system = sys.getwindowsversion()
    if system.product_type != 1 or system.build < 22000 or ctypes.windll.shell32.IsUserAnAdmin():
        raise RuntimeError("Run on Windows 11 under a non-elevated account")
    if installer.name != "AWQM.exe" or not installer.is_file():
        raise ValueError("Expected AWQM.exe")
    with installer.open("rb") as file:
        if hashlib.file_digest(file, "sha256").hexdigest() != expected_digest.lower():
            raise ValueError("Installer digest mismatch")
    baseline, baseline_version, baseline_hash = next(
        ((path, version, digest) for path, version, digest in (
            (upgrade_from_v0501, "0.50.1", V0501_SHA256), (upgrade_from_v0502, "0.50.2", V0502_SHA256),
            (upgrade_from_v0503, "0.50.3", V0503_SHA256), (upgrade_from_v0504, "0.50.4", V0504_SHA256),
            (upgrade_from_v0505, "0.50.5", V0505_SHA256),
            (upgrade_from_v0506, "0.50.6", V0506_SHA256),
            (upgrade_from_v0507, "0.50.7", V0507_SHA256)) if path is not None), (None, None, None))
    if baseline is not None:
        with baseline.open("rb") as file:
            if hashlib.file_digest(file, "sha256").hexdigest() != baseline_hash:
                raise ValueError("Unexpected baseline installer digest")
    local = Path(shell.SHGetFolderPath(0, shellcon.CSIDL_LOCAL_APPDATA, None, 0))
    app = local / "Programs" / "AWQM" / "AWQM.exe"
    metadata = local / "Programs" / "AWQM Setup"
    shortcut = Path(shell.SHGetFolderPath(0, shellcon.CSIDL_PROGRAMS, None, 0)) / SHORTCUT_NAME
    user_desktop = Path(shell.SHGetFolderPath(0, shellcon.CSIDL_DESKTOPDIRECTORY, None, 0))
    public_desktop = Path(shell.SHGetFolderPath(0, shellcon.CSIDL_COMMON_DESKTOPDIRECTORY, None, 0))
    desktop_shortcut = user_desktop / SHORTCUT_NAME

    def desktop_links():
        return {entry for directory in (user_desktop, public_desktop)
                for entry in directory.glob(desktop_shortcut.stem + "*.lnk")}

    if any(path.exists() for path in (app.parent, metadata, shortcut, local / "AWQM")) or registration() or desktop_links():
        raise RuntimeError("A clean AWQM user profile is required")

    output.mkdir(parents=True, exist_ok=False)
    helper = Path(__file__).with_name("installed_app_validation.py").resolve(strict=True)
    name = "AWQMInstallTest" + uuid.uuid4().hex
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    user32.CreateDesktopW.argtypes = [wintypes.LPCWSTR, wintypes.LPCWSTR, ctypes.c_void_p,
                                       wintypes.DWORD, wintypes.DWORD, ctypes.c_void_p]
    user32.CreateDesktopW.restype = wintypes.HANDLE
    user32.CloseDesktop.argtypes = [wintypes.HANDLE]
    desktop = user32.CreateDesktopW(name, None, None, 0, 0x01ff, None)
    if not desktop:
        raise ctypes.WinError(ctypes.get_last_error())
    receipt = output / "first-launch.json"
    try:
        try:
            first = baseline or installer
            mode = "--install-baseline" if baseline else "--install-defaults"
            run_on_desktop(name, [sys.executable, helper, mode, first,
                                  receipt, win32api.GetUserName()], output, 145)
            if json.loads(receipt.read_text(encoding="utf-8")).get("passed") is not True:
                raise RuntimeError("Default dashboard launch was not observed")
            if baseline is not None:
                version_file = app.with_name("VERSION.txt")
                baseline_links = set() if upgrade_from_v0501 else {desktop_shortcut}
                if version_file.read_text(encoding="utf-8").strip() != baseline_version or desktop_links() != baseline_links:
                    raise RuntimeError("Unexpected baseline version or desktop shortcut")
                run_on_desktop(name, [sys.executable, helper, "--upgrade-download", installer, app], output, 145)
                binary = win32api.GetFileVersionInfo(str(installer), "\\")
                ms, ls = binary["FileVersionMS"], binary["FileVersionLS"]
                expected_version = f"{ms >> 16}.{ms & 0xffff}.{ls >> 16}"
                if expected_version == baseline_version or version_file.read_text(encoding="utf-8").strip() != expected_version:
                    raise RuntimeError("Candidate did not upgrade the installed version")
            if desktop_links() != {desktop_shortcut} or not desktop_shortcut.is_file():
                raise RuntimeError("Expected one current-user desktop shortcut")
            run_on_desktop(name, [sys.executable, helper, shortcut, app], output, 85)
            run_on_desktop(name, [sys.executable, helper, desktop_shortcut, app], output, 85)
            run_on_desktop(name, [sys.executable, helper, "--repeat-download", installer, app],
                           output, 120)
            if desktop_links() != {desktop_shortcut}:
                raise RuntimeError("Reopening the download changed the number of desktop shortcuts")
            if device_settings:
                trial = Path(__file__).with_name("device_settings_validation.py").resolve(strict=True)
                run_on_desktop(name, [sys.executable, trial, app, output / "device-settings.json",
                                     "--wait-for-refresh"], output, 210)
        finally:
            record = registration()
            if record:
                if not record["DisplayName"].startswith("Aruba Wireless Quality Monitor"):
                    raise RuntimeError("Unexpected uninstall registration; installation preserved")
                remove = verified_uninstaller(Path(record["InstallLocation"]),
                                              Path(record["UninstallString"].strip('"')), app, local)
                run_on_desktop(name, [remove, "/VERYSILENT", "/SUPPRESSMSGBOXES", "/NORESTART"], output, 90)
            deadline = time.monotonic() + 15
            while (app.parent.exists() or metadata.exists() or shortcut.exists() or desktop_links() or registration()) and time.monotonic() < deadline:
                time.sleep(.25)
            if app.parent.exists() or metadata.exists() or shortcut.exists() or desktop_links() or registration():
                raise RuntimeError("Test installation cleanup could not be verified")
    finally:
        user32.CloseDesktop(desktop)
    result = {"status": "pass", "windows_build": system.build, "installer_sha256": expected_digest,
              "no_argument_install": True, "empty_live_dashboard": True, "sample_routes_removed": True, "start_menu_relaunch": True,
              "download_relaunch_without_reinstall": True, "duplicate_window_restored": True,
              "desktop_shortcut_launch": True, "single_desktop_shortcut": True,
              "desktop_shortcut_removed": True, "uninstall_verified": True}
    if baseline is not None:
        result["upgraded_from"] = baseline_version
        result["baseline_sha256"] = baseline_hash
        result["desktop_shortcut_upgrade_from_v" + baseline_version.replace(".", "")] = True
    if device_settings:
        result["device_settings"] = json.loads((output / "device-settings.json").read_text(encoding="utf-8"))
    (output / "result.json").write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(result))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("installer", type=Path)
    parser.add_argument("--sha256", required=True)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--device-settings", action="store_true", help="Also exercise in-app setup against loopback SSH")
    versions = parser.add_mutually_exclusive_group()
    versions.add_argument("--upgrade-from-v0501", type=Path,
                        help="Install the official v0.50.1 EXE first, then test the upgrade")
    versions.add_argument("--upgrade-from-v0502", type=Path,
                        help="Install the verified v0.50.2 EXE first, then test the upgrade")
    versions.add_argument("--upgrade-from-v0503", type=Path, help="Install the verified v0.50.3 EXE first")
    versions.add_argument("--upgrade-from-v0504", type=Path, help="Install the verified v0.50.4 EXE first")
    versions.add_argument("--upgrade-from-v0505", type=Path, help="Install the verified v0.50.5 EXE first")
    versions.add_argument("--upgrade-from-v0506", type=Path, help="Install the verified v0.50.6 EXE first")
    versions.add_argument("--upgrade-from-v0507", type=Path, help="Install the verified v0.50.7 EXE first")
    args = parser.parse_args()
    verify(args.installer.resolve(strict=True), args.sha256, args.output.resolve(), args.device_settings,
           args.upgrade_from_v0501.resolve(strict=True) if args.upgrade_from_v0501 else None,
           args.upgrade_from_v0502.resolve(strict=True) if args.upgrade_from_v0502 else None,
           args.upgrade_from_v0503.resolve(strict=True) if args.upgrade_from_v0503 else None,
           args.upgrade_from_v0504.resolve(strict=True) if args.upgrade_from_v0504 else None,
           args.upgrade_from_v0505.resolve(strict=True) if args.upgrade_from_v0505 else None,
           args.upgrade_from_v0506.resolve(strict=True) if args.upgrade_from_v0506 else None,
           args.upgrade_from_v0507.resolve(strict=True) if args.upgrade_from_v0507 else None)
