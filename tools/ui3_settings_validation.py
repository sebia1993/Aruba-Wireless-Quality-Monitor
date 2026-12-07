"""Exercise the real loopback shell with synthetic profiles, no live collection."""
from pathlib import Path
from tempfile import TemporaryDirectory

from playwright.sync_api import expect, sync_playwright
from tools.browser_device_validation import server


def run():
    with TemporaryDirectory() as tmp, sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        try:
            with server(Path(tmp).resolve()) as (base, token, devices):
                devices.dispatch({"action": "configure", "username": "fixture", "password": "fixture-only-password",
                                  "remember": False, "hosts": [f"192.0.2.{n}" for n in range(1, 5)]})
                errors = []
                page = browser.new_page(viewport={"width": 1366, "height": 768})
                page.on("pageerror", lambda error: errors.append(str(error)))
                page.goto(base + "devices#settings=" + token)

                def show(tab):
                    page.locator(f"[data-settings-tab={tab}]").click()

                expect(page.locator("#hosts")).to_be_editable()
                page.locator("#username").fill("operator-draft")
                show("account")
                expect(page.locator("#username")).to_have_value("operator-draft")
                expect(page.locator("#hosts")).to_be_hidden()
                show("devices")
                page.locator("#username").fill("fixture")
                with page.expect_response(lambda r: r.url.endswith("/api/desktop/devices")
                                          and r.request.post_data_json.get("action") == "configure") as response:
                    page.locator("#save").click()
                if response.value.status != 200:
                    raise AssertionError("Fixture account save failed")
                expect(page.locator("#configuration-draft")).to_be_hidden()
                expect(page.locator("#save")).to_be_disabled()
                show("groups")
                expect(page.locator("#group-name")).to_be_editable()
                page.locator("#group-id").fill("pair-1")
                page.locator("#group-name").fill("본관 HA")
                page.locator("#group-active").select_option("WLC-1")
                page.locator("#group-standby").select_option("WLC-1")
                page.locator("#group-save").click()
                expect(page.locator("#group-status")).to_contain_text("중복")
                page.locator("#group-standby").select_option("WLC-2")
                page.locator("#group-save").click()
                expect(page.locator("#group-choice")).to_have_value("pair-1")
                show("data")
                expect(page.locator("#desktop-storage")).to_be_attached()
                show("advanced")
                expect(page.locator("#prepare-handoff")).to_be_visible()
                show("collection")
                expect(page.locator("#interval")).to_be_editable()
                show("groups")
                expect(page.locator("#group-name")).to_have_value("본관 HA")
                page.locator("#group-name").fill("본관 HA 수정")
                page.locator("#group-save").click()
                expect(page.locator("#group-status")).to_contain_text("저장했습니다")
                page.reload()
                expect(page.locator("#hosts")).to_be_editable()
                show("groups")
                page.locator("#group-choice").select_option("pair-1")
                expect(page.locator("#group-name")).to_have_value("본관 HA 수정")
                page.once("dialog", lambda dialog: dialog.accept())
                page.locator("#group-delete").click()
                expect(page.locator("#group-choice")).to_have_value("")
                expect(page.locator("#group-choice option")).to_have_count(1)
                page.locator("#group-type").select_option("cluster")
                page.locator("#group-id").fill("cluster-a")
                page.locator("#group-name").fill("연구동")
                for slot in ("WLC-3", "WLC-4"):
                    page.locator(f'#group-members input[value="{slot}"]').check()
                page.locator("#group-save").click()
                expect(page.locator("#group-choice")).to_have_value("cluster-a")
                if devices.monitor.requests or errors:
                    raise AssertionError("Unexpected collection or browser error during display configuration")
                show("devices")
                expect(page.locator("#theme-toggle")).to_contain_text("다크")
                for selector in ("#theme-toggle", "#menu-toggle"):
                    with page.expect_response(lambda r: r.url.endswith("/api/desktop/devices")
                                              and r.request.post_data_json.get("action") == "set_display_preferences") as saved:
                        page.locator(selector).click()
                    if not saved.value.ok:
                        raise AssertionError("Desktop preference write failed")
                page.locator("#device-health .column-settings").click()
                dialog = page.locator(".column-editor")
                dialog.get_by_role("checkbox", name="호스트네임 확인", exact=True).uncheck()
                dialog.get_by_role("button", name="적용", exact=True).click()
                expect(dialog).not_to_be_attached()
                expect(page.locator("#device-health th").nth(1)).to_be_hidden()
                preferences = devices.profiles.display_preferences()
                if (preferences.get("theme") != "light" or not preferences.get("collapsed")
                        or not preferences.get("columns") or devices.monitor.requests or errors):
                    raise AssertionError("Desktop appearance did not persist independently of observations")
                page.close()

            # A new browser context and loopback server have no shared origin storage.
            with server(Path(tmp).resolve()) as (base, token, reopened):
                page = browser.new_page(viewport={"width": 1366, "height": 768})
                page.on("pageerror", lambda error: errors.append(str(error)))
                page.goto(base + "devices#settings=" + token)
                expect(page.locator("#theme-toggle")).to_contain_text("라이트")
                expect(page.locator("#menu-toggle")).to_have_attribute("aria-expanded", "false")
                expect(page.locator("#device-health th").nth(1)).to_be_attached()
                expect(page.locator("#device-health th").nth(1)).to_be_hidden()
                if reopened.monitor.requests or errors:
                    raise AssertionError("Profile restore initiated collection or raised a browser error")
                page.close()
                print("PASS UI3 settings: HA validation, edit/delete, cluster label, draft, tabs, "
                      "fresh session theme/menu/columns, SSH=0")
        finally:
            browser.close()


if __name__ == "__main__":
    run()
