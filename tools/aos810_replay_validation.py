"""Synthetic same-run oracle for the SSH reader, parser, SQLite, local API and browser."""
from contextlib import contextmanager
import json
from pathlib import Path
import sys
import tempfile
from threading import Thread
from unittest.mock import patch

from playwright.sync_api import expect, sync_playwright

from awqm.aos8 import merge_radios
from awqm.desktop_web import desktop_server
from awqm.device_monitor import DeviceMonitor
from awqm.device_profiles import Profiles
from awqm.device_web import DeviceWeb
from awqm.diagnostic import _controller_result, collect_readings
from awqm.ssh_shell import ShellSession
from awqm.storage import Store
from tools.fixtures.fixture_session import fixtures, table

# These transports deliver bytes only when the actual SSH shell sends its command.
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tests"))
from test_cli_response import InteractiveChannel
from test_scheduler import Clock, Transport

RADIO = "show ap radio-summary"
CPU = "show cpuload"


@contextmanager
def replay(root):
    ap, responses = fixtures(1)
    responses[RADIO] = table("APs Radios information",
        ["Name", "IP Address", "Band", "Mode", "EIRP/MaxEIRP", "NF/U/I", "Clients"],
        [[ap, "192.0.2.11", "5GHz", "AP:44+", "18/24", "-94/ 73/ 7", "13"]],
        "Total Radios:1")
    host = b"(REPLAY) [md] # "
    replies = {cmd + "\n": [(cmd + "\r\n" + value.replace("\n", "\r\n") + "\r\n").encode() + host]
               for cmd, value in responses.items()}
    replies["no paging\n"] = [b"no paging\r\n" + host]
    wire = InteractiveChannel([host], replies)
    clock = Clock()
    def connect(profile, password, *, stopped):
        shell = ShellSession(Transport(wire), clock.now, clock.sleep)
        shell.open()
        return shell
    profiles = Profiles(root)
    profiles.configure_shared("fixture", "fixture-password", False, ["192.0.2.1"])
    monitor = DeviceMonitor(connect)
    devices = DeviceWeb(profiles, monitor)
    events = {}
    def observe(session, **kwargs):
        data, times, results = collect_readings(session, **kwargs)
        events.update(run_id=kwargs["capture"].run_id, cpu=data[CPU],
                      result=_controller_result("WLC-1", dict(data), times, results))
        return data, times, results
    token = "fixture-" + "a" * 48
    with patch("awqm.device_monitor.collect_readings", observe), desktop_server(0, settings_token=token, devices=devices) as server:
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            yield f"http://127.0.0.1:{server.server_port}/devices#settings={token}", events, wire
        finally:
            server.shutdown()
            thread.join()
            devices.close()


def verify(browser):
    with tempfile.TemporaryDirectory() as temp, replay(Path(temp) / "profiles") as (url, events, wire):
        page = browser.new_page()
        page.set_default_timeout(12000)
        try:
            page.goto(url)
            page.locator("#device-nav [data-view=observations]").click()
            page.locator("#capture-enable").check()
            page.locator("#capture-start").click()
            page.wait_for_function("() => !document.querySelector('#source-results').textContent.includes('첫 관측 대기') && document.querySelector('#source-results').textContent.includes('조회 성공')")
            opener = page.locator('#source-results [data-command="show ap radio-summary"] .raw-open')
            opener.click()
            expect(page.locator("#capture-data pre").first).to_contain_text("-94/ 73/ 7")
            expect(page.locator("#capture-data pre").last).to_contain_text("-94/ 73/ 7")
            expect(page.locator("#capture-data td").filter(has_text="-94/ 73/ 7")).to_have_count(1)
            assert events["cpu"] == 20
            snapshot = events["result"].snapshot
            assert snapshot is not None and len(snapshot.radios) == 1
            converted = snapshot.radios[0]
            fields = ("band", "channel", "utilization", "interference", "noise", "clients")
            expected = ("5GHz", 44, 73, 7, -94, 13)
            assert tuple(converted[k] for k in fields) == expected
            radios, unresolved = merge_radios([snapshot])
            assert len(radios) == 1 and not unresolved
            store = Store(Path(temp) / "db", mode="diagnostic")
            assert store.save_cycle(radios) == 1
            saved, = store.history(radios[0].radio_id, snapshot.observed_at, snapshot.observed_at + 1)
            assert tuple(saved[k] for k in fields) == expected
            page.locator("#capture-close").click()
            with page.expect_response(lambda resp: resp.url.endswith("/api/desktop/devices") and
                                      (resp.request.post_data_json or {}).get("table") == "Radio") as result:
                page.locator("#table").select_option("Radio")
            api = result.value.json()
            source = next(source for slot in api["slots"] for source in slot["sources"] if source["command"] == RADIO)
            assert source["run_id"] == events["run_id"] == source["diagnostics"]["structure"]["trace"]["run_id"]
            row, = [r for r in api["table"]["rows"] if "44" in r]
            labels = ("대역", "채널", "이용률(%)", "간섭(%)", "노이즈(dBm)", "연결 수")
            indices = [api["table"]["headers"].index(label) for label in labels]
            assert tuple(row[i] for i in indices) == tuple(map(str, expected))
            cells = page.locator("#readings tbody tr").filter(has_text="5GHz").first.locator("td")
            for index, value in zip(indices, expected):
                expect(cells.nth(index)).to_have_text(str(value))
            assert wire.sent.count(RADIO + "\n") == 1
            print(json.dumps({"fixture": "synthetic AOS 8.10", "run_id": events["run_id"],
                              "expected_rows": 1, "received_rows": 1, "receive": "matched",
                              "normalized": "matched", "separated": 1,
                              "converted": 1, "sqlite": 1, "api": "matched", "browser": "matched",
                              "cpu": "matched", "first_mismatch": None, "field_verified": False}))
        finally:
            page.close()


if __name__ == "__main__":
    with sync_playwright() as runner:
        browser = runner.chromium.launch()
        try:
            verify(browser)
        finally:
            browser.close()
