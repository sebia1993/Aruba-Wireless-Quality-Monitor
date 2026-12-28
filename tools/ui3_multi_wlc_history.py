"""All-controller historical lookup on an isolated desktop without device I/O."""
import os
from datetime import datetime, timedelta, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from time import time
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

from playwright.sync_api import expect, sync_playwright

from awqm.model import Radio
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
        def reading(i, wlc, usage):
            ident = f"site:02:00:00:00:00:{i:02x}"
            name = f"TEST-AP-{i if i <= 51 else 50:04}"
            return Radio(ident + ":0", ident, name, wlc, "5GHz", 44, at, usage, 2, -95, 0,
                         source="aos8-cli-unvalidated")

        # The last Radio sorts ahead of the previous 50 once its risk becomes
        # available. Another WLC has a different AP with exactly the same name.
        view.store.save_batch([reading(i, "WLC-1", 98 if i == 51 else 32) for i in range(1, 52)]
                              + [reading(52, "WLC-2", 0)])
        view.publish({"registered_controllers": ["WLC-1", "WLC-2", "WLC-3"]},
                     [("site:02:00:00:00:00:01:0", now-5)])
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
            expect(target.locator("option:checked")).to_have_text("전체 WLC (3대)")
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
            origin = comparison.get_by_role("button", name="TEST-AP-0050 · 5GHz", exact=True)
            expect(origin).to_be_visible()
            expect(result.locator("[data-manual-export]")).to_have_count(0)
            origin.evaluate("b=>b.scrollIntoView({block:'center'})")
            before = origin.evaluate("b=>b.getBoundingClientRect().top")
            origin.click()
            expect(page.locator("#ap-manual-report-comparison")).to_contain_text("32%")
            assert requests == [("WLC-1", "1"), ("WLC-1", "2")]
            held.pop().continue_()
            progress = page.locator("#manual-inv-form + .ap-investigation-progress")
            expect(progress).to_contain_text("2 / 3대 완료 · 1대 조회 실패")
            expect(result.locator("[data-manual-export]")).to_have_count(0)
            expect(result).to_contain_text("51–51 / 51개")
            page.keyboard.press("Escape")
            expect(origin).to_be_focused()
            assert abs(origin.evaluate("b=>b.getBoundingClientRect().top")-before) < 2
            expect(report).to_have_value(datetime.fromtimestamp(at, kst).strftime("%Y-%m-%dT%H:%M"))
            progress.get_by_role("button", name="실패한 WLC만 다시 조회").click()
            expect(progress).to_contain_text("WLC 3 / 3대 조회 완료 · Radio 52개 · 측정값 확인 52개")
            assert requests == [("WLC-1", "1"), ("WLC-1", "2"), ("WLC-2", "1"),
                                ("WLC-3", "1"), ("WLC-2", "1")], requests
            expect(result.locator("[data-manual-export]")).to_have_count(2)
            expect(result).to_contain_text("51–51 / 51개")
            page.locator('[data-investigation-wlc="WLC-3"]').click()
            expect(result).to_contain_text("조회할 Radio가 없습니다")
            page.locator('[data-investigation-wlc="WLC-2"]').click()
            expect(comparison).to_contain_text("사용률 0%")
            expect(comparison).not_to_contain_text("사용률 32%")
            expect(comparison).to_contain_text("해당 시각 측정 기록 없음")
            expect(result).to_contain_text("저장된 위험 기록 없음")
            expect(result).to_contain_text("저장된 측정 기록")
            expect(result.locator("[data-manual-export=csv]")).to_contain_text("WLC-2")
            with page.expect_download() as file:
                result.locator("[data-manual-export=csv]").click()
            data = file.value.path().read_text(encoding="utf-8-sig")
            assert "WLC-2" in data and "TEST-AP-0050" in data and "TEST-AP-0051" not in data
            progress.evaluate("node=>window.scrollBy(0,node.getBoundingClientRect().top-74)")
            screen(page, "time-results")
            page.locator('[data-investigation-wlc="WLC-1"]').click()
            expect(result).to_contain_text("51–51 / 51개")
            result.get_by_role("button", name="이전 결과").click()
            expect(result).to_contain_text("1–50 / 51개")
            page.locator('[data-investigation-wlc="WLC-2"]').click()
            page.locator('[data-investigation-wlc="WLC-1"]').click()
            expect(result).to_contain_text("1–50 / 51개")
            page.locator("#manual-window-kind").select_option("range")
            started = int(time())
            run.click()
            expect(progress).to_contain_text("WLC 3 / 3대 조회 완료")
            assert len(cutoffs) == 4 and len(set(cutoffs)) == 1, cutoffs
            assert started <= cutoffs[0] <= int(time()) + 1, cutoffs
            target.select_option("WLC-1")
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
