"""Verify the existing AP paging and refresh coalescing on 624 synthetic APs."""
from tools.ui3_routes import open_ap_mode
from base64 import urlsafe_b64encode
import json
import re
import tempfile
import time
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

from playwright.sync_api import expect, sync_playwright

from awqm.diagnostic_view import DiagnosticView
from awqm.model import Radio
from awqm.radio_observation_status import RADIO_COMMAND
from awqm.storage import Store
from tools.browser_device_validation import server
from tools.browser_validation import fixture_spki, login
from tools.ui3_incident_rf_filters import service_fixture

COUNT = 624


def ap_source(request):
    url = urlsplit(request.url)
    if url.path.endswith("/api/desktop/analysis") and request.method == "POST":
        body = request.post_data_json
        url = urlsplit(body.get("source", "") if isinstance(body, dict) else "")
    return parse_qs(url.query) if url.path == "/api/observations/aps" else None


def check(page, *, service=False):
    page.set_default_timeout(6500)
    errors, calls, latencies = [], [], []
    page.on("pageerror", lambda exc: errors.append(str(exc)))
    page.on("request", lambda req: calls.append(p) if (p := ap_source(req)) is not None else None)
    clock_start = datetime.now(timezone.utc)
    page.clock.install(time=clock_start)
    page.locator("#nav [data-view=observations]").click()
    open_ap_mode(page, "ap")
    body = page.locator(".obs-hub-body")
    rows = body.locator('table[data-column-schema="obs-ap"] tbody tr')
    pager = body.locator(".pager")

    def measure(operate, expected_rows, counter):
        start = time.monotonic()
        operate()
        expect(pager).to_contain_text(counter)
        expect(rows).to_have_count(expected_rows)
        latencies.append(round((time.monotonic()-start)*1000))
        assert all(p["size"] == ["50"] for p in calls), calls

    expect(rows).to_have_count(25)
    expect(pager).to_contain_text("1 / 25 · 624건")
    assert calls and all(p["size"] == ["25"] for p in calls), calls
    calls.clear()
    page.locator("#obs-ap-page-size").select_option("50")
    expect(rows).to_have_count(50)
    expect(pager).to_contain_text("1 / 13 · 624건")
    assert len(calls) >= 1, calls
    first = rows.first.locator("[data-physical-ap]").inner_text()
    assert first == "SITE-AP-0001", first
    for page_number in range(2,14):
        measure(lambda: pager.get_by_role("button", name="다음").click(), 24 if page_number==13 else 50,
                f"{page_number} / 13 · 624건")
    expect(rows.last.locator("[data-physical-ap]")).to_have_text("SITE-AP-0624")
    expect(pager.get_by_role("button", name="다음")).to_be_disabled()
    measure(lambda: pager.get_by_role("button", name="이전").click(), 50, "12 / 13 · 624건")

    page.locator("#obs-radio-filter-details summary").click()
    sort = page.locator("#obs-hub-radio-sort")
    sort_button = rows.locator("xpath=ancestor::table").first.locator(
        "thead button[data-focus-key=observation-sort-obs-ap-clients]")
    heading = sort_button.locator("xpath=..")
    sort_button.focus()
    sort_button.press("Enter")
    expect(heading).to_have_attribute("aria-sort", "descending")
    expect(sort_button).to_be_focused()
    expect(rows.first.locator("[data-physical-ap]")).to_have_text("SITE-AP-0624")
    assert calls[-1]["page"]==["1"] and calls[-1]["sort"]==["clients"]
    sort_button.press("Space")
    expect(heading).to_have_attribute("aria-sort", "ascending")
    expect(rows.first.locator("[data-physical-ap]")).to_have_text("SITE-AP-0020")
    assert calls[-1]["sort"]==["clients_asc"]
    sort_button.press("Enter")
    expect(sort).to_have_value("severity")
    expect(rows.first.locator("[data-physical-ap]")).to_have_text("SITE-AP-0001")
    expect(heading).not_to_have_attribute("aria-sort", "ascending")

    measure(lambda: sort.select_option("recent_change"), 50, "1 / 13 · 624건")
    expect(rows.first.locator("[data-physical-ap]")).to_have_text("SITE-AP-0624")
    assert calls[-1]["sort"] == ["recent_change"]
    with page.expect_response(re.compile(r"/api/radios\?|/api/desktop/analysis$")):
        open_ap_mode(page, "radios")
    sort = page.locator("#obs-hub-radio-sort")
    if not sort.is_visible():
        page.locator("#obs-radio-filter-details summary").click()
    expect(sort).to_have_value("severity")
    expect(sort.locator("option[value=recent_change]")).to_have_count(0)
    radio_table = body.locator('table[data-column-schema="obs-radios"]')
    radio_head = radio_table.locator("thead button[data-focus-key=observation-sort-obs-radios-clients]")
    radio_head.click()
    expect(radio_head.locator("xpath=..")).to_have_attribute("aria-sort","descending")
    expect(radio_table.locator("tbody tr").first).to_contain_text("SITE-AP-0624")
    radio_head.click()
    expect(radio_head.locator("xpath=..")).to_have_attribute("aria-sort","ascending")
    expect(radio_table.locator("tbody tr").first).to_contain_text("SITE-AP-0020")
    radio_head.click()
    expect(sort).to_have_value("severity")
    expect(radio_table.locator("tbody tr").first).to_contain_text("SITE-AP-0001")
    open_ap_mode(page, "ap")
    if not sort.is_visible():
        page.locator("#obs-radio-filter-details summary").click()
    expect(sort).to_have_value("severity")
    measure(lambda: sort.select_option("severity"), 50, "1 / 13 · 624건")
    scope = page.locator("#obs-hub-wlc")
    measure(lambda: scope.select_option("WLC-2"), 50, "1 / 7 · 312건")
    before = len(calls)
    q = page.locator("#obs-hub-query")
    # Freeze wall-clock progress during the burst so no intermediate query can fire.
    ahead = datetime.now(timezone.utc)+timedelta(seconds=2)
    page.clock.pause_at(ahead)
    q.evaluate("""input=>{
      for(const value of ["s","site","siteap","siteap06","siteap0624"]){
        input.value=value;
        input.dispatchEvent(new Event("input",{bubbles:true}));
      }
    }""")
    page.clock.run_for(100)
    assert len(calls)==before, calls[before:]
    page.clock.run_for(100)
    expect(rows).to_have_count(1)
    expect(rows.first.locator("[data-physical-ap]")).to_have_text("SITE-AP-0624")
    expect(pager).to_contain_text("1 / 1 · 1건")
    assert len(calls)==before+1, calls[before:]
    assert calls[-1]["q"]==["siteap0624"] and calls[-1]["controller"]==["WLC-2"]
    assert calls[-1]["page"]==["1"] and calls[-1]["size"]==["50"]
    if service:
        # Use the real notification debounce entrypoint, not an artificial sleep.
        ap_id = rows.first.locator("[data-physical-ap]").get_attribute("data-physical-ap")
        observed_order = urlsafe_b64encode(bytes.fromhex(ap_id)).decode("ascii").rstrip("=")
        before_refresh = len(calls)
        page.evaluate("()=>{for(let i=0;i<20;i++)schedulePublicationRefresh();}")
        page.clock.run_for(100)
        assert len(calls)==before_refresh, calls[before_refresh:]
        with page.expect_response(lambda response: "/api/observations/aps?" in response.url) as refreshed:
            page.clock.run_for(100)
        assert refreshed.value.ok
        expect(rows).to_have_count(1)
        page.clock.run_for(250)
        assert calls[before_refresh:] == [dict(calls[before_refresh-1], observed_order=[observed_order])], calls[before_refresh:]
    assert not errors, errors
    return {"APs":COUNT,"slots":2,"max_page_rows":50,"last_page_rows":24,
            "page_and_scope_samples_ms":latencies,"debounced_search_requests":1,
            "publication_burst_requests":1 if service else None}


def main():
    with tempfile.TemporaryDirectory() as tmp, sync_playwright() as pw:
        root = Path(tmp)
        now = int(time.time())
        store = Store(root/"records",mode="diagnostic")
        records = []
        for n in range(1,COUNT+1):
            ap=f"fixture:02:00:00:00:{n//256:02x}:{n%256:02x}"
            records.append(Radio(ap+":0",ap,f"SITE-AP-{n:04d}",
                                 "WLC-1" if n<=COUNT//2 else "WLC-2","5GHz",36,now,
                                 35,5,-96,35 if n==COUNT else n%20,source="aos8-cli-unvalidated"))
        view=DiagnosticView(store,lambda:stamp)
        for stamp, previous in ((now-60, None), (now, now-60)):
            sample = [replace(row, observed_at=stamp, clients=row.clients + int(
                previous is None and n == COUNT)) for n, row in enumerate(records, 1)]
            store.save_batch(sample)
            payload = {slot: {"strict_fresh": True, "identified_count": COUNT//2,
                              "unidentified_count": 0, "raw_service_count": COUNT//2,
                              "db_status": "committed", "last_db_commit_at": stamp,
                              "pipeline": {"connected": True, "generation": 1,
                                           "radio_worker_instance": "fixture",
                                           "commands": {RADIO_COMMAND: {"status":"success",
                                               "last_success_at": stamp, "last_success_generation": 1,
                                               "previous_success_at": previous, "sample_interval": 60,
                                               "scheduled_interval": 60}}}}
                       for slot in ("WLC-1", "WLC-2")}
            view.publish({"radio_observation":{"controllers":payload}},
                         [(r.radio_id,stamp) for r in sample])
        with server(root/"desktop") as (url, token, devices), patch.object(devices.operations.diagnostics,"view",return_value=view):
            with pw.chromium.launch() as browser:
                page=browser.new_page(viewport={"width":390,"height":840})
                page.goto(url+"#settings="+token)
                print(json.dumps(dict(check(page),surface="Desktop 390px",chromium=browser.version)),flush=True)
                assert not devices.monitor.requests
        with service_fixture(root/"service",view) as (url,cert),                 pw.chromium.launch(args=["--ignore-certificate-errors-spki-list="+fixture_spki(cert)]) as browser:
            page=browser.new_page(viewport={"width":1200,"height":850})
            page.route(re.compile(r"/api/events/updates$"),lambda route:route.abort())
            login(page,url,"operator")
            print(json.dumps(dict(check(page, service=True),surface="Authenticated Service",chromium=browser.version)),flush=True)


if __name__=="__main__":
    main()
