"""Real Desktop theme behavior under an older read and out-of-order save latency."""
import os
from tempfile import TemporaryDirectory

from playwright.sync_api import expect, sync_playwright

from tools.browser_device_validation import server
from tools.ui3_routes import open_display_options


def main():
    with TemporaryDirectory() as root, server(root) as (url,token,devices), sync_playwright() as pw:
        devices.profiles.set_display_preferences({"theme":"system"})
        with pw.chromium.launch(executable_path=os.environ.get("AWQM_TEST_CHROMIUM")) as browser:
            page=browser.new_page(color_scheme="dark",viewport={"width":390,"height":840})
            held_read=[]
            held_write=[]
            saves=[]
            def hold(route):
                data=route.request.post_data_json
                action=data["action"]
                if action=="display_preferences" and not held_read:
                    held_read.append((route,route.fetch()))
                elif action=="set_display_preferences" and (theme:=data["preferences"].get("theme")):
                    saves.append(theme)
                    if len(saves)==1:
                        held_write.append(route)
                    else:
                        route.continue_()
                else:
                    route.continue_()
            page.route("**/api/desktop/devices",hold)
            page.goto(url+"#settings="+token)
            header=page.get_by_role("switch",name="다크 모드")
            expect(header).to_have_attribute("aria-checked","true")
            with page.expect_request(lambda r:r.url.endswith("/api/desktop/devices") and
                                     r.post_data_json.get("preferences",{}).get("theme")=="light"):
                header.click()
            expect(page.locator("html")).to_have_attribute("data-theme","light")
            assert len(held_read)==len(held_write)==1
            held_read[0][0].fulfill(response=held_read[0][1])
            expect(page.locator("html")).to_have_attribute("data-theme","light")
            header.press("Space")
            expect(header).to_have_attribute("aria-checked","true")
            assert page.locator("html").get_attribute("data-theme")=="dark"
            # Allow an unsynchronized second POST to reach the browser while the first is held.
            page.wait_for_timeout(250)
            assert saves==["light"], saves
            with page.expect_response(lambda r:r.url.endswith("/api/desktop/devices") and
                                       r.request.post_data_json.get("preferences",{}).get("theme")=="dark" and r.ok):
                held_write[0].continue_()
            assert devices.profiles.display_preferences()["theme"]=="dark"
            panel=open_display_options(page)
            mode=panel.locator("#v15-display-theme")
            expect(mode.locator('[data-setting-value="dark"]')).to_have_attribute("aria-pressed","true")
            header.press("Enter")
            expect(mode.locator('[data-setting-value="light"]')).to_have_attribute("aria-pressed","true")
            header.focus()
            page.keyboard.press("d")
            expect(mode.locator('[data-setting-value="dark"]')).to_have_attribute("aria-pressed","true")
            with page.expect_response(lambda r:r.url.endswith("/api/desktop/devices") and
                                       r.request.post_data_json.get("preferences",{}).get("theme")=="system" and r.ok):
                mode.locator('[data-setting-value="system"]').click()
            expect(header).to_have_attribute("aria-checked","true")
            assert page.locator("html").get_attribute("data-theme") is None
            page.emulate_media(color_scheme="light")
            expect(header).to_have_attribute("aria-checked","false")
            assert devices.profiles.display_preferences()["theme"]=="system"
            page.reload()
            expect(header).to_have_attribute("aria-checked","false")
            expect(open_display_options(page).locator("#v15-display-theme").locator('[data-setting-value="system"]')).to_have_attribute("aria-pressed","true")
            with page.expect_response(lambda r:r.url.endswith("/api/desktop/devices") and
                                       r.request.post_data_json.get("preferences",{}).get("theme")=="dark" and r.ok):
                header.press("Space")
            expect(page.locator("html")).to_have_attribute("data-theme","dark")
            assert header.locator("svg").count()>=1
            from tools.ui3_routes import open_settings_backup
            open_settings_backup(page)
            backup=page.locator("#operator-backup-preview")
            backup.get_by_label("설정 백업 JSON 파일").set_input_files({"name":"theme.json","mimeType":"application/json",
                "buffer":b'{"version":1,"settings":{"display":{"theme":"system"}}}'})
            backup.get_by_label("미리보기 방식").select_option("replace")
            backup.get_by_role("button",name="이 브라우저에 적용").click()
            with page.expect_response(lambda r:r.url.endswith("/api/desktop/devices") and
                                       r.request.post_data_json.get("preferences",{}).get("theme")=="system" and r.ok):
                page.get_by_role("dialog",name="화면 설정 복원 확인").get_by_role("button",name="적용",exact=True).click()
            expect(header).to_have_text("테마: 시스템")
            assert devices.profiles.display_preferences()["theme"]=="system"
            assert not devices.monitor.requests
    print("Theme: delayed actual profile cannot overwrite explicit choice; save order, mouse/Space/Enter/D, System on both OS modes, reload, no device calls")


if __name__=="__main__":
    main()
