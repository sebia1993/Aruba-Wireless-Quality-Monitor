"""Desktop keyboard paths for a reported time with no incident, and searching all scoped APs."""
from datetime import datetime, timedelta, timezone
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from time import time
from types import SimpleNamespace
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

from playwright.sync_api import expect, sync_playwright

from awqm.ap_client_surge import SurgeSource
from awqm.desktop_client_cohort import DesktopInventoryIdentity
from awqm.diagnostic_view import DiagnosticView
from awqm.incidents import Incidents
from awqm.model import Radio
from awqm.regular_connections import RegularConnections
from awqm.rf_quality_policy import DEFAULT_RF_POLICY, save_rf_quality_policy
from awqm.storage import Store
from tests.test_incident_workspace import synthetic_inventory
from tools.overview_review_browser import open_review_overview
from tools.browser_device_validation import server


def capture(page, label):
    if path := os.environ.get("AWQM_UX_EVIDENCE"):
        page.screenshot(path=str(Path(path)/(label+".png")))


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
                              now, 88 if i == 0 and k == 0 else 21+i,
                              39 if i == 0 and k == 1 else 2, -94, 0 if k else 7, source="aos8-cli-unvalidated"))
    at = now//60*60-3600
    for offset in (-300, 0, 300):
        store.save_batch([Radio(row.radio_id,row.ap_id,row.ap_name,row.controller,row.band,
                                36 if i == 0 else 11,at+offset,0 if offset == 0 else 37+i,0,
                                -95,7,source="aos8-cli-unvalidated")
                          for i,row in enumerate(rows[:2]) if offset or i == 1])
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
                open_review_overview(page, base, token, 1)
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
                listing = page.locator('table[data-column-schema="obs-ap"]')
                expect(listing.locator("thead th:visible")).to_have_text(["AP명","확인 사유·상태","AP 연결 단말 수"])
                row = listing.locator("tbody tr")
                expect(row).to_have_count(1)
                reasons = row.locator(".ap-row-reasons")
                expect(reasons).to_contain_text("5GHz CH 44 · 사용률 88%")
                expect(reasons).to_contain_text("2.4GHz CH 6 · 간섭률 39%")
                grid = row.locator(".ap-reading-grid")
                expect(grid).to_be_hidden()
                capture(page,"ap-review")
                expect(reasons.locator("progress[value='88'][max='100']")).to_have_count(1)
                expect(reasons.locator("progress[value='39'][max='100']")).to_have_count(1)
                expand = row.get_by_role("button",name="대역별 수치", exact=True)
                expect(expand).to_be_in_viewport(ratio=1)
                button_box, first_box = expand.bounding_box(), first.bounding_box()
                assert abs(button_box["y"] - first_box["y"]) < 12, "Keep the expansion control at the top of the row"
                expand.click()
                expect(grid).to_be_visible()
                assert sorted(grid.locator("progress").evaluate_all("nodes=>nodes.map(n=>n.value)")) == [2,21,39,88]
                expect(grid.locator("progress[data-tone]")).to_have_count(0)
                values = grid.locator("span").all_text_contents()
                assert sorted(tuple(values[i:i+3]) for i in range(0,len(values),3)) == [
                    ("2.4GHz · ch6","21%","39%"), ("5GHz · ch44","88%","2%")],values
                grid.scroll_into_view_if_needed()
                capture(page,"ap-readings")
                page.locator(".ap-metadata-filters > summary").press("Enter")
                page.get_by_role("button",name="이 페이지 대역별 수치 접기").click()
                expect(grid).to_be_hidden()
                first.click()
                expect(page.locator("#detail")).to_contain_text("AP-201")
                expect(page.locator(".ap-summary-radio")).to_be_visible()
                expect(page.locator(".ap-summary-radio .rf-sample-time")).to_have_count(2)
                page.get_by_role("button", name="발생 시각 전후 조회",exact=True).click()
                page.locator("#ap-manual-report-at").fill(
                    datetime.fromtimestamp(at,timezone(timedelta(hours=9))).strftime("%Y-%m-%dT%H:%M"))
                page.locator("#ap-manual-run-btn").click()
                comparisons = page.locator("#ap-manual-report-comparison .report-radio-comparison")
                expect(comparisons).to_have_count(2)
                for band,channel,utilization,interference in (("5GHz","44","88%","2%"),("2.4GHz","6","21%","39%")):
                    group = comparisons.filter(has_text=band)
                    items = group.locator("tbody tr")
                    expect(items.locator("td:first-child strong")).to_have_text(["발생 전","발생 시각","발생 후","최근 측정"])
                    expect(items.nth(3).locator("td").nth(1)).to_have_text(channel)
                    expect(items.nth(3).locator("td").nth(2)).to_have_text(utilization)
                    expect(items.nth(3).locator("td").nth(3)).to_have_text(interference)
                    expect(items.nth(3).locator("td").nth(5)).to_have_text("7대" if band=="5GHz" else "0대")
                    if band == "5GHz":
                        expect(items.nth(1)).to_contain_text("해당 시각 측정 기록 없음")
                        expect(items.nth(1).locator("progress")).to_have_count(0)
                        expect(items.nth(0).locator("td").nth(1)).to_have_text("36")
                    else:
                        expect(items.nth(1).locator("td").nth(2)).to_have_text("0%")
                        expect(items.nth(1).locator('progress[value="0"]')).to_have_count(2)
                    expect(items.nth(3)).to_contain_text("비교용")
                    bars = items.nth(3).locator("progress")
                    expect(bars).to_have_count(2)
                    assert bars.evaluate_all("""bars => bars.every(b => b.max===100 &&
                        b.getAttribute("aria-hidden")==="true" && !b.dataset.tone &&
                        b.parentElement.textContent===b.value+"%")""")
                handle = page.locator("#operator-drawer-resize")
                for key, width in ((None,420), ("Home",340), ("End",680)):
                    if key:
                        handle.press(key)
                    expect(handle).to_have_attribute("aria-valuenow",str(width))
                    sizes = comparisons.locator(".table-wrap").evaluate_all("""wraps => wraps.map(n=>[
                        n.clientWidth,n.scrollWidth,[...n.querySelectorAll("tbody td")].filter(c=>
                            c.scrollWidth>c.clientWidth+1 || c.scrollHeight>c.clientHeight+1).length
                    ])""")
                    assert len(sizes)==2 and all(0<w and scroll<=w+1 and not clipped
                                                for w,scroll,clipped in sizes), (width,sizes)
                    if width == 420:
                        capture(page,"ap-comparison")
                page.keyboard.press("Escape")
                expect(first).to_be_focused()
                page.locator("[data-ap-review-mode=all]").click()
                expect(row).to_have_count(12)
                page.get_by_role("button",name="이 페이지 대역별 수치 모두 보기").click()
                expect(listing.locator(".ap-reading-grid:visible")).to_have_count(12)
                page.close()
            assert not devices.monitor.requests
    finally:
        store.close()


def exercise_connection_history(root, browser):
    """Verify both a matched Radio and a connection-only AP over actual inventory transitions."""
    now = int(time())
    view = synthetic_inventory(root, now, 2)
    tracker = RegularConnections(view.store,"site")
    host,slot = "192.0.2.1","WLC-1"
    worker = SimpleNamespace(instance_id="one",generation=1,session=object(),blocked=False,
                             maintenance_requested=False,schedule=SimpleNamespace(paused=False))
    try:
        for i,state in enumerate(("Up","Down","Up","Down")):
            at = now-180+i*60
            entries = tuple(dict(name=name,mac="02:00:00:00:00:"+suffix,status=state,
                                 model="535",switch_ip=host)
                            for name,suffix in (("TEST-AP-0001","01"),("INVENTORY-ONLY","a1")))
            receipt = DesktopInventoryIdentity((slot,host,"one",1),1,str(i),SurgeSource(at,entries,{}))
            tracker.accept(slot,receipt,"fixture",60)
            tracker.tick({slot:worker},at)
        view.publish({"registered_controllers":[slot]}, [("site:02:00:00:00:00:01:0", now-5)],
                     regular_connections=tracker.snapshot)
        with server(root) as (base,token,devices):
            devices.profiles.configure_shared("fixture","fixture-only",False,[host])
            with patch.object(devices.operations.diagnostics,"view",return_value=view):
                page = browser.new_page(viewport={"width":1366,"height":768})
                page.set_default_timeout(5000)
                page.goto(base+"#settings="+token)
                page.locator("#nav [data-view=observations]").click()
                listing=page.locator('table[data-column-schema="obs-ap"] tbody')
                missing=listing.get_by_role("row").filter(has_text="INVENTORY-ONLY")
                expect(missing).to_contain_text("AP 연결 끊김")
                expect(missing).to_contain_text("24시간 2회")
                expect(missing).to_contain_text("미측정")
                search=page.locator("#obs-hub-query")
                search.fill("INVENTORY-ONLY")
                expect(listing.get_by_role("row")).to_have_count(1)
                link=missing.get_by_role("button",name="INVENTORY-ONLY",exact=True)
                link.click()
                history=page.locator("#detailBody #availability-detail")
                expect(history).to_contain_text("최근 24시간 끊김 2회")
                expect(history).to_contain_text("일부 기록만 확인됨")
                expect(history.locator("tbody tr td:last-child")).to_have_text(["연결 끊김","재연결","연결 끊김"])
                expect(history.get_by_role("button",name="닫기")).to_have_count(0)
                capture(page,"ap-connection-only")
                page.locator("#close").click()
                expect(link).to_be_focused()
                expect(search).to_have_value("INVENTORY-ONLY")
                search.fill("")
                listing.get_by_role("button",name="TEST-AP-0001",exact=True).click()
                expect(page.locator(".ap-incident-summary")).to_contain_text("최근 24시간 끊김 2회")
                page.get_by_role("button",name="장애 이력·조치",exact=True).click()
                expect(history).to_contain_text("최근 24시간 끊김 2회")
                expect(history).to_contain_text("TEST-AP-0001")
                page.close()
            assert not devices.monitor.requests
    finally:
        view.store.close()


def exercise_report_and_search(root, browser):
    """No incident, two WLCs and lookalike names. Only the scoped observations may appear."""
    now = int(time())
    at = now//60*60 - 86400
    kst = timezone(timedelta(hours=9))
    view = synthetic_inventory(root, now, 51)
    save_rf_quality_policy(root,DEFAULT_RF_POLICY,actor="fixture",now=at-3600)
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
            expect(page.locator(".ap-investigation-progress")).to_contain_text(
                "WLC-1 · 조회 완료 · Radio 51개 · 측정값 확인 2개 · 측정 기록 없음 49개")
            page.unroute("**/api/desktop/analysis", fail_last_once)
            assert batches == ["1", "2", "2"], batches
            expect(result.locator("[data-history-filter=review]")).to_have_text("확인 필요 1대")
            expect(result.locator("[data-history-filter=normal]")).to_have_text("정상 1대")
            expect(result.locator("[data-history-filter=unknown]")).to_have_text("판단 불가 49대")
            expect(result.locator("[data-history-filter=all]")).to_have_text("전체 AP 51대")
            expect(result).not_to_contain_text("+09:00")
            expect(comparison.locator("[data-history-ap]")).to_have_count(1)
            expect(comparison).to_contain_text("사용률 98%")
            expect(comparison.locator(".history-reading time").first).to_contain_text(
                datetime.fromtimestamp(at-300,kst).strftime("%H:%M"))
            result.locator("[data-history-filter=all]").click()
            expect(comparison.locator("tbody tr")).to_have_count(50)
            result.get_by_role("button",name="다음 결과").click()
            expect(comparison.locator("tbody tr")).to_have_count(1)
            result.get_by_role("button",name="이전 결과").click()
            expect(comparison).to_contain_text("측정 기록 없음")
            page.locator(".ap-investigation-progress").evaluate(
                "node=>window.scrollBy(0,node.getBoundingClientRect().top-72)")
            capture(page,"ap-51-radios")
            result.locator("summary").filter(has_text="조회 결과 저장").click()
            for ext in ("csv", "html"):
                with page.expect_download() as download:
                    result.locator(f"[data-manual-export={ext}]").click()
                contents = download.value.path().read_text(encoding="utf-8-sig")
                assert "TEST-AP-0051" in contents and same_name in contents

            expect(comparison).to_contain_text("사용률 98%")
            expect(comparison).to_contain_text("사용률 42%")
            expect(comparison).not_to_contain_text("사용률 99%")
            expect(comparison.get_by_role("row").filter(has_text=same_name)).to_have_count(1)
            # A same-named AP on another WLC must not be used on drill-down.
            comparison.get_by_role("button", name=same_name, exact=True).click()
            inline = comparison.locator("#manual-history-detail")
            expect(inline).to_contain_text("32%")
            expect(inline).to_contain_text("42%")
            expect(inline).to_contain_text("해당 시각 측정 기록 없음")
            expect(inline).not_to_contain_text("99%")
            ap_link = inline.get_by_role("button", name="AP 상세 보기", exact=True)
            ap_link.scroll_into_view_if_needed()
            before = ap_link.evaluate("n=>n.getBoundingClientRect().top")
            ap_link.click()
            expect(page.locator("#ap-manual-report-at")).to_have_value(report.input_value())
            detail = page.locator("#ap-manual-report-comparison")
            expect(detail.get_by_role("row").filter(has_text="발생 전")).to_contain_text("32%")
            expect(detail.get_by_role("row").filter(has_text="발생 시각")).to_contain_text("해당 시각 측정 기록 없음")
            expect(detail.get_by_role("row").filter(has_text="발생 후")).to_contain_text("42%")
            expect(detail.get_by_role("row").filter(has_text="최근 측정")).to_have_count(1)
            expect(detail).not_to_contain_text("99%")
            page.keyboard.press("Escape")
            expect(ap_link).to_be_focused()
            assert abs(ap_link.evaluate("n=>n.getBoundingClientRect().top")-before) < 2
            expect(comparison).to_contain_text("사용률 98%")
            # A retained AP outside the first 50 remains directly searchable.
            page.locator("#manual-target-kind").select_option("ap")
            target = page.locator("#manual-target-query")
            target.fill("TEST-AP-0051")
            target.press("Enter")
            expect(page.locator("#manual-target-select")).to_contain_text("보존 이력")
            expect(page.locator("#manual-target-select")).to_have_value(view.token("obs-ap\0"+last))
            page.get_by_role("button", name="발생 시각 전후 조회").click()
            expect(comparison.get_by_role("row").filter(has_text="발생 전")).to_contain_text("98%")
            expect(comparison).to_contain_text("해당 시각 측정 기록 없음")
            page.locator("#nav [data-view=observations]").click()
            review = page.locator("[data-ap-review-mode=review]")
            expect(review).to_have_attribute("aria-pressed","true")
            expect(scope).to_have_value("WLC-1")
            search = page.locator("#obs-hub-query")
            search.fill(clients[1]["id"][:16])
            expect(page.locator("#obs-empty-result")).to_contain_text("일치하는 관측 항목이 없습니다")
            search.fill(clients[0]["id"][:16])
            expect(page.locator("#ap-search-notice")).to_contain_text("WLC-1")
            expect(page.locator("#ap-search-notice")).to_contain_text("목록 필터를 잠시 해제")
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
            # A small target set hides paging controls. Membership uncertainty
            # must still be visible next to the disabled query button.
            def unresolved(route):
                source = urlsplit(route.request.post_data_json["source"])
                if source.path == "/api/incidents/targets":
                    response = route.fetch()
                    data = response.json()
                    data["observation_scope"] = {"history_basis":"membership_unconfirmed"}
                    route.fulfill(response=response,json=data)
                    return
                route.continue_()
            page.route("**/api/desktop/analysis", unresolved)
            page.locator("#ap-time-search").click()
            expect(page.locator("#manual-run-btn")).to_be_disabled()
            expect(page.locator("#manual-run-btn + [role=status]")).to_contain_text("당시 WLC 소속")
            expect(page.locator("#manual-run-btn + [role=status]")).to_be_visible()
            assert not errors,errors
            page.close()
        assert not devices.monitor.requests
    view.store.close()


if __name__ == "__main__":
    with TemporaryDirectory() as tmp, sync_playwright() as pw, pw.chromium.launch(
            executable_path=os.environ.get("AWQM_TEST_CHROMIUM")) as browser:
        exercise_cards(Path(tmp)/"cards", browser)
        exercise_report_and_search(Path(tmp)/"search", browser)
        exercise_connection_history(Path(tmp)/"connection", browser)
    print("Desktop 3/4 WLC, paired Radios, 51/51 query with retry, scoped comparison, search and connection history PASS")
