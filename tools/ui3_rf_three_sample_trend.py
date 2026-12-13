"""Compare three consecutive synthetic frames on the shared browser views."""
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


def sample_view(root):
    final = int(time())
    clock = [final - 120]
    store = Store(root, mode="diagnostic")
    view = DiagnosticView(store, lambda: clock[0], key=b"synthetic-rf-trend")
    ap = "fixture:02:00:00:00:00:01"

    def publish(index, *, duplicate=False):
        at = clock[0] = final - 120 + 60 * index
        row = Radio(ap + ":0", ap, "TREND FIXTURE", "WLC-1", "5GHz", 44,
                    at, (20, 23, 25)[index], 2, -95, (12, 6, 0)[index],
                    source="aos8-cli-unvalidated")
        if not duplicate:
            store.save_batch([row])
        view.publish({"radio_observation": {"controllers": {"WLC-1": {
            "db_status": "committed", "last_db_commit_at": at, "strict_fresh": True,
            "identified_count": 1, "unidentified_count": 0, "raw_service_count": 1,
            "pipeline": {"connected": True, "generation": 1, "radio_worker_instance": "local-fixture",
                "commands": {RADIO_COMMAND: {"status": "success", "last_success_at": at,
                    "last_success_generation": 1, "previous_success_at": at - 60 if index else None,
                    "sample_interval": 60, "scheduled_interval": 60}}}}}}},
            [(row.radio_id, at)])

    for i in range(3):
        publish(i)
    publish(2, duplicate=True)
    return view, clock


def check(page, clock):
    page.locator("#nav [data-view=observations]").click()
    for tab_name, schema in (("ap", "obs-ap"), ("radios", "obs-radios")):
        page.locator(f'[data-obs-tab="{tab_name}"]').click()
        row=page.locator(f'table[data-column-schema="{schema}"] tbody tr').filter(has_text="TREND FIXTURE")
        trails=row.locator(".operator-rf-trend")
        expect(trails).to_have_count(2)
        expect(trails.nth(0)).to_have_attribute("aria-label", "최근 연속 수집 3회: 상승 (품질 판정 아님)")
        expect(trails.nth(1)).to_have_text("↓")
    clock[0] += 21
    page.reload()
    page.locator("#nav [data-view=observations]").click()
    page.locator('[data-obs-tab="radios"]').click()
    expect(page.locator(".operator-rf-trend")).to_have_count(0)


if __name__=="__main__":
    with TemporaryDirectory() as tmp, sync_playwright() as pw:
        root=Path(tmp)
        view, clock=sample_view(root/"desktop-records")
        with server(root/"desktop") as (base,token,devices), pw.chromium.launch() as br:
            devices.profiles.configure_shared("fixture","fixture-only",False,["192.0.2.1"])
            with patch.object(devices.operations.diagnostics,"view",return_value=view):
                page=br.new_page(viewport={"width":390,"height":760})
                page.goto(base+"#settings="+token)
                check(page,clock)
            assert not devices.monitor.requests
            version=br.version
        view, clock=sample_view(root/"service-records")
        with service_fixture(root/"service",view) as (url,cert):
            with pw.chromium.launch(args=["--ignore-certificate-errors-spki-list="+fixture_spki(cert)]) as br:
                page=br.new_page()
                login(page,url,"operator")
                check(page,clock)
        print("Three-sample Radio/AP trend Desktop and authenticated Service Chromium PASS:",version)
