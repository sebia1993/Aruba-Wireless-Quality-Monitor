"""All-controller historical lookup on an isolated desktop without device I/O."""
import os
from datetime import datetime, timedelta, timezone
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from time import time
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

from playwright.sync_api import expect, sync_playwright

from awqm.model import Radio
from awqm.rf_quality_policy import RFQualityPolicy, save_rf_quality_policy
from tests.test_incident_workspace import synthetic_inventory
from tools.browser_device_validation import server


def screen(page, name):
    if output := os.environ.get("AWQM_UX_EVIDENCE"):
        page.screenshot(path=Path(output) / (name + ".png"))


def exercise(root, browser):
    now = int(time())
    at = now // 60 * 60 - 3600
    view = synthetic_inventory(root, now, 51)
    try:
        save_rf_quality_policy(root, RFQualityPolicy(util_watch=60, util_danger=85), now=at-900)
        save_rf_quality_policy(root, RFQualityPolicy(util_watch=60, util_danger=90), now=at+600)
        def reading(i, wlc, usage):
            ident = f"site:02:00:00:00:00:{i:02x}"
            name = f"TEST-AP-{i if i <= 51 else 50:04}"
            return Radio(ident + ":0", ident, name, wlc, "5GHz", 44, at, usage, 2, -95, 0,
                         source="aos8-cli-unvalidated")

        # The last Radio sorts ahead of the previous 50 once its risk becomes
        # available. Another WLC has a different AP with exactly the same name.
        moved = reading(51, "WLC-2", 88)
        view.store.save_batch([reading(i, "WLC-1", 32) for i in range(1, 51)]
                              + [reading(52, "WLC-2", 0),
                                 replace(moved, observed_at=at-300),
                                 replace(reading(51, "WLC-1", 32), observed_at=at+300, interference=37),
                                 replace(reading(51, "WLC-1", 42), radio_id=moved.ap_id+":1", band="2.4GHz", channel=6)])
        view.publish({"registered_controllers": ["WLC-1", "WLC-2", "WLC-3"]},
                     [("site:02:00:00:00:00:01:0", now-5), (moved.radio_id, now-5)])
        with server(root) as (base, token, devices), patch.object(
                devices.operations.diagnostics, "view", return_value=view):
            devices.profiles.configure_shared("fixture", "fixture-only", False,
                                              ["192.0.2.1", "192.0.2.2", "192.0.2.3"])
            page = browser.new_page(viewport={"width": 1366, "height": 768})
            page.set_default_timeout(10000)
            errors, requests, held, cutoffs = [], [], [], []
            page.on("pageerror", lambda err: errors.append(str(err)))
            page.goto(base+"#settings="+token)
            page.locator("#nav [data-view=observations]").click()
            page.locator("#ap-time-search").click()
            target = page.locator("#manual-target-select")
            expect(target).to_have_value("*")
            expect(target).to_be_hidden()
            expect(page.locator("#manual-target-kind option:checked")).to_have_text("전체 AP")
            report = page.locator("#manual-report-at")
            kst = timezone(timedelta(hours=9))
            report.fill(datetime.fromtimestamp(at, kst).strftime("%Y-%m-%dT%H:%M"))
            screen(page, "time-all")

            def intercept(route):
                url = urlsplit(route.request.post_data_json["source"])
                q = parse_qs(url.query)
                if url.path == "/api/incidents/manual-investigation" and "all_wlcs" in q:
                    task = (q["target_id"][0], q["batch"][0])
                    requests.append(task)
                    if "report_at" not in q:
                        cutoffs.append(int(q["end"][0]))
                    if len(requests) == 2:
                        held.append(route)
                        return
                    if task == ("WLC-2", "1") and requests.count(task) == 1:
                        route.fulfill(status=500, json={"error": "fixture"})
                        return
                route.continue_()

            page.route("**/api/desktop/analysis", intercept)
            run = page.locator("#manual-run-btn")
            run.click()
            result = page.locator("#manual-inv-result")
            comparison = page.locator("#manual-report-comparison")
            all_aps = result.locator("[data-history-filter=all]")
            review = result.locator("[data-history-filter=review]")
            expect(review).to_have_attribute("aria-pressed", "true")
            expect(review).to_have_text("확인 필요 0대")
            expect(result.locator("[data-manual-export]")).to_have_count(0)
            all_aps.click()
            origin = comparison.get_by_role("button", name="TEST-AP-0003", exact=True)
            origin.click()
            detail = page.locator("#manual-history-detail")
            expect(detail).to_contain_text("32%")
            assert requests == [("WLC-1", "1"), ("WLC-1", "2")], requests
            held.pop().continue_()
            progress = page.locator("#manual-inv-form + .ap-investigation-progress")
            expect(progress).to_contain_text("2 / 3대 완료 · 1대 조회 실패")
            expect(result.locator("[data-manual-export]")).to_have_count(0)
            expect(result).to_contain_text("1–50 / 51대")
            expect(origin).to_have_attribute("aria-expanded","true")
            expect(report).to_have_value(datetime.fromtimestamp(at, kst).strftime("%Y-%m-%dT%H:%M"))
            progress.get_by_role("button", name="실패한 WLC만 다시 조회").click()
            expect(progress).to_contain_text("WLC 3 / 3대 조회 완료 · Radio 53개 · 측정값 확인 53개")
            assert requests == [("WLC-1", "1"), ("WLC-1", "2"), ("WLC-2", "1"),
                                ("WLC-3", "1"), ("WLC-2", "1")], requests
            expect(all_aps).to_have_text("전체 AP 52대")
            expect(review).to_have_text("확인 필요 1대")
            expect(result.locator("[data-history-filter=normal]")).to_have_text("정상 51대")
            expect(result.locator("[data-manual-export]")).to_have_count(6)
            expect(result.locator("[data-investigation-wlc]")).to_have_count(0)
            expect(detail).to_contain_text("32%")
            review.click()
            expect(comparison.locator("[data-history-ap]")).to_have_count(1)
            expect(comparison).not_to_contain_text("현재 상태")
            expect(comparison).not_to_contain_text("58%")
            readings = comparison.locator(".history-reading")
            expect(readings.nth(0)).to_contain_text("사용률 88%")
            expect(readings.nth(0)).to_contain_text(datetime.fromtimestamp(at-300, kst).strftime("%H:%M:%S"))
            expect(readings.nth(0)).to_contain_text("위험")
            expect(readings.nth(1)).to_contain_text("간섭률 37%")
            expect(readings.nth(1)).to_contain_text(datetime.fromtimestamp(at+300, kst).strftime("%H:%M:%S"))
            comparison.get_by_role("button", name="TEST-AP-0051", exact=True).click()
            band = detail.locator(".report-radio-comparison").filter(has_text="5GHz")
            expect(band.get_by_role("row").filter(has_text="발생 전")).to_contain_text("WLC-2")
            expect(band.get_by_role("row").filter(has_text="발생 시각")).to_contain_text("미측정")
            expect(band.get_by_role("row").filter(has_text="발생 후")).to_contain_text("WLC-1")
            expect(band.get_by_role("row").filter(has_text="최근 측정")).to_contain_text("58%")
            progress.evaluate("node=>window.scrollBy(0,node.getBoundingClientRect().top-74)")
            screen(page, "time-results")
            all_aps.click()
            result.get_by_role("button", name="다음 결과").click()
            expect(result).to_contain_text("51–52 / 52대")
            for slot in ("WLC-1", "WLC-2"):
                expect(comparison.get_by_role("button", name="TEST-AP-0050 · "+slot, exact=True)).to_be_visible()
            expect(comparison).to_contain_text("사용률 0%")
            result.get_by_text("조회 결과 저장 (CSV · HTML)", exact=True).click()
            with page.expect_download() as file:
                result.locator("[data-manual-export=csv]").filter(has_text="WLC-2").click()
            data = file.value.path().read_text(encoding="utf-8-sig")
            assert "WLC-2" in data and "TEST-AP-0050" in data and "TEST-AP-0051" not in data
            page.locator("#manual-window-kind").select_option("range")
            started = int(time())
            run.click()
            expect(progress).to_contain_text("WLC 3 / 3대 조회 완료")
            assert len(cutoffs) == 4 and len(set(cutoffs)) == 1, cutoffs
            assert started <= cutoffs[0] <= int(time()) + 1, cutoffs
            page.locator("#manual-target-kind").select_option("ap")
            expect(page.locator("[data-investigation-wlc]")).to_have_count(0)
            expect(result.locator("[data-manual-export]")).to_have_count(0)
            assert not errors, errors
            assert not devices.monitor.requests
            page.close()
    finally:
        view.store.close()


if __name__ == "__main__":
    with TemporaryDirectory() as directory, sync_playwright() as pw, pw.chromium.launch(
            executable_path=os.environ.get("AWQM_TEST_CHROMIUM")) as browser:
        exercise(Path(directory), browser)
    print("All-WLC time selection, independent retry, stable AP return and scoped export PASS")
