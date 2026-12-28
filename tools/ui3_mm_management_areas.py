"""Real-browser smoke tests on synthetic Desktop and HTTPS Service only."""
from os import environ
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from time import time
from types import SimpleNamespace
from unittest.mock import patch

from playwright.sync_api import expect, sync_playwright
from tools.browser_device_validation import server
from tools.browser_validation import fixture_spki, login
from tools.ui3_incident_rf_filters import sample_view, service_fixture


def main():
    with TemporaryDirectory() as tmp, sync_playwright() as pw:
        root = Path(tmp)
        launch = {"executable_path": p} if (p := environ.get("AWQM_TEST_CHROMIUM_PATH")) else {}
        with server(root / "desktop") as (base, token, devices), pw.chromium.launch(**launch) as browser:
            profiles = devices.profiles
            profiles.configure_shared("fixture", "fixture-only", False, ["192.0.2.1", "192.0.2.2", "192.0.2.3", "192.0.2.4"])
            mm, wlc, other, outside = profiles.list()
            profiles.set_device_role(mm, "mm")
            profiles.set_wlc_sites({wlc.id: "합성 지점"}, profiles.wlc_sites()["revision"])
            now = time()
            assert profiles.record_management_roster(mm, {"members": (wlc.host, other.host),
                 "observed_at": now, "valid_until": now + 60}, Event())
            view = sample_view(root / "local-records")
            with patch.object(devices.operations.diagnostics, "view", return_value=view):
                page = browser.new_page(viewport={"width": 390, "height": 850})
                page.goto(base + "#settings=" + token)
                chooser = page.locator(".wlc-management-areas summary")
                expect(chooser).to_have_text("MM 관리 영역별 현황")
                chooser.focus()
                chooser.press("Enter")
                expect(page.locator(".wlc-management-areas")).to_contain_text("WLC 2대")
                rows = page.locator(".controller-card").filter(has_text="MM 관리 영역:")
                expect(rows).to_have_count(2)
                expect(page.locator("h4").filter(has_text="합성 지점")).to_have_count(1)
                page.locator("#nav [data-view=observations]").click()
                select = page.locator("#global-cluster-scope")
                expect(select.locator("option[value^='management:']")).to_have_count(1)
                assert select.select_option(f"management:ma-{mm.id}")
                expect(page.locator("#scope-summary")).to_contain_text("MM 관리 영역 ma-" + mm.id)
                wlc_filter = page.locator("#global-wlc")
                expect(wlc_filter.locator("option")).to_have_count(3)
                expect(wlc_filter.locator(f"option[value='{outside.id}']")).to_have_count(0)
                page.locator("#nav [data-view=overview]").click()
                expect(page.locator(".controller-card")).to_have_count(2)
                assert not devices.monitor.requests
        targets = tuple(SimpleNamespace(id=f"WLC-{i}", ip=f"192.0.2.{i}") for i in (1, 2))
        with service_fixture(root / "service", sample_view(root / "service-records"),
                             service_targets=targets) as (url, cert), pw.chromium.launch(
                **launch, args=["--ignore-certificate-errors-spki-list=" + fixture_spki(cert)]) as browser:
            page = browser.new_page()
            login(page, url, "operator")
            expect(page.locator(".controller-card")).to_have_count(2)
            expect(page.locator(".wlc-management-areas")).to_have_count(0)
    print("Desktop management area + independent HTTPS Service baseline: PASS")


if __name__ == "__main__":
    main()
