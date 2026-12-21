"""S02: the real local settings entry opens device management in one step.

Run explicitly while developing the settings redesign. The pre-change shell
is expected to fail; connect it to Windows browser CI after implementation.
Only synthetic registered devices are used, with collection mocked by the
same isolated server as other desktop browser acceptance probes.
"""
import os
from pathlib import Path
from tempfile import TemporaryDirectory

from playwright.sync_api import expect, sync_playwright
from tools.browser_device_validation import server


def verify(page):
    page.locator("#nav [data-view=settings]").click()
    tabs = page.get_by_role("tablist", name="환경 설정 분류")
    expect(tabs).to_be_visible(timeout=4000)
    expect(tabs.get_by_role("tab")).to_have_text(
        ["장비 및 계정", "수집 및 알림", "데이터 관리"], timeout=4000)
    expect(tabs.get_by_role("tab", name="장비 및 계정")).to_have_attribute("aria-selected", "true")


def run():
    with TemporaryDirectory() as tmp, sync_playwright() as playwright:
        with server(Path(tmp).resolve()) as (base, token, devices):
            devices.dispatch({
                "action": "configure", "username": "fixture", "password": "fixture-only-password",
                "remember": False, "hosts": ["192.0.2.10"],
            })
            browser = playwright.chromium.launch(executable_path=os.environ.get("AWQM_TEST_CHROMIUM"))
            try:
                page = browser.new_page(viewport={"width": 1366, "height": 768})
                page.goto(base + "#settings=" + token)
                verify(page)
                assert len(devices.profiles.list()) == 1
                assert not devices.monitor.requests
            finally:
                browser.close()


if __name__ == "__main__":
    run()
