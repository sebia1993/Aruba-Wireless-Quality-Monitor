"""Exercise native Windows tab selection in an isolated headed Chromium session."""
import argparse
import os
from tempfile import TemporaryDirectory
import time
from unittest.mock import patch

from awqm.desktop_app import Dashboard
from awqm.desktop_browser import DesktopBrowser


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
                deadline = time.monotonic() + 5
                while time.monotonic() < deadline and "synthetic secondary" not in win32gui.GetWindowText(hwnd):
                    page.wait_for_timeout(50)
                assert "synthetic secondary" in win32gui.GetWindowText(hwnd)
                while time.monotonic() - browser.opened_at < 1.6:
                    page.wait_for_timeout(100)
                assert browser.open(dash.browser_url(url))
                assert marker in win32gui.GetWindowText(hwnd), "Native foreground tab did not return to AWQM"
                assert launch.call_count == 1 and len(ctx.pages) == 2, "Dashboard opened an extra tab"
                print("Existing AWQM tab restored in isolated Windows Chromium; two tabs, one launch.")
        finally:
            browser.closed.set()
            ctx.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--channel", choices=["chrome","msedge","chromium"], default="chrome")
    validate(parser.parse_args().channel)
