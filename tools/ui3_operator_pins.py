"""Exercise per-account AP pin persistence in real Chromium over local fixture routes."""
from tools.ui3_routes import open_ap_mode, expand_ap_secondary, expand_ap_filters
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from playwright.sync_api import expect, sync_playwright

from awqm.user_interests import UserInterests
from tools.browser_device_validation import server
from tools.browser_validation import fixture_spki, login
from tools.ui3_incident_rf_filters import sample_view, service_fixture


def add_from_list(page):
    page.set_default_timeout(6000)
    page.locator("#nav [data-view=observations]").click()
    open_ap_mode(page, "ap")
    rows = page.locator('table[data-column-schema="obs-ap"] tbody tr')
    row = rows.filter(has_text="DEMO-RF-1")
    pin = row.locator(".operator-ap-pin")
    expect(pin).to_have_attribute("aria-pressed", "false")
    expect(rows.first).not_to_contain_text("DEMO-RF-1")
    pin.click()
    expect(pin).to_have_attribute("aria-pressed", "true")
    expect(rows.first).to_contain_text("DEMO-RF-1")
    expand_ap_filters(page)
    page.locator('#obs-hub [data-radio-quick="attention"]').click()
    expect(rows.first).to_be_visible()
    expect(row).to_have_count(0)
    expand_ap_filters(page)
    page.locator('#obs-hub [data-radio-quick=""]').click()
    expect(rows.first).to_contain_text("DEMO-RF-1")
    expand_ap_secondary(page)
    page.locator("#ap-interest-menu > summary").click()
    panel = page.locator("#operator-ap-pins")
    expect(panel).to_contain_text("DEMO-RF-1")
    return panel


def reopen_then_remove(page):
    if not page.locator("#ap-interest-menu").is_visible():
        page.locator("#nav [data-view=observations]").click()
    if not page.locator("#ap-interest-menu").evaluate("n=>n.open"):
        expand_ap_secondary(page)
        page.locator("#ap-interest-menu > summary").click()
    panel = page.locator("#operator-ap-pins")
    expect(panel).to_contain_text("DEMO-RF-1")
    panel.get_by_role("button",name="DEMO-RF-1",exact=True).click()
    panel_detail = page.locator("#detailBody")
    expect(panel_detail).to_contain_text("물리 AP")
    pin = panel_detail.locator(".operator-ap-pin")
    expect(pin).to_have_attribute("aria-pressed","true")
    pin.click()
    expect(panel).to_have_count(0)
    undo=page.get_by_role("button",name="AP 고정 해제 실행 취소")
    expect(undo).to_be_visible()
    undo.click()
    expect(panel).to_contain_text("DEMO-RF-1")
    expect(pin).to_have_attribute("aria-pressed","true")
    expect(page.locator("#notice")).to_contain_text("고정을 되돌렸습니다")
    pin.click()
    expect(panel).to_have_count(0)
    expect(undo).to_be_visible()
    expect(undo).to_have_count(0,timeout=6000)


def verify(playwright, root):
    view = sample_view(root / "records")
    with server(root / "desktop") as (base, token, devices), playwright.chromium.launch() as browser:
        devices.dispatch(dict(action="configure", username="fixture", password="fixture-only",
                              remember=False, hosts=["192.0.2.1"]))
        with patch.object(devices.operations.diagnostics, "view", return_value=view):
            page = browser.new_page(viewport={"width":1366,"height":768})
            page.goto(base + "#settings=" + token)
            add_from_list(page)
            page.reload()
            reopen_then_remove(page)
            assert not devices.monitor.requests
    interests = UserInterests(root / "interests.db")
    with service_fixture(root / "service", view, interests=interests) as (url,cert):
        with playwright.chromium.launch(args=["--ignore-certificate-errors-spki-list=" + fixture_spki(cert)]) as browser:
            operator=browser.new_page(viewport={"width":1366,"height":768})
            login(operator,url,"operator")
            add_from_list(operator)
            admin=browser.new_page()
            login(admin,url,"admin")
            expect(admin.locator("#content .ui-kpi").first).to_be_visible()
            assert not interests.list("fixture-admin",view)["rows"]
            assert len(interests.list("fixture-operator",view)["rows"]) == 1
            admin.locator("#nav [data-view=observations]").click()
            expand_ap_secondary(admin)
            admin.locator("#ap-interest-menu > summary").click()
            expect(admin.locator("#operator-ap-pins")).to_have_count(0)
            reopen_then_remove(operator)
            operator.keyboard.press("Escape")
            add_from_list(operator)
            # Persisted but currently unresolved APs still have an explicit unpin path.
            with view.lock:
                view.rows=[]
                view.ap_index.clear()
            operator.reload()
            operator.locator("#nav [data-view=observations]").click()
            expand_ap_secondary(operator)
            operator.locator("#ap-interest-menu > summary").click()
            saved=operator.locator("#operator-ap-pins")
            expect(saved).to_contain_text("현재 관측 확인 불가")
            expect(saved.get_by_role("button",name="저장된 물리 AP")).to_be_disabled()
            saved.get_by_role("button",name="관심 AP 고정 해제").click()
            expect(saved).to_have_count(0)
            assert not interests.list("fixture-operator",view)["rows"]
            expect(operator.get_by_role("button",name="AP 고정 해제 실행 취소")).to_have_count(0)


if __name__ == "__main__":
    with TemporaryDirectory() as tmp, sync_playwright() as pw:
        verify(pw,Path(tmp))
    print("Operator AP pins Chromium: PASS (list/detail, persistence, service account isolation)")
