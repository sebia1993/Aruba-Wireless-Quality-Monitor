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
        save_rf_quality_policy(root, RFQualityPolicy(util_watch=60, util_danger=85), now=at-2400)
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
                              + [replace(reading(52, "WLC-2", 86), observed_at=at-2100),
                                 reading(52, "WLC-2", 0),
                                 replace(moved, observed_at=at-300),
                                 replace(reading(51, "WLC-1", 32), observed_at=at+300, interference=37,
                                         band="2.4GHz", channel=11),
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
            targets = []

            def fail_target_once(route):
                url = urlsplit(route.request.post_data_json["source"])
                if url.path == "/api/incidents/targets":
                    targets.append(parse_qs(url.query))
                    if len(targets) == 1:
                        route.fulfill(status=500, json={"error": "fixture"})
                        return
                route.continue_()

            page.route("**/api/desktop/analysis", fail_target_once)
            page.locator("#ap-time-search").click()
            retry_targets = page.locator("#manual-target-retry")
            run = page.locator("#manual-run-btn")
            expect(retry_targets).to_be_visible()
            expect(run).to_be_disabled()
            report = page.locator("#manual-report-at")
            radius = page.locator("#manual-report-radius")
            kst = timezone(timedelta(hours=9))
            report.fill(datetime.fromtimestamp(at, kst).strftime("%Y-%m-%dT%H:%M"))
            radius.select_option("30")
            screen(page, "time-target-retry")
            retry_targets.click()
            target = page.locator("#manual-target-select")
            expect(target).to_have_value("*")
            expect(target).to_be_hidden()
            expect(retry_targets).to_be_hidden()
            expect(run).to_be_enabled()
            expect(report).to_have_value(datetime.fromtimestamp(at, kst).strftime("%Y-%m-%dT%H:%M"))
            expect(radius).to_have_value("30")
            assert len(targets) == 2 and targets[0] == targets[1], targets
            page.unroute("**/api/desktop/analysis", fail_target_once)
            expect(page.locator("#manual-target-kind option:checked")).to_have_text("전체 AP")
            screen(page, "time-all")

            def intercept(route):
                url = urlsplit(route.request.post_data_json["source"])
                q = parse_qs(url.query)
                if url.path == "/api/incidents/manual-investigation" and "all_wlcs" in q:
                    task = (q["target_id"][0], q["batch"][0])
                    requests.append(task)
                    if "report_at" not in q:
                        cutoffs.append(int(q["end"][0]))
                    if len(requests) == 2 or ("report_at" not in q and task[0] in ("WLC-2", "WLC-3")):
                        held.append(route)
                        return
                    if task == ("WLC-2", "1") and requests.count(task) == 1:
                        route.fulfill(status=500, json={"error": "fixture"})
                        return
                route.continue_()

            page.route("**/api/desktop/analysis", intercept)
            run.click()
            result = page.locator("#manual-inv-result")
            comparison = page.locator("#manual-report-comparison")
            all_aps = result.locator("[data-history-filter=all]")
            review = result.locator("[data-history-filter=review]")
            expect(review).to_have_attribute("aria-pressed", "true")
            expect(review).to_have_text("확인 필요")
            expect(comparison).to_contain_text("조회하는 중")
            progress = page.locator("#manual-inv-form + .ap-investigation-progress")
            expect(progress).to_contain_text("WLC-1 · Radio 50 / 52개 조회 완료 · 2쪽 조회 중")
            expect(result).not_to_contain_text("판정된 AP가 없습니다")
            expect(result.locator("[data-manual-export]")).to_have_count(0)
            all_aps.click()
            origin = comparison.get_by_role("button", name="TEST-AP-0003", exact=True)
            origin.click()
            detail = page.locator("#manual-history-detail")
            expect(detail).to_contain_text("32%")
            assert requests == [("WLC-1", "1"), ("WLC-1", "2")], requests
            held.pop().continue_()
            expect(progress).to_contain_text("2 / 3대 완료 · 1대 조회 실패")
            expect(result.locator("[data-manual-export]")).to_have_count(0)
            expect(progress).to_contain_text("조회 실패 (WLC-2)")
            expect(result).to_contain_text("1–50 · 조회된 결과")
            expect(review).to_have_text("확인 필요 1대 발견")
            expect(result.locator("[data-history-filter=unknown]")).to_have_text("판단 불가")
            expect(result).to_contain_text("전체 대수를 확정할 수 없습니다")
            expect(origin).to_have_attribute("aria-expanded","true")
            expect(report).to_have_value(datetime.fromtimestamp(at, kst).strftime("%Y-%m-%dT%H:%M"))
            screen(page, "time-failed")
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
            expect(readings.nth(0)).to_contain_text("5GHz · CH 44")
            # 88% was dangerous then, even though the later policy starts at 90%.
            expect(readings.nth(0).locator('progress[value="88"]')).to_have_attribute("data-tone", "bad")
            expect(readings.nth(1)).to_contain_text("간섭률 37%")
            expect(readings.nth(1)).to_contain_text("2.4GHz · CH 11")
            expect(readings.nth(1)).to_contain_text(datetime.fromtimestamp(at+300, kst).strftime("%H:%M:%S"))
            comparison.get_by_role("button", name="TEST-AP-0051", exact=True).click()
            band = detail.locator(".report-radio-comparison").filter(has_text="5GHz")
            headers = detail.locator(".report-radio-comparison h5").all_text_contents()
            assert len(headers)==2 and all(any(title.endswith(" · Radio "+n) for title in headers)
                                           for n in ("1","2")), headers
            expect(band.locator("h5")).to_contain_text("2.4GHz / 5GHz")
            expect(band.get_by_role("row").filter(has_text="발생 전")).to_contain_text("WLC-2")
            expect(band.get_by_role("row").filter(has_text="발생 전")).to_contain_text("5GHz")
            expect(band.get_by_role("row").filter(has_text="발생 시각")).to_contain_text("미측정")
            expect(band.get_by_role("row").filter(has_text="발생 후")).to_contain_text("WLC-1")
            expect(band.get_by_role("row").filter(has_text="발생 후")).to_contain_text("2.4GHz")
            expect(band.get_by_role("row").filter(has_text="최근 측정")).to_contain_text("58%")
            expect(band.get_by_role("row").filter(has_text="최근 측정").locator("td").last).to_have_text("7대")
            progress.evaluate("node=>window.scrollBy(0,node.getBoundingClientRect().top-74)")
            screen(page, "time-results")
            for width in (320, 390, 820, 821, 1366):
                page.set_viewport_size({"width": width, "height": 768})
                expect(band.get_by_role("row").filter(has_text="발생 전")).to_contain_text("88%")
                assert comparison.locator(".history-table").evaluate_all(
                    "wraps => wraps.length>1 && wraps.every(n => n.scrollWidth<=n.clientWidth+1)"
                ), f"History comparison overflow at {width}px"
                if width<=820:
                    assert comparison.locator(".history-table tbody td").evaluate_all(
                        "cells=>cells.every(c=>c.scrollHeight<=c.clientHeight+1)"
                    ), f"History cells overlap at {width}px"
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
            # Wait on each later WLC, not just the first page. A review from
            # page two and a different AP from WLC-2 must appear independently.
            expect(review).to_have_text("확인 필요 1대 발견")
            expect(progress).to_contain_text("WLC-2 조회 중")
            expect(comparison).to_contain_text("사용률 88%")
            expect(result.locator("[data-manual-export]")).to_have_count(0)
            expect(all_aps).to_have_text("전체 AP")
            assert requests[-1] == ("WLC-2", "1"), requests
            held.pop().continue_()
            expect(review).to_have_text("확인 필요 2대 발견")
            expect(progress).to_contain_text("WLC-3 조회 중")
            expect(comparison).to_contain_text("사용률 86%")
            expect(comparison.locator("[data-history-ap]")).to_have_count(2)
            expect(result.locator("[data-manual-export]")).to_have_count(0)
            assert requests[-1] == ("WLC-3", "1"), requests
            screen(page, "time-partial")
            all_aps.click()
            result.get_by_role("button", name="다음 결과").click()
            expect(result).to_contain_text("51–52 · 조회된 결과")
            held.pop().continue_()
            expect(progress).to_contain_text("WLC 3 / 3대 조회 완료")
            expect(review).to_have_text("확인 필요 2대")
            expect(all_aps).to_have_attribute("aria-pressed", "true")
            expect(result).to_contain_text("51–52 / 52대")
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


def exercise_unknown(root, browser):
    """No observations and partial observations are distinct from a failed request."""
    now = int(time())
    at = now // 60 * 60 - 3600
    view = synthetic_inventory(root, now, 5)
    try:
        save_rf_quality_policy(root, RFQualityPolicy(util_watch=60, util_danger=85), now=at-900)
        rows = []
        for i in range(1, 4):
            ident = f"site:02:00:00:00:00:{i:02x}"
            rows.append(Radio(ident+":0", ident, f"TEST-AP-{i:04}", "WLC-1", "5GHz", 44, at,
                              36, 2, -95, 0, source="aos8-cli-unvalidated"))
        view.store.save_batch(rows)
        view.publish({"registered_controllers": ["WLC-1", "WLC-2"]}, [(r.radio_id, now-5) for r in rows])
        with server(root) as (base, token, devices), patch.object(
                devices.operations.diagnostics, "view", return_value=view):
            devices.profiles.configure_shared("fixture", "fixture-only", False, ["192.0.2.1", "192.0.2.2"])
            page = browser.new_page(viewport={"width": 1366, "height": 768})
            errors = []
            page.on("pageerror", lambda err: errors.append(str(err)))
            page.goto(base+"#settings="+token)
            page.locator("#nav [data-view=observations]").click()
            page.locator("#ap-time-search").click()
            report = page.locator("#manual-report-at")
            run = page.locator("#manual-run-btn")
            result = page.locator("#manual-inv-result")
            comparison = page.locator("#manual-report-comparison")
            progress = page.locator("#manual-inv-form + .ap-investigation-progress")
            unknown = result.locator("[data-history-filter=unknown]")
            normal = result.locator("[data-history-filter=normal]")
            review = result.locator("[data-history-filter=review]")
            kst = timezone(timedelta(hours=9))
            for stamp, missing in ((at-3600, 5), (at, 2)):
                report.fill(datetime.fromtimestamp(stamp, kst).strftime("%Y-%m-%dT%H:%M"))
                run.click()
                expect(progress).to_contain_text(f"측정 기록 없음 {missing}개")
                expect(review).to_have_text("확인 필요 0대")
                expect(unknown).to_have_text(f"판단 불가 {missing}대")
                expect(unknown).to_have_attribute("aria-pressed", "true")
                expect(normal).to_have_text(f"정상 {5-missing}대")
                expect(comparison.locator("[data-history-ap]")).to_have_count(missing)
                expect(comparison.locator("[data-history-status=unknown] small")).to_have_text(
                    ["측정 기록 없음"]*missing)
                expect(result).not_to_contain_text("조회 실패")
                screen(page, f"time-unknown-{missing}")

            # A user who already chose a different cohort retains that choice,
            # even when the final batch later confirms there are no alerts.
            held = []

            def hold_last(route):
                url = urlsplit(route.request.post_data_json["source"])
                if url.path == "/api/incidents/manual-investigation" and parse_qs(url.query)["target_id"] == ["WLC-2"]:
                    held.append(route)
                    return
                route.continue_()

            page.route("**/api/desktop/analysis", hold_last)
            run.click()
            expect(review).to_have_text("확인 필요")
            expect(unknown).to_have_attribute("aria-pressed", "false")
            normal.click()
            opened = comparison.get_by_role("button", name="TEST-AP-0002", exact=True)
            opened.click()
            expect(page.locator("#manual-history-detail")).to_contain_text("36%")
            held.pop().continue_()
            expect(unknown).to_have_text("판단 불가 2대")
            expect(normal).to_have_attribute("aria-pressed", "true")
            expect(opened).to_have_attribute("aria-expanded", "true")
            expect(page.locator("#manual-history-detail")).to_contain_text("36%")

            # A second band on another WLC can change the selected AP's grade.
            # Keep that detail open without counting its AP in both filters.
            second = replace(rows[1], radio_id=rows[1].ap_id+":1", controller="WLC-2",
                             band="2.4GHz", channel=6, utilization=91)
            view.store.save_batch([second])
            view.publish({"registered_controllers": ["WLC-1", "WLC-2"]},
                         [(r.radio_id, now-5) for r in [*rows, second]])
            run.click()
            expect(progress).to_contain_text("WLC-2 조회 중")
            normal.click()
            opened.click()
            expect(page.locator("#manual-history-detail")).to_contain_text("36%")
            held.pop().continue_()
            expect(review).to_have_text("확인 필요 1대")
            expect(normal).to_have_text("정상 2대")
            expect(normal).to_have_attribute("aria-pressed", "true")
            expect(result.locator("[data-history-filter=all]")).to_have_text("전체 AP 5대")
            expect(opened).to_have_attribute("aria-expanded", "true")
            expect(comparison).to_contain_text("판정이 바뀌었습니다")
            expect(page.locator("#manual-history-detail")).to_contain_text("91%")
            opened.click()
            expect(opened).to_have_count(0)
            expect(comparison.locator("[data-history-ap]")).to_have_count(2)
            assert not errors, errors
            assert not devices.monitor.requests
            page.close()
    finally:
        view.store.close()


if __name__ == "__main__":
    with TemporaryDirectory() as directory, sync_playwright() as pw, pw.chromium.launch(
            executable_path=os.environ.get("AWQM_TEST_CHROMIUM")) as browser:
        exercise(Path(directory)/"multi", browser)
        exercise_unknown(Path(directory)/"unknown", browser)
    print("History: target retry, incremental AP review, 52 APs / 53 Radios, 5 and 2 unknown, stable selection and scoped export PASS")
