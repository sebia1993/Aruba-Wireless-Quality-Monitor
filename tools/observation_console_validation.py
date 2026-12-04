"""Exercise the observation list, drawer and scoped download on a real fixture host."""
import csv
from contextlib import nullcontext
from pathlib import Path
import tempfile
import threading
from unittest.mock import patch

from playwright.sync_api import expect
from tools.ap_source_validation import check_ap_source, repeated_radio_capture

from tools.ap_trend_validation import check_ap_trend
from tools.browser_navigation import open_view
from tools.fixtures.fixture_session import FixtureSession
from awqm.cli_response import CliReply, ReceiveEvidence
from awqm.desktop_web import desktop_server
from awqm.device_monitor import DeviceMonitor
from awqm.device_profiles import Profiles
from awqm.device_web import DeviceWeb
from awqm.local_diagnostics import LocalDiagnostics


def check_observation_console(page, output, host):
    open_view(page, "observations")
    work = page.locator(".observation-console")
    results = work.locator(".observation-results")
    tabs = work.locator("[data-observation-tab]")
    expect(tabs).to_have_count(4 if host == "desktop" else 3)
    expect(results.locator("tbody tr")).to_have_count(50)
    expect(results).to_contain_text("102건")
    expect(work.get_by_label("관측 정렬")).to_have_value("risk")
    expect(results.locator("tbody tr").first).to_contain_text("DEMO-BROWSER-0102")
    high = results.locator("tbody tr").first
    expect(high.locator(".observation-percent[data-tone=high] meter")).to_have_js_property("value",85)
    expect(high.get_by_role("button",name="원문",exact=True)).to_be_visible()
    def is_radio_detail(request):
        if host == "desktop":
            return request.url.endswith("/api/desktop/analysis") and request.post_data_json["source"].startswith("/api/radio?")
        return "/api/radio?" in request.url
    with page.expect_response(lambda reply: is_radio_detail(reply.request)) as first_detection:
        high.get_by_role("button",name="DEMO-BROWSER-0102",exact=True).click()
    official = page.get_by_role("dialog").get_by_role("region",name="RF 품질과 위험 상태")
    expect(official).to_contain_text("승인 50/100")
    expect(official.locator(".observation-badge")).to_have_text("최초 위험")
    expect(official).to_contain_text("연속 1회 위험 기준 충족")
    page.get_by_role("dialog").get_by_role("button",name="닫기").click()
    # Exercise the second DETECTED interval in the same drawer. Preserve all
    # other data from the authenticated fixture response, including its deadline.
    pattern = "**/api/desktop/analysis" if host == "desktop" else "**/api/radio?*"
    second_body = first_detection.value.json()
    second_body["rf_assessment"]["risk_evidence"]["consecutive_bad"] = 2
    def second_detection(route):
        if not is_radio_detail(route.request):
            route.continue_()
            return
        route.fulfill(json=second_body)
    page.route(pattern, second_detection)
    try:
        high.get_by_role("button",name="DEMO-BROWSER-0102",exact=True).click()
        expect(official.locator(".observation-badge")).to_have_text("위험 감지")
        expect(official).to_contain_text("연속 2회 위험 기준 충족 · 3회부터 지속 위험")
        page.get_by_role("dialog").get_by_role("button",name="닫기").click()
    finally:
        page.unroute(pattern, second_detection)
    page.screenshot(path=output / ("observations-" + host + ".png"), animations="disabled")
    work.get_by_role("button", name="다음 페이지").click()
    expect(results).to_contain_text("2 / 3")
    work.get_by_role("button", name="이전 페이지").click()
    work.get_by_label("관측 정렬").select_option("utilization")
    # The highest-utilization stored row is on page three of the plain name list.
    expect(results.locator("tbody tr").first).to_contain_text("DEMO-BROWSER-0102")
    work.get_by_label("관측 AP 또는 WLC 검색").fill("DEMO-BROWSER-0001")
    work.get_by_role("button", name="검색 적용").click()
    expect(results.locator("tbody tr")).to_have_count(1)
    expect(results.locator("tbody .observation-percent").first).to_contain_text("40%")
    with page.expect_download() as download:
        work.get_by_text("Radio CSV", exact=True).click()
    assert download.value.suggested_filename == "awqm-observed-radios.csv"
    with download.value.path().open(encoding="utf-8-sig", newline="") as stream:
        data = list(csv.DictReader(stream))
    assert [row["AP"] for row in data] == ["DEMO-BROWSER-0001"]
    results.get_by_role("button", name="DEMO-BROWSER-0001").click()
    drawer = page.get_by_role("dialog", name="DEMO-BROWSER-0001")
    expect(drawer.get_by_text("사용률 (%)")).to_be_visible()
    reference = drawer.get_by_role("region", name="RF 품질과 위험 상태")
    expect(reference).to_contain_text("참고 100/100")
    expect(reference).to_contain_text("판정 보류")
    peers = drawer.get_by_role("region", name="동일 AP Radio 비교")
    expect(peers.locator("tbody tr")).to_have_count(2)
    expect(peers).to_contain_text("DEMO-BROWSER-0002")
    peers.get_by_role("button", name="DEMO-BROWSER-0002").click()
    other = page.get_by_role("dialog", name="DEMO-BROWSER-0002")
    quality = other.get_by_role("region",name="RF 품질과 위험 상태")
    expect(quality).to_contain_text("참고 50/100")
    expect(quality).to_contain_text("채널 사용률 78% · 위험 기준 75% 이상")
    expect(quality).to_contain_text("판정 보류")
    expect(quality.locator(".observation-badge")).to_have_count(0)
    if host == "service":
        expect(quality.get_by_role("button",name="이 WLC의 품질 승인 설정")).to_have_count(0)
    page.screenshot(path=output / ("rf-reference-50-" + host + ".png"), animations="disabled")
    other.get_by_role("region", name="동일 AP Radio 비교").get_by_role("button", name="DEMO-BROWSER-0001").click()
    drawer.get_by_role("button", name="품질 추세").click()
    expect(drawer.locator(".history-chart svg")).to_be_visible()
    check_ap_trend(page, output, host)
    page.screenshot(path=output / ("radio-drawer-" + host + ".png"), animations="disabled")
    drawer.get_by_role("button", name="CLI 원문").click()
    expect(drawer).to_contain_text("보관하고 있지 않습니다." if host == "desktop" else "보관하지 않습니다.")
    drawer.get_by_role("button", name="닫기").click()
    work.locator("[data-observation-tab=ap]").click()
    expect(results).to_contain_text("관측된 물리 AP")
    expect(results.locator("tbody tr")).to_have_count(1)
    expect(results.locator("tbody tr").first).to_contain_text("1개")
    work.get_by_role("button",name="범위 해제").click()
    expect(results).to_contain_text("관측된 물리 AP")
    expect(results.locator("tbody tr").first).to_contain_text("2개")
    results.locator("tbody button").first.click()
    expect(page.get_by_role("region", name="동일 AP Radio 비교").locator("tbody tr")).to_have_count(2)
    page.get_by_role("dialog").get_by_role("button",name="닫기").click()
    work.locator("[data-observation-tab=commands]").click()
    if host == "desktop":
        expect(page.locator("#table")).to_have_value("명령 결과")
        expect(page.locator("#local-observation-pane")).to_have_attribute("open", "")
    else:
        expect(results).to_contain_text("명령별 수집 상태")
    return {"filtered_csv_rows": len(data), "drawer_history": True}


def check_channel_capture(browser, output):
    """Follow a tile to the raw source committed for its Radio, with a fixture-only transport."""
    class Shell(FixtureSession):
        transport = None
        def __init__(self):
            super().__init__(1)
            self.commands = []
            command = "show ap radio-summary"
            self.responses[command] = (self.responses[command]
                .replace("-94/ 94/ 5","-94/75/30".ljust(len("-94/ 94/ 5")))
                .replace("-96/ 24/ 2","-96/ 0/ -".ljust(len("-96/ 24/ 2"))))
            self.responses[command] = repeated_radio_capture(self.responses[command], self.ap)

        def run_response(self, command, *, target=None, timeout=30, idle_timeout=10, capture=None):
            self.commands.append(command)
            raw = self.responses.get(command, "Unsupported command")
            if capture:
                capture.receive(command, raw=raw.encode(), normalized=raw, status="complete",
                                page_transitions=0, prompt_seen=True)
            return CliReply(raw, ReceiveEvidence(command, source="ssh", prompt_status="matched", echo_status="matched"))

    shell = Shell()
    with tempfile.TemporaryDirectory() as folder:
        profiles = Profiles(Path(folder) / "desktop")
        profiles.configure_shared("fixture", "fixture-only", False, ["192.0.2.1"])
        diagnostics = LocalDiagnostics(profiles.root / "data", profiles=profiles.list)
        monitor = DeviceMonitor(lambda *args, **kwargs:shell, interval=600,
                                diagnostics=diagnostics, owner_factory=nullcontext)
        devices = DeviceWeb(profiles, monitor)
        context = browser.new_context(viewport={"width":1366, "height":768}, color_scheme="dark")
        try:
            devices.dispatch({"action":"start_all"})
            with desktop_server(0, settings_token="fixture-session", devices=devices) as server:
                worker = threading.Thread(target=server.serve_forever, daemon=True)
                worker.start()
                try:
                    page = context.new_page()
                    page.goto(f"http://127.0.0.1:{server.server_port}/#settings=fixture-session")
                    tile = page.get_by_role("button", name="5GHz 채널 44 Radio 관측", exact=True)
                    expect(tile).to_be_visible(timeout=20000)
                    command_count = len(shell.commands)
                    tile.click()
                    result = page.locator(".observation-results")
                    expect(result.locator("tbody tr")).to_have_count(1)
                    expect(result.locator(".observation-percent[data-tone=high]")).to_have_count(2)
                    expect(result.locator(".observation-percent meter")).to_have_js_property("value",75)
                    result.get_by_role("button", name=shell.ap, exact=True).click()
                    drawer = page.get_by_role("dialog", name=shell.ap, exact=True)
                    assessment = drawer.get_by_role("region", name="RF 품질과 위험 상태")
                    expect(assessment).to_contain_text("참고 20/100")
                    expect(assessment).to_contain_text("채널 사용률 75%")
                    expect(assessment).to_contain_text("현장 승인 전")
                    expect(drawer.get_by_role("region", name="동일 AP Radio 비교").locator("tbody tr")).to_have_count(2)
                    drawer.get_by_role("button",name="닫기").click()
                    result.get_by_role("button", name="원문", exact=True).click()
                    expect(drawer.get_by_role("button",name="CLI 원문",exact=True)).to_have_attribute("aria-pressed","true")
                    drawer.get_by_role("button", name="이 시점의 원문 열기", exact=True).click()
                    capture = page.locator("#capture-data")
                    check_ap_source(page, drawer, capture, shell, output)
                    expect(drawer).to_be_visible()
                    drawer.get_by_role("button",name="닫기").click()
                    page.get_by_role("button",name="범위 해제").click()
                    low = result.locator("tbody tr").filter(has_text="2.4GHz")
                    expect(low.locator(".observation-percent meter")).to_have_js_property("value",0)
                    expect(low.locator(".observation-percent[data-tone=unknown]")).to_have_text("미측정")
                    low.get_by_role("button", name=shell.ap, exact=True).click()
                    expect(assessment).to_contain_text("간섭률 누락")
                    expect(assessment).not_to_contain_text("/100")
                    drawer.get_by_role("button", name="닫기").click()
                    view = diagnostics.view()
                    # Already-open assessment expires on the evidence deadline, without reopening or polling the WLC.
                    with patch.object(view, "clock", return_value=view.meta["published_at"]+20):
                        result.locator("tbody tr").filter(has_text="5GHz").get_by_role("button",name=shell.ap,exact=True).click()
                        expect(assessment).to_contain_text("참고 20/100")
                        expect(assessment).to_contain_text("조회 유효시간 경과")
                        expect(assessment).not_to_contain_text("/100")
                    assessment.get_by_role("button",name="판정 다시 확인").click()
                    expect(assessment).to_contain_text("참고 20/100")
                    drawer.get_by_role("button",name="Radio 이력 및 관련 AP").click()
                    history_quality = page.locator("#detailBody").get_by_role("region",name="RF 품질과 위험 상태")
                    expect(history_quality).to_contain_text("참고 20/100")
                    with page.expect_popup() as popup:
                        page.locator("#detailBody").get_by_role("link",name="전체 페이지에서 열기").click()
                    standalone = popup.value
                    standalone_quality = standalone.get_by_role("region",name="RF 품질과 위험 상태")
                    expect(standalone_quality).to_contain_text("참고 20/100")
                    expect(standalone_quality.get_by_role("button",name="이 WLC의 품질 승인 설정")).to_have_count(0)
                    standalone.close()
                    with patch.object(view, "clock", return_value=view.clock()+600):
                        page.evaluate("() => window.AwqmObservation.refresh()")
                        old = result.locator("tbody tr").filter(has_text="5GHz")
                        expect(old.locator(".observation-percent[data-tone=old]")).to_have_count(2)
                        expect(old.locator(".observation-percent").first).to_contain_text("이전 75%")
                        old.get_by_role("button", name=shell.ap, exact=True).click()
                        expect(assessment).to_contain_text("이전 관측")
                        expect(assessment).not_to_contain_text("/100")
                        drawer.get_by_role("button", name="닫기").click()
                    page.locator("[data-observation-tab=ap]").click()
                    raw_ap = page.locator("#readings").get_by_role("button",name=shell.ap,exact=True).first
                    raw_ap.click()
                    expect(assessment).to_contain_text("수집 표의 행만으로는 물리 Radio를 식별할 수 없습니다.")
                    expect(assessment).not_to_contain_text("/100")
                    drawer.get_by_role("button", name="CLI 원문", exact=True).click()
                    drawer.get_by_role("button", name="관련 Radio 선택").click()
                    expect(result.get_by_role("button",name=shell.ap,exact=True)).to_have_count(2)
                    expect(result).to_contain_text("WLC-1")
                    page.get_by_role("button", name="범위 해제").click()
                    page.locator("[data-observation-tab=ap]").click()
                    raw_ap.click()
                    assessment.get_by_role("button",name="이 WLC의 품질 승인 설정").click()
                    expect(page.locator("#test-results [data-approval-owner='WLC-1']")).to_be_focused()
                    assert len(shell.commands) == command_count, "Reading the source issued another device command"
                    return {"radio_rows":1, "same_ap_radios":2, "exact_raw_and_parsed_rows":2, "extra_device_commands":0,
                            "scoped_radio_rows":2,"full_capture_rows":3,"repeated_header_line_jump":True,
                            "prefix_collision_excluded":True,"missing_source_withheld":True,
                            "row_source_shortcut":True, "high_zero_missing_stale_metrics":True,
                            "expiry_on_open_drawer":True,"standalone_rf_quality":True,"raw_ap_exact_wlc_approval":True}
                finally:
                    server.shutdown()
                    worker.join()
        finally:
            context.close()
            devices.close()
