"""Chromium checks for exact filters on local synthetic cached observations."""
from collections import deque
from contextlib import ExitStack
import json
import tempfile
from time import monotonic
from unittest.mock import patch

from tools.command_browser import open_command_browser
from tools.ui3_routes import open_settings_category
from playwright.sync_api import expect


BSS = "SSID / BSSID"


def set_fixture(devices, slot, names):
    profile = next(p for p in devices.profiles.list() if p.id == slot)
    r = [("LAB-AP", name, "LAB-BSS", "5GHz") for name in names]
    devices.monitor.states[slot] = dict(profile=profile, running=False, tables={
        BSS: (("AP", "SSID", "BSSID", "대역"), r),
        "Radio": (("AP", "대역"), [("LAB-AP", "2.4GHz"), ("LAB-AP", "5GHz")])},
        row_filter_keys={BSS: tuple({"band": "5GHz", "ssid": name} for name in names),
                         "Radio": ({"band": "2.4GHz", "ssid": None}, {"band": "5GHz", "ssid": None})},
        sources=[dict(command="show ap bss-table", label="SSID / BSSID", status="parsed",
                      rows=len(r), last_success_at=1700000000)])


def expect_initial_ssid_ready(page, opener, select_bss, *, devices):
    """Record readiness evidence without delaying or loosening the existing check."""
    started = monotonic()
    events = deque(maxlen=8)
    replies = deque(maxlen=4)
    server_events = deque(maxlen=64)
    snapshot_stages = deque(maxlen=96)

    def elapsed():
        return round((monotonic() - started) * 1000)

    def matches(request):
        if request.method != "POST" or not request.url.endswith("/api/desktop/devices"):
            return False
        try:
            fields = request.post_data_json
        except Exception:
            return False
        return isinstance(fields, dict) and fields.get("action") == "read" and fields.get("table") == BSS

    dispatch = devices.dispatch

    def observe_dispatch(fields):
        if not isinstance(fields, dict) or fields.get("action") != "read":
            return dispatch(fields)
        label = "bss" if fields.get("table") == BSS else "other"
        server_events.append({"read": label, "dispatch_enter_ms": elapsed()})
        try:
            return dispatch(fields)
        finally:
            server_events.append({"read": label, "dispatch_exit_ms": elapsed()})

    def timed_stage(label, call):
        def observed(*args, **kwargs):
            before = elapsed()
            snapshot_stages.append({"stage": label, "enter_ms": before})
            try:
                return call(*args, **kwargs)
            finally:
                snapshot_stages.append({"stage": label, "exit_ms": elapsed()})
        return observed

    def on_request(request):
        if matches(request):
            events.append({"request_ms": elapsed()})

    def on_response(response):
        if matches(response.request):
            events.append({"response_ms": elapsed(), "http": response.status})

    def on_finished(request):
        if matches(request):
            events.append({"body_received_ms": elapsed()})
            replies.append(request)

    def on_failure(request):
        if matches(request):
            events.append({"request_failed_ms": elapsed()})

    handlers = (("request", on_request), ("response", on_response),
                ("requestfinished", on_finished), ("requestfailed", on_failure))
    for name, handler in handlers:
        page.on(name, handler)
    passed = False
    try:
        with ExitStack() as stack:
            stack.enter_context(patch.object(devices, "dispatch", new=observe_dispatch))
            # _snapshot entry follows DeviceWeb.lock acquisition. A gap from
            # dispatch to snapshot therefore isolates serialization from IO.
            stages = (
                (devices, ("_snapshot", "_saved", "_paused_hosts", "_ownership",
                           "collection_cadence", "_history_storage")),
                (devices.profiles, ("shared_credentials", "exception_metadata",
                                    "device_batch_reviews", "hostnames", "device_role")),
                (devices.operations, ("cluster_sources",)),
                (devices.operations.v15.control_ledger, ("blocking_actions",)),
            )
            for target, names in stages:
                for name in names:
                    method = getattr(target, name, None)
                    if callable(method):
                        stack.enter_context(patch.object(target, name,
                            new=timed_stage(name, method)))
            select_bss()
            expect(opener).to_be_enabled(timeout=1800)
            passed = True
    finally:
        measured = elapsed()
        server_at_deadline = list(server_events)
        stages_at_deadline = list(snapshot_stages)
        for name, handler in handlers:
            page.remove_listener(name, handler)
        try:
            # DOM reason and pager are reduced to fixed labels, never row text.
            dom = page.evaluate(r"""() => {
                const text = id => document.getElementById(id)?.textContent || "";
                const pager = text("page");
                return {
                    selected_bss: document.getElementById("table")?.value === "SSID / BSSID",
                    disabled: document.getElementById("ssid-choice")?.getAttribute("aria-disabled") === "true",
                    reason: text("ssid-reason") ? "not_applicable" : "none",
                    availability: text("ssid-availability") === "현재 범위 0건" ? "no_match" : "none",
                    pager: pager.includes("조회 중") ? "pending" :
                        pager.includes("조회할 수 없습니다") ? "unavailable" :
                        /\d+행/.test(pager) ? "rows" : "other"
                };
            }""")
            payloads = []
            for request in replies:
                reply = request.response()
                if reply is None:
                    continue
                try:
                    data = reply.json()
                    table = data.get("table") if isinstance(data, dict) else None
                    table = table if isinstance(table, dict) else {}
                    flags = table.get("filter_capabilities")
                    payloads.append({"status": reply.status, "ssid_capable":
                        flags.get("ssid") is True if isinstance(flags, dict) else None,
                        "rows": len(table["rows"]) if isinstance(table.get("rows"), list) else None,
                        "options": len(table["ssid_options"]) if isinstance(table.get("ssid_options"), list) else None})
                except Exception:
                    payloads.append({"status": reply.status, "body_unavailable": True})
            print("SSID_INITIAL_READINESS " + json.dumps({
                "passed": passed, "assertion_ms": measured, "events": list(events),
                "replies": payloads, "dom": dom, "server": server_at_deadline, "stages": stages_at_deadline
            }, sort_keys=True), flush=True)
        except Exception:
            print("SSID_INITIAL_READINESS " + json.dumps({
                "passed": passed, "assertion_ms": measured, "events": list(events),
                "dom_evidence_unavailable": True, "server": server_at_deadline, "stages": stages_at_deadline
            }, sort_keys=True), flush=True)


def verify(browser, server):
    with tempfile.TemporaryDirectory() as root, server(root) as (base, token, devices):
        config = dict(action="configure", username="fixture", password="fixture-only-password", remember=False,
                      hosts=["192.0.2.1", "192.0.2.2"])
        devices.dispatch(config)
        names = ["Group"] * 101 + ["", "미확인", "전체", "<strong>fixture</strong>", "After page 1"]
        set_fixture(devices, "WLC-1", names)
        set_fixture(devices, "WLC-2", ["Other"])
        page = browser.new_page(viewport={"width": 1280, "height": 800})
        page_errors = []
        page.on("pageerror", lambda error: page_errors.append(str(error)))
        try:
            page.goto(base + "devices#settings=" + token)
            expect(page.locator("#test-summary")).to_contain_text("등록 2대")
            expect(page.locator("#settings-open-overview")).to_be_visible()
            page.locator("[data-view=observations]").click()
            open_command_browser(page)
            opener = page.locator("#ssid-choice")
            query = page.locator("#ssid-query")
            next_page = page.locator("#next")
            previous = page.locator("#previous")
            rows = page.locator("#readings tbody tr")
            pager = page.locator("#page")
            five = page.locator('[data-band="5GHz"]')
            all_bands = page.locator('[data-band="all"]')
            expect_initial_ssid_ready(page, opener, lambda: page.locator("#table").select_option(BSS),
                                      devices=devices)
            expect(rows).to_have_count(100)
            five.click()
            expect(five).to_have_attribute("aria-pressed", "true")
            opener.click()
            for label in ("전체 SSID", "(빈 SSID)", "“미확인”", "“전체”", "“After page 1”", "“<strong>fixture</strong>”"):
                expect(page.get_by_role("option", name=label, exact=True)).to_be_visible()
            expect(page.locator("#ssid-options strong")).to_have_count(0)
            query.fill("page 1")
            expect(rows).to_have_count(100)
            query.press("Escape")
            expect(opener).to_be_focused()
            opener.click()
            query.fill("roup")
            query.press("ArrowDown")
            query.press("Enter")
            expect(opener).to_be_focused()
            expect(pager).to_contain_text("101행")
            next_page.click()
            expect(pager).to_contain_text("2/2")
            expect(rows).to_have_count(1)
            set_fixture(devices, "WLC-1", ["Group"])
            # The ordinary polling timer must retain both filters and clamp the page.
            expect(pager).to_contain_text("1/1", timeout=8000)
            expect(rows).to_have_text("LAB-APGroupLAB-BSS5GHz")
            expect(previous).to_be_disabled()
            expect(next_page).to_be_disabled()

            set_fixture(devices, "WLC-1", ["Other"])
            page.evaluate("window.awqmRefreshDevices()")
            expect(pager).to_contain_text("0행")
            expect(page.locator("#ssid-availability")).to_have_text("현재 범위 0건")
            expect(opener).to_have_text("“Group”")
            page.locator("#observation-query").fill("LAB-AP")
            page.locator("#observation-search button[type=submit]").click()
            expect(page.locator("#source-results tr")).to_have_count(2)
            expect(rows).to_contain_text("필터 조건")
            page.locator("#clear-search").click()

            page.locator("#table").select_option("Radio")
            expect(opener).to_be_disabled()
            expect(page.locator("#ssid-reason")).to_contain_text("이 표에는 적용하지 않음")
            expect(rows).to_have_count(1)
            expect(rows).to_contain_text("5GHz")
            page.locator("#table").select_option("AP")
            expect(five).to_be_disabled()
            page.locator("#table").select_option(BSS)
            expect(opener).to_have_text("“Group”")
            expect(five).to_have_attribute("aria-pressed", "true")
            expect(pager).to_contain_text("0행")
            assert not devices.monitor.requests
            # Starting/stopping routine collection is explicit and keeps the chosen filters.
            page.locator("[data-view=overview]").click()
            expect(page.locator("#overview-start")).to_be_hidden()
            action = page.locator("#header-collection-action")
            expect(action).to_contain_text("정기 수집 시작")
            starts = []
            page.on("request", lambda r: starts.append(1) if r.url.endswith("/api/desktop/devices")
                    and r.post_data_json.get("action") in ("startup_begin","start_selected") else None)
            action.click()
            confirm = page.locator("#start-selected")
            expect(confirm).to_be_enabled()
            assert not starts and not devices.monitor.requests
            confirm.evaluate("button => {button.click(); button.click();}")
            expect(action).to_contain_text("정기 수집 중지")
            assert len(starts) == 1, starts
            page.locator("#nav [data-view=observations]").click()
            open_command_browser(page)
            try:
                expect(page.locator("#test-results tr[data-test-status=success]")).to_have_count(2)
            except AssertionError:
                # Discriminate delayed UI from a single admitted fixture start.
                # Only fixture slot labels and fixed status attributes, never credentials.
                statuses=page.locator("#test-results tr").evaluate_all(
                    "rows=>rows.map(row=>({state:row.dataset.testStatus||null}))")
                print("COLLECTION_START_STATUS",json.dumps({"states":statuses,
                    "synthetic_starts":devices.monitor.requests,"header_requests":len(starts)}),flush=True)
                raise
            expected_starts = [("WLC-1", False), ("WLC-2", False)]
            assert devices.monitor.requests == expected_starts
            expect(opener).to_have_text("“Group”")
            page.evaluate("() => act({action:'stop', id:selected}, '중지')")
            expect(opener).to_have_text("“Group”")
            expect(pager).to_contain_text("0행")
            for width in (360, 768, 1280):
                page.set_viewport_size({"width": width, "height": 800})
                expect(opener).to_be_visible()
                expect(page.locator("#ssid-availability")).to_be_visible()
                assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
            expect(page.locator("#capture-view [data-band], #capture-view #ssid-query")).to_have_count(0)

            # Resolve a former choice after the newer request has already rendered.
            set_fixture(devices, "WLC-1", ["Group"])
            page.evaluate("""() => {
                const original = window.fetch;
                window.fetch = async (...args) => {
                  const response = await original(...args);
                  const req = JSON.parse(args[1].body);
                  if (req.filters?.band === '2.4GHz' && !window.held) {
                    await new Promise(resolve => { window.held = resolve; document.body.dataset.held = "true"; });
                  }
                  return response;
                };
            }""")
            page.locator('[data-band="2.4GHz"]').click()
            expect(page.locator("body")).to_have_attribute("data-held", "true")
            all_bands.click()
            expect(all_bands).to_have_attribute("aria-pressed", "true")
            expect(pager).to_contain_text("1행")
            page.evaluate("async () => { window.held(); await new Promise(requestAnimationFrame); }")
            expect(all_bands).to_have_attribute("aria-pressed", "true")
            expect(pager).to_contain_text("1행")
            expect(rows).to_contain_text("Group")
            set_fixture(devices, "WLC-1", ["Other"])

            # A successful local configure clears filters even if the account did not change.
            page.evaluate("(body) => act(body, '저장')", config)
            expect(opener).to_have_text("전체 SSID")
            expect(rows).to_contain_text("Other")
            five.click()
            opener.click()
            query.fill("Other")
            query.press("Enter")
            expect(opener).to_have_text("“Other”")
            # Same username and host list, changed password in another tab, with an unsaved local edit.
            opener.click()
            query.fill("old-query")
            open_settings_category(page, "장비 관리")
            page.locator("#username").fill("unsaved")
            devices.dispatch(dict(config, password="fixture-b"))
            set_fixture(devices, "WLC-1", ["Current scope"])
            with page.expect_response(lambda r: r.url.endswith("/api/desktop/devices")
                                      and r.request.post_data_json.get("action") == "read"):
                page.evaluate("window.awqmRefreshDevices()")
            expect(page.locator("#username")).to_have_value("unsaved")
            page.once("dialog", lambda dialog: dialog.accept())
            page.locator("[data-view=observations]").click()
            open_command_browser(page)
            expect(opener).to_have_text("전체 SSID")
            expect(all_bands).to_have_attribute("aria-pressed", "true")
            expect(query).to_have_value("")
            expect(query).to_be_hidden()
            expect(page.locator("#ssid-options [role=option]")).to_have_count(0)
            expect(page.locator("#readings")).not_to_contain_text("Other")

            set_fixture(devices, "WLC-1", ["PrivateFixture"])
            page.evaluate("window.awqmRefreshDevices()")
            expect(rows).to_contain_text("PrivateFixture")
            del devices.monitor.states["WLC-1"]["row_filter_keys"][BSS]
            page.evaluate("window.awqmRefreshDevices()")
            expect(page.locator("#notice")).to_contain_text("정확한 필터")
            expect(page.locator("#readings")).not_to_contain_text("PrivateFixture")
            expect(pager).not_to_contain_text("0행")
            set_fixture(devices, "WLC-1", ["PrivateFixture"])
            page.evaluate("window.awqmRefreshDevices()")
            expect(rows).to_contain_text("PrivateFixture")
            five.click()
            opener.click()
            query.fill("Private")
            # Failed HTTP authorization must clear any rendered privileged results and selection.
            page.route("**/api/desktop/devices", lambda route: route.fulfill(
                status=403, content_type="application/json", body='{"error":"session expired"}'))
            page.evaluate("window.awqmRefreshDevices()")
            expect(page.locator("#notice")).to_contain_text("session expired")
            expect(opener).to_have_text("전체 SSID")
            expect(query).to_have_value("")
            expect(query).to_be_hidden()
            expect(page.locator("#ssid-options [role=option]")).to_have_count(0)
            expect(page.locator("#readings")).not_to_contain_text("PrivateFixture")
            assert not page_errors, page_errors
            assert devices.monitor.requests == expected_starts, "Filtering unexpectedly contacted a device"
        finally:
            page.close()
