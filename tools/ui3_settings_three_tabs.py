"""S02: the real local settings entry opens device management in one step.

The existing Windows browser job invokes this entry point. Keep the original
S02 journey and run the additional S05/S10/S14/S15 browser probes afterwards.
All devices, credentials and HTTPS material are isolated fixtures.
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
        ["장비 및 계정", "수집 주기", "감시 및 알림", "데이터 및 백업", "화면 표시"], timeout=4000)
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
                page.locator("#show-append").click()
                field = page.locator("#append-device-hosts")
                field.fill("192.0.2.10,192.0.2.11\t2001:db8::12\n192.0.2.11 invalid")
                page.get_by_role("button", name="주소 먼저 확인").click()
                summary = page.locator("#append-device-result")
                expect(summary).to_contain_text("신규 2대 · 이미 등록 1건 · 입력 중복 1건")
                expect(summary).to_contain_text("형식 오류 1건: 2행 2번째")
                field.fill("192.0.2.10,192.0.2.11\t2001:db8::12")
                expect(summary).to_be_empty()
                page.get_by_role("button", name="주소 먼저 확인").click()
                expect(summary).to_contain_text("신규 2대 · 이미 등록 1건 · 입력 중복 0건")
                assert len(devices.profiles.list()) == 1
                assert not devices.monitor.requests
            finally:
                browser.close()


if __name__ == "__main__":
    from tools.settings_collection_presets_browser import main as check_cadence
    from tools.settings_registration_start_edges_browser import run as check_start_edges
    from tools.settings_narrow_input_browser import run as check_inputs
    from tools.settings_role_session_browser import run as check_roles

    run()
    check_start_edges()
    check_cadence()
    check_inputs()
    check_roles()
