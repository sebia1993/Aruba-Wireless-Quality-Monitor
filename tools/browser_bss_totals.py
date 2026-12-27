"""Exercise grant-only BSS totals with synthetic CLI and the real loopback viewer."""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from tools.ui3_routes import start_existing_devices

from tools.command_browser import open_command_browser
from playwright.sync_api import expect

from awqm.cli_observation import LocalTable
from awqm.cli_response import synthetic_context
from awqm.client import bss_table
from tools.fixtures.fixture_session import table


BSS = "show ap bss-table"
FIXTURE = Path(__file__).resolve().parents[1] / "tests" / "fixtures" / "aruba_cli" / "bss_secondary_mismatch_warn_01.txt"
HUGE = "12345678901234567891"


def _publish(devices, text, *, keep_totals=True):
    owner = "WLC-1"
    store = devices.captures
    run = store.begin_recent(owner, store.identity_epoch(owner), "bss-browser-test")
    run.receive(BSS, raw=text.encode(), normalized=text, status="complete", page_transitions=0, prompt_seen=True)
    ctx = synthetic_context(BSS)
    ctx.local_table = LocalTable(run)
    rows = bss_table(text, context=ctx)
    status = "partial" if ctx.diagnostics.dropped_row_count else "parsed"
    diag = ctx.diagnostics.to_dict()
    diag["structure"]["trace"]["run_id"] = run.run_id
    run.finish(BSS, text, ctx.local_table.view(), diag, status=status,
               bss_client_totals=ctx.local_bss_totals if keep_totals else None)
    store.publish_recent(run)
    state = devices.monitor.states[owner]
    sources = [s for s in state["sources"] if s["command"] != BSS] + [
        dict(command=BSS, label="SSID / BSSID", status=status, rows=len(rows), run_id=run.run_id,
             diagnostics=diag, last_success_at=1700000000)
    ]
    name = "SSID / BSSID"
    table_data = (("AP 이름", "SSID", "BSSID"), [(r["ap_name"], r["ssid"], r["bssid"]) for r in rows])
    keys = tuple({"band": r["band"], "ssid": r["ssid"]} for r in rows)
    devices.monitor.states[owner] = dict(state, sources=sources, tables={**state["tables"], name: table_data},
                                          row_filter_keys={**state["row_filter_keys"], name: keys})


def verify_bss_totals(browser, server):
    with TemporaryDirectory() as root, server(root) as (base, token, devices):
        devices.profiles.configure_shared("fixture", "fixture-only-password", False, ["192.0.2.1"])
        context = browser.new_context(permissions=["clipboard-read", "clipboard-write"])
        try:
            page = context.new_page()
            page.goto(base + "devices#settings=" + token)
            start_existing_devices(page)
            open_command_browser(page)
            expect(page.locator("#test-summary")).to_contain_text("수집 중 1대")
            calls = list(devices.monitor.requests)
            fixture = FIXTURE.read_text(encoding="utf-8")
            source = page.locator('#source-results tr[data-command="show ap bss-table"]')
            box = page.locator("#capture-bss-totals")
            normal = "BSS 목록은 정상 조회되었습니다."

            def open_fixture(text, *, keep_totals=True):
                _publish(devices, text, keep_totals=keep_totals)
                page.evaluate("refresh()")
                if page.locator("#source-diagnostics-panel").get_attribute("open") is None:
                    page.locator("#source-diagnostics-panel > summary").click()
                source.locator(".raw-open").click()
                expect(box).to_be_visible()

            open_fixture(fixture)
            expect(box).to_contain_text("BSS 행 수 2 / Num APs 2 · 일치")
            expect(box.locator("dd")).to_have_text(["3", "9", "−6"])
            expect(box).to_contain_text(normal)
            expect(source).to_contain_text("조회 성공 · 2건 확인 · 단말 수 일부 불일치")

            # Changing the current source while the grant is pinned must leave historical values in place.
            devices.monitor.states["WLC-1"]["sources"][-1]["status"] = "cpu_protection"
            page.evaluate("refresh()")
            expect(box).not_to_contain_text(normal)
            expect(box).to_contain_text("이전 수집 결과")
            expect(box.locator("dd")).to_have_text(["3", "9", "−6"])
            page.locator("#capture-close").click()
            source.locator(".raw-open").click()
            expect(box).to_contain_text("이전 수집 결과")
            page.locator("#capture-close").click()

            fields = ["bss", "ess", "ip", "band/ht-mode/bandwidth", "ch/EIRP/max-EIRP", "type", "cur-cl", "ap name", "fm"]
            rows = [[f"02:00:00:00:{i // 256:02x}:{i % 256:02x}", f"LAB-{i}", "192.0.2.1",
                     "5GHz/HE/20MHz", "44/18/24", "ap", HUGE if i == 299 else 0, "LAB-AP", "T"]
                    for i in range(300)]
            long_text = table("Aruba AP BSS Table", fields, rows, "Num APs:300\nNum Associations:1")
            open_fixture(long_text)
            expect(box.locator("dd")).to_have_text([HUGE, "1", "+12345678901234567890"])
            expect(box).to_contain_text("전체 응답 기준 · 현재 표는 일부만 표시")
            for body in (dict(action="read", id="WLC-1", page=1), dict(action="search", query="LAB-299", page=0)):
                public = page.evaluate("body => api(body)", {**body, "table": "SSID / BSSID"})
                assert "bss_client_totals" not in json.dumps(public)
                assert "12345678901234567890" not in json.dumps(public)
                expect(box.locator("dd")).to_have_text([HUGE, "1", "+12345678901234567890"])
            snapshot = page.locator("#capture-command option:checked").get_attribute("data-snapshot")
            assert snapshot
            page.locator("#capture-close").click()

            # Operate the main controls. The only nonzero count belongs to LAB-299,
            # which the exact LAB-0 selection removes from the displayed rows.
            page.locator("#table").select_option("SSID / BSSID")
            page.locator('[data-band="5GHz"]').click()
            page.locator("#ssid-choice").click()
            page.locator("#ssid-query").fill("LAB-0")
            page.locator("#ssid-query").press("Enter")
            expect(page.locator("#readings tbody tr")).to_have_count(1)
            expect(page.locator("#readings tbody td").nth(1)).to_have_text("LAB-0")
            for search in ("", "LAB-299"):
                if search:
                    page.locator("#observation-query").fill(search)
                    page.locator("#observation-search button[type=submit]").click()
                    expect(page.locator("#page")).to_contain_text("0행")
                source.locator(".raw-open").click()
                expect(page.locator("#capture-command option:checked")).to_have_attribute("data-snapshot", snapshot)
                expect(box.locator("dd")).to_have_text([HUGE, "1", "+12345678901234567890"])
                page.locator("#capture-close").click()
            page.locator("#clear-search").click()
            page.locator("#table").select_option("장비")
            source.locator("summary").click()
            source.get_by_role("button", name="진단 정보 복사").click()
            copied = page.evaluate("navigator.clipboard.readText()")
            assert "BSS_SECONDARY_TOTAL_MISMATCH" in copied
            assert all(key not in copied for key in ("bss_client_totals", "row_sum", "reported_total", "difference", HUGE))
            for path in Path(root).rglob("*"):
                if path.is_file():
                    assert HUGE.encode() not in path.read_bytes()

            for text, keep, labels, message in (
                (fixture.replace("Num Associations:9", "Num Associations:3"), True,
                 ["3", "3", "0"], "일치합니다"),
                (fixture.replace("Num Associations:9", ""), True,
                 ["3", "미제공", "비교 불가"], "장비가 부가 합계를 제공하지 않음"),
                (fixture.replace("02:a3:1e:ff:db:d2", "xx:a3:1e:ff:db:d2"), True,
                 ["미측정", "9", "비교 불가"], "미측정 또는 불완전한 행이 있어 합계 비교 불가"),
                (fixture, False, [], "비교값 미보관"),
            ):
                open_fixture(text, keep_totals=keep)
                expect(box.locator("dd")).to_have_text(labels)
                expect(box).to_contain_text(message)
                expect(box).not_to_contain_text(normal)
                page.locator("#capture-close").click()
            assert devices.monitor.requests == calls
        finally:
            context.close()
