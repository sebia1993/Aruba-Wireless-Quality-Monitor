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
from tools.fixtures.fixture_session import FixtureSession, fixtures, table

# These transports deliver bytes only when the actual SSH shell sends its command.
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tests"))
from test_cli_response import InteractiveChannel
from test_scheduler import Clock, Transport

RADIO = "show ap radio-summary"
CPU = "show cpuload"
INVENTORY = "show ap database long"


@contextmanager
def replay(root):
    fixture_ap, responses = fixtures(1)
    ap = "LAB #1"
    responses = {key: value.replace(fixture_ap, ap.ljust(len(fixture_ap))) for key, value in responses.items()}
    responses[INVENTORY] = table("AP Database",
        ["Name", "Group", "AP Type", "IP Address", "Status", "Switch IP", "Standby IP", "Wired MAC Address", "Serial #"],
        [[ap if i == 11 else f"PAGED-{i}", "GROUP", "535", f"192.0.2.{i}", "Up 1d", "198.51.100.1", "198.51.100.9",
          f"02:00:00:00:01:{i:02x}", f"TEST-{i}"] for i in range(1, 102)], "Total APs:101")
    responses["show ap active details"] = table("Active AP Table",
        ["Name", "IP Address", "Cluster Role", "Radio 0 Band Ch/EIRP/MaxEIRP/Clients", "Radio 1 Band Ch/EIRP/MaxEIRP/Clients"],
        [[ap, "192.0.2.11", "A", "AP:5GHz-HE:44+/18/24/4", "AP:2.4GHz-HE:6/12/20/4"],
         ["LAB #2", "192.0.2.150", "A", "AP:5GHz-HE:149/18/24/4", "AP:2.4GHz-HE:1/12/20/4"]], "Num APs:2")
    responses[RADIO] = table("APs Radios information",
        ["Name", "Group", "IP Address", "Band", "Mode", "EIRP/MaxEIRP", "NF/U/I", "Clients"],
        [[ap, "GROUP", "192.0.2.11", "5GHz", "AP:44+", "18/24", "-94/ 73/ 7", "13"]],
        "Total Radios:1")
    host = b"(REPLAY) [md] # "
    replies = {cmd + "\n": [(cmd + "\r\n" + value.replace("\n", "\r\n") + "\r\n").encode() + host]
               for cmd, value in responses.items()}
    replies["no paging\n"] = [b"no paging\r\n" + host]
    wire = InteractiveChannel([host], replies)
    clock = Clock()
    def connect(profile, password, *, stopped):
        if profile.id == "WLC-2":
            peer = FixtureSession(2)
            peer.responses = {key: value.replace(peer.ap, ap.ljust(len(peer.ap)))
                              for key, value in peer.responses.items()}
            return peer
        shell = ShellSession(Transport(wire), clock.now, clock.sleep)
        shell.open()
        return shell
    profiles = Profiles(root)
    profiles.configure_shared("fixture", "fixture-password", False, ["192.0.2.1", "192.0.2.2"])
    monitor = DeviceMonitor(connect)
    devices = DeviceWeb(profiles, monitor)
    events = {}
    def observe(session, **kwargs):
        data, times, results = collect_readings(session, **kwargs)
        if kwargs["capture"] is not None:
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
            page.locator("#observed-slot").select_option("WLC-2")
            page.locator("#capture-start").click()
            expect(page.locator('#source-results tr[data-command="show ap radio-summary"]')).to_contain_text("조회 성공")
            page.locator("#observed-slot").select_option("WLC-1")
            page.locator("#capture-enable").check()
            page.locator("#capture-start").click()
            page.wait_for_function("() => !document.querySelector('#source-results').textContent.includes('첫 관측 대기') && document.querySelector('#source-results').textContent.includes('조회 성공')")
            with page.expect_response(lambda resp: resp.url.endswith("/api/desktop/devices") and
                                      (resp.request.post_data_json or {}).get("table") == "Radio") as result:
                page.locator("#table").select_option("Radio")
            api = result.value.json()
            source = next(source for slot in api["slots"] for source in slot["sources"] if source["command"] == RADIO)
            trace = source["diagnostics"]["structure"]["trace"]
            assert (trace.get("stored_rows"), trace.get("projected_rows"), trace.get("displayed_rows")) == (1, 1, 1)
            page.locator("#observation-query").fill("LAB #1")
            page.locator("#observation-search button[type=submit]").click()
            expect(page.locator("#search-source-header")).to_be_visible()
            search_radio = '#source-results tr[data-command="show ap radio-summary"]'
            for slot, count in (("WLC-1", 1), ("WLC-2", 2)):
                row = page.locator(f'{search_radio}[data-slot="{slot}"]')
                expect(row.locator("td").first).to_contain_text("192.0.2." + slot[-1])
                row.locator("summary").click()
                expect(row.locator(".diag-list")).to_contain_text(f"전체 표시 대상 {count} · 현재 페이지 행 {count}")
            peer_row = page.locator(f'{search_radio}[data-slot="WLC-2"]')
            peer_row.locator(".raw-open").click()
            expect(page.locator("#capture-notice")).to_contain_text("이 실행의 원문 없음")
            page.locator("#capture-close").click()
            own_row = page.locator(f'{search_radio}[data-slot="WLC-1"]')
            with page.expect_response(lambda resp: resp.url.endswith("/api/desktop/local-capture") and
                                      resp.request.post_data_json["action"] == "view") as opened:
                own_row.locator(".raw-open").click()
            assert opened.value.request.post_data_json["id"] == "WLC-1"
            private = opened.value.json()["capture"]
            capture_trace = private["diagnostics"]["structure"]["trace"]
            assert {k:v for k,v in capture_trace.items() if k != "displayed_rows"} == {
                k:v for k,v in trace.items() if k != "displayed_rows"}
            assert capture_trace["displayed_rows"] is None
            source_line = own_row.locator("li").filter(has_text="기대 ").text_content()
            expect(page.locator("#capture-data")).to_contain_text(source_line)
            expect(page.locator("#capture-data pre").first).to_contain_text("LAB #1")
            expect(page.locator("#capture-data pre").last).to_contain_text("LAB #1")
            expect(page.locator("#capture-data td").filter(has_text="LAB #1")).to_have_count(1)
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
            expect(page.locator("#observation-query")).to_have_value("LAB #1")
            expect(page.locator("#observed")).to_contain_text("전체 WLC 검색")
            page.locator("#clear-search").click()
            expect(page.locator("#observed")).not_to_contain_text("전체 WLC 검색")
            assert source["run_id"] == events["run_id"] == source["diagnostics"]["structure"]["trace"]["run_id"]
            row, = [r for r in api["table"]["rows"] if "44" in r]
            labels = ("대역", "채널", "이용률(%)", "간섭(%)", "노이즈(dBm)", "연결 수")
            indices = [api["table"]["headers"].index(label) for label in labels]
            assert tuple(row[i] for i in indices) == tuple(map(str, expected))
            cells = page.locator("#readings tbody tr").filter(has_text="5GHz").first.locator("td")
            for index, value in zip(indices, expected):
                expect(cells.nth(index)).to_have_text(str(value))
            inventory = page.locator(f'#source-results tr[data-command="{INVENTORY}"]')
            inventory.locator("summary").click()
            expect(inventory).to_contain_text("전체 표시 대상 101 · 현재 페이지 행 미확인")
            page.locator("#table").select_option("AP")
            expect(inventory).to_contain_text("전체 표시 대상 101 · 현재 페이지 행 100")
            expect(page.locator("#readings tbody tr")).to_have_count(100)
            page.locator("#next").click()
            expect(inventory).to_contain_text("전체 표시 대상 101 · 현재 페이지 행 1")
            expect(page.locator("#readings tbody tr")).to_have_count(2)
            page.locator("#observation-query").fill("LAB #2")
            with page.expect_response(lambda response: response.url.endswith("/api/desktop/devices")
                                      and response.request.post_data_json["action"] == "search") as searched:
                page.locator("#observation-search button[type=submit]").click()
            result = searched.value.json()
            filtered = next(src for src in result["slots"][0]["sources"] if src["command"] == INVENTORY)
            assert filtered["diagnostics"]["structure"]["trace"]["displayed_rows"] == 0
            expect(inventory.locator(".diag-list")).to_contain_text("전체 표시 대상 101 · 현재 페이지 행 0")
            expect(page.locator("#readings tbody tr")).to_have_count(1)
            assert wire.sent.count(RADIO + "\n") == 1
            print(json.dumps({"fixture": "synthetic AOS 8.10", "run_id": events["run_id"],
                              "expected_rows": trace["expected_rows"], "received_rows": trace["received_rows"],
                              "receive": "matched", "normalized": "matched", "separated": trace["separated_rows"],
                              "converted": trace["converted_rows"], "sqlite": len(radios),
                              "projected": trace["projected_rows"], "displayed": trace["displayed_rows"],
                              "api": "matched", "browser": "matched", "inventory_pagination": "matched",
                              "search_source_counts": "matched", "cpu": "matched",
                              "first_mismatch": None, "field_verified": False}))
        finally:
            page.close()


if __name__ == "__main__":
    with sync_playwright() as runner:
        browser = runner.chromium.launch()
        try:
            verify(browser)
        finally:
            browser.close()
