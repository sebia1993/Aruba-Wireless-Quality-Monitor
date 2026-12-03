"""Actual Chromium exercise of the localhost settings UI with a deterministic collector."""
from contextlib import contextmanager
from concurrent.futures import Future
from collections import Counter
import json
import re
from pathlib import Path
import tempfile
import threading
import time

from playwright.sync_api import sync_playwright, expect
from awqm.device_monitor import ASSOCIATION, CPU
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

    def configure_interval(self, seconds):
        self.interval = seconds

    def reset_login_block(self):
        pass

    def state(self, id):
        return self.states.get(id, {})

    def publish_recent(self, owner, command, *, marker, status="parsed", transport="complete",
                       mode="routine", diagnostics=None, blocks=None, truncated=False):
        epoch = self.captures.identity_epoch(owner)
        run = self.captures.begin_recent(owner, epoch, f"tok-{owner}", mode=mode)
        raw_bytes = (marker + "\x1b[2C<script>fixture()</script>\r\n").encode()
        run.receive(command, raw=raw_bytes, normalized=marker, status=transport,
                    page_transitions=0, prompt_seen=transport == "complete", truncated=truncated)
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

    def start(self, profile, password, *, once=False, probe=False, capture=None, detail=None):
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
        collecting = success and not probe and not once
        lookup = "confirmed" if has_name else "permission_denied" if success else "unknown"
        routine_sources = []
        if collecting:
            radio_run, _, radio_diag = self.publish_recent(
                profile.id, "show ap radio-summary", marker=f"ROUTINE-{profile.id}-RADIO-V1", mode="routine",
            )
            cpu_run, _, cpu_diag = self.publish_recent(
                profile.id, "show cpuload", marker=f"ROUTINE-{profile.id}-CPU-V1", mode="routine",
            )
            routine_sources = [
                dict(command="show ap radio-summary", label="Radio", status="parsed", rows=2,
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
            tables={"Radio": (("AP 이름", "대역", "채널", "모드", "이용률(%)", "간섭(%)", "노이즈(dBm)", "연결 수", "Radio ID", "Radio 시각", "연결 수 시각"),
                              [(f"AP-{profile.id}-1", "5GHz", "36", "AP", "10", "1", "-94", "1", "r1", "2026-12-03 00:00:00", "2026-12-03 00:00:00"),
                               (f"AP-{profile.id}-2", "2.4GHz", "6", "AP", "12", "2", "-95", "2", "r2", "2026-12-03 00:00:00", "2026-12-03 00:00:00")])} if collecting else {})
        if success and once:
            sources = []
            entries = [
                ("show ap radio-summary", "Radio", "parse_error", "pager_incomplete"),
                ("show cpuload", "CPU", "parsed", "complete"),
            ]
            if detail:
                entries.append((detail[0], "AP 상세", "parsed", "complete"))
            recent = None
            if capture is None:
                recent = self.captures.begin_recent(
                    profile.id, self.captures.identity_epoch(profile.id), f"once-{profile.id}", mode="once",
                )
            sink = capture if capture is not None else recent
            for name, label, parsed, reception in entries:
                source = {"command": name, "label": label, "status": parsed}
                if sink is not None:
                    marker = "LOCAL-CAPTURE-FIXTURE"
                    sink.receive(name, raw=(marker+"\x1b[2C<script>fixture()</script>").encode(),
                                 normalized=marker, status=reception,
                                 page_transitions=0, prompt_seen=reception=="complete")
                    blocks = [{"kind": "selected", "columns": ["Name"], "rows": [[marker]]}]
                    diagnostics = {"command_key": name}
                    if parsed == "parse_error":
                        blocks.append({"kind": "repeated", "columns": ["Name"], "rows": []})
                        diagnostics["reason_code"] = "AMBIGUOUS_TABLE_BLOCKS"
                    sink.finish(name, marker, {"blocks": blocks}, diagnostics, status=parsed)
                    source["run_id"] = sink.run_id
                sources.append(source)
            if recent is not None:
                self.captures.publish_recent(recent)
            self.states[profile.id].update(sources=sources, tables={"AP": (("AP 이름",), [("AP-1",)])})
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
def server(root, monitor=None):
    profiles = Profiles(root)
    devices = DeviceWeb(profiles, monitor if monitor is not None else Monitor(profiles))
    token = "browser-test-" + "a" * 40
    with desktop_server(0, settings_token=token, devices=devices) as http:
        worker = threading.Thread(target=http.serve_forever, daemon=True)
        worker.start()
        try:
            yield f"http://127.0.0.1:{http.server_port}/", token, devices
        finally:
            http.shutdown()
            worker.join()
            devices.close()


def verify_capture(browser):
    def copy_checklist(page):
        page.locator("#capture-copy").click()
        expect(page.locator("#capture-copy-status")).to_have_text("체크표를 복사했습니다.")
        return page.evaluate("navigator.clipboard.readText()")

    def action_response(response, endpoint, action):
        request = response.request
        return (request.method == "POST" and request.url.endswith(endpoint)
                and request.post_data_json.get("action") == action)

    def save_password(page, password):
        page.locator("#password").fill(password)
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

    def start_capture(page):
        previous = page.evaluate("""() => {
          const slot = snapshot?.slots.find(item => item.id === selected);
          const source = slot?.sources.find(item => item.command === 'show ap radio-summary');
          return {owner: selected, run: source?.run_id || null,
                  precise: document.getElementById('capture-enable').checked};
        }""")
        with page.expect_response(lambda response: action_response(response, "/api/desktop/local-capture", "start")) as pending:
            page.locator("#capture-start").click()
        response = pending.value
        assert response.status == 200
        result = response.json()
        assert result.get("ok") is True
        # The deterministic monitor publishes each fixture run before returning
        # its completed Future. Bind the UI to THIS run, never an old visible row.
        source = next(item for item in devices.monitor.state(previous["owner"])["sources"]
                      if item["command"] == "show ap radio-summary")
        run_id = source["run_id"]
        assert run_id and run_id != previous["run"]
        capture = devices.captures.source_sidecar(previous["owner"], source["command"],
                    source_run_id=run_id, source_status=source["status"])
        expected_snapshot = None
        if previous["precise"]:
            assert result.get("run_id") == run_id
        else:
            assert result.get("run_id") is None
            assert capture["availability"] == "available" and capture["snapshot_id"]
            expected_snapshot = capture["snapshot_id"]
        page.wait_for_function("""expected => {
          const slot = snapshot?.slots.find(item => item.id === expected.owner);
          const source = slot?.sources.find(item => item.command === 'show ap radio-summary');
          return !busy && !snapshot?.testing && source?.run_id === expected.run &&
            (expected.precise || (source.capture?.availability === 'available' &&
                                  source.capture?.snapshot_id === expected.snapshot));
        }""", arg={"owner": previous["owner"], "run": run_id, "precise": previous["precise"],
                   "snapshot": expected_snapshot}, timeout=10000)
        # This is set only by start() after response processing and its awaited
        # refresh; keeping it explicit also covers the final page-unload trial.
        expect(page.locator("#capture-start")).to_be_enabled(timeout=10000)
        expect(page.locator("#capture-enable")).not_to_be_checked()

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

            # 1) Routine start_all WITHOUT precision checkbox -> open -> close -> reopen -> reload -> reopen (0 extra SSH).
            page.locator("#start").click()
            expect(page.locator("#heading")).to_have_text("실시간 관측")
            expect(page.locator("#capture-enable")).not_to_be_checked()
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
            # Raw marker must NOT appear in main page before opening modal.
            expect(page.locator("body")).not_to_contain_text("ROUTINE-WLC-1-RADIO-V1")

            opener = page.locator('#source-results tr[data-slot="WLC-1"][data-command="show ap radio-summary"] .raw-open')
            opener.click()
            expect(page.locator("#capture-notice")).to_contain_text("일반 점검에서 수집한 원문")
            expect(page.locator("#capture-data pre.cli-raw-output")).to_have_count(1)
            expect(page.locator("#capture-data .capture-raw-console")).to_have_count(1)
            raw_console = page.locator("#capture-data details").nth(0).locator(".capture-raw-console")
            expect(raw_console).to_have_count(1)
            expect(raw_console.locator("pre.capture-raw-console__text")).to_have_class(re.compile(r"\bcli-raw-output\b"))
            expect(raw_console.locator(".capture-raw-console__title")).to_have_text("CLI OUTPUT")
            expect(raw_console.locator(".capture-raw-console__value")).to_have_text("show ap radio-summary")
            expect(page.locator("#capture-data pre").first).to_have_class(re.compile(r"\bcli-raw-output\b"))
            expect(page.locator("#capture-data pre").last).not_to_have_class(re.compile(r"\bcli-raw-output\b"))
            expect(page.locator("#capture-data details").nth(1).locator(".capture-raw-console")).to_have_count(0)
            expect(page.locator("#capture-data details").nth(2).locator(".capture-raw-console")).to_have_count(0)
            expect(page.locator("#capture-data pre").first).to_contain_text("ROUTINE-WLC-1-RADIO-V1\\x1b")
            expect(page.locator("#capture-data pre").last).to_have_text("ROUTINE-WLC-1-RADIO-V1")
            expect(page.locator("#capture-data script")).to_have_count(0)
            # Close and reopen -> still readable, zero collector calls.
            page.locator("#capture-close").click()
            expect(page.locator("#capture-view")).not_to_be_visible()
            opener.click()
            expect(page.locator("#capture-data pre").first).to_contain_text("ROUTINE-WLC-1-RADIO-V1")
            # Reload tab and reopen -> still readable without precision mode or SSH.
            page.reload()
            check_dashboard_entry(page)
            open_card(page, "WLC-1", "명령 결과")
            opener.click()
            expect(page.locator("#capture-data pre").first).to_contain_text("ROUTINE-WLC-1-RADIO-V1")
            assert len(devices.monitor.requests) == requests_after_start

            # 2) While modal is open, publish newer routine snapshot -> open dialog stays pinned to V1 and offers explicit switch.
            v2_run, _, v2_diag = devices.monitor.publish_recent(
                "WLC-1", "show ap radio-summary", marker="ROUTINE-WLC-1-RADIO-V2", mode="routine",
            )
            devices.monitor.states["WLC-1"]["sources"][0].update(run_id=v2_run, diagnostics=v2_diag)
            page.evaluate("() => refresh()")
            expect(page.locator("#capture-update")).to_be_visible()
            expect(page.locator("#capture-data pre").first).to_contain_text("ROUTINE-WLC-1-RADIO-V1")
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
            second.locator('#source-results tr[data-slot="WLC-1"][data-command="show ap radio-summary"] .raw-open').click()
            expect(second.locator("#capture-data pre").first).to_contain_text("ROUTINE-WLC-1-RADIO-V2")
            assert second_open_keys and second_open_keys[-1] not in [k for _, k in open_keys]
            second.locator("#capture-close").click()
            assert len(devices.monitor.requests) == requests_after_start

            # 6) Normal stop preserves recent snapshot with stopped notice; situational notices (CPU gate, parse_error, evicted, not_collected).
            second.locator("#device-nav [data-view=settings]").click()
            second.locator("#slot").select_option("WLC-1")
            second.locator("#stop").click()
            expect(second.locator("#stop")).to_be_disabled()
            page.locator("#refresh").click()
            opener.click()
            expect(page.locator("#capture-notice")).to_contain_text("점검 중지 · 마지막 수집 원문")
            expect(page.locator("#capture-data pre").first).to_contain_text("ROUTINE-WLC-1-RADIO-V2")
            page.locator("#capture-close").click()

            # Situational notices: CPU gate (previous_attempt), parse_error with previous good observation, evicted, not_collected.
            devices.monitor.states["WLC-1"]["sources"][0]["status"] = "cpu_protection"
            page.locator("#refresh").click()
            opener.click()
            expect(page.locator("#capture-notice")).to_contain_text("이번 주기 미실행 · 아래 원문은 이전 실행")
            page.locator("#capture-close").click()

            err_run, _, err_diag = devices.monitor.publish_recent(
                "WLC-1", "show ap radio-summary", marker="ROUTINE-WLC-1-ERR", status="parse_error",
                diagnostics={"reason_code": "TABLE_ROW_COUNT_MISMATCH"}, truncated=True,
            )
            devices.monitor.states["WLC-1"]["sources"][0].update(
                status="parse_error", run_id=err_run, diagnostics=err_diag, last_success_at=1700000000,
            )
            page.locator("#refresh").click()
            opener.click()
            expect(page.locator("#capture-notice")).to_contain_text("최근 시도는 파싱 실패 · 관측 표는 마지막 정상값을 표시 중")
            expect(page.locator("#capture-notice")).to_contain_text("원문 보관 한도 도달")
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
            page.locator("#refresh").click()
            page.locator('#source-results tr[data-slot="WLC-1"][data-command="show ap database long"] .raw-open').click()
            expect(page.locator("#capture-notice")).to_contain_text("보관 한도로 원문이 제거되었습니다")
            page.locator("#capture-close").click()

            # Not collected notice for a command with no snapshot yet.
            devices.monitor.states["WLC-1"]["sources"].append(
                dict(command="show ap active details", label="활성 AP", status="not_run")
            )
            page.locator("#refresh").click()
            page.locator('#source-results tr[data-slot="WLC-1"][data-command="show ap active details"] .raw-open').click()
            expect(page.locator("#capture-notice")).to_contain_text("아직 수집된 원문이 없습니다")
            assert copy_checklist(page).endswith("파싱 코드 모름 / ③ 표시 행 모름")
            page.locator("#capture-close").click()

            # 7) Normal 1-shot run (checkbox unchecked) populates recent cache without allocating detail _views;
            #    explicit precision run with detail command (show ap arm neighbors) keeps AP target check & detail lease.
            start_capture(page)
            expect(page.locator("#source-results tr[data-command='show ap radio-summary']")).to_be_visible()
            assert not devices.captures._views
            opener.click()
            expect(page.locator("#capture-notice")).to_contain_text("부분 수집")
            expect(page.locator("#capture-data pre").first).to_contain_text("LOCAL-CAPTURE-FIXTURE\\x1b")
            page.locator("#capture-close").click()

            page.locator("#capture-enable").check()
            page.locator("#capture-detail").select_option("show ap arm neighbors")
            expect(page.locator("#capture-target")).to_have_value("AP-1")
            start_capture(page)
            expect(page.locator("#capture-enable")).not_to_be_checked()
            marker = "LOCAL-CAPTURE-FIXTURE"
            expect(page.locator("body")).not_to_contain_text(marker)
            opener.click()
            expect(page.locator("#capture-notice")).to_contain_text("부분 수집")
            expect(page.locator("#capture-data pre").first).to_contain_text(marker + "\\x1b")
            expect(page.locator("#capture-data pre").last).to_have_text(marker)
            expect(page.locator("#capture-data td")).to_have_text(marker)
            expect(page.locator("#capture-data script")).to_have_count(0)
            page.locator("#capture-pattern").select_option("C")
            copied = copy_checklist(page)
            run_id = page.locator("#capture-command option:checked").get_attribute("data-run")
            assert copied.endswith("파싱 코드 AMBIGUOUS_TABLE_BLOCKS / ③ 표시 행 선택 표 행 있음, 반복 머리글 행 없음")
            assert run_id and all(private not in copied for private in (run_id, marker, "192.0.2.1", "Name", "1행", "0행"))
            if ("패턴 C" not in copied or "명령 키 radio" not in copied or "제한·타임아웃 있음" not in copied
                    or marker in copied or "WLC" in copied):
                raise RuntimeError("Unexpected field checklist values")
            page.locator("#capture-command").select_option("show cpuload")
            expect(page.locator("#capture-notice")).to_contain_text("수신 완료")
            assert copy_checklist(page).endswith("파싱 코드 없음 / ③ 표시 행 선택 표 행 있음")
            page.locator("#capture-command").select_option("show ap arm neighbors")
            expect(page.locator("#capture-notice")).to_contain_text("show ap arm neighbors")
            expect(page.locator("#capture-data td")).to_have_text(marker)

            # 8) Account change in second tab closes open viewer and blocks delayed open/view responses + cleans up late grants.
            reads = events.count("view")
            save_password(second, "fixture-new-password")
            expect(page.locator("#capture-view")).not_to_be_visible(timeout=8000)
            expect(page.locator("#capture-data")).to_be_empty()
            assert events.count("view") == reads
            save_password(second, "fixture-only-password")
            expect(second.locator("#save")).to_be_disabled()
            # After account change, old recent captures were revoked.
            page.locator("#refresh").click()
            opener.click()
            expect(page.locator("#capture-notice")).to_contain_text("폐기")
            page.locator("#capture-close").click()

            # Re-populate routine capture, hold an in-flight 'open' response, then change account in second tab.
            start_capture(page)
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

            # 9) Page unload releases active detail view / grants cleanly.
            devices.profiles.configure_shared("fixture", "fixture-only-password", False, ["192.0.2.1"])
            page.locator("#refresh").click()
            page.locator("#capture-enable").check()
            start_capture(page)
            expect(page.locator("#capture-enable")).not_to_be_checked()
            page.goto("about:blank")
            deadline = time.monotonic() + 5
            while (devices.captures._views or devices.captures._grants) and time.monotonic() < deadline:
                time.sleep(.02)
            if devices.captures._views or devices.captures._grants or errors:
                raise RuntimeError(f"Capture lifecycle or view-only operation failed: {errors}")
        finally:
            ctx.close()


TABLES = ("AP", "Radio", "SSID / BSSID", "명령 결과")


def check_dashboard_entry(page):
    first_menu = page.locator("#device-nav button").first
    expect(first_menu).to_have_text("운영 대시보드", timeout=2000)
    first_menu.click()
    expect(page.locator("#heading")).to_have_text("운영 대시보드")
    expect(page.locator("#overview")).to_be_visible()
    expect(page.locator("#prepare-handoff")).not_to_be_visible()


def card_for(page, slot):
    return page.locator(f"#cards article.kpi[data-slot-id='{slot}']")


def open_card(page, slot, table):
    card_for(page, slot).get_by_role("button", name=table, exact=True).click()
    expect(page.locator("#heading")).to_have_text("실시간 관측")
    expect(page.locator("#observed-slot")).to_have_value(slot)
    expect(page.locator("#table")).to_have_value(table)


@contextmanager
def hold_response(page, matches):
    """Hold the actual response for one request while subsequent reads finish."""
    path = "**/api/desktop/devices"
    held = []

    def intercept(route):
        if not held and matches(route.request.post_data_json):
            held.append(route)
        else:
            route.continue_()

    page.route(path, intercept)
    try:
        with page.expect_request(lambda req: req.url.endswith("/api/desktop/devices") and matches(req.post_data_json)):
            yield
        assert len(held) == 1, "Expected a matching deferred request"
        route = held[0]
        response = route.fetch()
        with page.expect_event("requestfinished", predicate=lambda req: req == route.request):
            route.fulfill(response=response)
        page.evaluate("() => new Promise(done => requestAnimationFrame(() => requestAnimationFrame(done)))")
    finally:
        page.unroute(path, intercept)


def browser_time(page, epoch):
    return page.evaluate("t => new Date(t * 1000).toLocaleString('ko-KR')", epoch)


def check_dashboard_metrics(page, metrics):
    for index, readings in enumerate(metrics, 1):
        card = card_for(page, f"WLC-{index}")
        expect(card.get_by_role("heading")).to_have_text(f"fixture-WLC-{index} (192.0.2.{20+index})")
        expect(card).to_contain_text("이름 확인됨")
        expect(card).to_contain_text("SSH 인증 성공")
        expect(card).to_contain_text("장비 마지막 성공 · " + browser_time(page, 1700000000))
        for offset, (key, unit) in enumerate((("cpu", "%"), ("active_connections", ""))):
            value, status = readings[offset]
            field = card.locator(f"[data-metric='{key}']")
            expect(field.locator(".metric-value")).to_have_text("미측정" if value is None else f"{value}{unit}")
            if value is None:
                expect(field.locator(".metric-time")).to_have_count(0)
            else:
                prefix = "" if status == "parsed" else "이전 값 · "
                time_label = browser_time(page, 1700000000 + 100 * index + offset)
                expect(field.locator(".metric-time")).to_have_text(prefix + time_label)
                expect(field.locator(".metric-time.previous")).to_have_count(int(status != "parsed"))
    expect(card_for(page, "WLC-3")).to_contain_text("부분 관측")


def check_delayed_navigation(page):
    # A's Radio request finishes after B's AP table is already on screen.
    with hold_response(page, lambda data: data.get("id") == "WLC-1" and data.get("table") == "Radio"):
        open_card(page, "WLC-1", "Radio")
        expect(page.locator("#page")).to_contain_text("조회 중")
        check_dashboard_entry(page)
        open_card(page, "WLC-2", "AP")
        expect(page.locator("#readings tbody tr").first).to_have_text("WLC-2 / AP / 1")
    expect(page.locator("#readings tbody tr").first).to_have_text("WLC-2 / AP / 1")
    expect(page.locator("#observed-slot")).to_have_value("WLC-2")
    expect(page.locator("#table")).to_have_value("AP")

    # An old global search finishes after a card resets scope and pagination.
    with hold_response(page, lambda data: data["action"] == "search" and data["query"] == "WLC-1"):
        page.locator("#observation-query").fill("WLC-1")
        page.locator("#observation-search button[type=submit]").click()
        check_dashboard_entry(page)
        open_card(page, "WLC-2", "AP")
        expect(page.locator("#readings tbody tr").first).to_have_text("WLC-2 / AP / 1")
    expect(page.locator("#observation-query")).to_have_value("")
    expect(page.locator("#observed")).not_to_contain_text("전체 WLC 검색")
    expect(page.locator("#readings tbody tr").first).to_have_text("WLC-2 / AP / 1")


def verify_cached_dashboard(browser, output):
    metrics = (
        ((0, "parsed"), (0, "parsed")),
        ((12.5, "parsed"), (21, "parsed")),
        ((26, "parsed"), (8, "partial")),
        ((None, "not_run"), (None, "not_run")),
    )
    with tempfile.TemporaryDirectory() as root, server(root) as (base, token, devices):
        addresses = [f"192.0.2.{n}" for n in range(21, 25)]
        devices.dispatch({"action": "configure_start", "username": "fixture", "password": "fixture-only-password",
                          "remember": False, "hosts": addresses})
        page = browser.new_page(viewport={"width":1280, "height":800})
        page.goto(base + "devices#settings=" + token)
        expect(page.locator("#test-results tr[data-test-status=success]")).to_have_count(4)
        expect(page.locator("#heading")).to_have_text("장비 설정")
        for index, readings in enumerate(metrics, 1):
            slot = f"WLC-{index}"
            state = devices.monitor.states[slot]
            # The routine capture fixture already publishes a CPU source. Keep one
            # source per command as the real collector does.
            for offset, ((value, status), command) in enumerate(zip(readings, (CPU, ASSOCIATION))):
                when = 1700000000 + 100 * index + offset if value is not None else None
                source = next((item for item in state["sources"] if item["command"] == command), None)
                if source is None:
                    source = dict(command=command, label="단말")
                    state["sources"].append(source)
                source.update(value=value, last_success_at=when, status=status)
            if index == 3:
                state["observation"] = "부분 관측 · 단말 해석 실패"
            state["tables"] = {table: (("관측값",), [(f"{slot} / {table} / {i}",) for i in range(1, 102)])
                               for table in TABLES}
        for index in range(1, 8):
            devices.alert_history.appendleft(dict(id="WLC-1", status=f"시험 오류 <em>{index}</em>", at=1700000000+index))

        actions = Counter()
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.on("request", lambda req: actions.update([req.post_data_json["action"]])
                if req.url.endswith("/api/desktop/devices") else None)
        try:
            page.goto(base + "#settings=" + token)
            expect(page.locator("#heading")).to_have_text("운영 대시보드")
            expect(page.locator("#cards article.kpi")).to_have_count(len(metrics))
            original_url = page.url
            completed = 0
            for width, height in ((1280, 800), (390, 844)):
                page.set_viewport_size({"width":width, "height":height})
                check_dashboard_entry(page)
                check_dashboard_metrics(page, metrics)
                alerts = page.locator("#dashboard-alerts")
                expect(alerts).to_contain_text("수집 오류 알림 꺼짐")
                expect(alerts.locator("li")).to_have_count(5)
                expect(alerts.locator("em")).to_have_count(0)
                for offset in range(5):
                    expect(alerts.locator("li").nth(offset)).to_contain_text(f"시험 오류 <em>{7 - offset}</em>")
                assert not page.evaluate("document.documentElement.scrollWidth > innerWidth")
                page.evaluate("window.scrollTo(0, 0)")
                page.screenshot(path=output.with_name(f"{output.stem}-{width}.png"))
                for index in range(1, 5):
                    slot = f"WLC-{index}"
                    for table in TABLES:
                        open_card(page, slot, table)
                        expect(page.locator("#heading")).to_be_focused()
                        expect(page.locator("#readings tbody tr").first).to_have_text(f"{slot} / {table} / 1")
                        expect(page.locator("#page")).to_have_text("101행 · 1/2")
                        expect(page.locator("#previous")).to_be_disabled()
                        check_dashboard_entry(page)
                        completed += 1
            # Navigate from a non-first global search page to a different controller.
            open_card(page, "WLC-1", "Radio")
            page.locator("#observation-query").fill("WLC-1")
            page.locator("#observation-search button[type=submit]").click()
            expect(page.locator("#observed")).to_contain_text("전체 WLC 검색")
            page.locator("#next").click()
            expect(page.locator("#page")).to_have_text("101행 · 2/2")
            check_dashboard_entry(page)
            open_card(page, "WLC-2", "Radio")
            expect(page.locator("#observation-query")).to_have_value("")
            expect(page.locator("#page")).to_have_text("101행 · 1/2")
            expect(page.locator("#readings tbody tr").first).to_have_text("WLC-2 / Radio / 1")
            check_dashboard_entry(page)
            check_delayed_navigation(page)
            check_dashboard_entry(page)
            # Keep keyboard focus while a server-side metric changes under a pending refresh.
            button = card_for(page, "WLC-2").get_by_role("button", name="AP", exact=True)
            cpu_source = next(item for item in devices.monitor.states["WLC-2"]["sources"] if item["command"] == CPU)
            cpu_source["value"] = 14
            with hold_response(page, lambda data: data["action"] == "read"):
                page.locator("#refresh").click()
                button.focus()
                expect(button).to_be_focused()
            expect(card_for(page, "WLC-2").locator("[data-metric='cpu'] .metric-value")).to_have_text("14%")
            expect(button).to_be_focused()
            page.keyboard.press("Enter")
            expect(page.locator("#heading")).to_be_focused()
            expect(page.locator("#readings tbody tr").first).to_have_text("WLC-2 / AP / 1")
            expect(page).to_have_url(original_url)
            page.locator("[data-view=operations]").click()
            expect(page.locator("#operations #service-management")).to_be_visible()
            expect(page.locator("#open-service-dashboard")).to_have_text("서버 운영 관제 화면 열기")
            expect(page.locator("#alerts-enabled")).not_to_be_checked()
            # A late initial read must respect an explicit menu choice before initialization.
            with hold_response(page, lambda data: data["action"] == "read"):
                page.reload()
                page.locator("[data-view=operations]").click()
            expect(page.locator("#cards article.kpi")).to_have_count(4)
            expect(page.locator("#heading")).to_have_text("운영 설정")
            assert not errors and not devices.handoff_pending and not devices.profiles.alerts_enabled()
            assert set(actions) == {"read", "search"} and len(devices.monitor.requests) == 4
            return dict(card_actions=completed, tested_viewports=["1280x800", "390x844"],
                        dashboard_actions=dict(actions), latest_five_errors=True, focus_survives_refresh=True,
                        search_page_reset=True, out_of_order_reads=True, out_of_order_search=True,
                        delayed_startup_selection=True)
        finally:
            page.close()


def verify(output):
    with tempfile.TemporaryDirectory() as root, server(root) as (base, token, devices), sync_playwright() as pw:
        browser = pw.chromium.launch()
        try:
            dashboard = verify_cached_dashboard(browser, output)
            verify_capture(browser)
            page = browser.new_page(viewport={"width":1280,"height":800})
            errors = []
            page.on("pageerror", lambda error: errors.append(str(error)))
            page.goto(base + "devices")
            expect(page.locator("#notice")).to_contain_text("Windows AWQM")
            page.goto(base + "#settings=" + token)
            expect(page.locator("#heading")).to_have_text("장비 설정")
            expect(page.locator("#notice")).to_contain_text("WLC 관리 IP")
            check_dashboard_entry(page)
            expect(page.locator("#cards")).to_contain_text("등록된 WLC가 없습니다")
            page.locator("#register-device").click()
            expect(page.locator("#heading")).to_have_text("장비 설정")
            expect(page.locator("#start")).to_be_disabled()
            expect(page.locator("#host-inputs :is(input, textarea, select, button, summary)")).to_have_count(1)
            expect(page.locator("#host-inputs #hosts")).to_be_editable()
            expect(page.locator("#settings :is(#trust-host, #fingerprint, #known_hosts)")).to_have_count(0)
            page.locator("#device-nav [data-view=observations]").click()
            expect(page.locator("#readings tbody")).to_have_text("미측정")
            page.locator("#device-nav [data-view=settings]").click()
            ids = [f"WLC-{n}" for n in range(1, 8)]
            addresses = "\n".join(f"192.0.2.{n}" for n in range(10, 17))
            page.locator("#hosts").fill(addresses)
            page.locator("#username").fill("fixture")
            page.locator("#password").fill("fixture-only-password")
            with page.expect_request(lambda req: req.method == "POST" and req.url.endswith("/api/desktop/devices")
                                     and req.post_data_json.get("action") == "configure_start") as pending:
                page.get_by_role("button", name="저장하고 점검 시작").click()
            if pending.value.post_data_json["hosts"] != addresses.splitlines():
                raise RuntimeError("Expected address strings only for device registration")
            expect(page.locator("#heading")).to_have_text("실시간 관측")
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
            page.locator("#refresh").click()
            expect(page.locator("#observed")).to_contain_text("무선 명령 5개 해석 실패")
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
            page.locator("#refresh").click()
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
            page.locator("#refresh").click()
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
            page.locator("#refresh").click()
            expect(diag_row).to_contain_text("부분 조회 · 유효 2건 · 제외 1행")
            expect(diag_row.locator(".diag-list")).to_contain_text("추출 3행")
            expect(diag_row.locator(".diag-list")).to_contain_text("INVALID_NUMERIC_CAST · 1행")
            expect(page.locator("#readings tbody")).to_contain_text("미측정")
            devices.monitor.states["WLC-1"]["sources"] = [
                dict(command=cmd, label=label, status="parsed", rows=0, last_success_at=1700000000,
                     next_due_at=1700000060) for cmd, label in (
                         ("show ap association", "단말"), ("show ap bss-table", "SSID / BSSID"))]
            page.locator("#refresh").click()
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
            expect(page.locator("#cards .kpi")).to_have_count(7)
            expect(page.locator("#cards")).to_contain_text(fifth_name)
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
            page.locator("#device-nav [data-view=operations]").click()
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
            page.locator("#device-nav [data-view=operations]").click()
            devices.monitor.states["WLC-1"].update(status="SSH 연결 실패",running=False)
            alerts = devices.poll_alerts()
            if [a["status"] for a in alerts if a["id"] == "WLC-1"] != ["SSH 연결 실패"] or devices.poll_alerts():
                raise RuntimeError("Alert deduplication failed")
            page.locator("#refresh").click()
            expect(page.locator("#alert-history")).to_contain_text("SSH 연결 실패")
            page.locator("#device-nav [data-view=overview]").click()
            expect(page.locator("#dashboard-alerts")).to_contain_text("SSH 연결 실패")
            page.locator("#device-nav [data-view=operations]").click()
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
            page.locator("#device-nav [data-view=operations]").click()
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
            page.locator("#device-nav [data-view=operations]").click()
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
                      "cached_all_wlc_search":True,"explicit_local_handoff":True,
                      "approved_service_navigation":True,"parse_diagnostics_and_copy":True,
                      "local_capture_opt_in_lifecycle":True,"routine_raw_viewer_lifecycle":True,
                      "raw_console_style_pane1_only":True, "dashboard":dashboard}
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
