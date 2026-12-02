"""Actual Chromium exercise of the localhost settings UI with a deterministic collector."""
from contextlib import contextmanager
from concurrent.futures import Future
import json
from pathlib import Path
import re
import tempfile
import threading

from playwright.sync_api import sync_playwright, expect
from awqm import __version__
from awqm.device_monitor import ASSOCIATION, CPU
from awqm.device_profiles import Profiles
from awqm.device_web import DeviceWeb
from awqm.desktop_web import desktop_server


class Monitor:
    def __init__(self, profiles):
        self.profiles = profiles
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

    def start(self, profile, password, *, once=False, probe=False):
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
        self.states[profile.id] = dict(profile=profile, running=collecting,
            status=("조회 완료" if collecting else "연결 성공") if success else
                   ("CLI 열기 실패" if authenticated else "인증 실패"),
            hostname=self.names.get(profile.id, "fixture-" + profile.id) if has_name else None,
            hostname_checked_at=1700000000 if has_name else None, hostname_status=lookup,
            host_key_fingerprint=fingerprint if authenticated else None,
            connection="SSH 인증 성공" if authenticated else "SSH 인증 실패", cli="조회 완료" if collecting else "미실행",
            observed_at=1700000000 if collecting else None,
            observation="정상 관측" if collecting else "미측정",
            sources=[dict(command="show ap radio-summary", label="Radio", status="parsed",
                          rows=2, last_success_at=1700000000, next_due_at=1700000060)] if collecting else [],
            tables={"Radio": (("채널",), [("36",), ("40",)])} if collecting else {})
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
        pass


@contextmanager
def server(root):
    profiles = Profiles(root)
    devices = DeviceWeb(profiles, Monitor(profiles))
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


def verify_delayed_dashboard_read(page):
    # The old poll and the service status lookup finish after a second WLC is selected.
    page.locator("#cards [data-slot-id='WLC-1']").get_by_role("button", name="AP", exact=True).click()
    expect(page.locator("#readings tbody")).to_contain_text("WLC-1 / AP")
    deferred = {}

    def hold_first_response(route):
        data = route.request.post_data_json
        action = data["action"]
        if action not in deferred and (action == "service_setup" or
                                       (action == "read" and data["id"] == "WLC-1")):
            deferred[action] = route
        else:
            route.continue_()

    path = "**/api/desktop/devices"
    page.route(path, hold_first_response)
    page.locator("#refresh").click()
    page.locator("[data-view=operations]").click()
    page.locator("#check-service-setup").click()
    page.locator("[data-view=overview]").click()
    page.locator("#cards [data-slot-id='WLC-2']").get_by_role("button", name="AP", exact=True).click()
    for action in ("read", "service_setup"):
        route = deferred[action]
        with page.expect_response(lambda reply: reply.request == route.request) as pending:
            route.continue_()
        pending.value.finished()
    expect(page.locator("#readings tbody")).to_contain_text("WLC-2 / AP")
    expect(page.locator("#observed-slot")).to_have_value("WLC-2")
    page.unroute(path, hold_first_response)


def verify_cached_dashboard(browser):
    # Give every controller a different source outcome and sample time.
    # These are cache contents, as if the background worker had already polled.
    metrics = [
        ((0, "parsed"), (0, "parsed")),
        ((12.5, "parsed"), (21, "parsed")),
        ((26, "parsed"), (8, "parse_error")),
        ((None, "not_run"), (None, "not_run")),
    ]
    tables = ("AP", "Radio", "SSID / BSSID", "명령 결과")
    with tempfile.TemporaryDirectory() as root, server(root) as (base, token, devices):
        page = browser.new_page(viewport={"width":1280, "height":800})
        try:
            page.goto(base + "devices#settings=" + token)
            expect(page.locator("#heading")).to_have_text("장비 설정")
            page.locator("#hosts").fill("\n".join(f"192.0.2.{n}" for n in range(21, 25)))
            page.locator("#username").fill("fixture")
            page.locator("#password").fill("fixture-only-password")
            page.get_by_role("button", name="저장하고 점검 시작").click()
            expect(page.locator("#test-results tr[data-test-status=success]")).to_have_count(4)
            expect(page.locator("#heading")).to_have_text("실시간 관측")
            for index, readings in enumerate(metrics, start=1):
                slot = f"WLC-{index}"
                state = devices.monitor.states[slot]
                for offset, ((value, status), command) in enumerate(zip(readings, (CPU, ASSOCIATION))):
                    state["sources"].append(dict(command=command, label=command, status=status, value=value,
                                                 last_success_at=1700000000 + index * 100 + offset if value is not None else None))
                state["tables"].update({name: (("비교값",), [(f"{slot} / {name}",)]) for name in tables})
                if index == 3:
                    state["observation"] = "부분 관측 · 단말 해석 실패"

            original_url = page.url
            initial_requests = list(devices.monitor.requests)
            if initial_requests != [(f"WLC-{i}", False) for i in range(1, 5)]:
                raise RuntimeError("Expected four existing collector sessions")
            api_actions = []
            def record_action(req):
                if req.url.endswith("/api/desktop/devices") and req.method == "POST":
                    api_actions.append(req.post_data_json["action"])
            page.on("request", record_action)
            page.locator("#refresh").click()
            for width, height in ((1280,800), (390,844)):
                page.set_viewport_size({"width":width, "height":height})
                page.get_by_role("button", name="운영 대시보드", exact=True).click()
                expect(page.locator("#heading")).to_have_text("운영 대시보드")
                expect(page.locator("#cards article[data-slot-id]")).to_have_count(4)
                expect(page.locator("#prepare-handoff")).not_to_be_visible()
                for index, readings in enumerate(metrics, start=1):
                    card = page.locator(f"#cards [data-slot-id='WLC-{index}']")
                    for offset, ((value, status), key) in enumerate(zip(readings, ("cpu", "active_connections"))):
                        metric = card.locator(f"[data-metric='{key}']")
                        if value is None:
                            expect(metric).to_contain_text("미측정")
                            continue
                        suffix = "%" if key == "cpu" else ""
                        stamp = page.evaluate("t => new Date(t * 1000).toLocaleString('ko-KR')",
                                              1700000000 + index * 100 + offset)
                        sample = ("이전 값 · " if status == "parse_error" else "") + stamp
                        expected = rf"^{re.escape(f'{value}{suffix}')}\s*{re.escape(sample)}$"
                        expect(metric.get_by_role("definition")).to_have_text(re.compile(expected))
                if page.evaluate("document.documentElement.scrollWidth > innerWidth"):
                    raise RuntimeError("Dashboard cards overflow the viewport")
                for index, table in enumerate(tables, start=1):
                    slot = f"WLC-{index}"
                    page.locator(f"#cards [data-slot-id='{slot}']").get_by_role("button", name=table, exact=True).click()
                    expect(page.locator("#observed-slot")).to_have_value(slot)
                    expect(page.locator("#table")).to_have_value(table)
                    expect(page.locator("#readings tbody")).to_contain_text(f"{slot} / {table}")
                    page.get_by_role("button", name="운영 대시보드", exact=True).click()
            expect(page).to_have_url(original_url)
            if set(api_actions) - {"read"} or not api_actions or devices.handoff_pending:
                raise RuntimeError(f"Viewing dashboard changed local state: {api_actions}")
            verify_delayed_dashboard_read(page)
            if devices.monitor.requests != initial_requests or not all(s["running"] for s in devices.monitor.states.values()):
                raise RuntimeError("Viewing dashboard changed active collector sessions")
            if devices.monitor.interval != 60:
                raise RuntimeError("Viewing dashboard changed the default collection interval")
        finally:
            page.close()


def verify(output):
    with tempfile.TemporaryDirectory() as root, server(root) as (base, token, devices), sync_playwright() as pw:
        browser = pw.chromium.launch()
        try:
            page = browser.new_page(viewport={"width":1280,"height":800})
            errors = []
            page.on("pageerror", lambda error: errors.append(str(error)))
            page.goto(base + "devices")
            expect(page.locator("#notice")).to_contain_text("Windows AWQM")
            page.goto(base + "#settings=" + token)
            expect(page.locator("#heading")).to_have_text("장비 설정")
            expect(page.locator("#notice")).to_contain_text("WLC 관리 IP")
            expect(page.locator("#device-nav [data-view=overview]")).to_have_text("운영 대시보드")
            page.get_by_role("button", name="운영 대시보드", exact=True).click()
            expect(page.locator("#heading")).to_have_text("운영 대시보드")
            expect(page.locator("#cards")).to_contain_text("등록된 WLC가 없습니다")
            page.locator("#overview").get_by_role("button", name="장비 등록").click()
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
                             raw="RAW-PAYLOAD-SENTINEL",
                             failure_stage="after_footer", failure_line=8, failure_shape="footer",
                             title_count=1, title_line_numbers=[1], header_count=1, header_column_count=11,
                             page_transition_count=0, repeated_headers_accepted=0,
                             received_row_count=1, primary_footer_count=1, declared_row_count=3,
                             secondary_totals_present=False, secondary_consistency="not_present",
                             prompt_status="matched", echo_status="matched", no_paging_status="completed_no_error",
                             received_bytes=420, elapsed_ms=15, attempt_at=1700000010, last_success_at=1700000000,
                             source_kind="ssh", field_validated=False),
                         last_attempt_at=1700000012, last_success_at=1700000000, next_due_at=1700000060),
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
            expect(diag_row.locator(".diag-list")).to_contain_text("주 합계 줄 1회")
            expect(diag_row.locator(".diag-list")).to_contain_text("프롬프트 matched")
            expect(diag_row.locator(".diag-list")).to_contain_text("실패 위치 · 합계 뒤 · 8번째 줄 · 합계 줄")
            expect(diag_row.locator(".diag-list")).to_contain_text(f"로컬 수집기 · AWQM {__version__}")
            attempted = page.evaluate("new Date(1700000012000).toLocaleString('ko-KR')")
            expect(diag_row.locator(".diag-list")).to_contain_text("마지막 시도 · " + attempted)
            diag_row.locator("button.copy-diag").click()
            copied_raw = page.evaluate("window.__awqmLastCopiedDiagnostics")
            copied = json.loads(copied_raw)
            if (copied.get("reason_code") != "TABLE_ROW_COUNT_MISMATCH"
                    or copied.get("received_row_count") != 1
                    or copied.get("declared_row_count") != 3
                    or copied.get("primary_footer_count") != 1
                    or copied.get("prompt_status") != "matched"
                    or (copied.get("failure_stage"), copied.get("failure_line"),
                        copied.get("failure_shape")) != ("after_footer", 8, "footer")
                    or copied.get("field_validated") is not False):
                raise RuntimeError("Copied diagnostics JSON did not match expected structure")
            displayed = diag_row.locator(".diag-list").inner_text()
            for forbidden in ("192.0.2.", "fixture-WLC", "fixture-only-password", "RAW-PAYLOAD-SENTINEL"):
                if forbidden in copied_raw or forbidden in displayed:
                    raise RuntimeError("Desktop diagnostics leaked a fixture identifier or raw data")
            success = page.locator("#source-results tr[data-command='show ap active details']")
            expect(success.locator(".diag-list")).not_to_contain_text("실패 위치")
            invalid = page.evaluate("safeDiagnosticsCopy({reason_code:'TABLE_ROW_LAYOUT', failure_stage:'fixture-WLC', "
                                    "failure_line:'8', failure_shape:['data_row']})")
            if any(invalid[k] is not None for k in ("failure_stage", "failure_line", "failure_shape")):
                raise RuntimeError("Invalid failure location reached the device copy")
            if devices.monitor.requests != requests_before_diag:
                raise RuntimeError("Expanding or copying diagnostics triggered collector requests")
            page.locator("#refresh").click()
            expect(diag_row.locator("details.diag-details")).to_have_attribute("open", "")
            radio_source = devices.monitor.states["WLC-1"]["sources"][0]
            radio_source["reason_code"] = "MULTIPLE_TABLE_BLOCKS"
            for stage, pages, stage_text, page_text in (
                    ("preamble", 0, "기대하는 표 제목에 도달하기 전", "페이지 전환 기록이 없습니다"),
                    ("legend", 2, "주 합계 전에 표가 다시 시작", "오류 줄과 페이지 경계의 일치 여부"),
                    ("after_footer", None, "주 합계 처리 후 추가 머리글", None)):
                radio_source["diagnostics"].update(reason_code="MULTIPLE_TABLE_BLOCKS",
                    failure_stage=stage, failure_shape="table_block", page_transition_count=pages)
                page.locator("#refresh").click()
                hint = diag_row.locator(".table-block-hint")
                expect(hint).to_contain_text(stage_text)
                if page_text:
                    expect(hint).to_contain_text(page_text)
                else:
                    expect(hint).not_to_contain_text("페이지")
            old_details = page.evaluate("""() => diagnosticsCell('WLC-1',
                {command:'show ap radio-summary', diagnostics:{}}).textContent""")
            if "로컬 수집기 · 미확인" not in old_details or "마지막 시도 · 미확인" not in old_details:
                raise RuntimeError("Missing runtime version or attempt time was displayed as known")
            radio_source["diagnostics"].update(page_transition_count=2, table_block_evidence="same_header_without_page")
            page.locator("#refresh").click()
            expect(diag_row.locator(".table-block-hint")).to_contain_text("열 이름·위치가 일치")
            expect(diag_row.locator(".table-block-hint")).to_contain_text("이 구획 시작에서는 페이지 전환이 확인되지 않았습니다")
            diag_row.locator("button.copy-diag").click()
            if json.loads(page.evaluate("window.__awqmLastCopiedDiagnostics")).get("table_block_evidence") != "same_header_without_page":
                raise RuntimeError("Table block evidence missing from desktop diagnostic copy")
            page.locator("#table").select_option("SSID / BSSID")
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
            expect(page.locator("#operations").get_by_role("heading", name="Windows 서비스 관리")).to_be_visible()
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
            verify_cached_dashboard(browser)
            result = {"status":"pass","desktop_and_mobile":True,"direct_web_registration":True,"save_and_start_single_login":True,"partial_wireless_observation_visible":True, "zero_and_unmeasured_distinct":True,
                      "address_only_registration":True, "browser_close_keeps_collection":True,"account_reuse":True,
                      "password_not_returned_to_form":True,"persisted_interval":True,"stop_and_remove":True,
                      "persisted_alert_preference":True,"deduplicated_alert_log":True,
                      "registered_controllers":len(ids),"hostname_search_and_selection":True,
                      "cli_and_hostname_failures_distinct":True,"renamed_hostname_reopened":True,
                      "cached_all_wlc_search":True,"explicit_local_handoff":True,
                      "approved_service_navigation":True,"parse_diagnostics_and_copy":True,
                      "collector_version":__version__,"multiple_table_diagnostics":True,
                      "local_dashboard_four_controllers":True,"local_dashboard_read_only_actions":True,
                      "local_dashboard_delayed_selection":True}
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
