"""Desktop keyboard paths for a reported time with no incident, and searching all scoped APs."""
from datetime import datetime, timedelta, timezone
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from time import time
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

from playwright.sync_api import expect, sync_playwright

from awqm.diagnostic_view import DiagnosticView
from awqm.incidents import Incidents
from awqm.model import Radio
from awqm.storage import Store
from tests.test_incident_workspace import synthetic_inventory
from tools.browser_device_validation import server


def exercise_cards(root, browser):
    """One missing controller and one AP with two risky Radios do not imply an incident."""
    now = int(time())
    slots = ["WLC-"+str(i) for i in range(1, 5)]
    store = Store(root/"data", mode="diagnostic")
    view = DiagnosticView(store, lambda: now, incidents=Incidents(store))
    rows = []
    for i in range(12):
        ap = f"site:02:00:00:00:00:{i+1:02x}"
        for k, (band, channel) in enumerate((("5GHz", 44), ("2.4GHz", 6))):
            rows.append(Radio(f"{ap}:{k}", ap, "AP-"+str(201+i), slots[i//4], band, channel,
                              now, 88 if i == 0 else 21+i, 2, -94, 7, source="aos8-cli-unvalidated"))
    store.save_batch(rows)
    pipeline = {"mode": "standard", "generation": 1, "connected": True,
                "commands": {"show ap radio-summary": {"status": "success",
                             "last_success_at": now, "last_success_generation": 1,
                             "sample_interval": 60, "scheduled_interval": 60}}}
    controllers = {slot: dict(pipeline=pipeline, strict_fresh=True, identified_count=8,
                              last_db_commit_at=now) for slot in slots[:3]}
    view.publish({"radio_observation": {"controllers": controllers},
                  "coherent_controllers": 3, "expected_controllers": 4,
                  "registered_controllers": slots}, current=[(r.radio_id, now) for r in rows])
    try:
        with server(root) as (base, token, devices):
            devices.profiles.configure_shared("fixture", "fixture-only", False,
                                              ["192.0.2."+str(i) for i in range(1, 5)])
            with patch.object(devices.operations.diagnostics, "view", return_value=view):
                page = browser.new_page(viewport={"width": 1366, "height": 768})
                page.set_default_timeout(10000)
                page.goto(base+"#settings="+token)
                collection = page.locator("[data-focus-key=overview-collection]")
                expect(collection).to_contain_text("1대 최신 자료 확인 필요")
                expect(collection.locator("strong")).to_have_text("3 / 4대")
                quality = page.locator("[data-focus-key=overview-quality]")
                expect(quality.locator("strong")).to_have_text("1대")
                expect(quality).to_contain_text("확인 필요 AP")
                expect(page.locator("[data-focus-key=overview-incidents]")).to_have_count(0)
                collection.click()
                missing = page.get_by_role("row").filter(has=page.locator("[data-focus-key=diag-slot-WLC-4]"))
                expect(missing).to_contain_text("수집 대기")
                page.locator("#nav [data-view=overview]").click()
                quality.click()
                expect(page.locator("#quality-suspect-count")).to_contain_text("1대")
                page.locator("#nav [data-view=observations]").click()
                first = page.locator("button[data-physical-ap]")
                expect(first).to_have_count(1)
                expect(first).to_have_text("AP-201")
                expect(first).to_be_in_viewport(ratio=1)
                first.click()
                expect(page.locator("#detail")).to_contain_text("AP-201")
                page.close()
            assert not devices.monitor.requests
    finally:
        store.close()


def exercise_report_and_search(root, browser):
    """No incident, two WLCs and lookalike names. Only the scoped observations may appear."""
    now = int(time())
    at = now//60*60 - 86400
    kst = timezone(timedelta(hours=9))
    view = synthetic_inventory(root, now, 51)
    same_name = "TEST-AP-0001"
    first = "site:02:00:00:00:00:01"
    other = "site:02:00:00:00:00:34"
    last = "site:02:00:00:00:00:33"
    view.store.save_batch([Radio(last+":0", last, "TEST-AP-0051", "WLC-1", "5GHz", 44,
                                 at-300, 98, 2, -95, 7, source="aos8-cli-unvalidated")])
    for offset, measured in ((-300, 32), (300, 42)):
        view.store.save_batch([
            Radio(ap+":0", ap, same_name, slot, "5GHz", 44, at+offset, value,
                  2, -95, 7, source="aos8-cli-unvalidated")
            for slot, ap, value in (("WLC-1", first, measured), ("WLC-2", other, 99))
        ])
    clients = [dict(id=view.token("client-"+slot), ap_name=same_name, controller=slot,
                    band="5GHz", observed_at=now-5, valid_until=now+90) for slot in ("WLC-1", "WLC-2")]
    view.publish({"registered_controllers":["WLC-1","WLC-2"]}, [(first+":0", now-5)],
                 client_enabled=True, client_views=clients)
    with server(root) as (base, token, devices):
        devices.profiles.configure_shared("fixture", "fixture-only", False, ["192.0.2.1", "192.0.2.2"])
        with patch.object(devices.operations.diagnostics, "view", return_value=view):
            page = browser.new_page(viewport={"width":1366,"height":768})
            page.set_default_timeout(6000)
            errors = []
            page.on("pageerror", lambda e: errors.append(str(e)))
            page.goto(base+"#settings="+token)
            scope=page.locator("#global-wlc")
            scope.select_option("WLC-1")
            page.locator("#nav [data-view=observations]").click()
            page.locator("#ap-time-search").click()
            expect(page.locator("#manual-target-select")).to_have_value("WLC-1")
            report = page.locator("#manual-report-at")
            report.fill(datetime.fromtimestamp(at, kst).strftime("%Y-%m-%dT%H:%M"))
            # A transient failure on the final Radio must not publish a partial report.
            batches = []
            def fail_last_once(route):
                source = urlsplit(route.request.post_data_json["source"])
                if source.path == "/api/incidents/manual-investigation":
                    batch = parse_qs(source.query).get("batch", [""])[0]
                    batches.append(batch)
                    if batches == ["1", "2"]:
                        route.fulfill(status=500, json={"error": "fixture"})
                        return
                route.continue_()
            page.route("**/api/desktop/analysis", fail_last_once)
            page.get_by_role("button", name="발생 시각 전후 조회").click()
            comparison = page.locator("#manual-report-comparison")
            result = page.locator("#manual-inv-result")
            expect(page.locator(".ap-investigation-progress")).to_contain_text("50개 조회 성공 · 1개 조회 실패")
            expect(result.locator("[data-manual-export]")).to_have_count(0)
            expect(comparison).not_to_contain_text("사용률 98%")
            page.get_by_role("button", name="실패한 항목 다시 조회").click()
            expect(page.locator(".ap-investigation-progress")).to_contain_text("51 / 51개 조회 완료")
            page.unroute("**/api/desktop/analysis", fail_last_once)
            assert batches == ["1", "2", "2"], batches
            expect(result.locator(".kpis").first).to_contain_text("대상 WLC")
            expect(result.locator(".kpis").first).not_to_contain_text("WLC WLC-1")
            expect(result).not_to_contain_text("+09:00")
            for ext in ("csv", "html"):
                with page.expect_download() as download:
                    result.locator(f"[data-manual-export={ext}]").click()
                contents = download.value.path().read_text(encoding="utf-8-sig")
                assert "TEST-AP-0051" in contents and same_name in contents

            expect(comparison).to_contain_text("사용률 98%")
            expect(comparison).to_contain_text("사용률 32%")
            expect(comparison).to_contain_text("WLC-1 · 채널 44 · 단말 7대")
            expect(comparison).to_contain_text("사용률 42%")
            expect(comparison).not_to_contain_text("사용률 99%")
            expect(comparison).to_contain_text("저장된 측정값 없음")
            expect(comparison.get_by_role("row").filter(has_text=same_name)).to_have_count(1)
            # A same-named AP on another WLC must not be used on drill-down.
            ap_link = comparison.get_by_role("button", name=same_name + " · 5GHz", exact=True)
            ap_link.click()
            expect(page.locator("#ap-manual-report-at")).to_have_value(report.input_value())
            detail = page.locator("#ap-manual-report-comparison")
            expect(detail).to_contain_text("사용률 32%")
            expect(detail).to_contain_text("사용률 42%")
            expect(detail).not_to_contain_text("사용률 99%")
            page.keyboard.press("Escape")
            expect(ap_link).to_be_focused()
            expect(comparison).to_contain_text("사용률 98%")
            # A retained AP outside the first 50 remains directly searchable.
            page.locator("#manual-target-kind").select_option("ap")
            target = page.locator("#manual-target-query")
            target.fill("TEST-AP-0051")
            target.press("Enter")
            expect(page.locator("#manual-target-select")).to_contain_text("보존 이력")
            expect(page.locator("#manual-target-select")).to_have_value(view.token("obs-ap\0"+last))
            page.get_by_role("button", name="발생 시각 전후 조회").click()
            expect(comparison).to_contain_text("사용률 98%")
            expect(comparison).to_contain_text("저장된 측정값 없음")
            page.locator("#nav [data-view=observations]").click()
            review = page.locator("[data-ap-review-mode=review]")
            expect(review).to_have_attribute("aria-pressed","true")
            expect(scope).to_have_value("WLC-1")
            search = page.locator("#obs-hub-query")
            search.fill(clients[1]["id"][:16])
            expect(page.locator("#obs-empty-result")).to_contain_text("일치하는 관측 항목이 없습니다")
            search.fill(clients[0]["id"][:16])
            expect(page.locator("#ap-search-notice")).to_contain_text("WLC-1")
            row = page.locator("table[data-column-schema=obs-ap] tbody tr")
            expect(row).to_have_count(1)
            expect(row).to_contain_text("단말 ID 일치")
            row.get_by_role("button",name=same_name,exact=True).click()
            record = page.locator("#v15-manual-hang-panel")
            expect(record.locator(":scope > summary")).to_have_text("현장 기록")
            expect(record).to_have_js_property("open", False)
            expect(page.locator(".ap-ssid-details")).to_have_js_property("open", False)
            expect(page.get_by_role("button", name="이 AP의 연결 단말 보기")).to_have_count(0)
            page.get_by_role("button", name="연결 단말·사용량", exact=True).click()
            evidence = page.locator(".ap-client-evidence")
            expect(evidence).to_contain_text(clients[0]["id"][:16])
            expect(evidence).not_to_contain_text(clients[1]["id"][:16])
            page.get_by_role("button", name="AP 요약으로 돌아가기").click()
            page.get_by_role("button", name="발생 시각 전후 조회", exact=True).click()
            expect(page.locator("#ap-manual-target-kind")).to_have_value("ap")
            expect(page.locator("#ap-manual-target-select")).to_have_value(view.token("obs-ap\0"+first))
            page.get_by_role("button", name="AP 요약으로 돌아가기",exact=True).click()
            expect(page.locator(".ap-detail-heading")).to_contain_text(same_name)
            # Opening the disclosure or adding a timestamped report is a
            # local action. It must never approve a single-AP investigation.
            manager = devices.operations.v15.hang_investigations
            def old_report(ap, slot):
                return manager.register_manual_report(physical_ap_id=view.token(ap+":0"),
                    ap_name=same_name, owner_wlc_id=slot, symptom_type="join_fail")["incident_id"]
            legacy = old_report(first, "WLC-1")
            foreign = [old_report(first, "WLC-2"), old_report(other, "WLC-2"), old_report(last, "WLC-1")]
            record.locator(":scope > summary").click()
            expect(record).to_contain_text(legacy)
            for identifier in foreign:
                expect(record).not_to_contain_text(identifier)
            assert not manager.list_investigations()
            record.get_by_label("실제 신고 시각", exact=False).fill(
                datetime.fromtimestamp(at, kst).strftime("%Y-%m-%dT%H:%M"))
            expect(record.get_by_label("접수 경로")).to_have_value("voc")
            expect(record.get_by_role("option", name="사용자 신고")).to_have_count(1)
            expect(record).to_contain_text("장비에 추가로 접속하지 않습니다.")
            record.get_by_role("button", name="신고만 기록", exact=True).click()
            expect(record.get_by_role("button", name="이 AP의 단말 정보 추가 조회 승인", exact=True)).to_have_count(2)
            incident, = manager.list_incidents(physical_ap_id=view.token("obs-ap\0"+first))
            assert incident["physical_ap_id"] == view.token("obs-ap\0"+first)
            assert incident["first_report_utc"] == at and not manager.list_investigations()
            new_row = record.locator("li").filter(has_text=incident["incident_id"])
            expect(new_row).to_contain_text("통신 정지 의심 · 신고 접수")
            expect(new_row).not_to_contain_text("OPEN_MANUAL")
            expect(new_row).not_to_contain_text("comm_stall")
            old_row = record.locator("li").filter(has_text=legacy)
            old_row.get_by_role("button", name="이 AP의 단말 정보 추가 조회 승인", exact=True).click()
            expect(record).to_contain_text("단말 정보 추가 조회 대기 중")
            job, = manager.list_investigations()
            assert (job["incident_id"], job["owner_wlc_id"]) == (legacy, "WLC-1")
            def check_cancelled(dialog):
                assert "이 사건의 대기 중인 추가 조사도 취소됩니다." in dialog.message
                dialog.dismiss()
            page.once("dialog", check_cancelled)
            old_row.get_by_role("button", name="복구 확인 후 사건 종료", exact=True).click()
            assert manager.get_incident(legacy)["state"] == "OPEN_MANUAL"
            page.once("dialog", lambda dialog: dialog.accept())
            old_row.get_by_role("button", name="복구 확인 후 사건 종료", exact=True).click()
            expect(record).to_contain_text("복구를 확인하고 사건을 종료했습니다.")
            expect(old_row).to_contain_text("복구 확인 후 종료")
            assert manager.get_incident(legacy)["state"] == "RECOVERED_CONFIRMED"
            assert manager.list_investigations()[0]["state"] == "CANCELLED"
            assert all(manager.get_incident(i)["state"] == "OPEN_MANUAL"
                       for i in [incident["incident_id"], *foreign])
            page.keyboard.press("Escape")
            expect(search).to_have_value(clients[0]["id"][:16])
            search.fill("")
            expect(page.locator("#ap-search-notice")).to_be_hidden()
            expect(review).to_be_visible()
            expect(review).to_have_attribute("aria-pressed","true")
            assert not errors,errors
            page.close()
        assert not devices.monitor.requests
    view.store.close()


if __name__ == "__main__":
    with TemporaryDirectory() as tmp, sync_playwright() as pw, pw.chromium.launch(
            executable_path=os.environ.get("AWQM_TEST_CHROMIUM")) as browser:
        exercise_cards(Path(tmp)/"cards", browser)
        exercise_report_and_search(Path(tmp)/"search", browser)
    print("Desktop 3/4 WLC, one AP with two Radios, zero incidents, scoped report, 51/51 coverage, retained AP and scoped client ID PASS")
