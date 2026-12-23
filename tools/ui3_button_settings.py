"""Exercise settings shortcuts with synthetic Desktop and authenticated Service."""
from pathlib import Path
import os
from tempfile import TemporaryDirectory
from playwright.sync_api import expect, sync_playwright
from tools.browser_device_validation import server
from tools.browser_validation import fixture_spki, login
from tools.ui3_incident_rf_filters import service_fixture
from tools.ui3_wlc_scope_tabs import synthetic_view

LABELS = ["장비 관리","모니터링","화면 설정","장애 감시","백업·복원","데이터 관리","프로그램","고급 설정"]

def exercise(page):
    page.locator('#nav [data-view="settings"]').click()
    menu=page.get_by_role("navigation",name="설정 바로가기",exact=True)
    expect(menu.get_by_role("button")).to_have_text(LABELS)
    expect(page.locator("#settings-tabs")).to_be_hidden()
    for label in LABELS:
        button=menu.get_by_role("button",name=label,exact=True)
        button.focus()
        page.keyboard.press("Enter")
        expect(menu).to_be_hidden()
        if label == "화면 설정":
            expect(page.locator("#operator-display-settings")).to_have_attribute("open","")
            theme=page.locator("#v15-display-theme")
            light=theme.locator('[data-setting-value="light"]')
            light.focus()
            page.keyboard.press("Space")
            expect(light).to_have_attribute("aria-pressed","true")
            count=page.locator('#v15-display-ap-size [data-setting-value="100"]')
            count.click()
            expect(count).to_have_attribute("aria-pressed","true")
        if label == "모니터링":
            manual=page.locator("#settings-manual-cadence")
            expect(manual).not_to_have_attribute("open","")
            summary=manual.locator(":scope > summary")
            summary.focus()
            page.keyboard.press("Enter")
            expect(manual).to_have_attribute("open","")
        if label == "장애 감시":
            expect(page.locator("#v15-hang-advanced-details")).to_have_attribute("open","")
        if label == "프로그램":
            expect(page.locator("#content")).to_contain_text("현재 AWQM 버전")
        if label == "고급 설정":
            advanced=page.get_by_role("navigation",name="고급 설정 바로가기",exact=True)
            expect(advanced.get_by_role("button")).to_have_text([
                "제어 전용 계정","수집 정책·명령","장비별 보호·점검","RF·장애 판정 기준","수집 진단 보기"])
            expect(page.locator("#settings-tabs")).to_be_hidden()
            expect(page.locator("#v15-control-account-slot")).to_have_count(0)
            advanced.get_by_role("button",name="RF·장애 판정 기준").press("Enter")
            expect(page.locator("#operator-reference-thresholds")).to_be_focused()
        page.get_by_role("button",name="설정으로 돌아가기").click()
        expect(menu).to_be_visible()
        expect(menu.get_by_role("button").first).to_be_focused()

def desktop_exercise(page):
    """The approved Desktop entry is a direct three-tab layout, not the old hub."""
    page.locator('#nav [data-view="settings"]').click()
    tabs=page.get_by_role("tablist",name="환경 설정 분류")
    expect(tabs.get_by_role("tab")).to_have_text(["장비 및 계정","수집 및 알림","데이터 관리"])
    expect(page.get_by_role("navigation",name="설정 바로가기",exact=True)).to_have_count(0)
    expect(tabs.get_by_role("tab",name="장비 및 계정")).to_have_attribute("aria-selected","true")
    from tools.ui3_routes import open_display_options
    open_display_options(page)
    light=page.locator("#v15-display-theme [data-setting-value=light]")
    light.focus()
    page.keyboard.press("Space")
    expect(light).to_have_attribute("aria-pressed","true")
    count=page.locator('#v15-display-ap-size [data-setting-value="100"]')
    count.click()
    expect(count).to_have_attribute("aria-pressed","true")
    page.locator("#operator-display-settings > summary").click()
    page.locator("#settings-control-account > summary").press("Enter")
    expect(page.locator("#v15-control-account-slot")).to_be_visible()
    page.locator("#settings-control-account > summary").press("Enter")
    tabs.get_by_role("tab",name="수집 및 알림").press("Enter")
    manual=page.locator("#settings-manual-cadence")
    expect(manual).not_to_have_attribute("open","")
    manual.locator(":scope > summary").press("Enter")
    expect(manual).to_have_attribute("open","")
    page.locator("#v15-hang-advanced-details > summary").press("Enter")
    expect(page.locator("#v15-hang-advanced-details")).to_have_attribute("open","")
    page.locator("#settings-collection-quality > summary").press("Enter")
    expect(page.locator("#operator-reference-thresholds")).to_be_visible()
    tabs.get_by_role("tab",name="데이터 관리").press("Enter")
    expect(page.locator("#settings-backup-primary")).not_to_have_attribute("open","")
    expect(page.locator("#content [data-open-offline-analysis]")).to_have_count(1)
    from tools.ui3_routes import expand_settings_backup
    expand_settings_backup(page)
    expect(page.locator("#operator-unified-settings-bundle")).to_be_visible()
    expect(page.locator("#awqm-settings-version")).to_contain_text("현재 AWQM 버전")
    tabs.get_by_role("tab",name="장비 및 계정").press("Enter")
    expect(tabs.get_by_role("tab",name="장비 및 계정")).to_have_attribute("aria-selected","true")
    expect(tabs.get_by_role("tab")).to_have_count(3)

def main():
    with TemporaryDirectory() as tmp,sync_playwright() as pw:
        root=Path(tmp)
        view=synthetic_view(root/"records")
        browser=os.getenv("AWQM_CHROMIUM")
        with server(root/"desktop") as (base,token,devices), pw.chromium.launch(executable_path=browser) as br:
            p=br.new_page(viewport={"width":390,"height":840})
            p.goto(base+"#settings="+token)
            desktop_exercise(p)
            p.goto(base.rstrip("/")+"/devices#settings="+token)
            expect(p.locator("#settings-tabs")).to_be_visible()
            expect(p.locator('[data-settings-tab="devices"]')).to_have_attribute("aria-selected","true")
            assert not devices.monitor.requests
        with service_fixture(root/"service",view) as (base,cert), pw.chromium.launch(executable_path=browser,args=[
            "--ignore-certificate-errors-spki-list="+fixture_spki(cert)]) as br:
            p=br.new_page()
            login(p,base,"operator")
            exercise(p)
    print("PASS: direct Desktop tabs and unchanged Service hub; keyboard routes and return")

if __name__=="__main__":
    main()
