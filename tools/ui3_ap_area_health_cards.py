"""Exercise AP-name area cards and keyboard drilldown in synthetic browsers."""
from tools.ui3_routes import open_all_ap
from tools.ui3_routes import open_ap_mode
from pathlib import Path
import os
from tempfile import TemporaryDirectory
from time import time
from unittest.mock import patch

from playwright.sync_api import expect, sync_playwright

from awqm.diagnostic_view import DiagnosticView
from awqm.model import Radio
from awqm.storage import Store
from tools.browser_device_validation import server
from tools.browser_validation import fixture_spki, login
from tools.ui3_incident_rf_filters import service_fixture


def sample_view(root):
    now = int(time())
    store = Store(root, mode="diagnostic")
    view = DiagnosticView(store, lambda: now, key=b"synthetic-area-card")
    rows = []
    for i, (name, util) in enumerate([
            ("AP-3F-01", 82), ("AP-3F-02", 63), ("AP-3F-03", 12),
            ("AP-3F-04", None), ("AP-4F-01", 15)], 1):
        ap = f"fixture:02:00:00:00:00:{i:02x}"
        rows.append(Radio(ap + ":0", ap, name, "WLC-1", "5GHz", 44,
                          now, util, 2, -97, (3,7,12,None,0)[i-1], source="aos8-cli-unvalidated"))
    store.save_batch(rows)
    view.publish({}, [(r.radio_id, now) for r in rows])
    return view


def check(page):
    page.locator("#nav [data-view=observations]").click()
    open_ap_mode(page, "ap")
    open_all_ap(page)
    # The All control changes before the asynchronous inventory response.
    # Wait for the actual complete inventory, then switch to area grouping.
    expect(page.locator('table[data-column-schema="obs-ap"] tbody tr')).to_have_count(5)
    expect(page.locator("#obs-hub .obs-hub-body")).to_have_attribute("aria-busy","false")
    page.get_by_role("combobox", name="보기 방식", exact=True).select_option("area")
    groups = page.locator(".operator-area-group")
    expect(groups).to_have_count(2)
    a = groups.filter(has=page.locator(".operator-area-title").get_by_text("AP-3F", exact=False))
    b = groups.filter(has=page.locator(".operator-area-title").get_by_text("AP-4F", exact=False))
    counts = a.locator(".operator-area-rf-count")
    expect(counts).to_have_text(["양호 1대", "주의 1대", "혼잡 1대", "판정 보류 1대", "점검 중 0대"])
    expect(a.locator("tbody tr")).to_have_count(4)
    expect(b.locator("tbody tr")).to_have_count(0)
    expect(a.locator(".operator-area-top-client")).to_have_text("측정 AP 중 최다 · AP-3F-03 · Radio 최대 12대")
    expect(b.locator(".operator-area-top-client")).to_be_visible()
    expect(b.locator(".operator-area-top-client")).to_have_text("측정 AP 중 최다 · AP-4F-01 · Radio 최대 0대")
    head = b.locator("summary")
    head.focus()
    expect(head).to_be_focused()
    page.keyboard.press("Enter")
    expect(b.locator("tbody tr")).to_have_count(1)
    expect(b.locator("tbody tr")).to_contain_text("AP-4F-01")
    expect(a.locator("tbody tr")).to_have_count(0)
    expect(page.locator(".operator-ap-areas .obs-note").first).to_contain_text("실제 층·장애를 확정하지 않습니다")


if __name__=="__main__":
    with TemporaryDirectory() as tmp, sync_playwright() as pw:
        root=Path(tmp)
        view=sample_view(root/"records")
        with server(root/"desktop") as (base,token,devices), pw.chromium.launch(executable_path=os.environ.get("AWQM_TEST_CHROMIUM")) as br:
            devices.profiles.configure_shared("fixture","fixture-only",False,["192.0.2.1"])
            with patch.object(devices.operations.diagnostics,"view",return_value=view):
                page=br.new_page(viewport={"width":390,"height":760})
                page.goto(base+"#settings="+token)
                check(page)
            assert not devices.monitor.requests
            version=br.version
        with service_fixture(root/"service",view) as (url,cert):
            with pw.chromium.launch(executable_path=os.environ.get("AWQM_TEST_CHROMIUM"),args=["--ignore-certificate-errors-spki-list="+fixture_spki(cert)]) as br:
                page=br.new_page()
                login(page,url,"operator")
                check(page)
        print("AP area health cards Desktop and authenticated Service Chromium PASS:",version)
