"""Development-only native Windows tray validation using real Win32 Shell_NotifyIcon.

This tool must never be imported by ``awqm`` or packaged into AWQM.exe.
It drives a real DesktopWindow (smoke=False) and Windows message loop with a
synthetic in-memory collector snapshot, recording every real Shell_NotifyIcon,
LoadImage, and DestroyIcon call.
"""
import argparse
import ctypes
from ctypes import wintypes
import json
from pathlib import Path
import subprocess
import sys
import threading
import time
from unittest.mock import patch

from awqm.desktop_app import DesktopWindow, TITLE, WINDOW_CLASS
from awqm.tray_icon import ICON_KEYS, Win32TrayBackend, tray_asset_dir
from awqm.tray_status import BASIC_COMMANDS, COMMAND_LABELS, COMMAND_PERIODS, CPU, RADIO, LocalTraySnapshot


class RecordingWin32TrayBackend(Win32TrayBackend):
    """Wrap the real Win32TrayBackend, recording every actual Win32 API call."""

    def __init__(self):
        self.calls = []
        self.loaded_files = []
        self.loaded_handles = set()
        self.destroyed_handles = set()
        self.stock_loads = 0

    def load_icon_file(self, path: Path) -> int:
        handle = super().load_icon_file(path)
        self.loaded_files.append(path.name)
        self.loaded_handles.add(handle)
        self.calls.append({"op": "load_icon_file", "file": path.name, "hicon": handle, "ok": True})
        return handle

    def load_stock_icon(self) -> int:
        handle = super().load_stock_icon()
        self.stock_loads += 1
        self.calls.append({"op": "load_stock_icon", "hicon": handle, "ok": True})
        return handle

    def destroy_icon(self, handle: int) -> None:
        super().destroy_icon(handle)
        self.destroyed_handles.add(handle)
        self.calls.append({"op": "destroy_icon", "hicon": handle, "ok": True})

    def notify_add(self, hwnd: int, icon_id: int, callback_message: int, hicon: int, tooltip: str) -> None:
        entry = {"op": "NIM_ADD", "hwnd": int(hwnd), "icon_id": icon_id, "hicon": hicon, "tooltip": tooltip}
        try:
            super().notify_add(hwnd, icon_id, callback_message, hicon, tooltip)
            entry["ok"] = True
        except OSError as exc:
            entry["ok"] = False
            entry["error"] = str(exc)
            raise
        finally:
            self.calls.append(entry)

    def notify_modify(self, hwnd: int, icon_id: int, callback_message: int, hicon: int, tooltip: str) -> None:
        entry = {"op": "NIM_MODIFY", "hwnd": int(hwnd), "icon_id": icon_id, "hicon": hicon, "tooltip": tooltip}
        try:
            super().notify_modify(hwnd, icon_id, callback_message, hicon, tooltip)
            entry["ok"] = True
        except OSError as exc:
            entry["ok"] = False
            entry["error"] = str(exc)
            raise
        finally:
            self.calls.append(entry)

    def notify_balloon(self, hwnd: int, icon_id: int, title: str, text: str, timeout_ms: int, info_flags: int) -> None:
        entry = {"op": "NIF_INFO", "hwnd": int(hwnd), "icon_id": icon_id, "title": title, "text": text}
        try:
            super().notify_balloon(hwnd, icon_id, title, text, timeout_ms, info_flags)
            entry["ok"] = True
        except OSError as exc:
            entry["ok"] = False
            entry["error"] = str(exc)
            raise
        finally:
            self.calls.append(entry)

    def notify_delete(self, hwnd: int, icon_id: int) -> None:
        entry = {"op": "NIM_DELETE", "hwnd": int(hwnd), "icon_id": icon_id}
        try:
            super().notify_delete(hwnd, icon_id)
            entry["ok"] = True
        except OSError as exc:
            entry["ok"] = False
            entry["error"] = str(exc)
            raise
        finally:
            self.calls.append(entry)


class _SyntheticProfiles:
    def __init__(self):
        self.items = []

    def list(self):
        return list(self.items)


class _SyntheticDevices:
    def __init__(self):
        self.profiles = _SyntheticProfiles()
        self.snapshot = LocalTraySnapshot(available=True, registered_count=0)
        self.closed = False

    def tray_snapshot(self, *, blocking=True):
        return self.snapshot

    def poll_alerts(self):
        return []

    def close(self):
        self.closed = True


class _SyntheticDashboardPreferences:
    def __init__(self):
        self.port = 0
        self.writes = []

    def dashboard_port(self):
        return self.port

    def set_dashboard_port(self, port):
        self.writes.append(port)
        self.port = port


class _SyntheticDashboard:
    def __init__(self):
        self.devices = _SyntheticDevices()
        self.profiles = _SyntheticDashboardPreferences()
        self.local_port = 18080
        self.local_web_error = None
        self.closed = False

    def select(self):
        return f"http://127.0.0.1:{self.local_port}/?awqm_window=fixture#settings=fixture"

    def browser_url(self, url, *, first_controller=False):
        return url

    def local_devices(self):
        return f"http://127.0.0.1:{self.local_port}/devices"

    def local_web_alive(self):
        return not self.closed

    def close(self):
        self.closed = True
        self.devices.close()


def _sources(now: float, overrides=None):
    overrides = overrides or {}
    items = []
    for cmd in BASIC_COMMANDS:
        item = {
            "command": cmd,
            "label": COMMAND_LABELS[cmd],
            "status": "parsed",
            "rows": None if cmd == CPU else 2,
            "reason_code": None,
            "last_success_at": now - 5.0,
            "last_attempt_at": now - 5.0,
            "next_due_at": now - 5.0 + 60.0 * COMMAND_PERIODS[cmd],
        }
        if cmd in overrides:
            item.update(overrides[cmd])
        items.append(item)
    return tuple(items)


def _device(now: float, *, running=True, status="조회 완료", sources=None):
    return {
        "id": "WLC-1",
        "running": running,
        "stale": False,
        "status": status,
        "connection": "SSH 인증 성공" if running else "연결 중단",
        "cli": status,
        "observation": "정상 관측",
        "observed_at": (now - 5.0) if sources else None,
        "current_command": None,
        "retry_at": None,
        "next_poll_at": now + 55.0 if running else None,
        "sources": () if sources is None else sources,
    }


def _git_sha() -> str:
    try:
        return subprocess.check_output(
            ["git", "rev-parse", "HEAD"],
            cwd=Path(__file__).resolve().parents[1],
            text=True,
            stderr=subprocess.DEVNULL,
        ).strip()
    except Exception:
        return "unknown"


def verify_measured_dpi(actual, expected):
    if type(actual) is not int or actual <= 0:
        raise RuntimeError("Win32 could not measure the management window DPI")
    if expected is not None and actual != expected:
        raise RuntimeError(f"Management window DPI {actual}; expected {expected}")
    return actual


def verify_tab_order(expected, next_child):
    """Verify the native tab ring in both directions; not physical key injection."""
    for index, child in enumerate(expected):
        for reverse, step in ((False, 1), (True, -1)):
            actual = next_child(child, reverse)
            target = expected[(index + step) % len(expected)]
            if actual != target:
                direction = "reverse" if reverse else "forward"
                raise RuntimeError(f"Unexpected {direction} tab stop at position {index + 1}")


def validate_native_tray(*, asset_dir: Path | None = None, expected_dpi: int | None = None) -> dict:
    if sys.platform != "win32":
        raise RuntimeError("tools.tray_validation requires Windows with pywin32")
    import win32con as c
    import win32gui as g

    resolved_assets = Path(asset_dir).resolve() if asset_dir is not None else tray_asset_dir().resolve()
    for key in ICON_KEYS:
        if not (resolved_assets / f"{key}.ico").is_file():
            raise RuntimeError(f"Missing tray asset: {resolved_assets / (key + '.ico')}")

    shell_tray_hwnd = int(g.FindWindow("Shell_TrayWnd", None) or 0)
    recorder = RecordingWin32TrayBackend()
    dashboard = _SyntheticDashboard()
    errors = []
    checks = {}
    layout = {}

    with patch("webbrowser.open", return_value=True):
        window = DesktopWindow(
            dashboard,
            installed=False,
            smoke=False,
            tray_backend=recorder,
            tray_asset_dir=resolved_assets,
        )
        hwnd = int(window.hwnd)

        def publish_snapshot():
            # A timer only schedules the bounded single reader. Wait for the
            # actual fixture snapshot, not an arbitrary number of timer ticks.
            deadline = time.monotonic() + 5
            while True:
                g.SendMessage(hwnd, c.WM_TIMER, 1, 0)
                if window._tray_sync.last_local_snapshot is dashboard.devices.snapshot:
                    return
                if time.monotonic() >= deadline:
                    raise TimeoutError("Status reader failed to publish the current snapshot")
                time.sleep(.03)

        def drive():
            try:
                deadline = time.monotonic() + 10.0
                while not window._loop_running:
                    if time.monotonic() >= deadline:
                        raise TimeoutError("DesktopWindow message loop did not start")
                    time.sleep(0.02)

                # Verify window identity remains fixed (status never appended to class/title).
                found = int(g.FindWindow(WINDOW_CLASS, TITLE) or 0)
                if found != hwnd:
                    raise RuntimeError(f"Expected fixed HWND {hwnd}, found {found}")
                checks["fixed_window_identity"] = True

                big = g.SendMessage(hwnd, c.WM_GETICON, 1, 0)
                small = g.SendMessage(hwnd, c.WM_GETICON, 0, 0)
                if not big or not small or big == small:
                    raise RuntimeError("Missing distinct native large and small application icons")
                checks["native_window_app_icons"] = True

                # 1. Startup registration via real Shell_NotifyIcon(NIM_ADD).
                if not window.tray:
                    raise RuntimeError(
                        f"Real Shell_NotifyIcon(NIM_ADD) failed (Shell_TrayWnd={shell_tray_hwnd})"
                    )
                if g.IsWindowVisible(hwnd):
                    raise RuntimeError("Window should hide to tray after initial NIM_ADD")
                checks["startup_add_and_hide"] = True

                # 2. STARTING (gray idle icon, awaiting first observation).
                now = time.time()
                dashboard.devices.snapshot = LocalTraySnapshot(
                    available=True,
                    registered_count=1,
                    monitored_ids=("WLC-1",),
                    devices=(_device(now, status="연결 중", sources=()),),
                )
                publish_snapshot()
                if window.presentation.phase != "STARTING" or window.presentation.icon_key != "idle":
                    raise RuntimeError(f"Expected STARTING/idle, got {window.presentation}")
                checks["starting_modify"] = True

                # 3. OK (green checkmark icon, all 6 basic commands parsed & fresh).
                dashboard.devices.snapshot = LocalTraySnapshot(
                    available=True,
                    registered_count=1,
                    monitored_ids=("WLC-1",),
                    devices=(_device(now, sources=_sources(now)),),
                )
                publish_snapshot()
                if window.presentation.phase != "OK" or window.presentation.icon_key != "ok":
                    raise RuntimeError(f"Expected OK/ok, got {window.presentation}")
                checks["ok_modify"] = True

                # 4. Unchanged tick must emit ZERO extra Shell_NotifyIcon calls.
                notify_before = sum(1 for item in recorder.calls if item["op"].startswith("NIM_"))
                publish_snapshot()
                notify_after = sum(1 for item in recorder.calls if item["op"].startswith("NIM_"))
                if notify_after != notify_before:
                    raise RuntimeError("Unchanged state caused extra Shell_NotifyIcon call")
                checks["unchanged_zero_calls"] = True

                # 5. WARNING (yellow exclamation icon, CPU ok + Radio partial -> NEVER green).
                dashboard.devices.snapshot = LocalTraySnapshot(
                    available=True,
                    registered_count=1,
                    monitored_ids=("WLC-1",),
                    devices=(_device(now, sources=_sources(now, overrides={RADIO: {"status": "partial"}})),),
                )
                publish_snapshot()
                if window.presentation.phase != "WARNING" or window.presentation.icon_key != "warning":
                    raise RuntimeError(f"Expected WARNING/warning, got {window.presentation}")
                checks["warning_modify"] = True

                # 6. ERROR (red cross icon, explicit total failure).
                dashboard.devices.snapshot = LocalTraySnapshot(
                    available=True,
                    registered_count=1,
                    monitored_ids=("WLC-1",),
                    devices=(_device(now, running=False, status="인증 실패", sources=()),),
                )
                publish_snapshot()
                if window.presentation.phase != "ERROR" or window.presentation.icon_key != "error":
                    raise RuntimeError(f"Expected ERROR/error, got {window.presentation}")
                checks["error_modify"] = True

                # 7. SHOW restores window; WM_CLOSE hides it back to tray without exiting.
                g.SendMessage(hwnd, c.WM_COMMAND, DesktopWindow.SHOW, 0)
                if not g.IsWindowVisible(hwnd):
                    raise RuntimeError("SHOW did not display the management window")
                startup, = window.management_menu_items()
                if any("서비스" in label for _, label, _ in startup):
                    raise RuntimeError("Retired service controls remain in the desktop menu")
                if not any(ident == DesktopWindow.AUTOSTART_ON and label == "Windows 로그인 시 AWQM 실행 켜기"
                           for ident, label, _ in startup):
                    raise RuntimeError("Current-user startup controls are missing")
                if g.IsWindowVisible(window.controls[DesktopWindow.FALLBACK]):
                    raise RuntimeError("Fallback menu is visible while tray icon is registered")
                checks["compact_settings_and_management_menu"] = True
                _, _, width, height = g.GetClientRect(hwnd)
                user32 = ctypes.WinDLL("user32", use_last_error=True)
                dpi = verify_measured_dpi(user32.GetDpiForWindow(wintypes.HWND(hwnd)), expected_dpi)
                layout.update(window_dpi=dpi, client_px=[width, height], controls={})
                for control in (window.MODE, window.ADDRESS, window.COPY_ADDRESS, window.PORT_LABEL,
                                window.PORT, window.SAVE_PORT, window.VERSION, window.UPDATE, window.NOTICE, window.HIDE):
                    left, top, right, bottom = g.GetWindowRect(window.controls[control])
                    x0, y0 = g.ScreenToClient(hwnd, (left, top))
                    x1, y1 = g.ScreenToClient(hwnd, (right, bottom))
                    layout["controls"][str(control)] = [x0, y0, x1, y1]
                    if not (0 <= x0 < x1 <= width and 0 <= y0 < y1 <= height):
                        raise RuntimeError(f"Execution settings control {control} outside client area (DPI={dpi})")
                checks["native_control_bounds_at_recorded_dpi"] = True
                tab_ids = (window.ADDRESS, window.COPY_ADDRESS, window.PORT, window.SAVE_PORT, window.UPDATE, window.HIDE)
                next_control = user32.GetNextDlgTabItem
                next_control.argtypes = (wintypes.HWND, wintypes.HWND, wintypes.BOOL)
                next_control.restype = wintypes.HWND
                verify_tab_order(tuple(window.controls[key] for key in tab_ids),
                                 lambda child, reverse: next_control(hwnd, child, reverse))
                checks["native_tab_order_forward_reverse"] = True
                layout["tab_control_ids"] = list(tab_ids)
                address = f"http://127.0.0.1:{dashboard.local_port}/"
                if g.GetWindowText(window.controls[window.ADDRESS]) != address:
                    raise RuntimeError("Displayed URL contains launch parameters or an incorrect address")
                with patch("awqm.desktop_preferences.copy_text", side_effect=OSError("fixture clipboard busy")) as copy:
                    g.SendMessage(hwnd, c.WM_COMMAND, window.COPY_ADDRESS, 0)
                    copy.assert_called_once_with(hwnd, address)
                if "복사할 수 없습니다" not in g.GetWindowText(window.controls[window.NOTICE]):
                    raise RuntimeError("Clipboard failure did not leave an actionable notice")
                checks["copy_without_secret_and_clipboard_failure"] = True
                for raw, expected in (("65535", 65535), ("65536", None), ("0", 0)):
                    g.SetWindowText(window.controls[window.PORT], raw)
                    before = list(dashboard.profiles.writes)
                    g.SendMessage(hwnd, c.WM_COMMAND, window.SAVE_PORT, 0)
                    target = before if expected is None else [*before, expected]
                    if dashboard.profiles.writes != target:
                        raise RuntimeError("Unexpected write from native port control")
                    notice = g.GetWindowText(window.controls[window.NOTICE])
                    if ("저장 권한" if expected is None else "다음 AWQM 실행") not in notice:
                        raise RuntimeError("Missing native port outcome notice")
                checks["port_bounds_and_write_result"] = True

                g.PostMessage(window.controls[window.PORT], c.WM_KEYDOWN, c.VK_ESCAPE, 0x00010001)
                deadline = time.monotonic() + 3
                while g.IsWindowVisible(hwnd) and time.monotonic() < deadline:
                    time.sleep(.02)
                if g.IsWindowVisible(hwnd) or not g.IsWindow(hwnd) or not window.tray or dashboard.closed:
                    raise RuntimeError("Esc did not hide settings while retaining the running dashboard")
                checks["real_queued_escape_hides_only"] = True
                g.SendMessage(hwnd, c.WM_COMMAND, window.SHOW, 0)
                g.SendMessage(hwnd, c.WM_CLOSE, 0, 0)
                if g.IsWindowVisible(hwnd) or not g.IsWindow(hwnd) or not window.tray:
                    raise RuntimeError("WM_CLOSE did not hide window while retaining tray icon")
                checks["show_and_wm_close_hide"] = True

                # 8. Open window, manually delete real Shell icon, send synthetic TaskbarCreated,
                #    verify real NIM_ADD re-registers latest ERROR state AND keeps open window visible.
                g.SendMessage(hwnd, c.WM_COMMAND, DesktopWindow.SHOW, 0)
                if not g.IsWindowVisible(hwnd):
                    raise RuntimeError("Window did not open before TaskbarCreated test")
                g.Shell_NotifyIcon(g.NIM_DELETE, (hwnd, 1))
                g.SendMessage(hwnd, window.taskbar_message, 0, 0)
                if not window.tray:
                    raise RuntimeError("Synthetic TaskbarCreated did not re-register tray icon")
                if not g.IsWindowVisible(hwnd):
                    raise RuntimeError("TaskbarCreated recovery unexpectedly hid open management window")
                checks["synthetic_taskbar_created_recovery"] = True

                # 9. Explicit AWQM exit (WM_COMMAND 105) -> STOPPING -> Dashboard.close() -> NIM_DELETE -> exit loop.
                release = threading.Event()
                close = dashboard.close
                def delayed():
                    release.wait(10)
                    close()
                dashboard.close = delayed
                try:
                    g.SendMessage(hwnd, c.WM_COMMAND, DesktopWindow.CLOSE, 0)
                    worker = window._shutdown.thread
                    deadline = time.monotonic() + 8
                    while not g.IsWindowVisible(window.controls[window.FORCE_EXIT]):
                        if time.monotonic() >= deadline:
                            raise TimeoutError("Missing delayed exit options")
                        time.sleep(.05)
                    g.SendMessage(hwnd, c.WM_COMMAND, window.KEEP_WAITING, 0)
                    g.SendMessage(hwnd, window.TRAY_MESSAGE, 1, c.WM_RBUTTONUP)
                    g.SendMessage(hwnd, c.WM_COMMAND, DesktopWindow.CLOSE, 0)
                    if (not g.IsWindowVisible(hwnd) or g.IsIconic(hwnd) or
                            g.IsWindowVisible(window.controls[window.PORT]) or
                            g.IsWindowVisible(window.controls[window.ADDRESS]) or
                            window._shutdown.thread is not worker or dashboard.closed):
                        raise RuntimeError("Repeated exit opened management or restarted the drain")
                    checks["delayed_exit_wait_and_tray_reopen"] = True
                finally:
                    release.set()
            except Exception as exc:
                errors.append(f"{type(exc).__name__}: {exc}")
                try:
                    if g.IsWindow(hwnd):
                        g.PostMessage(hwnd, c.WM_COMMAND, DesktopWindow.CLOSE, 0)
                except Exception:
                    pass

        driver = threading.Thread(target=drive, daemon=True, name="AWQM-tray-driver")
        driver.start()
        try:
            window.run()
        finally:
            driver.join(timeout=15.0)
            window.close()

    if errors:
        raise RuntimeError("; ".join(errors))

    notify_calls = [item for item in recorder.calls if item["op"].startswith("NIM_")]
    if not notify_calls:
        raise RuntimeError("No real Shell_NotifyIcon calls recorded")
    if any(not item["ok"] for item in notify_calls):
        raise RuntimeError(f"One or more Shell_NotifyIcon calls failed: {notify_calls}")
    if any(item["hwnd"] != hwnd or item["icon_id"] != 1 for item in notify_calls):
        raise RuntimeError("Inconsistent HWND or icon_id across Shell_NotifyIcon calls")
    if notify_calls[0]["op"] != "NIM_ADD" or notify_calls[-1]["op"] != "NIM_DELETE":
        raise RuntimeError(f"Unexpected Shell call boundaries: {[c['op'] for c in notify_calls]}")
    delete_count = sum(1 for item in notify_calls if item["op"] == "NIM_DELETE")
    if delete_count != 1:
        raise RuntimeError(f"Expected exactly 1 NIM_DELETE from DesktopWindow, observed {delete_count}")
    add_count = sum(1 for item in notify_calls if item["op"] == "NIM_ADD")
    if add_count != 2:  # initial add + synthetic TaskbarCreated recovery
        raise RuntimeError(f"Expected 2 NIM_ADD calls (startup + TaskbarCreated), observed {add_count}")
    if window.tray_icon.asset_errors:
        raise RuntimeError(f"Tray icon asset load errors: {window.tray_icon.asset_errors}")
    if set(recorder.loaded_files) != {f"{k}.ico" for k in ICON_KEYS}:
        raise RuntimeError(f"Expected all 5 tray icons loaded, got {sorted(set(recorder.loaded_files))}")
    if recorder.loaded_handles != recorder.destroyed_handles:
        raise RuntimeError(
            f"Owned HICON leak: loaded={len(recorder.loaded_handles)}, destroyed={len(recorder.destroyed_handles)}"
        )
    if recorder.stock_loads != 0:
        raise RuntimeError("Unexpected stock icon fallback during valid asset validation")
    if not dashboard.closed or not dashboard.devices.closed:
        raise RuntimeError("Explicit shutdown did not close Dashboard/DeviceWeb")

    checks["explicit_shutdown_and_delete"] = True
    checks["hicon_cleanup_zero_leaks"] = True
    checks["all_five_icons_loaded_from_disk"] = True

    winver = sys.getwindowsversion()
    return {
        "passed": True,
        "source_sha": _git_sha(),
        "asset_dir": str(resolved_assets),
        "windows_build": winver.build,
        "windows_product_type": winver.product_type,
        "shell_tray_hwnd": shell_tray_hwnd,
        "native_shell_notify_verified": True,
        "checks": checks,
        "layout": layout,
        "dpi_scope": "one native runner setting; no OS display setting modified",
        "expected_window_dpi": expected_dpi,
        "physical_tab_shift_tab_enter": "NOT_RUN",
        "notify_sequence": [item["op"] for item in notify_calls],
        "notify_call_count": len(notify_calls),
        "loaded_icons": sorted(set(recorder.loaded_files)),
        "owned_hicons_loaded": len(recorder.loaded_handles),
        "owned_hicons_destroyed": len(recorder.destroyed_handles),
        "real_explorer_restart": "NOT_RUN",
        "field_windows11_visual": "NOT_RUN",
        "field_validated": False,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--asset-dir", type=Path, default=None, help="Optional directory containing the 5 tray .ico files")
    parser.add_argument("--output", type=Path, default=None, help="Optional JSON file path for structured evidence")
    parser.add_argument("--expected-dpi", type=int, choices=(96, 120, 144),
                        help="Fail unless the window is actually at 100%%, 125%% or 150%% DPI")
    args = parser.parse_args()
    report = validate_native_tray(asset_dir=args.asset_dir, expected_dpi=args.expected_dpi)
    rendered = json.dumps(report, ensure_ascii=False, indent=2) + "\n"
    if args.output is not None:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(rendered, encoding="utf-8")
    print(rendered, end="")


if __name__ == "__main__":
    main()
