"""T04: an actual failed Desktop preference write is not shown as saved."""
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from playwright.sync_api import expect, sync_playwright

from tools.browser_device_validation import server
from tools.ui3_routes import open_display_options


def main():
    with TemporaryDirectory() as folder, sync_playwright() as pw, server(
            Path(folder)) as (url,key,devices), pw.chromium.launch(
            executable_path=os.environ.get("AWQM_TEST_CHROMIUM")) as browser:
        profiles = devices.profiles
        profiles.set_display_preferences({"theme":"system"})
        page = browser.new_page(color_scheme="dark",forced_colors="active",reduced_motion="reduce")
        page.goto(url+"#settings="+key)
        toggle = page.get_by_role("switch",name="다크 모드")
        expect(toggle).to_have_attribute("aria-checked","true")

        def settings_write(response):
            return (response.url.endswith("/api/desktop/devices") and response.request.method=="POST"
                    and response.request.post_data_json.get("action")=="set_display_preferences")
        with patch.object(profiles,"set_display_preferences",side_effect=ValueError("fixture persistence failure")) as write:
            with page.expect_response(settings_write) as failure:
                toggle.press("Enter")
            assert failure.value.status>=400
            expect(toggle).to_have_attribute("aria-checked","false")
            expect(toggle.locator("svg")).to_have_count(2)
            expect(page.get_by_text("현재 화면은 바뀌었지만 사용자 프로필 저장을 확인하지 못했습니다.",exact=True)).to_be_visible()
            assert write.call_count==1 and profiles.display_preferences()["theme"]=="system"
        selection=open_display_options(page).locator("#v15-display-theme")
        expect(selection.locator('[data-setting-value="light"]')).to_have_attribute("aria-pressed","true")
        fresh=browser.new_page(color_scheme="dark")
        fresh.goto(url+"#settings="+key)
        expect(open_display_options(fresh).locator("#v15-display-theme").locator('[data-setting-value="system"]')).to_have_attribute("aria-pressed","true")
        assert not devices.monitor.requests
    print("T04 failed Desktop preference write: temporary palette retained, saved system preference unchanged, feedback shown, no extra collection")


if __name__=="__main__":
    main()
