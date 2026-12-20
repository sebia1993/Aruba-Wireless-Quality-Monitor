"""Synthetic same-run oracle for the SSH reader, parser, SQLite, local API and browser."""
from contextlib import contextmanager
import json
from pathlib import Path
import sys
import tempfile
from threading import Thread
from unittest.mock import patch

from tools.command_browser import open_command_browser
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
ACTIVE = "show ap active details"
ASSOCIATION = "show ap association"
BSS = "show ap bss-table"
SPECTRUM_LEGEND = (
    'AP followed by "^" indicates that spctrum monitoring is enable on the radio in AP mode',
    'AP followed by "?" indicates that spctrum monitoring is enable on a radio that does not support it',
)


# Fixed CLI wording; the rows themselves are invented, and no live device is contacted.
HEADER_NOTES = {
    RADIO: SPECTRUM_LEGEND,
    ACTIVE: ("Flags: 1 = 802.1x authenticated AP; 2 = Using IKE version 2;",
             "       A = Enet1 in active/standby mode; B = Battery Boost On; C = Cellular;"),
    INVENTORY: ("Flags: 1 = 802.1x authenticated AP use EAP-PEAP; 1+ = 802.1x use EST; 1- = 802.1x use factory cert; 2 = Using IKE version 2",
                "       4 = WiFi Uplink"),
    ASSOCIATION: ("The phy column shows client's operational capabilities for current association",),
    BSS: ('Channel followed by "*" indicates channel selected due to unsupported configured channel.',),
}


@contextmanager
def replay(root, *, ap="LAB #1", radio_notes=SPECTRUM_LEGEND, resized_blocks=False, radio_total=2):
    fixture_ap, responses = fixtures(1)
    responses = {key: value.replace(fixture_ap, ap.ljust(len(fixture_ap))) for key, value in responses.items()}
    responses[INVENTORY] = table("AP Database",
        ["Name", "Group", "AP Type", "IP Address", "Status", "Switch IP", "Standby IP", "Wired MAC Address", "Serial #"],
        [[ap if i == 11 else f"PAGED-{i}", "GROUP", "535", f"192.0.2.{i}", "Up 1d", "198.51.100.1", "198.51.100.9",
          f"02:00:00:00:01:{i:02x}", f"TEST-{i}"] for i in range(1, 102)], "Total APs:101")
    responses[ACTIVE] = table("Active AP Table",
        ["Name", "IP Address", "Cluster Role", "Radio 0 Band Ch/EIRP/MaxEIRP/Clients", "Radio 1 Band Ch/EIRP/MaxEIRP/Clients"],
        [[ap, "192.0.2.11", "A", "AP:5GHz-HE:44+/18/24/4", "AP:2.4GHz-HE:6/12/20/4"],
         ["LAB #2", "192.0.2.150", "A", "AP:5GHz-HE:149/18/24/4", "AP:2.4GHz-HE:1/12/20/4"],
         ["PAGED-12", "192.0.2.12", "A", "AP:5GHz-HE:36/18/24/4", "AP:2.4GHz-HE:11/12/20/4"]], "Num APs:3")
    responses[RADIO] = table("APs Radios information",
        ["Name", "Group", "IP Address", "Band", "Mode", "EIRP/MaxEIRP", "NF/U/I", "Clients"],
        [[ap, "GROUP", "192.0.2.11", "5GHz", "AP^:44+", "18/24", "-94/ 73/ 7", "13"],
         ["PAGED-12", "GROUP", "192.0.2.12", "2.4GHz", "AP?:11", "12/20", "-96/ 36/ 2", "7"]],
        f"Total Radios:{radio_total}")
    for cmd, notes in HEADER_NOTES.items():
        lines = responses[cmd].splitlines()
        # Each synthetic response has one title, its underline, the headers and rule,
        # then one genuine row before the controller reprints its notes and headers.
        repeat = lines[2:4]
        if resized_blocks:
            # Keep the first column fixed and move all subsequent columns in this group.
            gap = lines[3].index(" ")
            repeat = [line[:gap] + " " * 6 + line[gap:] for line in repeat]
            lines[5:-1] = [line[:gap] + " " * 6 + line[gap:] for line in lines[5:-1]]
        lines[5:5] = [*(radio_notes if cmd == RADIO else notes), *repeat]
        responses[cmd] = "\n".join(lines)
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
        if isinstance(session, ShellSession) and kwargs["capture"] is not None:
            events.update(run_id=kwargs["capture"].run_id, cpu=data[CPU],
                          result=_controller_result("WLC-1", dict(data), times, results))
        return data, times, results
    token = "fixture-" + "a" * 48
    with patch("awqm.device_monitor.collect_readings", observe), desktop_server(0, settings_token=token, devices=devices) as server:
        # Test-owned request threads must finish before TemporaryDirectory
        # removes the audit database. Joining serve_forever alone only stops
        # accepting connections; Windows cannot unlink a file still in use.
        server.daemon_threads = False
        server.block_on_close = True
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            # This is a single-run parser/provenance oracle, not the
            # continuous scheduler trial. Only the isolated, synthetic
            # monitor is asked for its real one-shot collection path; the
            # browser still reads through the real authenticated Desktop API.
            def start_once():
                for profile in profiles.list():
                    monitor.start(profile, "fixture-password", once=True)
            yield f"http://127.0.0.1:{server.server_port}/devices#settings={token}", events, wire, start_once
        finally:
            server.shutdown()
            thread.join()
            devices.close()


def wait_for_capture(page):
    # The legacy raw viewer covers these six commands. Memory is separately
    # projected as a structured WLC reading, not a seventh raw snapshot.
    page.wait_for_function("""commands => {
        const sources = snapshot?.slots[0]?.sources;
        return !busy && sources?.length && commands.every(command => {
            const source = sources.find(s => s.command === command);
            return source?.run_id && source.capture?.snapshot_id &&
                source.capture.run_id === source.run_id;
        });
    }""", arg=[CPU, RADIO, ACTIVE, INVENTORY, ASSOCIATION, BSS])


def verify(browser):
    with tempfile.TemporaryDirectory() as temp, replay(Path(temp) / "profiles", resized_blocks=True) as (url, events, wire, start_once):
        page = browser.new_page()
        page.set_default_timeout(12000)
        try:
            page.goto(url)
            start_once()
            wait_for_capture(page)
            page.locator("#nav [data-view=observations]").click()
            open_command_browser(page)
            expect(page.locator("#observations")).to_be_visible()
            page.wait_for_function("""() => snapshot?.slots[1]?.sources.some(
                s => s.command === 'show ap radio-summary' && s.status === 'parsed')""")
            with page.expect_response(lambda resp: resp.url.endswith("/api/desktop/devices") and
                                      (resp.request.post_data_json or {}).get("table") == "Radio") as result:
                page.locator("#table").select_option("Radio")
            api = result.value.json()
            source = next(source for slot in api["slots"] for source in slot["sources"] if source["command"] == RADIO)
            trace = source["diagnostics"]["structure"]["trace"]
            assert (trace.get("stored_rows"), trace.get("projected_rows"), trace.get("displayed_rows")) == (2, 2, 2)
            assert (trace["expected_rows"], trace["separated_rows"], trace["converted_rows"]) == (2, 2, 2)
            expect(page.locator("#source-diagnostics-panel")).not_to_have_attribute("open", "")
            page.locator("#source-diagnostics-panel > summary").click()
            expect(page.locator(f'#source-results tr[data-command="{RADIO}"]')).to_contain_text("Total Radios 일치")
            assert source["status"] == "parsed" and source["rows"] == 2
            assert source["diagnostics"]["page_transition_count"] == 0
            assert source["diagnostics"]["repeated_headers_accepted"] == 1
            normal_response = json.dumps(api)
            assert "-96/ 36/ 2" not in normal_response and "spctrum monitoring" not in normal_response
            page.locator("#observation-query").fill("LAB #1")
            page.locator("#observation-search button[type=submit]").click()
            expect(page.locator("#search-source-header")).to_be_visible()
            search_radio = '#source-results tr[data-command="show ap radio-summary"]'
            for slot, count in (("WLC-1", 1), ("WLC-2", 2)):
                row = page.locator(f'{search_radio}[data-slot="{slot}"]')
                expect(row.locator("td").first).to_contain_text("192.0.2." + slot[-1])
                row.locator("summary").click()
                expect(row.locator(".diag-list")).to_contain_text(f"전체 표시 대상 2 · 현재 페이지 행 {count}")
            peer_row = page.locator(f'{search_radio}[data-slot="WLC-2"]')
            peer_row.locator(".raw-open").click()
            expect(page.locator("#capture-notice")).to_contain_text("아직 수집된 원문이 없습니다")
            expect(page.locator("#capture-data")).to_be_empty()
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
            expect(page.locator("#capture-snapshot-diagnostics")).to_contain_text(
                "기대 2 · 분리 2 · 변환 2 · 저장 2 · 전체 표시 대상 2 · 현재 페이지 행 미확인"
            )
            expect(page.locator("#capture-page-context")).to_contain_text("전체 표시 대상 2 · 현재 페이지 행 1")
            expect(page.locator("#capture-data pre.cli-raw-output")).to_have_count(1)
            expect(page.locator("#capture-data pre").first).to_contain_text("LAB #1")
            expect(page.locator(".normalized-viewport")).to_contain_text("LAB #1")
            expect(page.locator("#capture-data td").filter(has_text="LAB #1")).to_have_count(1)
            expect(page.locator("#capture-data pre").first).to_contain_text("-94/ 73/ 7")
            expect(page.locator(".normalized-viewport")).to_contain_text("-94/ 73/ 7")
            for pane in (page.locator("#capture-data pre").first, page.locator(".normalized-viewport")):
                for line in SPECTRUM_LEGEND:
                    expect(pane).to_contain_text(line)
            expect(page.locator("#capture-notice")).to_contain_text("페이지 전환 0회")
            grid = page.locator("#capture-data table")
            expect(grid).to_have_count(1)
            expect(grid.locator("caption")).to_have_text("연결된 표 · 표시 2행")
            expect(grid.locator("thead tr")).to_have_count(1)
            expect(grid.locator("td").filter(has_text="AP followed by")).to_have_count(0)
            for index, (name, rf) in enumerate((("LAB #1", "-94/ 73/ 7"), ("PAGED-12", "-96/ 36/ 2"))):
                row = grid.locator("tbody tr").nth(index)
                expect(row.locator("td").first).to_have_text(name)
                expect(row.get_by_role("cell", name=rf, exact=True)).to_be_visible()
            assert events["cpu"] == 20
            snapshot = events["result"].snapshot
            assert snapshot is not None and len(snapshot.radios) == 2
            converted = snapshot.radios[0]
            fields = ("band", "channel", "utilization", "interference", "noise", "clients")
            expected = ("5GHz", 44, 73, 7, -94, 13)
            assert tuple(converted[k] for k in fields) == expected
            radios, unresolved = merge_radios([snapshot])
            second_expected = ("2.4GHz", 11, 36, 2, -96, 7)
            assert tuple(snapshot.radios[1][k] for k in fields) == second_expected
            assert len(radios) == 2 and not unresolved
            store = Store(Path(temp) / "db", mode="diagnostic")
            assert store.save_cycle(radios) == 2
            for radio, values in zip(radios, (expected, second_expected)):
                saved, = store.history(radio.radio_id, snapshot.observed_at, snapshot.observed_at + 1)
                assert tuple(saved[k] for k in fields) == values
            for cmd, total, first_cell_after_repeat in (
                    (ACTIVE, 3, "LAB #2"),
                    (INVENTORY, 101, "PAGED-2"),
                    (ASSOCIATION, 8, "02:00:00:01:00:02"),
                    (BSS, 4, "02:ff:00:01:00:02")):
                command_source = next(item for item in api["slots"][0]["sources"] if item["command"] == cmd)
                diag = command_source["diagnostics"]
                assert command_source["rows"] == diag["declared_row_count"] == total
                assert diag["structure"]["trace"]["converted_rows"] == total
                assert (diag["page_transition_count"], diag["repeated_headers_accepted"]) == (0, 1)
                page.locator("#capture-command").select_option(cmd)
                expect(page.locator("#capture-notice")).to_contain_text(cmd)
                expect(page.locator("#capture-notice")).to_contain_text("페이지 전환 0회")
                for note in HEADER_NOTES[cmd]:
                    expect(page.locator("#capture-data pre").first).to_contain_text(note.strip())
                    expect(page.locator(".normalized-viewport")).to_contain_text(note.strip())
                    expect(page.locator("#capture-data td").filter(has_text=note.strip())).to_have_count(0)
                grid = page.locator("#capture-data table")
                expect(grid).to_have_count(1)
                expect(grid.locator("caption")).to_have_text(f"연결된 표 · 표시 {total}행")
                expect(grid.locator("thead tr")).to_have_count(1)
                expect(grid.locator("tbody tr")).to_have_count(total)
                expect(grid.locator("tbody tr").nth(1).get_by_role("cell", name=first_cell_after_repeat, exact=True)).to_be_visible()
            page.locator("#capture-close").click()
            expect(page.locator("#observation-query")).to_have_value("LAB #1")
            expect(page.locator("#observed")).to_contain_text("전체 WLC 검색")
            page.locator("#clear-search").click()
            expect(page.locator("#observed")).not_to_contain_text("전체 WLC 검색")
            assert source["run_id"] == events["run_id"] == source["diagnostics"]["structure"]["trace"]["run_id"]
            labels = ("대역", "채널", "이용률(%)", "간섭(%)", "노이즈(dBm)", "연결 수")
            indices = [api["table"]["headers"].index(label) for label in labels]
            for name, values in (("LAB #1", expected), ("PAGED-12", second_expected)):
                band = values[0]
                row, = [r for r in api["table"]["rows"] if r[0] == name and r[indices[0]] == band]
                assert tuple(row[i] for i in indices) == tuple(map(str, values))
                visible = page.locator("#readings tbody tr").filter(
                    has=page.get_by_role("cell", name=name, exact=True)).filter(
                    has=page.get_by_role("cell", name=band, exact=True))
                for index, value in zip(indices, values):
                    expect(visible.locator("td").nth(index)).to_have_text(str(value))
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
            assert all(wire.sent.count(command + "\n") == 1 for command in HEADER_NOTES) and " " not in wire.sent
            print(json.dumps({"fixture": "synthetic AOS 8.10", "run_id": events["run_id"],
                              "expected_rows": trace["expected_rows"], "received_rows": trace["received_rows"],
                              "receive": "matched", "normalized": "matched", "separated": trace["separated_rows"],
                              "converted": trace["converted_rows"], "sqlite": len(radios),
                              "projected": trace["projected_rows"], "displayed": trace["displayed_rows"],
                              "api": "matched", "browser": "matched", "inventory_pagination": "matched",
                              "counted_radio_blocks": "matched",
                              "search_source_counts": "matched", "unpaged_radio_repeat": "matched",
                              "spectrum_legend_repeat": "matched", "command_legend_repeats": "matched", "cpu": "matched",
                              "first_mismatch": None, "field_verified": False}))
        finally:
            page.close()
    verify_private_preview(browser)
    verify_private_preview(browser, mismatched_total=True)


def verify_private_preview(browser, *, mismatched_total=False):
    notes = SPECTRUM_LEGEND if mismatched_total else ("Unrecognized vendor explanation: rows continue on the following page.",
             "Example only: AP-UNRELATED at 192.0.2.250")
    with tempfile.TemporaryDirectory() as temp, replay(
            Path(temp), ap="LAB-01", radio_notes=notes, resized_blocks=mismatched_total,
            radio_total=3 if mismatched_total else 2) as (url, events, wire, start_once):
        page = browser.new_page()
        try:
            page.goto(url)
            start_once()
            wait_for_capture(page)
            page.locator("#nav [data-view=observations]").click()
            open_command_browser(page)
            expect(page.locator("#observations")).to_be_visible()
            expect(page.locator("#source-diagnostics-panel")).not_to_have_attribute("open", "")
            page.locator("#source-diagnostics-panel > summary").click()
            source = page.locator(f'#source-results tr[data-slot="WLC-1"][data-command="{RADIO}"]')
            expect(source).to_contain_text("해석 실패")
            with page.expect_response(lambda r: r.url.endswith("/api/desktop/devices") and
                                      r.request.post_data_json.get("table") == "Radio") as read:
                page.locator("#table").select_option("Radio")
            public = read.value.json()
            result = next(entry for entry in public["slots"][0]["sources"] if entry["command"] == RADIO)
            assert result["status"] == "parse_error" and result["last_success_at"] is None
            if mismatched_total:
                assert result["reason_code"] == "TABLE_ROW_COUNT_MISMATCH"
                trace = result["diagnostics"]["structure"]["trace"]
                assert (trace["separated_rows"], trace["expected_rows"], trace["stored_rows"]) == (2, 3, None)
            assert events["result"].snapshot is None
            utilization = public["table"]["headers"].index("이용률(%)")
            assert all(row[utilization] == "미측정" for row in public["table"]["rows"])
            private_markers = ("spctrum monitoring",) if mismatched_total else notes
            assert all(marker not in json.dumps(public) for marker in private_markers)
            with page.expect_response(lambda r: r.url.endswith("/api/desktop/local-capture") and
                                      r.request.post_data_json["action"] == "view") as opened:
                source.locator(".raw-open").click()
            private = opened.value.json()["capture"]
            assert private["prompt_seen"] and not private["truncated"] and private["page_transitions"] == 0
            for pane in (page.locator("#capture-data pre").first, page.locator(".normalized-viewport")):
                for line in notes:
                    expect(pane).to_contain_text(line)
            blocks = page.locator("#capture-data table")
            expect(blocks).to_have_count(2)
            for index, (ap_name, band, mode, rf) in enumerate((
                    ("LAB-01", "5GHz", "AP^:44+", "-94/ 73/ 7"),
                    ("PAGED-12", "2.4GHz", "AP?:11", "-96/ 36/ 2"))):
                block = blocks.nth(index)
                expect(block.locator("caption")).to_have_text("진단용 미확정 표 · 표시 1행")
                expect(block.locator("tr")).to_have_count(2)
                rendered_columns = block.locator("th").all_text_contents()
                for column, value in (("name", ap_name), ("band", band), ("mode", mode), ("nf/u/i", rf)):
                    expect(block.locator("td").nth(rendered_columns.index(column))).to_have_text(value)
            for note in notes:
                expect(page.locator("#capture-data table").filter(has_text=note)).to_have_count(0)
            expect(page.locator("#capture-data")).to_contain_text("미리보기는 관측값으로 저장하지 않습니다.")
            assert wire.sent.count(RADIO + "\n") == 1
            marker = "radio_total_mismatch" if mismatched_total else "diagnostic_table_preview"
            print(json.dumps({marker: "matched", "published_rf_rows": 0}))
        finally:
            page.close()


if __name__ == "__main__":
    with sync_playwright() as runner:
        browser = runner.chromium.launch()
        try:
            verify(browser)
        finally:
            browser.close()
