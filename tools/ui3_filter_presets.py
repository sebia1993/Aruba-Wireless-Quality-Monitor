"""Exercise browser-local observation presets without contacting equipment."""
from tools.ui3_routes import expand_ap_secondary, open_ap_mode
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from playwright.sync_api import expect, sync_playwright

from tools.browser_device_validation import server
from tools.browser_validation import fixture_spki, login
from tools.ui3_incident_rf_filters import sample_view, service_fixture



def check(page):
    page.set_default_timeout(6500)
    page.locator('#nav [data-view="observations"]').click()
    open_ap_mode(page, "radios")
    band = page.locator("#obs-hub-band")
    page.locator("#obs-radio-filter-details summary").click()
    band.select_option("5GHz")
    query = page.locator("#obs-hub-query")
    query.fill("synthetic-only-marker")
    panel = page.locator("#obs-quick-presets")
    expand_ap_secondary(page)
    panel.locator("summary").click()
    panel.get_by_label("프리셋 이름").fill("5GHz 후보")
    panel.get_by_role("button", name="현재 필터 저장").click()
    expect(panel.locator('[role="status"]')).to_have_text("프리셋을 저장했습니다.")
    raw = page.evaluate("""Object.entries(localStorage).filter(([k])=>k.startsWith('awqm_filter_presets_v1-'))""")
    assert len(raw) == 1 and "synthetic-only-marker" not in raw[0][1]
    assert "tab=radios" in raw[0][1] and "band=5GHz" in raw[0][1]
    band.select_option("2.4GHz")
    panel.get_by_role("button", name="5GHz 후보", exact=True).click()
    expect(band).to_have_value("5GHz")
    expect(query).to_have_value("synthetic-only-marker")
    expect(panel.locator("summary")).to_be_focused()
    open_ap_mode(page, "ap")
    expect(panel.get_by_role("button", name="5GHz 후보", exact=True)).to_have_count(0)
    page.reload()
    open_ap_mode(page, "radios")
    expand_ap_secondary(page)
    panel.locator("summary").click()
    panel.get_by_role("button", name="5GHz 후보 삭제", exact=True).click()
    expect(panel.locator('[role="status"]')).to_have_text("프리셋을 삭제했습니다.")
    expect(panel.get_by_role("button", name="5GHz 후보", exact=True)).to_have_count(0)
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth+1")


def main():
    with TemporaryDirectory() as tmp, sync_playwright() as pw:
        root = Path(tmp)
        view=sample_view(root/"records")
        with server(root/"desktop") as (url,token,devices), pw.chromium.launch() as browser:
            devices.profiles.configure_shared("fixture","fixture-only",False,["192.0.2.1"])
            with patch.object(devices.operations.diagnostics,"view",return_value=view):
                page=browser.new_page(viewport={"width":390,"height":840})
                page.goto(url+"#settings="+token)
                check(page)
            assert not devices.monitor.requests
            print("Desktop filter presets PASS",flush=True)
        with service_fixture(root/"service",view) as (url,cert), pw.chromium.launch(args=[
            "--ignore-certificate-errors-spki-list="+fixture_spki(cert)
        ]) as browser:
            page=browser.new_page(viewport={"width":1200,"height":840})
            login(page,url,"operator")
            check(page)
            print("Authenticated Service filter presets PASS",flush=True)


if __name__=="__main__":
    main()
