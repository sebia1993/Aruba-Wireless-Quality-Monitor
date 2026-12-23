"""Exercise native Windows tab selection in an isolated headed Chromium session."""
import argparse
import base64
import re
import json
import os
import platform
import subprocess
from tempfile import TemporaryDirectory
import time
from unittest.mock import patch

from awqm import desktop_browser as selector
from awqm.desktop_app import Dashboard
from awqm.desktop_browser import DesktopBrowser


def wait_for_selected_title(read_title, pump, marker, *, timeout=5):
    deadline = time.monotonic() + timeout
    while True:
        if marker in read_title():
            return True
        if time.monotonic() >= deadline:
            return False
        pump(50)



# Test-only stage markers. No window identifiers, tab labels/titles, URLs,
# credentials or raw provider error text may be included in diagnostics.
_UIA_TRACE_STAGES = (
    "start", "assembly_begin", "assembly_ready", "window_begin", "window_ready",
    "type_begin", "type_ready", "name_begin", "name_ready", "pattern_begin",
    "pattern_ready", "select_begin", "select_ready", "first_child_begin",
    "first_child_ready", "sibling_begin", "sibling_ready", "exhausted",
)


def traced_selection_script(script):
    marker = """
$awqmTraceClock = [System.Diagnostics.Stopwatch]::StartNew()
function Write-AwqmStage([string]$stage) {
    [Console]::Error.WriteLine("AWQM_STAGE|{0}|{1}", $stage, $awqmTraceClock.ElapsedMilliseconds)
}
Write-AwqmStage 'start'
"""
    pairs = [
        ("Add-Type -AssemblyName UIAutomationClient,UIAutomationTypes", "assembly", ""),
        ("$win = $ui::FromHandle([intptr][int64]$handle)", "window", "        "),
        ("$type = $element.Current.ControlType", "type", "                "),
        ("$name = $element.Current.Name", "name", "                    "),
        ("$selection = $element.GetCurrentPattern($selectionPattern)", "pattern", "                        "),
        ("$selection.Select()", "select", "                        "),
        ("$child = $walker.GetFirstChild($element)", "first_child", "                "),
        ("$child = $walker.GetNextSibling($child)", "sibling", "                    "),
    ]
    for call, stage, indent in pairs:
        original = indent + call
        assert script.count(original) == 1, stage
        script = script.replace(original, indent + "Write-AwqmStage '" + stage +
                                "_begin'\n" + original + "\n" + indent +
                                "Write-AwqmStage '" + stage + "_ready'", 1)
    assert script.count("$ErrorActionPreference = 'Stop'") == 1
    script = script.replace("$ErrorActionPreference = 'Stop'", "$ErrorActionPreference = 'Stop'\n" + marker, 1)
    assert script.count("\nexit 1") == 1
    return script.replace("\nexit 1", "\nWrite-AwqmStage 'exhausted'\nexit 1", 1)


def parse_uia_trace(raw):
    stages = []
    allowed = set(_UIA_TRACE_STAGES)
    for line in (raw or b"").decode("ascii", errors="ignore").splitlines():
        match = re.fullmatch(r"AWQM_STAGE\|([a-z_]+)\|([0-9]{1,8})", line)
        if match and match[1] in allowed:
            stages.append((match[1], int(match[2])))
    # Retain first and last stages and slow completed calls, never raw stderr.
    slow = sorted(((a, btime - atime) for (a, atime), (b, btime) in zip(stages, stages[1:])
                   if a.endswith("_begin") and b == a[:-6] + "_ready" and btime >= atime),
                  key=lambda pair: pair[1], reverse=True)[:8]
    return {"stage_count": len(stages), "first": stages[:5], "last": stages[-12:], "slow_calls_ms": slow}


def observe_native_activation(browser, url):
    """Observe one real chooser invocation without changing its limits or results."""
    result = {"reason": "activation_not_called"}
    original_activate = selector.activate_tab
    original_windows = selector._browser_windows
    original_run = subprocess.run

    def windows():
        candidates = original_windows()
        result["browser_window_count"] = len(candidates)
        if browser.owner:
            hwnd, pid = browser.owner
            result["owner_hwnd_enumerated"] = hwnd in candidates
            result["same_pid_window_count"] = sum(value == pid for value in candidates.values())
        return candidates

    def run(*args, **kwargs):
        result["reason"] = "uia_started"
        start = time.monotonic()
        try:
            # Instrument only this disposable fixture invocation, preserving
            # the same timeout, stdout/HWND contract and selection operations.
            argv = list(args[0])
            index = argv.index("-EncodedCommand") + 1
            original_script = base64.b64decode(argv[index]).decode("utf-16le")
            assert original_script == selector._SELECT_TAB
            argv[index] = base64.b64encode(traced_selection_script(original_script).encode("utf-16le")).decode("ascii")
            kwargs["stderr"] = subprocess.PIPE
            reply = original_run(argv, *args[1:], **kwargs)
            result["uia_stage_trace"] = parse_uia_trace(reply.stderr)
            result["uia_exit_code"] = reply.returncode
            result["uia_output_numeric"] = bool(reply.stdout and reply.stdout.strip().isdigit())
            result["reason"] = ("uia_nonzero_exit" if reply.returncode else
                                "uia_no_numeric_hwnd" if not result["uia_output_numeric"] else "uia_hwnd_returned")
            return reply
        except subprocess.TimeoutExpired as exc:
            result["reason"] = "uia_subprocess_timeout"
            result["uia_stage_trace"] = parse_uia_trace(exc.stderr)
            raise
        except OSError:
            result["reason"] = "uia_subprocess_oserror"
            raise
        finally:
            result["uia_elapsed_ms"] = round((time.monotonic() - start) * 1000)

    def activate(label, owner):
        result["reason"] = "window_lookup"
        start = time.monotonic()
        try:
            selected = original_activate(label, owner)
            result["selected"] = selected
            if selected:
                result["reason"] = ("uia_selected" if "uia_exit_code" in result else "active_title_selected")
            elif result["reason"] == "uia_hwnd_returned":
                result["reason"] = "returned_window_unavailable"
            elif result["reason"] == "window_lookup":
                result["reason"] = "no_owner" if not owner else "no_matching_window"
            return selected
        except ValueError:
            if result["reason"] == "window_lookup":
                result["reason"] = "activation_value_error"
            raise
        finally:
            result["activation_elapsed_ms"] = round((time.monotonic() - start) * 1000)

    with patch.object(selector, "_browser_windows", side_effect=windows), \
            patch.object(selector, "activate_tab", side_effect=activate), \
            patch.object(subprocess, "run", side_effect=run):
        opened = browser.open(url)
    return opened, result

def validate(channel):
    import win32gui
    from playwright.sync_api import Error as PlaywrightError, sync_playwright
    browser = DesktopBrowser()
    with TemporaryDirectory() as local, TemporaryDirectory() as profile, \
            patch.dict(os.environ, {"LOCALAPPDATA":local}), Dashboard() as dash, sync_playwright() as pw:
        url = dash.select(None)
        ctx = pw.chromium.launch_persistent_context(
            profile, channel=channel, headless=False, args=["--disable-background-networking"])
        try:
            page = ctx.pages[0]
            def first_open(marked):
                page.goto(marked,wait_until="domcontentloaded")
                return True
            with patch("webbrowser.open",side_effect=first_open) as launch:
                assert browser.open(dash.browser_url(url))
                deadline = time.monotonic() + 15
                while not browser.owner and time.monotonic() < deadline:
                    page.wait_for_timeout(100)
                assert browser.owner, "Desktop failed to identify its new dashboard window"
                hwnd, _ = browser.owner
                marker = "[AWQM-" + browser.marker + "]"
                assert marker in win32gui.GetWindowText(hwnd)
                other = ctx.new_page()
                other.set_content("<title>AWQM synthetic secondary tab</title>")
                other.bring_to_front()
                read_title = lambda: win32gui.GetWindowText(hwnd)
                assert wait_for_selected_title(read_title, page.wait_for_timeout, "synthetic secondary")
                while time.monotonic() - browser.opened_at < 1.6:
                    page.wait_for_timeout(100)
                assert marker in page.title(), "Inactive AWQM page lost its native tab marker"
                opened, evidence = observe_native_activation(browser, dash.browser_url(url))
                try:
                    assert opened, "Desktop failed to open or reactivate the dashboard"
                    assert launch.call_count == 1, "Native selection fell back to a browser relaunch"
                    assert len(ctx.pages) == 2, "Native selection did not retain exactly two tabs"
                    # UI Automation can acknowledge Select() before Chromium
                    # publishes the selected tab title to the exact same HWND.
                    assert wait_for_selected_title(read_title, page.wait_for_timeout, marker), (
                        "Native foreground tab did not return to AWQM")
                    assert launch.call_count == 1, "Dashboard opened an extra launch"
                    assert len(ctx.pages) == 2, "Dashboard opened an extra tab"
                finally:
                    # Report metadata and booleans only, not titles, URLs, HWNDs or tokens.
                    chrome = None
                    try:
                        version = ctx.new_cdp_session(page)
                        try:
                            chrome = version.send("Browser.getVersion").get("product")
                        finally:
                            version.detach()
                    except PlaywrightError:
                        pass
                    hwnd_exists = bool(win32gui.IsWindow(hwnd))
                    evidence.update(channel=channel, chrome_version=chrome, os_version=platform.version(),
                                    runner_os=os.environ.get("RUNNER_OS"), runner_image=os.environ.get("ImageOS"),
                                    runner_image_version=os.environ.get("ImageVersion"),
                                    opened=opened, launch_count=launch.call_count, tab_count=len(ctx.pages),
                                    original_hwnd_exists=hwnd_exists,
                                    original_hwnd_has_marker=hwnd_exists and marker in read_title())
                    print("Native tab selection diagnostics: "+json.dumps(evidence, sort_keys=True), flush=True)
                print("Existing AWQM tab restored in isolated Windows Chromium; two tabs, one launch.")
        finally:
            browser.closed.set()
            ctx.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--channel", choices=["chrome","msedge","chromium"], default="chrome")
    validate(parser.parse_args().channel)
