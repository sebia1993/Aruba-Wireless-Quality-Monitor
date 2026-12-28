"""Browser proof for two incident sections, partial retrieval and retained AP search."""
from pathlib import Path
import os
from datetime import datetime, timedelta, timezone
from tempfile import TemporaryDirectory
from time import time
from types import SimpleNamespace
from unittest.mock import patch

from playwright.sync_api import expect, sync_playwright

from awqm.hang_investigation import HangInvestigationManager
from awqm.model import Radio
from tests.test_incident_workspace import synthetic_inventory
from tools.browser_device_validation import server
from tools.browser_validation import fixture_spki, login
from tools.ui3_incident_rf_filters import service_fixture
from tools.ui3_routes import open_secondary


def seed_rf(view, now):
    # Resolve after both history cutoffs. Revision 1 was reviewed before revision 2.
    ident = "site:02:00:00:00:00:02"
    ledger = view.incidents
    for offset, state in ((-600, "DETECTED"), (-360, "PERSISTENT"), (-60, "RESOLVED")):
        radio = Radio(ident+":0", ident, "TEST-AP-0002", "WLC-1", "5GHz", 44,
                      now+offset, 20 if state=="RESOLVED" else 90, 5, -94)
        with ledger.transaction() as db:
            case = ledger.observe(db, radio, "epoch", SimpleNamespace(status=state), 50)
        if offset == -600:
            with patch.object(ledger, "clock", return_value=now-540):
                ledger.review(case, 1, "fixture", "operator", "supported", "radio_evidence", "RF04")


def verify_background_index_interaction(page, panel, current):
    """A real pending response cannot displace an actively inspected case."""
    expect(panel.locator('[aria-busy="true"]')).to_have_count(0)
    current.focus()  # initiate background read with focus outside the index
    held=[]
    def delay_case(route):
        request=route.request
        source=(request.post_data_json or {}).get("source","") if request.method=="POST" else request.url
        if "/api/incidents/cases?" in source and not held:
            held.append(route)
        else:
            route.continue_()
    paths=("**/api/desktop/analysis","**/api/incidents/cases?*")
    for path in paths:page.route(path,delay_case)
    try:
        page.evaluate("void document.querySelector('#incident-index').reload({background:true})")
        expect(panel.locator('[aria-busy="true"]')).to_have_count(1)
        assert held,"actual incident request was not delayed"
        summary=panel.locator("tbody details > summary").first
        summary.click()
        compare=panel.get_by_role("button",name="전후 비교",exact=True)
        expect(compare).to_be_visible()
        compare.focus()
        expect(compare).to_be_focused()
        page.evaluate("window.__fixtureIncidentRow=document.querySelector('#incident-index tbody tr')")
        with page.expect_response(lambda res:"/api/incidents/cases?" in (
            (res.request.post_data_json or {}).get("source","") if res.request.method=="POST" else res.url)):
            held[0].continue_()
        expect(panel.locator('[aria-busy="true"]')).to_have_count(0)
        expect(compare).to_be_focused()
        assert page.evaluate("window.__fixtureIncidentRow===document.querySelector('#incident-index tbody tr')")
        expect(panel.locator("tbody details")).to_have_js_property("open",True)
        page.evaluate("delete window.__fixtureIncidentRow")
    finally:
        for path in paths:page.unroute(path,delay_case)


def exercise(page, now):
    errors = []
    page.on("pageerror",lambda exc:errors.append(type(exc).__name__))
    page.set_default_timeout(7000)
    with patch("awqm.incident_workspace._hang", side_effect=RuntimeError("fixture")):
        open_secondary(page, "incidents")
        current = page.locator("[data-inc-tab=current]")
        history = page.locator("[data-inc-tab=history]")
        expect(page.locator(".inc-tabs [role=tab]")).to_have_text(["미종결 기록","기간별 기록"])
        expect(current).to_have_attribute("aria-selected","true")
        tools = page.locator("#incident-investigation-tools")
        expect(tools).to_have_js_property("open",False)
        expect(page.locator("#incident-rf-filters")).to_be_hidden()
        expect(tools.locator("[data-inc-panel=common-cause]")).to_be_hidden()
        panel = page.locator("#incident-index")
        expect(panel).to_contain_text("AP 통신 정지 의심 기록 조회 불가")
        expect(panel).to_contain_text("신고 접수")
        expect(panel).not_to_contain_text("OPEN_MANUAL")
        expect(panel).not_to_contain_text("comm_stall")
        expect(panel).to_contain_text("전체 건수 미확인")
        expect(panel).to_contain_text("TEST-AP-0001")
        retry = panel.get_by_role("button",name="사건 다시 조회")
        retry.focus()
        expect(retry).to_be_focused()
    retry.press("Enter")
    expect(panel).not_to_contain_text("조회 불가")
    expect(panel).to_contain_text("신고만 1건")
    expect(panel).to_contain_text("영향 확인 0건")
    expect(panel).not_to_contain_text("private-test-note")
    stages=panel.get_by_role("group",name="현재 사건 처리 단계")
    expect(stages.get_by_role("button",name="현재 사건 1건")).to_be_visible()
    expect(stages.get_by_role("button",name="조치 필요 1건")).to_be_visible()
    expect(stages.get_by_role("button",name="조치 중 0건")).to_be_visible()
    stages.get_by_role("button",name="조치 중 0건").click()
    expect(panel).to_contain_text("조건에 맞는 사건 기록이 없습니다.")
    stages.get_by_role("button",name="조치 필요 1건").click()
    expect(panel.locator("tbody tr")).to_have_count(1)
    stages.get_by_role("button",name="현재 사건 1건").click()
    expect(panel.locator("tbody tr")).to_have_count(1)
    verify_background_index_interaction(page,panel,current)
    panel.get_by_role("button", name="전후 비교", exact=True).click()
    comparison = page.locator("#v15-comparison-panel")
    expect(comparison).to_contain_text("기준 시각과 가장 가까운 측정값")
    expect(comparison).to_contain_text("사용률 58%")
    comparison.get_by_role("button", name="이전 화면으로 돌아가기").click()
    advanced=panel.locator("#incident-index-advanced > summary")
    expect(advanced).to_have_text("상세 필터")
    expect(page.get_by_label("메모 있음",exact=True)).to_be_hidden()
    advanced.press("Enter")
    page.get_by_label("메모 있음",exact=True).check()
    expect(advanced).to_have_text("상세 필터 (1)")
    expect(panel).to_contain_text("관련 기록 1건")
    tools.locator("summary").first.press("Enter")
    expect(tools).to_have_js_property("open",True)
    page.locator("[data-inc-panel=common-cause]").click()
    expect(page.locator("#v15-common-cause-panel")).to_contain_text("개별 조사 대상 AP 1건")
    current.press("ArrowRight")
    expect(history).to_have_attribute("aria-selected","true")
    expect(history).to_be_focused()
    panel.locator('[data-case-kind="rf"]').click()
    end = panel.locator('input[type="datetime-local"]')
    expect(end).to_be_hidden()
    panel.locator("#incident-index-advanced > summary").press("Enter")
    rf = panel.locator("tbody tr").filter(has_text="TEST-AP-0002")
    for offset, verdict in ((-480, "근거 지지"), (-180, "근거 지지 · 이전 근거")):
        end.fill(datetime.fromtimestamp(now+offset, timezone(timedelta(hours=9))).strftime("%Y-%m-%dT%H:%M"))
        end.press("Tab")
        expect(rf.locator("td").nth(4)).to_have_text(verdict)
        expect(rf).not_to_contain_text("종료")
        expect(panel).to_contain_text("RF 서비스 영향 확인 0건")
    end.fill("")
    end.press("Tab")
    expect(rf).to_contain_text("종료")
    # I01: both selection and applied search stay local to their own tab.
    query = panel.get_by_role("searchbox")
    query.fill("TEST-AP-0002")
    query.press("Enter")
    expect(rf).to_be_visible()
    current.click()
    expect(panel.get_by_label("메모 있음",exact=True)).to_be_checked()
    expect(panel.locator('[data-case-kind="all"]')).to_have_attribute("aria-pressed","true")
    panel.locator('[data-case-kind="hang"]').click()
    expect(panel.locator('[data-case-kind="hang"]')).to_have_attribute("aria-pressed","true")
    expect(page.locator('[data-inc-panel="hang"]')).to_have_attribute("aria-pressed","false")
    history.click()
    expect(query).to_have_value("TEST-AP-0002")
    expect(panel.locator('[data-case-kind="rf"]')).to_have_attribute("aria-pressed","true")
    current.click()
    expect(query).to_have_value("")
    expect(panel.locator('[data-case-kind="hang"]')).to_have_attribute("aria-pressed","true")
    history.click()
    expect(tools).to_have_js_property("open",False)
    tools.locator("summary").first.press("Enter")
    page.locator("[data-inc-panel=manual]").click()
    target = page.locator("#manual-target-select")
    kind = page.locator("#manual-target-kind")
    kind.select_option("ap")
    expect(target.locator("option")).to_have_count(50)
    expect(target).to_contain_text("TEST-AP-0050")
    page.get_by_role("button",name="다음 대상").click()
    expect(target.locator("option").first).to_contain_text("TEST-AP-0051")
    find = page.locator("#manual-target-query")
    find.fill("TEST-AP-2000")
    find.press("Enter")
    expect(target.locator("option")).to_have_count(1)
    expect(target).to_contain_text("보존 이력")
    page.locator("#manual-run-btn").click()
    expect(page.locator("#manual-inv-result")).to_contain_text("TEST-AP-2000")
    expect(page.locator("#manual-inv-result")).to_contain_text("저장된 측정 기록")
    # The synthetic archive predates any saved policy. Keep the reading,
    # but never assert a grade from today's defaults in either host.
    expect(page.locator("#manual-inv-findings")).to_contain_text("당시 기준 미확인")
    expect(page.locator("#manual-inv-findings")).to_contain_text("사용률 58%")
    expect(page.locator("#manual-inv-findings")).not_to_contain_text("주의 기준 도달")
    expect(page.locator("#manual-target-direct")).to_have_count(0)
    expect(kind.locator("option[value=client]")).to_have_count(0)
    assert page.evaluate("document.documentElement.scrollWidth<=innerWidth+1")
    assert not errors, errors


def main():
    with TemporaryDirectory() as tmp, sync_playwright() as pw:
        root = Path(tmp)
        now = int(time())
        view = synthetic_inventory(root, now, 2000)
        seed_rf(view, now)
        manager = HangInvestigationManager(root,clock=lambda:now)
        manager.register_manual_report(physical_ap_id="site:02:00:00:00:00:01",
            ap_name="TEST-AP-0001",owner_wlc_id="WLC-1",note="private-test-note")
        with server(root) as (base,token,devices), pw.chromium.launch(executable_path=os.environ.get("AWQM_TEST_CHROMIUM")) as browser:
            devices.profiles.configure_shared("fixture","fixture-only",False,["192.0.2.1"])
            with patch.object(devices.operations.diagnostics,"view",return_value=view):
                page = browser.new_page(viewport={"width":1366,"height":768})
                page.goto(base+"#settings="+token)
                exercise(page, now)
            assert not devices.monitor.requests
        with service_fixture(root/"service",view) as (url,cert), pw.chromium.launch(executable_path=os.environ.get("AWQM_TEST_CHROMIUM"),
                args=["--ignore-certificate-errors-spki-list="+fixture_spki(cert)]) as browser:
            page = browser.new_page(viewport={"width":390,"height":844})
            login(page,url,"operator")
            expect(page.locator("body")).to_have_attribute("data-screen", "overview")
            exercise(page, now)
        view.store.close()
    print("Two incident tabs, partial source recovery, AP #51 and archived AP #2000 PASS (Desktop + HTTPS Service)")


if __name__ == "__main__":
    main()
