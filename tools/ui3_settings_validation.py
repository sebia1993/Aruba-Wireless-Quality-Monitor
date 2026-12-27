"""Exercise the real loopback shell with synthetic profiles, no live collection."""
import os
from pathlib import Path
from tempfile import TemporaryDirectory

from playwright.sync_api import expect, sync_playwright
from tools.browser_device_validation import server
from tools.ui3_routes import expand_advanced_settings, open_settings_category


def run():
    with TemporaryDirectory() as tmp, sync_playwright() as playwright:
        browser = playwright.chromium.launch(executable_path=os.environ.get("AWQM_TEST_CHROMIUM"))
        try:
            with server(Path(tmp).resolve()) as (base, token, devices):
                devices.dispatch({"action": "configure", "username": "fixture", "password": "fixture-only-password",
                                  "remember": False, "hosts": [f"192.0.2.{n}" for n in range(1, 5)]})
                errors = []
                page = browser.new_page(viewport={"width": 1366, "height": 768})
                page.on("pageerror", lambda error: errors.append(str(error)))
                page.goto(base + "devices#settings=" + token)

                def show(tab):
                    mapped = {"account": "devices", "advanced": "collection", "groups": "devices"}.get(tab, tab)
                    page.locator(f"[data-settings-tab={mapped}]").click()
                    if tab == "groups":
                        panel = page.locator("#group-panel")
                        if not panel.evaluate("(element) => element.open"):
                            panel.locator(":scope > summary").click()

                expect(page.locator("#hosts")).to_be_editable()
                expect(page.locator("#username")).to_be_editable()
                page.locator("#username").fill("operator-draft")
                page.once("dialog", lambda dialog: dialog.dismiss())
                show("collection")
                expect(page.locator('[data-settings-tab="devices"]')).to_have_attribute("aria-selected", "true")
                expect(page.locator("#username")).to_have_value("operator-draft")
                page.locator("#username").fill("fixture")
                expect(page.locator("#save")).to_be_disabled()
                expect(page.locator("#configuration-draft")).to_be_hidden()
                # Re-enter the synthetic credential to exercise a real edit;
                # the unchanged account should not send a configure request.
                page.locator("#password").fill("fixture-only-password")
                expect(page.locator("#save")).to_be_enabled()
                previews, writes, read_previews = [], [], []
                def record_configure(request):
                    if request.method == "POST" and request.url.endswith("/api/desktop/devices"):
                        payload = request.post_data_json
                        if payload.get("action") in {"configure", "configure_start"}:
                            writes.append(True)
                        elif payload.get("action") == "preview_roster_replacement":
                            read_previews.append(set(payload))
                page.on("request",record_configure)
                def decide(dialog, apply=False):
                    previews.append(dialog.message)
                    if apply:
                        dialog.accept()
                    else:
                        dialog.dismiss()
                page.once("dialog",decide)
                page.locator("#save").click()
                assert previews and "WLC 4대 → 4대" in previews[-1] and "비밀번호: 교체" in previews[-1]
                assert "fixture" not in previews[-1] and "192.0.2." not in previews[-1]
                assert writes == []
                expect(page.locator("#save")).to_be_enabled()
                page.once("dialog",lambda dialog:decide(dialog,True))
                with page.expect_response(lambda r: r.url.endswith("/api/desktop/devices")
                                          and r.request.post_data_json.get("action") == "configure") as response:
                    page.locator("#save").click()
                assert len(writes)==1
                assert type(response.value.request.post_data_json["revision"]) is int
                if response.value.status != 200:
                    raise AssertionError("Fixture account save failed")
                expect(page.locator("#configuration-draft")).to_be_hidden()
                expect(page.locator("#save")).to_be_disabled()
                show("devices")
                hosts = page.locator("#hosts")
                original_hosts = hosts.input_value()
                hosts.fill("192.0.2.1\n192.0.2.2\n192.0.2.99")
                before = devices.profiles.root.joinpath("devices.sqlite3").read_bytes()
                page.once("dialog",decide)
                with page.expect_event("dialog"):
                    page.locator("#save").click()
                assert devices.profiles.root.joinpath("devices.sqlite3").read_bytes() == before
                assert read_previews == [{"action", "hosts", "username", "revision"}]
                assert "WLC 4대 → 3대" in previews[-1] and "추가 1대" in previews[-1]
                assert "등록 삭제 2대" in previews[-1] and "유지 2대" in previews[-1] and "192.0.2." not in previews[-1]
                assert len(writes)==1 and not devices.monitor.requests
                hosts.fill(original_hosts)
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
                expect(page.locator("#desktop-storage")).to_contain_text("합성 크기 기준")
                expect(page.locator("#data-settings")).to_contain_text("복구")
                expect(page.locator("#storage-policy")).to_contain_text("유지보수 상태")
                show("devices")
                # The existing service transition remains available under the
                # intentional advanced disclosure, not as a primary setting.
                service = page.locator("#settings-service-advanced")
                expect(service.locator(":scope > summary")).to_be_visible()
                expect(page.locator("#prepare-handoff")).to_be_hidden()
                service.locator(":scope > summary").press("Enter")
                expect(page.locator("#prepare-handoff")).to_be_visible()
                service.locator(":scope > summary").press("Enter")
                expect(page.locator("#prepare-handoff")).to_be_hidden()
                show("collection")
                page.locator("#settings-manual-cadence > summary").click()
                expect(page.get_by_label("업무 주기",exact=True)).to_be_editable()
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

                # The menu can be changed while the saved theme is still in flight.
                page = browser.new_context().new_page()
                held = []
                def hold(route):
                    if route.request.post_data_json.get("action") == "display_preferences":
                        held.append(route)
                    else:
                        route.continue_()
                page.route("**/api/desktop/devices", hold)
                page.goto(base + "#settings=" + token)
                expect(page.locator(".controller-card")).to_have_count(4)
                page.locator("#menu-toggle").click()
                assert len(held) == 1
                held.pop().continue_()
                expect(page.locator("html")).to_have_attribute("data-theme", "light")
                expect(page.locator("#menu-toggle")).to_have_attribute("aria-expanded", "false")
                second = page.context.new_page()
                second.goto(base + "#settings=" + token)
                for tab in (page, second):
                    expect(tab.locator(".controller-card")).to_have_count(4)
                    tab.locator("#global-wlc").select_option("WLC-1")
                page.locator("#nav [data-view=settings]").click()
                open_settings_category(page, "장비 관리")
                page.locator("#slot").select_option("WLC-1")
                page.get_by_label("표 정렬 (표시만 변경)").select_option("name-desc")
                # An independent, legitimate registration completes while the
                # browser's confirmed row action is on its way to the same server.
                sent=[]
                def change_roster(route):
                    if (route.request.method=="POST"
                            and route.request.post_data_json.get("action")=="remove"
                            and not sent):
                        payload=route.request.post_data_json
                        sent.append(payload)
                        reopened.dispatch({"action":"append_devices","hosts":["192.0.2.100"],
                            "revision":payload["revision"]})
                    route.continue_()
                page.route("**/api/desktop/devices",change_roster)
                page.once("dialog",lambda dialog: dialog.accept())
                with page.expect_response(lambda r:r.url.endswith("/api/desktop/devices")
                        and r.request.post_data_json.get("action")=="remove") as stale:
                    page.locator("#remove").click()
                assert stale.value.status==400 and sent[0]["host"]=="192.0.2.1"
                expect(page.locator("#slot option")).to_have_count(5)
                assert [row.host for row in reopened.profiles.list()]==[
                    "192.0.2.1","192.0.2.2","192.0.2.3","192.0.2.4","192.0.2.100"]
                page.unroute("**/api/desktop/devices",change_roster)
                page.locator("#slot").select_option("WLC-1")
                page.once("dialog", lambda dialog: dialog.accept())
                page.locator("#remove").click()
                expect(page.locator("#slot option")).to_have_count(4)
                second.evaluate("window.awqmRefreshDevices()")
                for tab in (page, second):
                    expect(tab.locator("#global-wlc option")).to_have_count(5)
                    expect(tab.locator("#global-wlc option[value=WLC-1]")).to_have_count(0)
                    expect(tab.locator("#global-wlc")).to_have_value("")
                second.close()
                page.close()
                print("PASS UI3 settings: HA validation, edit/delete, cluster label, draft, tabs, "
                      "fresh session theme/menu/columns, SSH=0")
        finally:
            browser.close()


if __name__ == "__main__":
    run()
