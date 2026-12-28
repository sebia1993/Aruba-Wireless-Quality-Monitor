"""Desktop selection recovery with a real browser, loopback API and scripted devices."""
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from playwright.sync_api import expect, sync_playwright

from awqm.storage import DatabaseCheckTimeout
from tools.desktop_http_fixture import server


def choose_targets(page, ids):
    # The first visit preselects existing eligible devices. A second tab can
    # open with the panel collapsed if an earlier start has already succeeded.
    panel = page.locator("#overview-device-control")
    boxes = panel.locator("#overview-start-options input")
    expect(boxes).to_have_count(10)
    if not panel.evaluate("n => n.open"):
        panel.locator("summary").first.click()
    expect(boxes.first).to_be_visible()
    page.locator("#start-clear").click()
    expect(panel.locator("input:checked")).to_have_count(0)
    for ident in ids:
        panel.locator(f'#overview-start-options input[value="{ident}"]').check()
    expect(panel.locator("#overview-start-options input:checked")).to_have_count(len(ids))
    expect(page.locator("#start-selected")).to_have_text(f"선택한 {len(ids)}대 수집 시작")


def exercise(browser, scenario):
    with TemporaryDirectory() as tmp, server(Path(tmp)/"desktop") as (url, token, devices):
        hosts = [f"192.0.2.{i}" for i in range(1,11)]
        devices.profiles.configure_shared("fixture","fixture-only-password",False,hosts)
        context = browser.new_context(viewport={"width": 1100, "height": 760})
        page = context.new_page()
        errors, requests = [], []
        page.on("pageerror",lambda error: errors.append(str(error)))
        delayed_roster = []

        def intercept(route):
            data = route.request.post_data_json
            action = data["action"]
            if action in ("start_selected","startup_begin","selected_start_status","selected_start_preview"):
                requests.append(data)
            if action == "start_selected" and scenario in ("lost","unsent"):
                if scenario == "lost":
                    assert route.fetch().ok
                route.abort()
            elif (scenario == "unsent" and action == "read" and not delayed_roster
                  and sum(r["action"] == "selected_start_status" for r in requests) == 4):
                # The manual receipt is back but the corresponding roster
                # has not arrived. Both buttons must reflect that busy state.
                delayed_roster.append(route)
            else:
                route.continue_()

        page.route("**/api/desktop/devices",intercept)
        try:
            page.goto(url+"#settings="+token)
            page.set_default_timeout(10000)
            choose_targets(page, ["WLC-1", "WLC-2", "WLC-3"])
            start = page.locator("#start-selected")
            feedback = page.locator("#device-control-result")
            if scenario == "blocked":
                with patch.object(devices.monitor,"start",side_effect=DatabaseCheckTimeout("fixture")):
                    start.click()
                    panel = page.locator("#startup-recovery-panel")
                    expect(panel).to_contain_text("storage_check_timeout", timeout=8000)
                again = panel.get_by_role("button",name="선택한 장비 다시 확인")
                again.click()
                dialog = page.locator("#selected-recovery")
                rows = dialog.locator("li")
                expect(rows).to_have_count(3)
                page.keyboard.press("Escape")
                expect(dialog).to_be_hidden()
                assert not devices.monitor.requests
                page.reload()
                again.click()
                expect(rows).to_have_count(3)
                devices.dispatch({"action":"pause_wlc","id":"WLC-2"})
                page.locator("#selected-recovery-confirm").click()
                expect(rows).to_have_count(2)
                expect(rows.first).to_contain_text(hosts[0])
                expect(rows.last).to_contain_text(hosts[2])
                expect(dialog).to_contain_text("다시 확인")
                assert not devices.monitor.requests
                page.set_viewport_size({"width":390,"height":740})
                assert dialog.evaluate("n=>n.scrollWidth<=n.clientWidth+1")
                dialog.get_by_role("button",name="2대 수집 다시 시작").click()
                expect(dialog).to_be_hidden()
                expect(panel).to_contain_text("첫 수집 완료 2/2대",timeout=8000)
                assert devices.monitor.requests == [("WLC-1",False),("WLC-3",False)]
                starts = [r for r in requests if r["action"]=="start_selected"]
                assert len(starts)==2 and starts[0]["request_id"]!=starts[1]["request_id"]
                assert starts[1]["ids"] == ["WLC-1","WLC-3"] and starts[1]["retry_of"]
                assert starts[1]["selection_token"] != starts[0]["selection_token"]
            else:
                start.evaluate("n=>{n.click();n.click()}")
                if scenario=="lost":
                    expect(feedback).to_contain_text("수집 시작 요청 접수 확인")
                    expect(page.locator("#startup-recovery-panel")).to_contain_text("첫 수집 완료 3/3대",timeout=8000)
                    assert devices.monitor.requests==[(f"WLC-{i}",False) for i in range(1,4)]
                else:
                    expect(feedback).to_contain_text("접수 여부 미확인", timeout=12000)
                    expect(start).to_be_disabled()
                    with page.expect_request(lambda req:req.url.endswith("/api/desktop/devices") and
                                             req.post_data_json.get("action")=="selected_start_status"), \
                         page.expect_request(lambda req:req.url.endswith("/api/desktop/devices") and
                                             req.post_data_json.get("action")=="read"):
                        page.locator("#selected-check-status").click()
                    expect(feedback).to_contain_text("접수 여부 미확인")
                    reset = page.locator("#selected-check-reset")
                    expect(reset).to_be_visible()
                    expect(reset).to_be_disabled()
                    expect(page.locator("#selected-check-status")).to_be_disabled()
                    assert len(delayed_roster) == 1
                    delayed_roster[0].continue_()
                    expect(reset).to_be_enabled()
                    reset.click()
                    expect(page.locator("#overview-start-options input:checked")).to_have_count(0)
                    assert not devices.monitor.requests
                starts=[r for r in requests if r["action"]=="start_selected"]
                checks=[r for r in requests if r["action"]=="selected_start_status"]
                assert len(starts)==1 and len(checks)==(1 if scenario=="lost" else 4)
                assert all(r=={"action":"selected_start_status","request_id":starts[0]["request_id"]} for r in checks)
                if scenario=="lost":
                    other=page.context.new_page()
                    try:
                        other.goto(url+"#settings="+token)
                        choose_targets(other, ["WLC-4"])
                        other.locator("#start-selected").click()
                        expect(other.locator("#startup-recovery-panel")).to_contain_text("첫 수집 완료 1/1대",timeout=10000)
                        expect(other.locator("#startup-recovery-panel")).not_to_contain_text("다른 정기 수집 요청")
                        page.bring_to_front()
                        expect(page.locator("#startup-recovery-panel")).to_contain_text("다른 정기 수집 요청",timeout=8000)
                        # The recovery panel can update before the device roster.
                        # Confirm the first receipt survives both asynchronous updates.
                        page.evaluate("awqmRefreshDevices()")
                        expect(page.locator('#overview-start-options input[value="WLC-4"]')).to_be_disabled()
                        expect(feedback).to_contain_text("선택한 3대 수집 시작 요청 접수 확인")
                        assert devices.monitor.requests==[(f"WLC-{i}",False) for i in range(1,5)]
                    finally:
                        other.close()
            assert starts[0]["ids"] == ["WLC-1","WLC-2","WLC-3"]
            assert all(r["mode"] == "selected" and r["selection_token"] for r in starts)
            assert not any(r["action"]=="startup_begin" for r in requests)
            assert not errors,errors
            print(f"Selected start {scenario} PASS: {len(starts)} starts in first tab, {len(devices.monitor.requests)} synthetic logins across tabs")
        finally:
            context.close()


if __name__ == "__main__":
    with sync_playwright() as driver:
        browser=driver.chromium.launch()
        try:
            for case in ("blocked","lost","unsent"):
                exercise(browser,case)
        finally:
            browser.close()
