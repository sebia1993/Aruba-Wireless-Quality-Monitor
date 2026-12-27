"""Desktop selection recovery with a real browser, loopback API and scripted devices."""
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from playwright.sync_api import expect, sync_playwright

from awqm.storage import DatabaseCheckTimeout
from tools.desktop_http_fixture import server


def exercise(browser, scenario):
    with TemporaryDirectory() as tmp, server(Path(tmp)/"desktop") as (url, token, devices):
        hosts = [f"192.0.2.{i}" for i in range(1,11)]
        devices.profiles.configure_shared("fixture","fixture-only-password",False,hosts)
        context = browser.new_context(viewport={"width": 1100, "height": 760})
        page = context.new_page()
        errors, requests = [], []
        page.on("pageerror",lambda error: errors.append(str(error)))

        def intercept(route):
            data = route.request.post_data_json
            action = data["action"]
            if action in ("start_selected","startup_begin","selected_start_status","selected_start_preview"):
                requests.append(data)
            if action == "start_selected" and scenario in ("lost","unsent"):
                if scenario == "lost":
                    assert route.fetch().ok
                route.abort()
            else:
                route.continue_()

        page.route("**/api/desktop/devices",intercept)
        try:
            page.goto(url+"#settings="+token)
            page.set_default_timeout(10000)
            page.locator("#overview-device-control summary").first.click()
            boxes = page.locator("#overview-start-options input")
            expect(boxes).to_have_count(10)
            for index in range(3):
                boxes.nth(index).check()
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
                dialog.get_by_role("button",name="2대 점검 다시 시작").click()
                expect(dialog).to_be_hidden()
                expect(panel).to_contain_text("첫 수집 완료 2/2대",timeout=8000)
                assert devices.monitor.requests == [("WLC-1",False),("WLC-3",False)]
                starts = [r for r in requests if r["action"]=="start_selected"]
                assert len(starts)==2 and starts[0]["request_id"]!=starts[1]["request_id"]
                assert starts[1]["ids"] == ["WLC-1","WLC-3"] and starts[1]["retry_of"]
            else:
                start.evaluate("n=>{n.click();n.click()}")
                if scenario=="lost":
                    expect(feedback).to_contain_text("점검 요청 접수 확인")
                    expect(page.locator("#startup-recovery-panel")).to_contain_text("첫 수집 완료 3/3대",timeout=8000)
                    assert devices.monitor.requests==[(f"WLC-{i}",False) for i in range(1,4)]
                else:
                    expect(feedback).to_contain_text("접수 여부 미확인", timeout=12000)
                    expect(start).to_be_disabled()
                    with page.expect_request(lambda req:req.url.endswith("/api/desktop/devices") and
                                             req.post_data_json.get("action")=="selected_start_status"):
                        page.locator("#selected-check-status").click()
                    expect(feedback).to_contain_text("접수 여부 미확인")
                    page.locator("#selected-check-reset").click()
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
                        other.locator("#overview-device-control summary").first.click()
                        other.locator('#overview-start-options input[value="WLC-4"]').check()
                        other.locator("#start-selected").click()
                        expect(other.locator("#startup-recovery-panel")).to_contain_text("첫 수집 완료 1/1대",timeout=10000)
                        expect(other.locator("#startup-recovery-panel")).not_to_contain_text("다른 점검 요청")
                        page.bring_to_front()
                        expect(page.locator("#startup-recovery-panel")).to_contain_text("다른 점검 요청",timeout=8000)
                        expect(feedback).to_contain_text("선택한 3대 점검 요청 접수 확인")
                        assert devices.monitor.requests==[(f"WLC-{i}",False) for i in range(1,5)]
                    finally:
                        other.close()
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
