"""Exercise native Windows tab selection in an isolated headed Chromium session."""
import argparse
import os
from tempfile import TemporaryDirectory
import time
from unittest.mock import patch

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


def validate(channel):
    import win32gui
    from playwright.sync_api import sync_playwright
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
                assert browser.open(dash.browser_url(url))
                assert launch.call_count == 1 and len(ctx.pages) == 2, "Native selection fell back to a browser relaunch"
                # UI Automation can acknowledge Select() before Chromium
                # publishes the selected tab title to the exact same HWND.
                assert wait_for_selected_title(read_title, page.wait_for_timeout, marker), (
                    "Native foreground tab did not return to AWQM")
                assert launch.call_count == 1 and len(ctx.pages) == 2, "Dashboard opened an extra tab"
                print("Existing AWQM tab restored in isolated Windows Chromium; two tabs, one launch.")
        finally:
            browser.closed.set()
            ctx.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--channel", choices=["chrome","msedge","chromium"], default="chrome")
    validate(parser.parse_args().channel)
