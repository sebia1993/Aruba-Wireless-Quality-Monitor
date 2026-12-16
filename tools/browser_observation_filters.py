"""Chromium checks for exact filters on local synthetic cached observations."""
import tempfile

from tools.command_browser import open_command_browser
from playwright.sync_api import expect


BSS = "SSID / BSSID"


def set_fixture(devices, slot, names):
    profile = next(p for p in devices.profiles.list() if p.id == slot)
    r = [("LAB-AP", name, "LAB-BSS", "5GHz") for name in names]
    devices.monitor.states[slot] = dict(profile=profile, running=False, tables={
        BSS: (("AP", "SSID", "BSSID", "대역"), r),
        "Radio": (("AP", "대역"), [("LAB-AP", "2.4GHz"), ("LAB-AP", "5GHz")])},
        row_filter_keys={BSS: tuple({"band": "5GHz", "ssid": name} for name in names),
                         "Radio": ({"band": "2.4GHz", "ssid": None}, {"band": "5GHz", "ssid": None})},
        sources=[dict(command="show ap bss-table", label="SSID / BSSID", status="parsed",
                      rows=len(r), last_success_at=1700000000)])


def verify(browser, server):
    with tempfile.TemporaryDirectory() as root, server(root) as (base, token, devices):
        config = dict(action="configure", username="fixture", password="fixture-only-password", remember=False,
                      hosts=["192.0.2.1", "192.0.2.2"])
        devices.dispatch(config)
        names = ["Group"] * 101 + ["", "미확인", "전체", "<strong>fixture</strong>", "After page 1"]
        set_fixture(devices, "WLC-1", names)
        set_fixture(devices, "WLC-2", ["Other"])
        page = browser.new_page(viewport={"width": 1280, "height": 800})
        page_errors = []
        page.on("pageerror", lambda error: page_errors.append(str(error)))
        try:
            page.goto(base + "devices#settings=" + token)
            expect(page.locator("#notice")).to_contain_text("점검 시작")
            page.locator("[data-view=observations]").click()
            open_command_browser(page)
            page.locator("#table").select_option(BSS)
            opener = page.locator("#ssid-choice")
            query = page.locator("#ssid-query")
            next_page = page.locator("#next")
            previous = page.locator("#previous")
            rows = page.locator("#readings tbody tr")
            pager = page.locator("#page")
            five = page.locator('[data-band="5GHz"]')
            all_bands = page.locator('[data-band="all"]')
            expect(opener).to_be_enabled(timeout=1800)
            expect(rows).to_have_count(100)
            five.click()
            expect(five).to_have_attribute("aria-pressed", "true")
            opener.click()
            for label in ("전체 SSID", "(빈 SSID)", "“미확인”", "“전체”", "“After page 1”", "“<strong>fixture</strong>”"):
                expect(page.get_by_role("option", name=label, exact=True)).to_be_visible()
            expect(page.locator("#ssid-options strong")).to_have_count(0)
            query.fill("page 1")
            expect(rows).to_have_count(100)
            query.press("Escape")
            expect(opener).to_be_focused()
            opener.click()
            query.fill("roup")
            query.press("ArrowDown")
            query.press("Enter")
            expect(opener).to_be_focused()
            expect(pager).to_contain_text("101행")
            next_page.click()
            expect(pager).to_contain_text("2/2")
            expect(rows).to_have_count(1)
            set_fixture(devices, "WLC-1", ["Group"])
            # The ordinary polling timer must retain both filters and clamp the page.
            expect(pager).to_contain_text("1/1", timeout=8000)
            expect(rows).to_have_text("LAB-APGroupLAB-BSS5GHz")
            expect(previous).to_be_disabled()
            expect(next_page).to_be_disabled()

            set_fixture(devices, "WLC-1", ["Other"])
            page.evaluate("window.awqmRefreshDevices()")
            expect(pager).to_contain_text("0행")
            expect(page.locator("#ssid-availability")).to_have_text("현재 범위 0건")
            expect(opener).to_have_text("“Group”")
            page.locator("#observation-query").fill("LAB-AP")
            page.locator("#observation-search button[type=submit]").click()
            expect(page.locator("#source-results tr")).to_have_count(2)
            expect(rows).to_contain_text("필터 조건")
            page.locator("#clear-search").click()

            page.locator("#table").select_option("Radio")
            expect(opener).to_be_disabled()
            expect(page.locator("#ssid-reason")).to_contain_text("이 표에는 적용하지 않음")
            expect(rows).to_have_count(1)
            expect(rows).to_contain_text("5GHz")
            page.locator("#table").select_option("AP")
            expect(five).to_be_disabled()
            page.locator("#table").select_option(BSS)
            expect(opener).to_have_text("“Group”")
            expect(five).to_have_attribute("aria-pressed", "true")
            expect(pager).to_contain_text("0행")
            assert not devices.monitor.requests
            # Starting/stopping routine collection is explicit and keeps the chosen filters.
            page.locator("[data-view=overview]").click()
            expect(page.locator("#overview-start")).to_be_hidden()
            action = page.locator("#header-collection-action")
            expect(action).to_contain_text("점검 시작")
            starts = []
            page.on("request", lambda r: starts.append(1) if r.url.endswith("/api/desktop/devices")
                    and r.post_data_json.get("action") == "header_start" else None)
            action.evaluate("button => {button.click(); button.click();}")
            expect(action).to_contain_text("점검 중지")
            assert len(starts) == 1, starts
            page.locator("#nav [data-view=observations]").click()
            open_command_browser(page)
            expect(page.locator("#test-results tr[data-test-status=success]")).to_have_count(2)
            expected_starts = [("WLC-1", False), ("WLC-2", False)]
            assert devices.monitor.requests == expected_starts
            expect(opener).to_have_text("“Group”")
            page.evaluate("() => act({action:'stop', id:selected}, '중지')")
            expect(opener).to_have_text("“Group”")
            expect(pager).to_contain_text("0행")
            for width in (360, 768, 1280):
                page.set_viewport_size({"width": width, "height": 800})
                expect(opener).to_be_visible()
                expect(page.locator("#ssid-availability")).to_be_visible()
                assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
            expect(page.locator("#capture-view [data-band], #capture-view #ssid-query")).to_have_count(0)

            # Resolve a former choice after the newer request has already rendered.
            set_fixture(devices, "WLC-1", ["Group"])
            page.evaluate("""() => {
                const original = window.fetch;
                window.fetch = async (...args) => {
                  const response = await original(...args);
                  const req = JSON.parse(args[1].body);
                  if (req.filters?.band === '2.4GHz' && !window.held) {
                    await new Promise(resolve => { window.held = resolve; document.body.dataset.held = "true"; });
                  }
                  return response;
                };
            }""")
            page.locator('[data-band="2.4GHz"]').click()
            expect(page.locator("body")).to_have_attribute("data-held", "true")
            all_bands.click()
            expect(all_bands).to_have_attribute("aria-pressed", "true")
            expect(pager).to_contain_text("1행")
            page.evaluate("async () => { window.held(); await new Promise(requestAnimationFrame); }")
            expect(all_bands).to_have_attribute("aria-pressed", "true")
            expect(pager).to_contain_text("1행")
            expect(rows).to_contain_text("Group")
            set_fixture(devices, "WLC-1", ["Other"])

            # A successful local configure clears filters even if the account did not change.
            page.evaluate("(body) => act(body, '저장')", config)
            expect(opener).to_have_text("전체 SSID")
            expect(rows).to_contain_text("Other")
            five.click()
            opener.click()
            query.fill("Other")
            query.press("Enter")
            expect(opener).to_have_text("“Other”")
            # Same username and host list, changed password in another tab, with an unsaved local edit.
            opener.click()
            query.fill("old-query")
            page.locator("[data-view=settings]").click()
            page.locator('[data-settings-tab="devices"]').click()
            page.locator("#username").fill("unsaved")
            devices.dispatch(dict(config, password="fixture-b"))
            set_fixture(devices, "WLC-1", ["Current scope"])
            with page.expect_response(lambda r: r.url.endswith("/api/desktop/devices")
                                      and r.request.post_data_json.get("action") == "read"):
                page.evaluate("window.awqmRefreshDevices()")
            expect(page.locator("#username")).to_have_value("unsaved")
            page.once("dialog", lambda dialog: dialog.accept())
            page.locator("[data-view=observations]").click()
            open_command_browser(page)
            expect(opener).to_have_text("전체 SSID")
            expect(all_bands).to_have_attribute("aria-pressed", "true")
            expect(query).to_have_value("")
            expect(query).to_be_hidden()
            expect(page.locator("#ssid-options [role=option]")).to_have_count(0)
            expect(page.locator("#readings")).not_to_contain_text("Other")

            set_fixture(devices, "WLC-1", ["PrivateFixture"])
            page.evaluate("window.awqmRefreshDevices()")
            expect(rows).to_contain_text("PrivateFixture")
            del devices.monitor.states["WLC-1"]["row_filter_keys"][BSS]
            page.evaluate("window.awqmRefreshDevices()")
            expect(page.locator("#notice")).to_contain_text("정확한 필터")
            expect(page.locator("#readings")).not_to_contain_text("PrivateFixture")
            expect(pager).not_to_contain_text("0행")
            set_fixture(devices, "WLC-1", ["PrivateFixture"])
            page.evaluate("window.awqmRefreshDevices()")
            expect(rows).to_contain_text("PrivateFixture")
            five.click()
            opener.click()
            query.fill("Private")
            # Failed HTTP authorization must clear any rendered privileged results and selection.
            page.route("**/api/desktop/devices", lambda route: route.fulfill(
                status=403, content_type="application/json", body='{"error":"session expired"}'))
            page.evaluate("window.awqmRefreshDevices()")
            expect(page.locator("#notice")).to_contain_text("session expired")
            expect(opener).to_have_text("전체 SSID")
            expect(query).to_have_value("")
            expect(query).to_be_hidden()
            expect(page.locator("#ssid-options [role=option]")).to_have_count(0)
            expect(page.locator("#readings")).not_to_contain_text("PrivateFixture")
            assert not page_errors, page_errors
            assert devices.monitor.requests == expected_starts, "Filtering unexpectedly contacted a device"
        finally:
            page.close()
