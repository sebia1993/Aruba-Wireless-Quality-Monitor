"""Select this desktop session's browser tab through Windows accessibility."""
from pathlib import Path
import base64
import os
import secrets
import subprocess
import sys
import threading
import time
import webbrowser


# UI Automation receives native window handles and a generated, non-secret label.
# SelectionItem selects an inactive tab without sending keystrokes or reading an address bar.
_SELECT_TAB = r"""
$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName UIAutomationClient,UIAutomationTypes
$ui = [System.Windows.Automation.AutomationElement]
$walker = [System.Windows.Automation.TreeWalker]::ControlViewWalker
$tabItem = [System.Windows.Automation.ControlType]::TabItem
$document = [System.Windows.Automation.ControlType]::Document
$selectionPattern = [System.Windows.Automation.SelectionItemPattern]::Pattern
foreach ($handle in $env:AWQM_BROWSER_WINDOWS.Split(',')) {
    try {
        $win = $ui::FromHandle([intptr][int64]$handle)
        # Search toolbar controls broadly before diving into nested controls.
        # A Chromium document subtree can be arbitrarily large or unresponsive.
        $pending = [System.Collections.Queue]::new()
        $pending.Enqueue(@($win, 0))
        $seen = 0
        while ($pending.Count -gt 0 -and $seen -lt 256) {
            $pair = $pending.Dequeue()
            $element = $pair[0]
            $depth = $pair[1]
            $seen++
            try {
                $type = $element.Current.ControlType
                if ($type -eq $document) { continue }
                if ($type -eq $tabItem) {
                    $name = $element.Current.Name
                    if ($name -and $name.Contains($env:AWQM_TAB_LABEL)) {
                        $selection = $element.GetCurrentPattern($selectionPattern)
                        $selection.Select()
                        [Console]::WriteLine($handle)
                        exit 0
                    }
                    continue
                }
                if ($depth -ge 10) { continue }
                $child = $walker.GetFirstChild($element)
                while ($child -and ($seen + $pending.Count) -lt 256) {
                    $pending.Enqueue(@($child, ($depth + 1)))
                    if (($seen + $pending.Count) -ge 256) { break }
                    $child = $walker.GetNextSibling($child)
                }
            } catch [System.Windows.Automation.ElementNotAvailableException] { continue }
        }
    } catch [System.Windows.Automation.ElementNotAvailableException] { continue }
}
exit 1
"""


def _browser_windows():
    import pywintypes
    import win32gui
    import win32process
    windows = {}
    def collect(hwnd, unused):
        try:
            if win32gui.IsWindowVisible(hwnd) and win32gui.GetClassName(hwnd) in ("Chrome_WidgetWin_1", "MozillaWindowClass"):
                windows[hwnd] = win32process.GetWindowThreadProcessId(hwnd)[1]
        except pywintypes.error:
            pass  # A window may close while Windows is enumerating it.
    win32gui.EnumWindows(collect, None)
    return windows


def activate_tab(label, owner):
    import pywintypes
    import win32con
    import win32gui
    windows = _browser_windows()
    hwnd = next((w for w in windows if label in win32gui.GetWindowText(w)), None)
    if hwnd is None:
        if not owner:
            return False
        previous, pid = owner
        candidates = sorted((w for w, proc in windows.items() if proc == pid), key=lambda w: w != previous)
        if not candidates:
            return False
        powershell = Path(os.environ["SystemRoot"]) / "System32/WindowsPowerShell/v1.0/powershell.exe"
        encoded = base64.b64encode(_SELECT_TAB.encode("utf-16le")).decode("ascii")
        env = {**os.environ, "AWQM_TAB_LABEL": label, "AWQM_BROWSER_WINDOWS": ",".join(map(str, candidates))}
        result = subprocess.run([str(powershell), "-NoLogo", "-NoProfile", "-NonInteractive", "-EncodedCommand", encoded],
                                env=env, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                creationflags=subprocess.CREATE_NO_WINDOW, timeout=8)
        if result.returncode != 0:
            return False
        hwnd = int(result.stdout.strip())
        if hwnd not in candidates:
            return False
    if not hwnd or not win32gui.IsWindow(hwnd):
        return False
    if win32gui.IsIconic(hwnd):
        win32gui.ShowWindow(hwnd, win32con.SW_RESTORE)
    try:
        win32gui.SetForegroundWindow(hwnd)
    except (OSError, pywintypes.error):
        win32gui.FlashWindow(hwnd, True)
    return True


class DesktopBrowser:
    def __init__(self):
        self.marker = secrets.token_hex(6)
        self.opened_at = None
        self.lock = threading.Lock()
        self.owner = None
        self.closed = threading.Event()

    def _remember_window(self):
        import pywintypes
        import win32gui
        label = "[AWQM-" + self.marker + "]"
        for _ in range(60):
            if self.closed.is_set():
                return
            for hwnd, pid in _browser_windows().items():
                try:
                    if label in win32gui.GetWindowText(hwnd):
                        self.owner = hwnd, pid
                        return
                except pywintypes.error:
                    continue
            if self.closed.wait(.25):
                return

    def open(self, url):
        if self.closed.is_set():
            return False
        if not self.lock.acquire(blocking=False):
            return True
        try:
            if self.closed.is_set():
                return False
            # Activating a previously-open tab cannot route it to a new roster.
            if self.opened_at is not None and not url.endswith("&collection=targets"):
                # Repeated clicks during shell launch can arrive before the tab exists.
                if time.monotonic() - self.opened_at < 1.5:
                    return True
                try:
                    if not self.closed.is_set() and activate_tab("[AWQM-" + self.marker + "]", self.owner):
                        return True
                except (OSError, ValueError, subprocess.TimeoutExpired):
                    pass
            marked = url + ("&" if "#" in url else "#") + "awqm_window=" + self.marker
            if not self.closed.is_set() and webbrowser.open(marked):
                self.opened_at = time.monotonic()
                if sys.platform == "win32":
                    threading.Thread(target=self._remember_window, name="AWQM-browser-window", daemon=True).start()
                return True
            return False
        finally:
            self.lock.release()
