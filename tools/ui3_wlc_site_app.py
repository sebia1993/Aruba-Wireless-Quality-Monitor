"""Verify displayed site names from synthetic Desktop and authenticated Service."""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace

from playwright.sync_api import expect, sync_playwright

from tools.fixtures.https.display import service_wlc_sites
from tools.browser_device_validation import server
from tools.browser_validation import fixture_spki, login
from tools.ui3_incident_rf_filters import sample_view, service_fixture


def verify(page):
    site = page.locator(".wlc-site")
    expect(site).to_have_count(1)
    expect(site.locator("h4").first).to_have_text("합성 본관")
    expect(site.locator(".controller-card")).to_have_count(2)
    assert sorted(site.locator(".controller-card").evaluate_all("items=>items.map(x=>x.dataset.controller)")) == ["WLC-1","WLC-2"]
    first = site.locator(".controller-card").first
    site.get_by_role("button", name="합성 본관 지점·건물 접기").click()
    expect(first).to_be_hidden()
    site.get_by_role("button", name="합성 본관 지점·건물 펼치기").click()
    expect(first).to_be_visible()
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth+1")


def main():
    with TemporaryDirectory() as tmp, sync_playwright() as pw:
        root = Path(tmp)
        names = {"WLC-1":"합성 본관", "WLC-2":"합성 본관"}
        with server(root/"desktop") as (base, token, devices), pw.chromium.launch() as browser:
            devices.profiles.configure_shared("fixture", "fixture-only-password", False, ["192.0.2.1", "192.0.2.2"])
            devices.profiles.set_wlc_sites(names, devices.profiles.wlc_sites()["revision"])
            page = browser.new_page(viewport={"width":390,"height":850})
            page.goto(base+"#settings="+token)
            verify(page)
            assert not devices.monitor.requests
            print("Desktop site display PASS", flush=True)
        root_cfg = root/"protected"
        (root_cfg/"config").mkdir(parents=True)
        targets = tuple(SimpleNamespace(id=f"WLC-{i}", ip=f"192.0.2.{i}") for i in (1,2))
        (root_cfg/"config"/"wlc-site-display.json").write_text(json.dumps({"version":1, "sites":[
            {"controller":target.id, "management_ip":target.ip, "group_name":names[target.id]}
            for target in targets]}), encoding="utf-8")
        service_names, error = service_wlc_sites(SimpleNamespace(root=root_cfg, targets=targets))
        assert not error and service_names == names
        with service_fixture(root/"service",sample_view(root/"records"),service_targets=targets,
                             wlc_site_names=service_names) as (url,cert), pw.chromium.launch(
            args=["--ignore-certificate-errors-spki-list="+fixture_spki(cert)]
        ) as browser:
            page = browser.new_page(viewport={"width":1100,"height":840})
            login(page,url,"operator")
            verify(page)
            expect(page.locator(".wlc-site")).not_to_contain_text("192.0.2.")
            print("Authenticated Service site display PASS", flush=True)


if __name__ == "__main__":
    main()
