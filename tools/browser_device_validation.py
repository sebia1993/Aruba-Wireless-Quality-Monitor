"""Actual Chromium exercise of the localhost settings UI with a deterministic collector."""
from tools.command_browser import open_command_browser
from tools.ui3_routes import expand_advanced_settings
from contextlib import contextmanager
from concurrent.futures import Future
import json
import re
from pathlib import Path
import tempfile
import threading
import time

from playwright.sync_api import sync_playwright, expect
from tools.browser_observation_filters import verify as verify_filters
from awqm.device_profiles import Profiles
from awqm.device_web import DeviceWeb
from awqm.desktop_web import desktop_server
from awqm.cli_response import ParseContext, legacy_reply
from awqm.aos8 import ParseError, radio_summary


from awqm.local_capture import CaptureStore


class Monitor:
    def __init__(self, profiles):
        self.profiles = profiles
        self.captures = CaptureStore()
        self.states = {}
        self.requests = []
        self.names = {}
        self.interval = 60
        self.incomplete_radio = False

    def configure_interval(self, seconds):
        self.interval = seconds

    def reset_login_block(self):
        pass

    def state(self, id):
        return self.states.get(id, {})

    def tray_metadata(self, ids):
        return tuple({"id": dev_id, **{k: self.state(dev_id).get(k) for k in (
            "memory", "hostname", "hostname_status", "running", "status", "connection", "observed_at")},
            "sources": self.state(dev_id).get("sources", ())} for dev_id in ids)

    def publish_recent(self, owner, command, *, marker, status="parsed", transport="complete",
                       mode="routine", diagnostics=None, blocks=None, truncated=False):
        epoch = self.captures.identity_epoch(owner)
        run = self.captures.begin_recent(owner, epoch, f"tok-{owner}", mode=mode)
        raw_bytes = (marker + "\x1b[2C<script>fixture()</script>\r\n").encode()
        run.receive(command, raw=raw_bytes, normalized=marker, status=transport,
                    page_transitions=0, prompt_seen=transport in ("complete", "capture_limit"), truncated=truncated)
        diag = {"command_key": command, "structure": {"trace": {
            "run_id": run.run_id, "storage_kind": "memory", "stored_rows": 2, "projected_rows": 2,
            "separated_rows": 2, "converted_rows": 2, "expected_rows": 2,
        }}}
        if diagnostics:
            diag.update(diagnostics)
        table_blocks = blocks if blocks is not None else [{"kind": "selected", "columns": ["Name"], "rows": [[marker]]}]
        run.finish(command, marker, {"blocks": table_blocks}, diag, status=status)
        meta = self.captures.publish_recent(run)[command]
        return run.run_id, meta, diag

    def start(self, profile, password, *, probe=False, preflight=False):
        self.requests.append((profile.id, probe))
        authenticated = profile.username == "fixture" and password == "fixture-only-password"
        fingerprint = "SHA256:" + "A" * 43
        if authenticated:
            # Model the host-key pin written by the SSH transport to this temporary profile store.
            with self.profiles._database() as db:
                db.execute("INSERT OR IGNORE INTO ssh_host_keys(host,port,fingerprint) VALUES(?,22,?)",
                           (profile.host, fingerprint))
        success = authenticated and profile.id != "WLC-7"
        has_name = success and profile.id != "WLC-6"
        collecting = success and not probe
        lookup = "confirmed" if has_name else "permission_denied" if success else "unknown"
        routine_sources = []
        if collecting:
            radio_run, _, radio_diag = self.publish_recent(
                profile.id, "show ap radio-summary", marker=f"ROUTINE-{profile.id}-RADIO-V1",
                status="partial" if self.incomplete_radio else "parsed",
                transport="pager_incomplete" if self.incomplete_radio else "complete",
            )
            cpu_run, _, cpu_diag = self.publish_recent(
                profile.id, "show cpuload", marker=f"ROUTINE-{profile.id}-CPU-V1", mode="routine",
            )
            routine_sources = [
                dict(command="show ap radio-summary", label="Radio",
                     status="partial" if self.incomplete_radio else "parsed", rows=2,
                     run_id=radio_run, diagnostics=radio_diag, last_success_at=1700000000, next_due_at=1700000060),
                dict(command="show cpuload", label="CPU", status="parsed", rows=None,
                     run_id=cpu_run, diagnostics=cpu_diag, last_success_at=1700000000, next_due_at=1700000060),
            ]
        self.states[profile.id] = dict(profile=profile, running=collecting,
            status=("조회 완료" if collecting else "연결 성공") if success else
                   ("CLI 열기 실패" if authenticated else "인증 실패"),
            hostname=self.names.get(profile.id, "fixture-" + profile.id) if has_name else None,
            hostname_checked_at=1700000000 if has_name else None, hostname_status=lookup,
            host_key_fingerprint=fingerprint if authenticated else None,
            connection="SSH 인증 성공" if authenticated else "SSH 인증 실패", cli="조회 완료" if collecting else "미실행",
            observed_at=1700000000 if collecting else None,
            observation="정상 관측" if collecting else "미측정",
            sources=routine_sources,
            row_filter_keys={"Radio": ({"band": "5GHz", "ssid": None}, {"band": "2.4GHz", "ssid": None})} if collecting else {},
            tables={"Radio": (("AP 이름", "대역", "채널", "모드", "이용률(%)", "간섭(%)", "노이즈(dBm)", "연결 수", "Radio ID", "Radio 시각", "연결 수 시각"),
                              [(f"AP-{profile.id}-1", "5GHz", "36", "AP", "10", "1", "-94", "1", "r1", "2026-12-03 00:00:00", "2026-12-03 00:00:00"),
                               (f"AP-{profile.id}-2", "2.4GHz", "6", "AP", "12", "2", "-95", "2", "r2", "2026-12-03 00:00:00", "2026-12-03 00:00:00")])} if collecting else {})
        if preflight and probe and success:
            self.states[profile.id]["preflight"]=dict(paging="denied",cpu="parsed",radio="parsed",
                                                       active="permission_denied")
        future = Future()
        future.set_result("success" if success else "failed" if authenticated else "auth_failed")
        return future

    def stop(self, id):
        if id in self.states:
            self.states[id].update(running=False, status="중지됨")

    def stop_all(self):
        for id in self.states:
            self.stop(id)

    def ownership_state(self):
        return "active" if any(s["running"] for s in self.states.values()) else "idle"

    def forget(self, id):
        self.states.pop(id, None)

    def close(self):
        self.captures.close()


@contextmanager
def server(root, *, core_only=True,lifecycle=lambda:"running"):
    profiles = Profiles(root)
    devices = DeviceWeb(profiles, Monitor(profiles), core_only=core_only)
    token = "browser-test-" + "a" * 40
    with desktop_server(0, settings_token=token, devices=devices,lifecycle=lifecycle) as http:
        # A closed browser can leave the last audit read in flight. Have the
        # fixture server join handlers before Windows removes the profile.
        http.daemon_threads = False
        worker = threading.Thread(target=http.serve_forever, daemon=True)
        worker.start()
        try:
            yield f"http://127.0.0.1:{http.server_port}/", token, devices
        finally:
            http.shutdown()
            worker.join()
            http.server_close()
            devices.close()


def verify_missing_structure(browser):
    """A missing formatter must not suppress known observations or their source rows."""
    with tempfile.TemporaryDirectory() as tmp, server(tmp) as (base, token, devices):
        devices.profiles.configure_shared("fixture", "fixture-only-password", False, ["192.0.2.1", "192.0.2.2"])
        page = browser.new_page(viewport={"width": 1150, "height": 800})
        errors = []
        page.on("pageerror", lambda error: errors.append(error.name))
        page.route("**/cli-structure.js", lambda route: route.abort())
        try:
            with page.expect_event("requestfailed", predicate=lambda r: r.url.endswith("/cli-structure.js")):
                page.goto(base + "devices#settings=" + token)
            page.locator("#start").click()
            expect(page.locator("#test-summary")).to_have_text("점검 중인 장비 2 / 2대", timeout=10000)
            open_command_browser(page)
            panel = page.locator("#source-diagnostics-panel > summary")
            expect(panel).to_be_visible()
            panel.click()
            row = page.locator('#source-results tr[data-slot="WLC-1"][data-command="show ap radio-summary"]')
            expect(row).to_be_visible()
            row.locator(".diag-details > summary").click()
            expect(row.locator(".diag-list")).to_contain_text("새로고침")
            row.locator(".raw-open").click()
            expect(page.locator("#capture-data pre.cli-raw-output")).to_contain_text("ROUTINE-WLC-1-RADIO-V1")
            expect(page.locator("#capture-data")).to_contain_text("새로고침")
            page.keyboard.press("Escape")
            expect(page.locator("#capture-view")).to_be_hidden()
            assert not errors and len(devices.monitor.requests) == 2
        finally:
            page.close()


def verify_capture(browser):
    def action_response(response, endpoint, action):
        request = response.request
        return (request.method == "POST" and request.url.endswith(endpoint)
                and request.post_data_json.get("action") == action)

    def save_password(page, password):
        page.locator('[data-settings-tab="devices"]').click()
        page.locator("#password").fill(password)
        page.once("dialog",lambda dialog: dialog.accept())
        with page.expect_response(lambda response: action_response(response, "/api/desktop/devices", "configure")) as pending:
            page.locator("#save").click()
        response = pending.value
        assert response.status == 200 and response.json().get("ok") is True
        # A disabled Save button also describes the in-flight busy state. Observe
        # the finished action and its refresh before depending on new credentials.
        page.wait_for_function("() => !busy && !edited && snapshot?.account?.has_password", timeout=10000)
        expect(page.locator("#password")).to_have_value("")
        expect(page.locator("#save")).to_be_disabled()
        assert devices.profiles.shared_credentials()[1] == password

    def start_routine(page):
        previous = page.evaluate("""() => snapshot?.slots[0]?.sources.find(
            s => s.command === 'show ap radio-summary')?.run_id || null""")
        page.locator("#device-nav [data-view=settings]").click()
        # With a second WLC still running the unified action stops the group
        # first. Verify the stop and the transition back to Start explicitly.
        toggle = page.locator("#start")
        expect(toggle).to_be_enabled()
        if toggle.get_attribute("data-toggle-state") == "running":
            expect(toggle).to_have_text("점검 중지")
            with page.expect_response(lambda r: action_response(r, "/api/desktop/devices", "stop_all")) as stop:
                toggle.click()
            assert stop.value.status == 200 and stop.value.json().get("stopped") is True
        expect(toggle).to_have_attribute("data-toggle-state", "idle")
        expect(toggle).to_have_text("점검 시작")
        with page.expect_response(lambda r: action_response(r, "/api/desktop/devices", "start_all")) as pending:
            page.locator("#start").click()
        assert pending.value.status == 200
        page.wait_for_function("""previous => {
            const source = snapshot?.slots[0]?.sources.find(s => s.command === 'show ap radio-summary');
            return !busy && !snapshot.testing && source?.run_id && source.run_id !== previous &&
                source.capture?.snapshot_id && source.capture.run_id === source.run_id;
        }""", arg=previous, timeout=10000)
        expect(page.locator("#heading")).to_have_text("AP 장애 분석")
        open_command_browser(page)

    with tempfile.TemporaryDirectory() as tmp, server(tmp) as (base, token, devices):
        devices.profiles.configure_shared("fixture", "fixture-only-password", False, ["192.0.2.1", "192.0.2.2"])
        ctx = browser.new_context(permissions=["clipboard-read", "clipboard-write"], viewport={"width":1150,"height":800})
        try:
            page = ctx.new_page()
            events = []
            open_keys = []
            errors = []
            page.on("pageerror", lambda e: errors.append(str(e)))
            def track_request(req):
                if req.url.endswith("/api/desktop/local-capture"):
                    body = req.post_data_json
                    events.append(body["action"])
                    if body["action"] == "open":
                        open_keys.append((page, body["view"]))
            page.on("request", track_request)
            page.goto(base + "devices#settings=" + token)

            # Fail on incomplete delivery even when the degraded panel can still be used.
            assert page.evaluate("""() => typeof cliStructureLines === 'function' &&
                typeof captureEditor !== 'undefined' && typeof renderParsedTables === 'function' &&
                !!window.localCapture"""), "missing desktop diagnostic script"
            # A routine start supplies reopenable observations without extra SSH.
            page.locator("#start").click()
            expect(page.locator("#heading")).to_have_text("AP 장애 분석")
            open_command_browser(page)
            expect(page.locator("#capture-controls, #capture-start, #capture-enable, #capture-detail, #capture-target, "
                                "#capture-pattern, #capture-copy, #capture-copy-status")).to_have_count(0)
            # Navigation follows the start acknowledgement; later WLC logins run
            # on the sequential worker. Wait for the UI to observe the finished
            # intended batch before recording the exact no-extra-SSH baseline.
            expect(page.locator("#test-summary")).to_have_text("점검 중인 장비 2 / 2대", timeout=10000)
            for owner in ("WLC-1", "WLC-2"):
                started = page.locator(f'#test-results tr[data-id="{owner}"]')
                expect(started).to_have_attribute("data-test-status", "success")
                expect(started).to_have_attribute("data-connected", "true")
                expect(started).to_have_attribute("data-observation", "ok")
            requests_after_start = len(devices.monitor.requests)
            assert requests_after_start == 2, devices.monitor.requests
            # Raw marker must NOT appear in main page before opening modal, and source diagnostics starts collapsed.
            expect(page.locator("body")).not_to_contain_text("ROUTINE-WLC-1-RADIO-V1")
            expect(page.locator("#source-diagnostics-panel")).not_to_have_attribute("open", "")
            page.locator("#source-diagnostics-panel > summary").click()
            expect(page.locator("#source-diagnostics-panel")).to_have_attribute("open", "")

            source_row = page.locator('#source-results tr[data-slot="WLC-1"][data-command="show ap radio-summary"]')
            opener = source_row.locator(".raw-open")
            opener.click()
            expect(page.locator("#capture-notice")).to_contain_text("일반 점검에서 수집한 원문")
            expect(page.locator("#capture-data pre.cli-raw-output")).to_have_count(1)
            expect(page.locator("#capture-data .capture-raw-console")).to_have_count(1)
            raw_console = page.locator("#capture-data details").nth(0).locator(".capture-raw-console")
            expect(raw_console).to_have_count(1)
            expect(raw_console.locator("pre.capture-raw-console__text")).to_have_class(re.compile(r"\bcli-raw-output\b"))
            raw_style = raw_console.locator("pre").evaluate("""node => {
                const style = getComputedStyle(node);
                return [style.whiteSpace, style.overflowX, style.fontWeight, style.color, style.backgroundColor];
            }""")
            assert raw_style == ["pre", "auto", "700", "rgb(255, 255, 255)", "rgb(21, 35, 54)"]
            expect(raw_console.locator(".capture-raw-console__title")).to_have_text("CLI OUTPUT")
            expect(raw_console.locator(".capture-raw-console__value")).to_have_text("show ap radio-summary")
            expect(page.locator("#capture-data pre").first).to_have_class(re.compile(r"\bcli-raw-output\b"))
            expect(page.locator(".normalized-body")).not_to_have_class(re.compile(r"\bcli-raw-output\b"))
            expect(page.locator("#capture-data details").nth(1).locator(".capture-raw-console")).to_have_count(0)
            expect(page.locator("#capture-data details").nth(2).locator(".capture-raw-console")).to_have_count(0)
            expect(page.locator("#capture-data pre").first).to_contain_text("ROUTINE-WLC-1-RADIO-V1\\x1b")
            expect(page.locator(".normalized-body")).to_have_text("ROUTINE-WLC-1-RADIO-V1")
            expect(page.locator("#capture-data script")).to_have_count(0)
            # Close and reopen -> still readable, zero collector calls.
            page.locator("#capture-close").click()
            expect(page.locator("#capture-view")).not_to_be_visible()
            opener.click()
            expect(page.locator("#capture-data pre").first).to_contain_text("ROUTINE-WLC-1-RADIO-V1")
            # Reload tab and reopen -> still readable without precision mode or SSH.
            page.reload()
            page.locator("#device-nav [data-view=observations]").click()
            open_command_browser(page)
            expect(page.locator("#source-diagnostics-panel")).not_to_have_attribute("open", "")
            page.locator("#source-diagnostics-panel > summary").click()
            opener.click()
            expect(page.locator("#capture-data pre").first).to_contain_text("ROUTINE-WLC-1-RADIO-V1")
            assert len(devices.monitor.requests) == requests_after_start

            historic_binding = page.evaluate("""() => {
                const slot=snapshot.slots.find(slot=>slot.id==="WLC-1");
                const source=slot.sources.find(item=>item.command==="show ap radio-summary");
                return {owner:slot.id,command:source.command,snapshot_id:source.capture.snapshot_id,
                        run_id:source.capture.run_id,captured_at:source.capture.captured_at};
            }""")
            # 2) While modal is open, publish newer routine snapshot -> open dialog stays pinned to V1 and offers explicit switch.
            v2_run, _, v2_diag = devices.monitor.publish_recent(
                "WLC-1", "show ap radio-summary", marker="ROUTINE-WLC-1-RADIO-V2", mode="routine",
            )
            devices.monitor.states["WLC-1"]["sources"][0].update(run_id=v2_run, diagnostics=v2_diag)
            page.evaluate("() => refresh()")
            expect(page.locator("#capture-update")).to_be_visible()
            expect(page.locator("#capture-data pre").first).to_contain_text("ROUTINE-WLC-1-RADIO-V1")
            # Open the retained first run in a second tab while a newer run is current.
            # This exercises the presentation side of the server-validated Incident binding.
            evidence_page=ctx.new_page()
            try:
                evidence_page.goto(base + "#settings=" + token)
                evidence_page.wait_for_function("() => snapshot?.slots[0]?.sources?.length > 0")
                assert evidence_page.evaluate("binding => localCapture.openEvidence(binding)", historic_binding)
                expect(evidence_page.locator("#capture-data pre").first).to_contain_text("ROUTINE-WLC-1-RADIO-V1")
                expect(evidence_page.locator("#capture-data")).not_to_contain_text("ROUTINE-WLC-1-RADIO-V2")
                expect(evidence_page.locator("#capture-command")).to_be_disabled()
                expect(evidence_page.locator("#capture-update")).to_be_hidden()
                evidence_page.locator("#capture-close").click()
                mismatch={**historic_binding, "captured_at":historic_binding["captured_at"]-1}
                evidence_page.evaluate("binding => localCapture.openEvidence(binding)", mismatch)
                expect(evidence_page.locator("#capture-notice")).to_contain_text("일치하지 않습니다.")
                expect(evidence_page.locator("#capture-data")).to_be_empty()
                assert len(devices.monitor.requests)==requests_after_start
            finally:
                evidence_page.close()
            page.locator("#capture-latest").click()
            expect(page.locator("#capture-data pre").first).to_contain_text("ROUTINE-WLC-1-RADIO-V2")
            expect(page.locator("#capture-update")).to_be_hidden()

            # 3) Changing main table / search / page must NOT alter fixed snapshot diagnostics; page context stays separate.
            fixed_before = page.locator("#capture-snapshot-diagnostics").inner_text()
            page.evaluate("() => { document.getElementById('table').value = 'Radio'; return refresh(); }")
            expect(page.locator("#capture-page-context")).to_contain_text("현재 페이지 행 2")
            page.evaluate("() => { document.getElementById('table').value = '장비'; return refresh(); }")
            expect(page.locator("#capture-page-context")).to_contain_text("현재 페이지 행 미확인")
            assert page.locator("#capture-snapshot-diagnostics").inner_text() == fixed_before
            page.locator("#capture-close").click()

            # 4) Whole-WLC search: while WLC-1 is selected, open WLC-2 raw viewer and keep WLC-2 across async refresh.
            page.locator("#table").select_option("Radio")
            page.locator("#observation-query").fill("AP-WLC-2-1")
            page.locator("#observation-search button[type=submit]").click()
            expect(page.locator("#search-source-header")).to_be_visible()
            wlc2_opener = page.locator('#source-results tr[data-slot="WLC-2"][data-command="show ap radio-summary"] .raw-open')
            wlc2_opener.click()
            expect(page.locator("#capture-data pre").first).to_contain_text("ROUTINE-WLC-2-RADIO-V1")
            page.evaluate("() => refresh()")
            expect(page.locator("#capture-view")).to_be_visible()
            expect(page.locator("#capture-data pre").first).to_contain_text("ROUTINE-WLC-2-RADIO-V1")
            page.locator("#capture-close").click()
            page.locator("#clear-search").click()

            # 5) Second tab gets its OWN fresh grant key for the same allowed recent snapshot (never reuses tab 1's key).
            second = ctx.new_page()
            second_open_keys = []
            second.on("request", lambda req: second_open_keys.append(req.post_data_json["view"])
                      if req.url.endswith("/api/desktop/local-capture") and req.post_data_json["action"] == "open" else None)
            second.goto(base + "devices#settings=" + token)
            second.locator("#device-nav [data-view=observations]").click()
            open_command_browser(second)
            expect(second.locator("#source-diagnostics-panel")).not_to_have_attribute("open", "")
            second.locator("#source-diagnostics-panel > summary").click()
            second.locator('#source-results tr[data-slot="WLC-1"][data-command="show ap radio-summary"] .raw-open').click()
            expect(second.locator("#capture-data pre").first).to_contain_text("ROUTINE-WLC-1-RADIO-V2")
            assert second_open_keys and second_open_keys[-1] not in [k for _, k in open_keys]
            second.locator("#capture-close").click()
            assert len(devices.monitor.requests) == requests_after_start

            # 6) Normal stop preserves recent snapshot with stopped notice; situational notices (CPU gate, parse_error, evicted, not_collected).
            second.locator("#device-nav [data-view=settings]").click()
            second.locator("#slot").select_option("WLC-1")
            second.locator("#stop").click()
            # Busy also disables Stop. Wait for both tabs to render the stopped slot before opening its snapshot.
            expect(second.locator('#test-results tr[data-id="WLC-1"]')).to_contain_text("점검 중지 · 이전 값")
            expect(second.locator("#stop")).to_be_disabled()
            page.evaluate("window.awqmRefreshDevices()")
            expect(page.locator('#test-results tr[data-id="WLC-1"]')).to_contain_text("점검 중지 · 이전 값")
            opener.click()
            expect(page.locator("#capture-notice")).to_contain_text("점검 중지 · 마지막 수집 원문")
            expect(page.locator("#capture-data pre").first).to_contain_text("ROUTINE-WLC-1-RADIO-V2")
            page.locator("#capture-close").click()

            # Situational notices: CPU gate (previous_attempt), parse_error with previous good observation, evicted, not_collected.
            devices.monitor.states["WLC-1"]["sources"][0]["status"] = "cpu_protection"
            page.evaluate("window.awqmRefreshDevices()")
            expect(source_row).to_contain_text("CPU 보호로 보류")
            opener.click()
            expect(page.locator("#capture-notice")).to_contain_text("이번 주기 미실행 · 아래 원문은 이전 실행")
            page.locator("#capture-close").click()

            err_run, _, err_diag = devices.monitor.publish_recent(
                "WLC-1", "show ap radio-summary", marker="ROUTINE-WLC-1-ERR", status="parse_error",
                transport="capture_limit", diagnostics={
                    "reason_code": "AMBIGUOUS_TABLE_BLOCKS", "source_kind": "synthetic",
                    "prompt_status": "matched", "echo_status": "matched",
                    "structure": {"stage1": {"full_response_footer_count": 1, "stopped_header_number": 2}},
                }, truncated=True,
            )
            devices.monitor.states["WLC-1"]["sources"][0].update(
                status="parse_error", run_id=err_run, diagnostics=err_diag, last_success_at=1700000000,
            )
            page.evaluate("window.awqmRefreshDevices()")
            expect(source_row).to_contain_text("응답 해석 실패")
            opener.click()
            expect(page.locator("#capture-notice")).to_contain_text("최근 시도는 파싱 실패 · 관측 표는 마지막 정상값을 표시 중")
            expect(page.locator("#capture-notice")).to_contain_text("①·②는 수신 응답의 앞부분만 표시합니다.")
            expect(page.locator("#capture-notice")).not_to_contain_text("부분 수집")
            expect(page.locator("#capture-snapshot-diagnostics")).to_contain_text("전체 응답에서 찾은 합계 줄 · 1개")
            expect(page.locator("#capture-snapshot-diagnostics")).to_contain_text("2번째 머리글에서 파싱 중단")
            page.locator("#capture-close").click()

            # Evicted notice when a snapshot was evicted by memory budget.
            from awqm.local_capture import CaptureMetadata
            with devices.captures._lock:
                devices.captures._latest.pop(("WLC-1", "show ap database long"), None)
                devices.captures._latest_meta[("WLC-1", "show ap database long")] = CaptureMetadata(
                    snapshot_id=None, run_id="1" * 32, captured_at=1700000000,
                    availability="evicted", relation="previous_attempt", mode="routine",
                    command="show ap database long",
                )
            devices.monitor.states["WLC-1"]["sources"].append(
                dict(command="show ap database long", label="AP 목록", status="parsed", last_success_at=1700000000)
            )
            page.evaluate("window.awqmRefreshDevices()")
            page.locator('#source-results tr[data-slot="WLC-1"][data-command="show ap database long"] .raw-open').click()
            expect(page.locator("#capture-notice")).to_contain_text("보관 한도로 원문이 제거되었습니다")
            page.locator("#capture-close").click()

            # Not collected notice for a command with no snapshot yet.
            devices.monitor.states["WLC-1"]["sources"].append(
                dict(command="show ap active details", label="활성 AP", status="not_run")
            )
            page.evaluate("window.awqmRefreshDevices()")
            page.locator('#source-results tr[data-slot="WLC-1"][data-command="show ap active details"] .raw-open').click()
            expect(page.locator("#capture-notice")).to_contain_text("아직 수집된 원문이 없습니다")
            expect(page.locator("#capture-notice")).not_to_contain_text("기다려")
            page.locator("#capture-close").click()

            # A fresh routine run can also produce an incomplete response.
            devices.monitor.incomplete_radio = True
            start_routine(page)
            assert not devices.captures._views
            marker = "ROUTINE-WLC-1-RADIO-V1"
            expect(page.locator("body")).not_to_contain_text(marker)
            if page.locator("#source-diagnostics-panel").get_attribute("open") is None:
                page.locator("#source-diagnostics-panel > summary").click()
            opener.click()
            expect(page.locator("#capture-notice")).to_contain_text("부분 수집")
            expect(page.locator("#capture-data pre").first).to_contain_text(marker + "\\x1b")
            expect(page.locator("#capture-data details").nth(1)).to_contain_text(marker)
            expect(page.locator("#capture-data td")).to_have_text(marker)
            expect(page.locator("#capture-data script")).to_have_count(0)
            page.locator("#capture-command").select_option("show cpuload")
            expect(page.locator("#capture-notice")).to_contain_text("수신 완료")
            expect(page.locator("#capture-data td")).to_have_text("ROUTINE-WLC-1-CPU-V1")

            # 8) Account change in second tab closes open viewer and blocks delayed open/view responses + cleans up late grants.
            reads = events.count("view")
            save_password(second, "fixture-new-password")
            expect(page.locator("#capture-view")).not_to_be_visible(timeout=8000)
            expect(page.locator("#capture-data")).to_be_empty()
            assert events.count("view") == reads
            save_password(second, "fixture-only-password")
            expect(second.locator("#save")).to_be_disabled()
            # After account change, old recent captures were revoked and diagnostics panel collapsed.
            page.evaluate("window.awqmRefreshDevices()")
            expect(page.locator("#source-diagnostics-panel")).not_to_have_attribute("open", "")
            # The previous account revision also has a collapsed panel. Its replacement
            # closes the disclosure again before rendering the revoked command row.
            page.wait_for_function("""revision => {
                const radio = snapshot?.slots.find(s => s.id === 'WLC-1')?.sources.find(
                    s => s.command === 'show ap radio-summary');
                return snapshot?.observation_scope_revision === revision &&
                    radio?.capture?.availability === 'revoked' && !radio.capture.snapshot_id;
            }""", arg=devices.observation_scope_revision, timeout=10000)
            page.locator("#source-diagnostics-panel > summary").click()
            expect(page.locator("#source-diagnostics-panel")).to_have_attribute("open", "")
            opener.click()
            expect(page.locator("#capture-notice")).to_contain_text("폐기")
            assert events.count("view") == reads
            page.locator("#capture-close").click()

            # Re-populate routine capture, hold an in-flight 'open' response, then change account in second tab.
            start_routine(page)
            if page.locator("#source-diagnostics-panel").get_attribute("open") is None:
                page.locator("#source-diagnostics-panel > summary").click()
            expect(page.locator('#source-results tr[data-slot="WLC-1"][data-command="show ap radio-summary"]')).to_be_visible()
            delayed = []
            def hold_open(route):
                if route.request.post_data_json["action"] == "open":
                    delayed.append((route, route.fetch()))
                else:
                    route.continue_()
            page.route("**/api/desktop/local-capture", hold_open)
            opener.click()
            deadline = time.monotonic() + 5
            while not delayed and time.monotonic() < deadline:
                page.wait_for_timeout(10)
            assert len(delayed) == 1
            assert delayed[0][1].status == 200 and delayed[0][1].json().get("granted") is True
            save_password(second, "fixture-third-password")
            expect(page.locator("#capture-view")).not_to_be_visible(timeout=8000)
            with page.expect_event("requestfinished", predicate=lambda req: req.url.endswith("/api/desktop/local-capture")
                                   and req.post_data_json["action"] == "open"):
                delayed[0][0].fulfill(response=delayed[0][1])
            page.bring_to_front()
            page.evaluate("() => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)))")
            expect(page.locator("#capture-data")).to_be_empty()
            second.close()
            page.unroute("**/api/desktop/local-capture")

            # Page unload releases an active routine grant.
            devices.profiles.configure_shared("fixture", "fixture-only-password", False, ["192.0.2.1"])
            page.evaluate("window.awqmRefreshDevices()")
            start_routine(page)
            if page.locator("#source-diagnostics-panel").get_attribute("open") is None:
                page.locator("#source-diagnostics-panel > summary").click()
            opener.click()
            expect(page.locator("#capture-data pre").first).to_contain_text(marker)
            page.goto("about:blank")
            deadline = time.monotonic() + 5
            while (devices.captures._views or devices.captures._grants) and time.monotonic() < deadline:
                time.sleep(.02)
            if devices.captures._views or devices.captures._grants or errors:
                raise RuntimeError(f"Capture lifecycle or view-only operation failed: {errors}")
        finally:
            ctx.close()


def verify_capture_interaction(browser):
    with tempfile.TemporaryDirectory() as tmp, server(tmp) as (base, token, devices):
        devices.profiles.configure_shared("fixture", "fixture-only-password", False, ["192.0.2.1"])
        context = browser.new_context(viewport={"width": 360, "height": 780}, has_touch=True)
        try:
            page = context.new_page()
            page.set_default_timeout(6000)
            errors = []
            page.on("pageerror", lambda e: errors.append(str(e)))
            page.goto(base + "devices#settings=" + token)
            page.locator("#start").click()
            open_command_browser(page)
            expect(page.locator("#source-diagnostics-panel")).not_to_have_attribute("open", "")
            page.locator("#source-diagnostics-panel > summary").click()
            command = "show ap radio-summary"
            opener = page.locator(f'#source-results tr[data-command="{command}"] .raw-open')
            dialog = page.locator("#capture-view")
            panel = page.locator("#capture-data")
            raw = panel.locator(".cli-raw-output")
            retry = page.get_by_role("button", name="다시 불러오기")
            expect(opener).to_be_visible()
            monitor_calls = devices.monitor.requests.copy()
            assert monitor_calls == [("WLC-1", False)]
            wide_rows = [[f"fixture-{row}-{col}" for col in range(12)] for row in range(35)]
            run_id, _, diag = devices.monitor.publish_recent("WLC-1", command, marker="RADIO-V1", blocks=[
                {"kind": "selected", "columns": [f"column-{i}" for i in range(12)], "rows": wide_rows}
            ])
            devices.monitor.states["WLC-1"]["sources"][0].update(run_id=run_id, diagnostics=diag)
            page.evaluate("() => refresh()")
            opener.click()
            expect(raw).to_contain_text("RADIO-V1")
            rect = dialog.bounding_box()
            assert rect["x"] >= 8 and rect["x"] + rect["width"] <= 352
            outside = (2, rect["y"] + 10)
            inside = (rect["x"] + 5, rect["y"] + 5)
            page.mouse.click(*inside)
            page.mouse.move(*inside)
            page.mouse.down()
            page.mouse.move(*outside, steps=5)
            page.mouse.up()
            page.mouse.click(*outside, button="right")
            page.mouse.move(*outside)
            page.mouse.down()
            page.mouse.move(outside[0], outside[1] + 30, steps=4)
            page.mouse.up()
            raw.hover()
            page.mouse.wheel(0, 180)
            scrolled = panel.locator("table").evaluate("""table => {
                let box = table.parentElement;
                while (box && !['auto','scroll'].includes(getComputedStyle(box).overflowX))
                    box = box.parentElement;
                if (!box) return false;
                box.scrollLeft = 100;
                return box.scrollLeft > 0;
            }""")
            assert scrolled
            expect(dialog).to_be_visible()
            page.evaluate("() => refresh()")  # replaces the original opener in the live table
            page.touchscreen.tap(*outside)
            expect(dialog).to_be_hidden()
            expect(panel).to_be_empty()
            expect(opener).to_be_focused()

            held = []
            pending = []
            requests = []

            def intercept(route):
                data = route.request.post_data_json
                requests.append(data)
                if pending and data["action"] == pending[0]:
                    pending.pop(0)
                    held.append((route, route.fetch()))
                else:
                    route.continue_()

            def wait_held():
                until = time.monotonic() + 5
                while not held and time.monotonic() < until:
                    page.wait_for_timeout(10)
                assert len(held) == 1
                return held.pop()

            def settle():
                page.evaluate("() => new Promise(done => requestAnimationFrame(() => requestAnimationFrame(done)))")

            page.route("**/api/desktop/local-capture", intercept)
            # A late successful open is closed, even when a new viewer is already active.
            pending.append("open")
            opener.click()
            old_open, old_response = wait_held()
            assert old_response.json()["granted"]
            expect(panel).to_have_attribute("aria-busy", "true")
            expect(page.locator("#capture-notice")).to_have_text("저장된 수집 결과를 여는 중…")
            page.keyboard.press("Escape")
            expect(dialog).to_be_hidden()
            expect(panel).to_have_attribute("aria-busy", "false")
            pending.append("view")
            opener.click()
            new_view, new_response = wait_held()
            old_key = old_open.request.post_data_json["view"]
            with page.expect_request(lambda r: r.url.endswith("/api/desktop/local-capture") and
                                     r.post_data_json == {"action": "close", "view": old_key}):
                old_open.fulfill(response=old_response)
            settle()
            expect(panel).to_have_attribute("aria-busy", "true")
            expect(panel).to_be_empty()
            new_view.fulfill(response=new_response)
            expect(raw).to_contain_text("RADIO-V1")
            expect(panel).to_have_attribute("aria-busy", "false")

            # Closing while view is pending must never reinsert private DOM.
            pending.append("view")
            page.locator("#capture-command").select_option("show cpuload")
            late_view, late_response = wait_held()
            page.mouse.click(*outside)
            expect(dialog).to_be_hidden()
            late_view.fulfill(response=late_response)
            settle()
            expect(panel).to_be_empty()
            expect(panel).to_have_attribute("aria-busy", "false")

            # A delayed failure from the old command cannot affect the current command.
            pending.append("view")
            opener.click()
            failed_view, _ = wait_held()
            page.locator("#capture-command").select_option("show cpuload")
            expect(raw).to_contain_text("CPU-V1")
            failed_view.fulfill(status=503, json={"error": "일시적인 읽기 실패"})
            settle()
            expect(retry).to_be_hidden()
            expect(raw).to_contain_text("CPU-V1")

            # Hold a second grant so the pinned V1 survives the fixture's V2 publication.
            snapshot_id = devices.captures.recent_metadata("WLC-1", command).snapshot_id
            pin = "f" * 64
            devices.captures.open_recent("WLC-1", pin, snapshot_id)
            pending.append("view")
            page.locator("#capture-command").select_option(command)
            failed_view, _ = wait_held()
            failed_view.fulfill(status=503, json={"error": "일시적인 읽기 실패"})
            expect(retry).to_be_visible()
            expect(panel).to_be_empty()
            run, _, diag = devices.monitor.publish_recent("WLC-1", command, marker="RADIO-V2")
            devices.monitor.states["WLC-1"]["sources"][0].update(run_id=run, diagnostics=diag)
            page.evaluate("() => refresh()")
            expect(page.locator("#capture-update")).to_be_visible()
            previous_opens = [r for r in requests if r["action"] == "open"]
            pending.append("open")
            retry.click()
            retry_open, retry_response = wait_held()
            page.evaluate("() => document.querySelector('#capture-retry').click()")
            settle()
            current_opens = [r for r in requests if r["action"] == "open"]
            assert len(current_opens) == len(previous_opens) + 1
            assert current_opens[-1]["snapshot_id"] == snapshot_id
            assert current_opens[-1]["view"] != previous_opens[-1]["view"]
            retry_open.fulfill(response=retry_response)
            expect(raw).to_contain_text("RADIO-V1")
            expect(retry).to_be_hidden()
            page.locator("#capture-latest").click()
            expect(raw).to_contain_text("RADIO-V2")
            devices.captures.discard(pin)
            page.locator("#capture-close").click()
            expect(opener).to_be_focused()
            # Authentication failures are terminal; an expired grant can reopen the retained snapshot.
            pending.append("open")
            opener.click()
            denied, _ = wait_held()
            denied.fulfill(status=403, json={"error": "권한 없음"})
            expect(page.locator("#capture-notice")).to_contain_text("열람 권한")
            expect(retry).to_be_hidden()
            page.keyboard.press("Escape")
            devices.captures.ttl = 0.8
            opener.click()
            expect(raw).to_contain_text("RADIO-V2")
            expect(page.locator("#capture-notice")).to_contain_text("만료")
            expect(panel).to_be_empty()
            expect(retry).to_be_hidden()
            devices.captures.ttl = 300
            page.locator("#capture-latest").click()
            expect(raw).to_contain_text("RADIO-V2")
            page.keyboard.press("Escape")
            assert devices.monitor.requests == monitor_calls and devices.monitor.state("WLC-1")["running"]
            assert not errors
        finally:
            context.close()


def verify(output):
    from tools.browser_bss_totals import verify_bss_totals
    from tools.redesign_controls import verify as verify_controls
    with tempfile.TemporaryDirectory() as root, server(root) as (base, token, devices), sync_playwright() as pw:
        browser = pw.chromium.launch()
        try:
            verify_controls(browser, server)
            verify_bss_totals(browser, server)
            verify_capture_interaction(browser)
            from tools.capture_presentation_validation import verify_normalized, verify_grids
            verify_normalized(browser, base+"devices#settings="+token)
            verify_grids(browser, base+"devices#settings="+token)
            verify_filters(browser, server)
            verify_missing_structure(browser)
            verify_capture(browser)
            page = browser.new_page(viewport={"width":1280,"height":800})
            errors = []
            page.on("pageerror", lambda error: errors.append(str(error)))
            page.goto(base + "devices")
            expect(page.locator("#notice")).to_contain_text("Windows AWQM")
            page.goto(base + "#settings=" + token)
            expect(page.locator("#heading")).to_have_text("종합 현황")
            page.locator("#device-nav [data-view=settings]").click()
            expect(page.locator("#heading")).to_have_text("환경 설정")
            expect(page.locator("#notice")).to_contain_text("WLC 관리 IP")
            expect(page.locator("#start")).to_be_disabled()
            expect(page.locator("#host-inputs :is(input, textarea, select, button, summary)")).to_have_count(1)
            expect(page.locator("#host-inputs #hosts")).to_be_editable()
            expect(page.locator("#settings :is(#trust-host, #fingerprint, #known_hosts)")).to_have_count(0)
            page.locator("#device-nav [data-view=observations]").click()
            open_command_browser(page)
            expect(page.locator("#readings tbody")).to_have_text("미측정")
            page.locator("#device-nav [data-view=settings]").click()
            page.locator("#wizard-manual").click()
            ids = [f"WLC-{n}" for n in range(1, 8)]
            addresses = "\n".join(f"192.0.2.{n}" for n in range(10, 17))
            page.locator("#hosts").fill(addresses)
            page.locator("#username").fill("fixture")
            page.locator("#password").fill("fixture-only-password")
            page.once("dialog",lambda dialog: dialog.accept())
            with page.expect_response(lambda rsp: rsp.request.method == "POST"
                                      and rsp.url.endswith("/api/desktop/devices")
                                      and rsp.request.post_data_json.get("action") == "configure_start") as pending:
                page.get_by_role("button", name="저장하고 점검 시작").click()
            response = pending.value
            if response.request.post_data_json["hosts"] != addresses.splitlines():
                raise RuntimeError("Expected address strings only for device registration")
            if response.status != 200:
                raise AssertionError(f"Device registration failed: HTTP {response.status}, {response.json().get('error')}")
            # Wait for the actual save-and-start response before checking its navigation.
            expect(page.locator("#heading")).to_have_text("AP 장애 분석", timeout=15000)
            open_command_browser(page)
            expect(page.locator("#source-results")).to_contain_text("2건 확인")
            expect(page.locator("#test-results tr[data-test-status=success]")).to_have_count(6)
            fifth_name = "fixture-WLC-5 (192.0.2.14)"
            expect(page.locator("#test-results tr[data-id=WLC-5]")).to_contain_text(fifth_name)
            name_denied = page.locator("#test-results tr[data-id=WLC-6]")
            expect(name_denied).to_contain_text("SSH 인증 성공")
            expect(name_denied).to_contain_text("호스트네임 조회 실패 · 권한 부족")
            expect(page.locator("#test-results tr[data-id=WLC-7]")).to_contain_text("CLI 열기 실패")
            expect(page.locator("#password")).to_have_value("")
            if not all(devices.monitor.state(id).get("observed_at") for id in ids[:-1]):
                raise RuntimeError("Single-click collection did not start for each reachable controller")
            expect(page.locator("#observed")).to_contain_text("정상 관측")
            devices.monitor.states["WLC-1"].update(observation="부분 관측 · CPU만 갱신 · 무선 명령 5개 해석 실패",
                sources=[
                    dict(command="show ap radio-summary", label="Radio", status="parse_error", rows=None,
                         reason_code="TABLE_ROW_COUNT_MISMATCH",
                         diagnostics=dict(
                             parser_contract="aos8_radio_summary_v2", command_key="show ap radio-summary",
                             reason_code="TABLE_ROW_COUNT_MISMATCH", warning_codes=[],
                             title_count=1, title_line_numbers=[1], header_count=1, header_column_count=11,
                             page_transition_count=0, repeated_headers_accepted=0,
                             received_row_count=1, primary_footer_count=1, declared_row_count=3,
                             secondary_totals_present=False, secondary_consistency="not_present",
                             prompt_status="matched", echo_status="matched", no_paging_status="completed_no_error",
                             received_bytes=420, elapsed_ms=15, attempt_at=1700000010, last_success_at=1700000000,
                             source_kind="ssh", field_validated=False),
                         last_success_at=1700000000, next_due_at=1700000060),
                    dict(command="show ap active details", label="활성 AP", status="parsed", rows=2,
                         diagnostics=dict(
                             parser_contract="aos8_active_details_v2", command_key="show ap active details",
                             reason_code=None, warning_codes=[],
                             title_count=2, title_line_numbers=[1, 14], header_count=2, header_column_count=10,
                             page_transition_count=1, repeated_headers_accepted=1,
                             received_row_count=2, primary_footer_count=1, declared_row_count=2,
                             secondary_totals_present=False, secondary_consistency="not_present",
                             prompt_status="matched", echo_status="matched", no_paging_status="denied",
                             received_bytes=810, elapsed_ms=22, attempt_at=1700000010, last_success_at=1700000010,
                             source_kind="ssh", field_validated=False),
                         last_success_at=1700000010, next_due_at=1700000070),
                ])
            page.evaluate("window.awqmRefreshDevices()")
            expect(page.locator("#observed")).to_contain_text("무선 명령 5개 해석 실패")
            expect(page.locator("#source-diagnostics-panel")).not_to_have_attribute("open", "")
            page.locator("#source-diagnostics-panel > summary").click()
            expect(page.locator("#source-results")).to_contain_text("응답 해석 실패 · 수신 1행 / 합계 3행 · 이전 값")
            expect(page.locator("#source-results")).to_contain_text("조회 성공 · 2건 확인 · 반복 머리글 처리 1회")
            requests_before_diag = list(devices.monitor.requests)
            diag_row = page.locator("#source-results tr[data-command='show ap radio-summary']")
            diag_row.locator("details.diag-details summary").click()
            expect(diag_row.locator("details.diag-details")).to_have_attribute("open", "")
            expect(diag_row.locator(".diag-list")).to_contain_text("TABLE_ROW_COUNT_MISMATCH")
            expect(diag_row.locator(".diag-list")).to_contain_text("수신 1행 / 합계 3행")
            diag_row.locator("button.copy-diag").click()
            copied_raw = page.evaluate("window.__awqmLastCopiedDiagnostics")
            copied = json.loads(copied_raw)
            if (copied.get("reason_code") != "TABLE_ROW_COUNT_MISMATCH"
                    or copied.get("received_row_count") != 1
                    or copied.get("declared_row_count") != 3
                    or copied.get("field_validated") is not False):
                raise RuntimeError("Copied diagnostics JSON did not match expected structure")
            for forbidden in ("192.0.2.", "fixture-WLC", "fixture-only-password"):
                if forbidden in copied_raw:
                    raise RuntimeError("Copied diagnostics leaked sensitive identifier")
            if devices.monitor.requests != requests_before_diag:
                raise RuntimeError("Expanding or copying diagnostics triggered collector requests")
            page.evaluate("window.awqmRefreshDevices()")
            expect(diag_row.locator("details.diag-details")).to_have_attribute("open", "")
            page.locator("#table").select_option("SSID / BSSID")
            raw = ("APs Radios information\nName            Private-Fixture\n"
                   "----            ---------------\nHidden-Fixture  Hidden-Value\nTotal Radios:1")
            ctx = ParseContext.from_reply(legacy_reply("show ap radio-summary", raw))
            try:
                radio_summary(raw, context=ctx)
            except ParseError as exc:
                malformed = dict(command="show ap radio-summary", label="Radio", status="parse_error",
                                 reason_code=exc.code, diagnostics=ctx.diagnostics.to_dict())
            else:
                raise RuntimeError("Malformed synthetic header unexpectedly parsed")
            devices.monitor.states["WLC-1"]["sources"] = [malformed]
            page.evaluate("window.awqmRefreshDevices()")
            expect(diag_row).to_contain_text("HEADER_MISMATCH")
            expect(diag_row.locator(".diag-list")).to_contain_text("미등록 열 1개")
            expect(diag_row.locator(".diag-list")).to_contain_text("1단계 · 표 분리")
            expect(diag_row.locator(".diag-list")).to_contain_text("누락된 필수 열")
            expect(diag_row.locator(".diag-list")).to_contain_text("2단계 · 필드 변환 미실행")
            diag_row.locator("button.copy-diag").click()
            safe = page.evaluate("window.__awqmLastCopiedDiagnostics")
            if (any(key in safe for key in ("Private-Fixture", "Hidden-", "dash_starts", "first_row", "header_line", "block_layouts"))
                    or "UNKNOWN_HEADER" not in safe):
                raise RuntimeError("Unexpected contents of copied header diagnostics")
            fixture = Path(__file__).resolve().parents[1] / "tests/fixtures/aruba_cli/radio_doc_01.txt"
            mixed = fixture.read_text(encoding="utf-8").replace("-96/ 67/ 5", "-xx/ 67/ 5")
            ctx = ParseContext.from_reply(legacy_reply("show ap radio-summary", mixed))
            valid = radio_summary(mixed, context=ctx)
            devices.monitor.states["WLC-1"]["sources"] = [
                dict(command="show ap radio-summary", label="Radio", status="partial",
                     rows=len(valid), diagnostics=ctx.diagnostics.to_dict())]
            page.evaluate("window.awqmRefreshDevices()")
            expect(diag_row).to_contain_text("부분 조회 · 유효 2건 · 제외 1행")
            expect(diag_row.locator(".diag-list")).to_contain_text("추출 3행")
            expect(diag_row.locator(".diag-list")).to_contain_text("INVALID_NUMERIC_CAST · 1행")
            expect(page.locator("#readings tbody")).to_contain_text("미측정")
            devices.monitor.states["WLC-1"]["sources"] = [
                dict(command=cmd, label=label, status="parsed", rows=0, last_success_at=1700000000,
                     next_due_at=1700000060) for cmd, label in (
                         ("show ap association", "단말"), ("show ap bss-table", "SSID / BSSID"))]
            page.evaluate("window.awqmRefreshDevices()")
            expect(page.locator("#readings tbody")).to_have_text("0건 확인")
            page.locator("#table").select_option("Radio")
            expect(page.locator("#readings tbody tr")).to_have_count(2)
            page.locator("#observed-slot").select_option(label=fifth_name)
            expect(page.locator("#observed")).to_contain_text(fifth_name)
            expect(page.locator("#readings tbody tr")).to_have_count(2)
            page.locator("#observation-query").fill("fixture-WLC-5")
            page.locator("#observation-search button[type=submit]").click()
            expect(page.locator("#observed")).to_contain_text("전체 WLC 검색")
            expect(page.locator("#readings tbody tr")).to_have_count(2)
            expect(page.locator("#readings tbody tr").first).to_contain_text("fixture-WLC-5")
            page.locator("#observation-query").fill("no-such-identifier")
            page.locator("#observation-search button[type=submit]").click()
            expect(page.locator("#readings tbody")).to_have_text("검색 결과가 없습니다.")
            page.locator("#clear-search").click()
            expect(page.locator("#readings tbody tr")).to_have_count(2)
            expected = [(id, False) for id in ids]
            if devices.monitor.requests != expected:
                raise RuntimeError("Browser did not reach the expected collector actions")
            page.close()
            if not devices.monitor.state("WLC-1")["running"]:
                raise RuntimeError("Closing the browser stopped the collector")
            page = browser.new_page(viewport={"width":390,"height":844})
            page.on("pageerror", lambda error: errors.append(str(error)))
            page.goto(base + "devices#settings=" + token)
            page.locator("#nav [data-view=overview]").click()
            expect(page.locator("#content .controller-card")).to_have_count(7)
            expect(page.locator('.controller-card[data-controller="WLC-5"] .wlc-host-line')).to_have_text("fixture-WLC-5")
            expect(page.locator("#cards")).to_be_empty()
            expect(page.locator("#overview")).to_be_hidden()
            expect(page.locator("#header-collection-action")).to_contain_text("점검 중지")
            page.locator("#device-nav [data-view=settings]").click()
            page.locator("#slot").select_option(label=fifth_name)
            if page.evaluate("document.documentElement.scrollWidth > innerWidth"):
                raise RuntimeError("Registered WLC names overflow the mobile viewport")
            page.locator("#slot").select_option("WLC-2")
            expect(page.locator("#username")).to_have_value("fixture")
            expect(page.locator("#hosts")).to_have_value(addresses)
            expect(page.locator("#password")).to_have_value("")
            page.locator("#slot").select_option(label=fifth_name)
            page.locator("#stop").click()
            expect(page.locator("#stop")).to_be_disabled()
            devices.monitor.names["WLC-5"] = "renamed-controller"
            page.locator("#retry").click()
            renamed = "renamed-controller (192.0.2.14)"
            expect(page.locator("#slot option:checked")).to_have_text(renamed)
            expect(page.locator("#test-results tr[data-id=WLC-5]")).to_contain_text("마지막 확인")
            expected.append(("WLC-5", True))
            # Reopen the same profile store with a new monitor and no session credentials.
            with server(root) as (reopened, other_token, other_devices):
                restored = browser.new_page()
                restored.goto(reopened + "devices#settings=" + other_token)
                restored_row = restored.locator("#test-results tr[data-id=WLC-5]")
                expect(restored_row).to_contain_text(renamed)
                expect(restored_row).to_contain_text("저장된 이름 · 마지막 확인")
                expect(restored_row).to_contain_text("미연결")
                if other_devices.monitor.requests:
                    raise RuntimeError("Reading a saved hostname initiated a connection")
                restored.close()
            page.locator("#device-nav [data-view=settings]").click()
            page.locator("[data-settings-tab=collection]").click()
            connections_before = len(devices.monitor.requests)
            page.locator("#local-command-periods summary").click()
            expect(page.locator("#local-period-rows tr").filter(has_text="show memory")).to_contain_text("180초")
            expect(page.locator("#local-period-rows tr").filter(has_text="show cpuload")).to_have_count(1)
            page.locator("#interval").fill("601")
            expect(page.locator("#save-interval")).to_be_disabled()
            page.locator("#interval").fill("120")
            expect(page.locator("#local-period-rows tr").filter(has_text="show ap database long")).to_contain_text("1200초")
            if devices.profiles.poll_interval() != 60 or len(devices.monitor.requests) != connections_before:
                raise RuntimeError("Period preview altered settings or started a connection")
            page.locator("#cancel-interval").click()
            expect(page.locator("#interval")).to_have_value("60")
            page.locator("#interval").fill("120")
            page.locator("#save-interval").click()
            expect(page.locator("#notice")).to_contain_text("수집 주기를 저장")
            if devices.profiles.poll_interval() != 120 or devices.monitor.interval != 120:
                raise RuntimeError("Interval was not applied and persisted")
            page.locator("#alerts-enabled").check()
            page.locator("#save-alerts").click()
            expect(page.locator("#notice")).to_contain_text("알림 설정을 저장")
            if not devices.profiles.alerts_enabled():
                raise RuntimeError("Alert preference was not persisted")
            page.locator("#device-nav [data-view=settings]").click()
            page.locator("#slot").select_option("WLC-2")
            page.locator("#stop").click()
            expect(page.locator("#stop")).to_be_disabled()
            expect(page.locator("#test-results tr[data-id=WLC-2]")).to_contain_text("점검 중지")
            if devices.monitor.state("WLC-2")["running"]:
                raise RuntimeError("Stop did not reach collector")
            page.locator("#device-nav [data-view=settings]").click()
            page.locator("[data-settings-tab=collection]").click()
            devices.monitor.states["WLC-1"].update(status="SSH 연결 실패",running=False)
            alerts = devices.poll_alerts()
            if [a["status"] for a in alerts if a["id"] == "WLC-1"] != ["SSH 연결 실패"] or devices.poll_alerts():
                raise RuntimeError("Alert deduplication failed")
            page.evaluate("window.awqmRefreshDevices()")
            expect(page.locator("#alert-history")).to_contain_text("SSH 연결 실패")
            page.locator("#device-nav [data-view=settings]").click()
            page.locator("[data-settings-tab=collection]").click()
            page.locator("#check-service-setup").click()
            expect(page.locator("#service-setup-result")).to_contain_text("전환 준비가 끝나면")
            page.locator("#prepare-handoff").click()
            expect(page.locator("#handoff-status")).to_contain_text("전환 준비 완료")
            page.locator("#check-service-setup").click()
            expect(page.locator("#service-setup-result")).to_contain_text("승인 주소 미확인")
            expect(page.locator("#open-service-dashboard")).to_be_enabled()
            page.locator("#open-service-dashboard").click()
            expect(page.locator("#notice")).to_contain_text("승인된 HTTPS 운영 주소를 확인할 수 없습니다")
            page.locator("#device-nav [data-view=settings]").click()
            expect(page.locator("#save")).to_be_disabled()
            expect(page.locator("#start")).to_be_disabled()
            page.locator("#device-nav [data-view=settings]").click()
            page.locator("[data-settings-tab=collection]").click()
            page.locator("#enable-local").click()
            expect(page.locator("#handoff-status")).to_contain_text("로컬 조회 요청 가능")
            if devices.monitor.requests != expected:
                raise RuntimeError("Handoff must not reconnect to WLC")
            page.locator("#device-nav [data-view=settings]").click()
            page.locator("#slot").select_option("WLC-1")
            page.on("dialog", lambda dialog: dialog.accept())
            page.locator("#remove").click()
            expect(page.locator("#notice")).to_contain_text("삭제")
            page.locator("#slot").select_option("WLC-2")
            page.locator("#remove").click()
            expect(page.locator("#slot option")).to_have_count(5)
            page.locator("#hosts").fill("")
            page.locator("#save").click()
            expect(page.locator("#test-results")).to_contain_text("등록된 WLC가 없습니다.")
            if devices.profiles.list() or errors:
                raise RuntimeError("Profile removal or browser execution failed")
            if page.evaluate("document.documentElement.scrollWidth > innerWidth"):
                raise RuntimeError("Mobile layout overflows")
            page.locator("#device-nav [data-view=settings]").click()
            page.locator("[data-settings-tab=collection]").click()
            expect(page.locator("#open-service-dashboard")).to_be_disabled()
            page.locator("#prepare-handoff").click()
            expect(page.locator("#open-service-dashboard")).to_be_enabled()
            devices.service_endpoint = lambda: "https://ops.example:8443/"
            page.locator("#check-service-setup").click()
            expect(page.locator("#service-setup-result")).to_contain_text("승인 주소를 확인했습니다")
            navigations = []
            def intercept(route):
                navigations.append((route.request.url, route.request.all_headers()))
                route.fulfill(status=200, content_type="text/html", body="<h1>Fixture service login</h1>")
            page.route("https://ops.example:8443/", intercept)
            page.locator("#open-service-dashboard").click()
            expect(page).to_have_url("https://ops.example:8443/")
            expect(page.locator("h1")).to_have_text("Fixture service login")
            if len(navigations) != 1:
                raise RuntimeError("Expected exactly one explicit service navigation")
            url, headers = navigations[0]
            if token in url or token in str(headers) or "x-awqm-settings" in headers or "referer" in headers:
                raise RuntimeError("Local capability or referrer leaked across service boundary")
            if devices.monitor.requests != expected:
                raise RuntimeError("Service navigation initiated local collection")
            result = {"status":"pass","desktop_and_mobile":True,"direct_web_registration":True,"save_and_start_single_login":True,"partial_wireless_observation_visible":True, "zero_and_unmeasured_distinct":True,
                      "address_only_registration":True, "browser_close_keeps_collection":True,"account_reuse":True,
                      "password_not_returned_to_form":True,"persisted_interval":True,"stop_and_remove":True,
                      "persisted_alert_preference":True,"deduplicated_alert_log":True,
                      "registered_controllers":len(ids),"hostname_search_and_selection":True,
                      "cli_and_hostname_failures_distinct":True,"renamed_hostname_reopened":True,
                      "exact_observation_filters":True, "cached_all_wlc_search":True,"explicit_local_handoff":True,
                      "approved_service_navigation":True,"parse_diagnostics_and_copy":True,
                      "removed_capture_controls_absent":True,"routine_raw_viewer_lifecycle":True,
                      "backdrop_focus_and_pointer_guards":True,"pinned_retry_and_late_responses":True,
                      "raw_console_style_pane1_only":True}
            result["private_bss_totals_precision_stale_and_copy"] = True
            output.write_text(json.dumps(result, indent=2), encoding="utf-8")
            print(json.dumps(result))
        finally:
            browser.close()


if __name__ == "__main__":
    import argparse
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()
    verify(args.output)
