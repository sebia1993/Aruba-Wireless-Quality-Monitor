"""Synthetic product-route proof that whole-AP totals do not drive Radio alerts."""
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from time import time
from unittest.mock import patch

from playwright.sync_api import expect, sync_playwright

from awqm.diagnostic_view import DiagnosticView
from awqm.model import Radio
from awqm.radio_observation_status import RADIO_COMMAND
from awqm.storage import Store
from tools.browser_device_validation import server
from tools.browser_validation import fixture_spki, login
from tools.ui3_incident_rf_filters import service_fixture
from tools.ui3_routes import open_all_ap, open_ap_mode


def seed(store):
    stamp = int(time())
    view = DiagnosticView(store, lambda: stamp)
    rows = []
    for idx, counts in enumerate(((30, 35), (5, 60)), start=1):
        physical = f"fixture:02:00:00:00:00:{idx:02x}"
        for slot, (band, channel, count) in enumerate(zip(("2.4GHz", "5GHz"), (6, 36), counts)):
            rows.append(Radio(f"{physical}:{slot}", physical, f"LAB-CLIENT-{idx}", "WLC-1",
                              band, channel, stamp, 35, 4, -96, count, source="aos8-cli-unvalidated"))
    store.save_batch(rows)
    info = {"strict_fresh": True, "identified_count": len(rows), "unidentified_count": 0,
            "raw_service_count": len(rows), "db_status": "committed", "last_db_commit_at": stamp,
            "pipeline": {"connected": True, "generation": 1, "radio_worker_instance": "fixture",
                         "commands": {RADIO_COMMAND: {"status": "success", "last_success_at": stamp,
                                                        "last_success_generation": 1, "sample_interval": 60,
                                                        "scheduled_interval": 60}}}}
    view.publish({"radio_observation": {"controllers": {"WLC-1": info}}},
                 [(row.radio_id, stamp) for row in rows])
    return view


def verify(page):
    page.locator("#nav [data-view=observations]").click()
    open_ap_mode(page, "ap")
    open_all_ap(page)
    rows = page.locator('table[data-column-schema="obs-ap"] tbody tr')
    a = rows.filter(has_text="LAB-CLIENT-1")
    b = rows.filter(has_text="LAB-CLIENT-2")
    for row in (a, b):
        expect(row).to_contain_text("65대")
        expect(row).not_to_contain_text("Radio 합산")
    expect(a.locator(".ap-client-alert-badge")).to_have_count(0)
    expect(b.locator(".ap-client-alert-badge")).to_have_text("과밀 참고 · 5GHz · ch36 · 60대")

    query = page.locator("#obs-hub-query")
    query.fill("ch6")
    expect(b).to_contain_text("2.4GHz · ch6")
    expect(b).not_to_contain_text("5GHz · ch36")
    for row in (a, b):
        expect(row).to_contain_text("65대")
        expect(row).not_to_contain_text("Radio 합산")
        expect(row.locator(".ap-client-alert-badge")).to_have_count(0)

    query.fill("ch36")
    expect(b).to_contain_text("5GHz · ch36")
    expect(b).not_to_contain_text("2.4GHz · ch6")
    expect(b).to_contain_text("65대")
    expect(b).not_to_contain_text("Radio 합산")
    expect(a.locator(".ap-client-alert-badge")).to_have_count(0)
    expect(b.locator(".ap-client-alert-badge")).to_have_text("과밀 참고 · 5GHz · ch36 · 60대")


def main():
    exe = os.environ.get("AWQM_TEST_CHROMIUM")
    with TemporaryDirectory() as folder, sync_playwright() as pw:
        root = Path(folder)
        with Store(root / "records", mode="diagnostic") as store:
            view = seed(store)
            with server(root / "desktop") as (url, token, devices), \
                 patch.object(devices.operations.diagnostics, "view", return_value=view), \
                 pw.chromium.launch(executable_path=exe) as browser:
                page = browser.new_page()
                page.goto(url + "#settings=" + token)
                verify(page)
                assert not devices.monitor.requests
            with service_fixture(root / "service", view) as (url, cert), \
                 pw.chromium.launch(executable_path=exe, args=[
                     "--ignore-certificate-errors-spki-list=" + fixture_spki(cert)]) as browser:
                page = browser.new_page()
                login(page, url, "operator")
                verify(page)
                print(f"Chromium {browser.version}: Desktop + HTTPS, 2 tied AP totals, 2 channel filters, "
                      "only scoped 60-client Radio warned; zero Desktop device calls")


if __name__ == "__main__":
    main()
