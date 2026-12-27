"""Exercise authenticated Desktop site editor with no actual devices."""
from pathlib import Path
from tempfile import TemporaryDirectory

from playwright.sync_api import expect, sync_playwright

from tools.browser_device_validation import server


def main():
    with TemporaryDirectory() as tmp, sync_playwright() as pw:
        root = Path(tmp)
        with server(root) as (base,token,devices), pw.chromium.launch() as browser:
            devices.dispatch({"action":"configure","username":"fixture","password":"fixture-only",
                              "remember":False,"hosts":["192.0.2.1","192.0.2.2"]})
            page = browser.new_page(viewport={"width":390,"height":840})
            page.set_default_timeout(5000)
            requests, errors = [], []
            page.on("pageerror", lambda error: errors.append(str(error)))
            page.on("request", lambda r: requests.append(r.post_data_json.get("action")) if
                    r.url.endswith("/api/desktop/devices") and r.method=="POST" else None)
            page.goto(base+"devices#settings="+token)
            from tools.ui3_routes import open_settings_category
            open_settings_category(page, "장비 및 계정")
            page.locator("#group-panel > summary").click()
            editor = page.locator("#wlc-site-editor")
            expect(editor.locator("summary")).to_be_visible()
            assert "wlc_sites" not in requests and "set_wlc_site_row" not in requests
            editor.locator("summary").click()
            choose=editor.locator("#wlc-site-controller")
            name=editor.locator("#wlc-site-name")
            save=editor.locator("#wlc-site-save")
            clear=editor.locator("#wlc-site-clear")
            status=editor.locator("#wlc-site-status")
            choose.select_option("WLC-1")
            expect(name).to_have_value("")
            expect(save).to_be_disabled()
            name.fill("합성 본관")
            assert "set_wlc_site_row" not in requests
            save.click()
            expect(status).to_contain_text("저장했습니다")
            expect(clear).to_be_enabled()
            assert devices.profiles.wlc_sites()["group_names"] == {"WLC-1":"합성 본관"}
            # A concurrent editor wins. Do not overwrite newer state or retry silently.
            state=devices.profiles.wlc_sites()
            devices.profiles.set_wlc_sites({**state["group_names"], "WLC-2":"동시 편집"},state["revision"])
            name.fill("오래된 초안")
            save.click()
            expect(status).to_contain_text("새로 불러오세요")
            expect(name).to_have_value("오래된 초안")
            assert devices.profiles.wlc_sites()["group_names"] == {"WLC-1":"합성 본관","WLC-2":"동시 편집"}
            page.once("dialog",lambda dialog: dialog.accept())
            editor.locator("#wlc-site-reload").click()
            expect(name).to_have_value("합성 본관")
            clear.click()
            expect(status).to_contain_text("표시명을 해제했습니다")
            assert devices.profiles.wlc_sites()["group_names"] == {"WLC-2":"동시 편집"}
            assert requests.count("set_wlc_site_row") == 3
            assert not devices.monitor.requests and not errors, errors
            # New local session restores only the saved label; editing still requires explicit opening.
            second=browser.new_page(viewport={"width":390,"height":840})
            second.goto(base+"#settings="+token)
            expect(second.locator(".wlc-site")).to_contain_text("동시 편집")
            assert second.evaluate("document.documentElement.scrollWidth <= innerWidth+1")
            print("Desktop site editor save / stale denial / clear / independent browser restore PASS")


if __name__ == "__main__":
    main()
