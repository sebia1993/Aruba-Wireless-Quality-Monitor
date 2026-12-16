"""Browser proof for two incident sections, partial retrieval and retained AP search."""
from pathlib import Path
from tempfile import TemporaryDirectory
from time import time
from unittest.mock import patch

from playwright.sync_api import expect, sync_playwright

from awqm.hang_investigation import HangInvestigationManager
from tests.test_incident_workspace import synthetic_inventory
from tools.browser_device_validation import server
from tools.browser_validation import fixture_spki, login
from tools.ui3_incident_rf_filters import service_fixture
from tools.ui3_routes import open_secondary


def exercise(page):
    errors = []
    page.on("pageerror",lambda exc:errors.append(type(exc).__name__))
    page.set_default_timeout(7000)
    with patch("awqm.incident_workspace._hang", side_effect=RuntimeError("fixture")):
        open_secondary(page, "incidents")
        current = page.locator("[data-inc-tab=current]")
        history = page.locator("[data-inc-tab=history]")
        expect(page.locator(".inc-tabs [role=tab]")).to_have_text(["현재 장애","지난 장애 · 이력 조사"])
        expect(current).to_have_attribute("aria-selected","true")
        panel = page.locator("#incident-index")
        expect(panel).to_contain_text("AP Hang 조회 불가")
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
    panel.locator("summary").first.click()
    panel.get_by_role("button", name="전후 비교", exact=True).click()
    comparison = page.locator("#v15-comparison-panel")
    expect(comparison).to_contain_text("기준 시각 T 근접 관측")
    expect(comparison).to_contain_text("사용률 58%")
    comparison.get_by_role("button", name="이전 화면으로 돌아가기").click()
    page.get_by_label("메모 있음",exact=True).check()
    expect(panel).to_contain_text("관련 기록 1건")
    page.locator("[data-inc-panel=common-cause]").click()
    expect(page.locator("#v15-common-cause-panel")).to_contain_text("개별 조사 대상 AP 1건")
    current.press("ArrowRight")
    expect(history).to_have_attribute("aria-selected","true")
    expect(history).to_be_focused()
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
    expect(page.locator("#manual-inv-result")).to_contain_text("저장 표본")
    expect(page.locator("#manual-target-direct")).to_have_count(0)
    expect(kind.locator("option[value=client]")).to_have_count(0)
    assert page.evaluate("document.documentElement.scrollWidth<=innerWidth+1")
    assert not errors, errors


def main():
    with TemporaryDirectory() as tmp, sync_playwright() as pw:
        root = Path(tmp)
        now = int(time())
        view = synthetic_inventory(root, now, 2000)
        manager = HangInvestigationManager(root,clock=lambda:now)
        manager.register_manual_report(physical_ap_id="site:02:00:00:00:00:01",
            ap_name="TEST-AP-0001",owner_wlc_id="WLC-1",note="private-test-note")
        with server(root) as (base,token,devices), pw.chromium.launch() as browser:
            devices.profiles.configure_shared("fixture","fixture-only",False,["192.0.2.1"])
            with patch.object(devices.operations.diagnostics,"view",return_value=view):
                page = browser.new_page(viewport={"width":1366,"height":768})
                page.goto(base+"#settings="+token)
                exercise(page)
            assert not devices.monitor.requests
        with service_fixture(root/"service",view) as (url,cert), pw.chromium.launch(
                args=["--ignore-certificate-errors-spki-list="+fixture_spki(cert)]) as browser:
            page = browser.new_page(viewport={"width":390,"height":844})
            login(page,url,"operator")
            exercise(page)
        view.store.close()
    print("Two incident tabs, partial source recovery, AP #51 and archived AP #2000 PASS (Desktop + HTTPS Service)")


if __name__ == "__main__":
    main()
