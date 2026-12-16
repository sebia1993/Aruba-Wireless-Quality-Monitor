"""REQ-11. Drive Desktop and authenticated Service with synthetic local publications only."""
from functools import partial
from pathlib import Path
from tempfile import TemporaryDirectory
from time import time
from types import SimpleNamespace
from unittest.mock import patch

from playwright.sync_api import expect, sync_playwright

from awqm.diagnostic_view import DiagnosticView
from awqm.diagnostic_web import handler_for
from awqm.display_settings import index_groups
from awqm.model import Radio
from awqm.storage import Store
from tools.browser_device_validation import server
from tools.browser_validation import fixture_spki, login
from tools.ui3_incident_rf_filters import service_fixture


def verify(page, *, service):
    page.set_default_timeout(5000)
    errors = []
    page.on("pageerror", lambda exc: errors.append(str(exc)))
    page.locator("#nav [data-view=observations]").click()
    primary = page.locator("#obs-hub-scope")
    table = page.locator('table[data-column-schema="obs-ap"] tbody tr')
    expect(table).to_have_count(8)
    expect(page.locator("#obs-scope-note")).to_contain_text("소속 미확인 1대")
    expect(primary).to_have_value("all")
    primary.select_option("group:east")
    expect(table).to_have_count(4)
    expect(page.locator("#obs-panel")).not_to_contain_text("west-only")
    wlc = page.locator("#obs-hub-wlc")
    expect(wlc.locator("option")).to_have_count(5)
    if not wlc.is_visible():
        page.locator("#obs-radio-filter-details > summary").click()
    wlc.select_option("WLC-3")
    expect(table).to_have_count(1)
    expect(page.locator("#scope-summary")).to_contain_text("WLC 한정 WLC-3")
    page.locator("#clear-global-wlc").click()
    expect(primary).to_have_value("group:east")
    expect(table).to_have_count(4)
    primary.select_option("group:west")
    expect(table).to_have_count(2)
    expect(page.locator("#obs-panel")).to_contain_text("west-only")
    primary.select_option("standalone")
    expect(table).to_have_count(1)
    expect(page.locator("#obs-panel")).to_contain_text("solo-only")
    primary.select_option("group:east")
    expect(table).to_have_count(4)
    page.locator("#nav [data-view=overview]").click()
    expect(page.locator(".controller-card")).to_have_count(4)
    page.go_back()
    expect(primary).to_have_value("group:east")
    expect(table).to_have_count(4)
    assert not errors, errors


def main():
    with TemporaryDirectory() as tmp, sync_playwright() as pw:
        root = Path(tmp)
        now = int(time())
        slots = [f"WLC-{i}" for i in range(1, 9)]
        hosts = [f"192.0.2.{i}" for i in range(1, 9)]
        groups = [{"id": key, "type": "cluster", "name": key,
                   "members": [{"controller": s, "role": ""} for s in members]}
                  for key, members in (("east", slots[:4]), ("west", slots[4:6]))]
        store = Store(root / "records", mode="diagnostic")
        rows = []
        for i, slot in enumerate(slots, 1):
            ap = f"site:02:00:00:00:00:{i:02x}"
            name = {1: "same", 5: "same", 6: "west-only", 7: "solo-only"}.get(i, "ap-" + slot)
            rows.append(Radio(ap+":0", ap, name, slot, "5GHz", 44, now,
                              35, 5, -96, 3, source="aos8-cli-unvalidated"))
        store.save_batch(rows)
        view = DiagnosticView(store, lambda: now, selected_controllers=slots)
        view.publish({"cluster": {"nodes": [
            {"controller": slot, "observed_at": now, "membership_affiliation":
             "standalone" if slot == slots[6] else "awaiting" if slot == slots[7] else "confirmed"}
            for slot in slots]}}, [(r.radio_id, now) for r in rows])
        with server(root / "desktop") as (url, token, devices), patch.object(
                devices.operations.diagnostics, "view", return_value=view):
            devices.dispatch({"action": "configure", "username": "fixture", "password": "fixture-local",
                              "remember": False, "hosts": hosts})
            devices.profiles.set_display_groups(groups, devices.profiles.display_groups()["revision"])
            with pw.chromium.launch() as browser:
                page = browser.new_page(viewport={"width": 1200, "height": 850})
                page.goto(url + "#settings=" + token)
                verify(page, service=False)
            assert not devices.monitor.requests
        targets = tuple(SimpleNamespace(id=s, ip=h) for s, h in zip(slots, hosts))
        fixture = partial(handler_for, display_groups=index_groups(groups, set(slots)))
        with patch("tools.ui3_incident_rf_filters.handler_for", fixture), service_fixture(
                root / "service", view, service_targets=targets) as (url, cert):
            with pw.chromium.launch(args=["--ignore-certificate-errors-spki-list=" + fixture_spki(cert)]) as browser:
                page = browser.new_page(viewport={"width": 1200, "height": 850})
                login(page, url, "operator")
                verify(page, service=True)
        store.close()
        print("PASS Desktop and Service observation scope, strict intersection, history navigation, SSH=0")


if __name__ == "__main__":
    main()
