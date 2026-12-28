"""Exercise settings shortcuts with synthetic Desktop and authenticated Service."""
from pathlib import Path
import os
from tempfile import TemporaryDirectory
from playwright.sync_api import expect, sync_playwright
from tools.browser_device_validation import server
from tools.browser_validation import fixture_spki, login
from tools.ui3_incident_rf_filters import service_fixture
from tools.ui3_wlc_scope_tabs import synthetic_view

from tools.ui3_routes import SETTINGS_LABELS, open_settings_category, expand_settings_backup


def exercise(page, role):
    page.set_default_timeout(7000)
    desktop = role == "desktop"
    writable = role in ("desktop","admin")
    compact = page.viewport_size["width"] <= 700
    errors = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    entry=page.locator("#nav [data-view=settings]")
    if compact and not entry.is_visible():
        page.locator("#menu-toggle").press("Enter")
    expect(entry).to_be_visible()
    expect(entry).to_be_enabled()
    entry.press("Enter")
    tabs = page.locator("#settings-tabs")
    toggle = page.locator("#settings-menu-toggle")
    if compact:
        expect(tabs).to_be_hidden()
        toggle.press("Enter")
    expect(tabs.get_by_role("tab")).to_have_text(SETTINGS_LABELS)
    expect(tabs.get_by_role("tab").first).to_have_attribute("aria-selected", "true")
    expect(page.locator("#header-collection-action")).to_have_count(0)
    expect(page.locator("#overview-tools")).to_be_hidden()
    if writable:
        expect(page.locator("#settings-open-overview")).to_be_visible()
    else:
        expect(page.locator("#settings-open-overview")).to_have_count(0)
    if compact:
        page.keyboard.press("Escape")
        expect(toggle).to_be_focused()
        expect(tabs).to_be_hidden()
    else:
        tabs.get_by_role("tab").first.press("ArrowDown")
        expect(tabs.get_by_role("tab").nth(1)).to_be_focused()
        page.keyboard.press("Home")
    if desktop:
        # Device-specific actions stay hidden until the initial roster arrives.
        # Pressing Enter on a hidden summary would reopen the compact menu.
        expect(page.locator("#test-results tr[data-id]")).to_have_count(1,timeout=15000)
    if writable:
        account = page.locator("#settings-control-account")
        expect(account.locator(":scope > summary")).to_be_visible()
        expect(account).to_have_js_property("open",False)
        account.locator(":scope > summary").press("Enter")
        expect(account).to_have_js_property("open",True)
        expect(account.locator("#v15-control-account-slot")).to_be_visible()
        account.locator(":scope > summary").press("Enter")
        expect(account).to_have_js_property("open",False)
    else:
        expect(page.locator("#settings-control-account")).to_have_count(0)
    if not desktop:
        expect(page.locator("#hosts,#username,#password")).to_have_count(0)
        expect(page.locator("#content")).to_contain_text("Windows 서비스 호스트")
    for key, label in zip(["collection","quality","data","display"],SETTINGS_LABELS[1:]):
        open_settings_category(page,label)
        if compact:
            expect(toggle).to_be_focused()
            expect(tabs).to_be_hidden()
        expect(page.locator("#workspace-panels")).to_have_attribute("aria-labelledby", "settings-tab-"+key)
        if key=="collection":
            manual=page.locator("#settings-manual-cadence")
            expect(manual).to_be_visible()
            expect(manual).to_have_js_property("open",False)
            manual.locator(":scope > summary").press("Enter")
            interval = page.get_by_label("업무 주기",exact=True)
            expect(interval).to_have_value("60")
            if writable:
                expect(interval).to_be_editable()
            else:
                expect(interval).to_be_disabled()
            expect(page.locator("#interval,#alerts-enabled:visible,#v15-hang-advanced-details")).to_have_count(0)
        if key=="quality":
            expect(page.locator("#availability-settings,#ap-watch-conditions,#settings-watch-link")).to_have_count(0)
            for selector in ("#settings-collection-quality","#v15-hang-advanced-details"):
                panel=page.locator(selector)
                expect(panel).to_be_visible()
                expect(panel).to_have_js_property("open",False)
                panel.locator(":scope > summary").press("Enter")
                expect(panel).to_have_attribute("open","")
            expect(page.locator("#operator-reference-thresholds")).to_have_count(0)
            if desktop:
                expect(page.locator("#alerts-enabled")).to_be_visible()
        if key=="data":
            expect(page.locator("#settings-backup-primary")).not_to_have_attribute("open","")
            expect(page.locator("#settings-observation-backup")).not_to_have_attribute("open","")
            expect(expand_settings_backup(page)).to_be_visible()
            expect(page.locator("#content [data-open-offline-analysis]")).to_have_count(int(desktop))
        if key=="display":
            expect(page.locator("#operator-display-settings")).to_have_attribute("open","")
            light=page.locator('#v15-display-theme [data-setting-value="light"]')
            expect(light).to_be_visible()
            expect(light).to_be_enabled()
            light.press("Space")
            expect(light).to_have_attribute("aria-pressed","true")
            count=page.locator('#v15-display-ap-size [data-setting-value="100"]')
            count.click()
            expect(count).to_have_attribute("aria-pressed","true")
            expect(page.locator("#awqm-settings-version")).to_contain_text("현재 AWQM 버전")
            expect(page.locator("#v15-quality-policy-panel")).to_have_count(0)
        assert page.evaluate("document.documentElement.scrollWidth<=innerWidth+1"),(role,key)
    page.go_back()
    expect(page.locator("#settings-tab-data")).to_have_attribute("aria-selected","true")
    page.go_forward()
    expect(page.locator("#settings-tab-display")).to_have_attribute("aria-selected","true")
    if writable:
        page.locator("#settings-open-overview").click()
    else:
        page.locator("#nav [data-view=overview]").click()
    expect(page.locator("[data-focus-key=overview-collection]")).to_be_visible()
    if not desktop:
        from tools.ui3_routes import open_service_control
        open_service_control(page)
        expect(page.locator("#settings-menu")).to_be_hidden()
        expect(page.get_by_role("button",name="수집 보호·점검 상태 조회")).to_have_count(int(writable))
    assert not errors, errors


def main():
    with TemporaryDirectory() as tmp,sync_playwright() as pw:
        root=Path(tmp)
        view=synthetic_view(root/"records")
        browser=os.getenv("AWQM_CHROMIUM")
        with server(root/"desktop") as (base,token,devices), pw.chromium.launch(executable_path=browser) as br:
            devices.dispatch({"action":"configure","username":"fixture","password":"fixture-only-password",
                              "hosts":["192.0.2.10"],"remember":False})
            p=br.new_page(viewport={"width":390,"height":840},has_touch=True)
            p.goto(base+"#settings="+token)
            exercise(p,"desktop")
            p.goto(base.rstrip("/")+"/devices#settings="+token)
            expect(p.locator("#settings-menu-toggle")).to_be_visible()
            expect(p.locator('[data-settings-tab="devices"]')).to_have_attribute("aria-selected","true")
            assert not devices.monitor.requests
        with service_fixture(root/"service",view) as (base,cert), pw.chromium.launch(executable_path=browser,args=[
            "--ignore-certificate-errors-spki-list="+fixture_spki(cert)]) as br:
            for role in ("operator","admin"):
                p=br.new_page()
                login(p,base,role)
                exercise(p,role)
                p.close()
    print("PASS: shared Desktop/Service menu, roles, keyboard, mobile disclosure and return")

if __name__=="__main__":
    main()
