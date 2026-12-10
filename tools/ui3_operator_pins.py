"""Exercise per-account AP pin persistence in real Chromium over local fixture routes."""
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
    page.locator("#obs-tab-ap").click()
    row = page.locator('table[data-column-schema="obs-ap"] tbody tr').filter(has_text="DEMO-RF-1")
    pin = row.locator(".operator-ap-pin")
    expect(pin).to_have_attribute("aria-pressed", "false")
    pin.click()
    expect(pin).to_have_attribute("aria-pressed", "true")
    page.locator("#nav [data-view=overview]").click()
    panel = page.locator("#operator-ap-pins")
    expect(panel).to_contain_text("DEMO-RF-1")
    return panel


def reopen_then_remove(page):
    panel = page.locator("#operator-ap-pins")
    expect(panel).to_contain_text("DEMO-RF-1")
    panel.get_by_role("button",name="DEMO-RF-1",exact=True).click()
    panel_detail = page.locator("#detailBody")
    expect(panel_detail).to_contain_text("물리 AP")
    pin = panel_detail.locator(".operator-ap-pin")
    expect(pin).to_have_attribute("aria-pressed","true")
    pin.click()
    expect(panel).to_have_count(0)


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
            expect(admin.locator("#operator-ap-pins")).to_have_count(0)
            # Persisted but currently unresolved APs still have an explicit unpin path.
            with view.lock:
                view.rows=[]
                view.ap_index.clear()
            operator.reload()
            saved=operator.locator("#operator-ap-pins")
            expect(saved).to_contain_text("현재 관측 확인 불가")
            expect(saved.get_by_role("button",name="저장된 물리 AP")).to_be_disabled()
            saved.get_by_role("button",name="현황 고정 해제").click()
            expect(saved).to_have_count(0)
            assert not interests.list("fixture-operator",view)["rows"]


if __name__ == "__main__":
    with TemporaryDirectory() as tmp, sync_playwright() as pw:
        verify(pw,Path(tmp))
    print("Operator AP pins Chromium: PASS (list/detail, persistence, service account isolation)")
