"""Loopback browser regressions for scoped history, analysis and pinned CLI captures."""
from tools.ui3_routes import open_secondary, expand_incident_tools
from datetime import datetime, timedelta, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
import time
from types import SimpleNamespace
from unittest.mock import patch

from playwright.sync_api import expect, sync_playwright

from tests.test_cluster_load_distribution import (
    AP_LOAD, CLIENT_LOAD, MEMBERSHIP, _DesktopClusterShell, make_load, make_membership,
)
from tools.browser_device_validation import server
from tools.browser_validation import fixture


def incidents(p, view):
    loc = p.locator
    loc("#global-wlc").select_option("WLC-2")
    open_secondary(p, "incidents")
    loc("button[data-inc-tab=history]").click()
    expand_incident_tools(p)
    host = loc("#incidents-history-host")
    expect(host).to_contain_text("0건")
    cutoff = datetime.fromtimestamp(int(view.clock()) - 650, timezone(timedelta(hours=9)))
    p.get_by_label("조회 기준 시각 KST").fill(cutoff.strftime("%Y-%m-%dT%H:%M:%S"))
    p.get_by_role("button", name="과거 시점 조회").click()
    expect(host).to_contain_text("까지 기록된 장애 상태")
    expect(host).to_contain_text("0건")
    expect(host.locator("tbody tr")).to_have_count(0)
    loc("button[data-inc-panel=manual]").click()
    kind, targets = loc("#manual-target-kind"), loc("#manual-target-select")
    expect(targets).to_have_value("WLC-2")
    expect(kind.locator("option[value=client]")).to_have_count(0)
    expect(loc("#manual-target-direct")).to_have_count(0)
    for choice in ("ap", "radio"):
        kind.select_option(choice)
        expect(targets).to_be_enabled()
        expect(targets).to_have_value("")
        expect(targets).not_to_contain_text("WLC-1")
    loc("#global-wlc").select_option("WLC-1")
    kind.select_option("ap")
    expect(targets).to_contain_text("WLC-1")
    held = []

    def delay(route):
        if "/api/incidents/manual-investigation?" in route.request.post_data_json["source"]:
            held.append(route)
        else:
            route.continue_()

    p.route("**/api/desktop/analysis", delay)
    with p.expect_request(lambda r: r.url.endswith("/api/desktop/analysis")
                          and "manual-investigation?" in r.post_data_json["source"]):
        loc("#manual-run-btn").click()
    kind.select_option("wlc")
    expect(targets).to_have_value("WLC-1")
    with p.expect_response(lambda r: r.url.endswith("/api/desktop/analysis")
                           and "manual-investigation?" in r.request.post_data_json["source"]) as response:
        held.pop().continue_()
    assert response.value.status == 200
    expect(loc("#manual-run-btn")).to_be_enabled()
    expect(loc("#manual-inv-result")).not_to_contain_text("분석 중")
    p.unroute("**/api/desktop/analysis", delay)
    loc("button[data-inc-tab=history]").click()
    expand_incident_tools(p)
    target = host.locator("tbody button").first
    for close in ("back", "escape", "button"):
        target.click()
        loc("#detailBody").get_by_role("button", name="장애 이력 상세", exact=True).click()
        expect(loc("#detailBody .kpis .kpi span")).to_have_text(["상태", "최초 관측", "마지막 관측", "서비스 영향"])
        loc("#expand-detail").click()
        expect(loc("#detail")).to_have_class("expanded")
        p.keyboard.press("Shift+Tab")
        assert p.evaluate("document.querySelector('#detail').contains(document.activeElement)")
        if close == "back":
            p.go_back()
            expect(loc("#detail")).to_be_hidden()
            expect(target).to_be_focused()
            p.go_forward()
            expect(loc("#detail")).to_have_class("expanded")
            expect(loc("#detailBody .kpis .kpi span")).to_have_text(["상태", "최초 관측", "마지막 관측", "서비스 영향"])
            p.go_back()
        elif close == "escape":
            p.keyboard.press("Escape")
        else:
            loc("#close").click()
        expect(loc("#detail")).to_be_hidden()
        expect(target).to_be_focused()
        expect(loc("#global-wlc")).to_have_value("WLC-1")
    p.evaluate("document.body.dataset.testHistoryDocument='original'")
    p.go_back()
    expect(loc("body")).to_have_attribute("data-screen", "observations")
    p.go_back()
    expect(loc("body")).to_have_attribute("data-screen", "overview")
    expect(loc("body")).to_have_attribute("data-test-history-document", "original")
    p.go_forward()
    expect(loc("body")).to_have_attribute("data-screen", "observations")
    expect(loc("body")).to_have_attribute("data-test-history-document", "original")
    p.go_back()
    expect(loc("body")).to_have_attribute("data-screen", "overview")


def diagnostics(p, devices):
    loc = p.locator
    monitor = devices.monitor
    dg = devices.operations.diagnostics
    dg._usage = lambda _: SimpleNamespace(total=500 * 2**30, free=100 * 2**30)
    dg.open_writer(devices.profiles.list()[0])
    try:
        ips = {"WLC-1": "192.0.2.11", "WLC-2": "192.0.2.12"}
        counts = {"WLC-1": (1, 2), "WLC-2": (2, 1)}
        shell = _DesktopClusterShell({
            MEMBERSHIP: make_membership("WLC-1", ips),
            AP_LOAD: make_load("WLC-1", ips, "APs", counts),
            CLIENT_LOAD: make_load("WLC-1", ips, "Clients", counts),
        })
        dg.accept("WLC-1", shell, {"show cpuload": 18}, {"show cpuload": int(time.time())},
                  [{"command": "show cpuload", "status": "parsed"}], [], devices.captures,
                  devices.captures.identity_epoch("WLC-1"), started=time.monotonic(), stopped=Event(),
                  supplemental=True)
        assert shell.calls == [MEMBERSHIP, AP_LOAD, CLIENT_LOAD]
        before = list(monitor.requests)
        p.evaluate("window.awqmRefreshDevices()")
        loc('.controller-card[data-controller="WLC-1"]').click()
        loc("#detailBody").get_by_role("button", name="CLI 원문 보기").click()
        expect(loc("#capture-stages")).to_be_visible()
        p.keyboard.press("Escape")
        loc("#close").click()
        open_secondary(p, "diagnostics")
        loc("#diag-wlc-filter").select_option("")
        loc("#diag-all-commands > summary").click()

        def row(command, owner="WLC-1"):
            return loc(f'#diag-source-results [data-slot="{owner}"][data-command="{command}"]')

        for command in (MEMBERSHIP, AP_LOAD, CLIENT_LOAD):
            expect(row(command)).to_have_count(1)
            expect(row(command).locator("td").nth(3)).not_to_have_text("미확인")
            expect(row(command)).not_to_contain_text("이전 시도")
            expect(row(command, "WLC-2").locator(".diag-raw-open")).to_be_disabled()
        for command in (AP_LOAD, "show ap radio-summary"):
            button = row(command).locator(".diag-raw-open")
            v1 = devices.captures.recent_metadata("WLC-1", command)
            if command == AP_LOAD:
                button.click()
                expect(loc("#capture-meta")).to_contain_text(v1.run_id)
                expect(loc("#capture-command")).to_be_enabled()
            run, _, diag = monitor.publish_recent("WLC-1", command, marker="SYNTHETIC-V2",
                                                   status="partial", transport="pager_incomplete")
            if command != AP_LOAD:
                monitor.states["WLC-1"]["sources"][0].update(run_id=run, status="partial", diagnostics=diag)
            p.evaluate("window.awqmRefreshDevices()")
            if command != AP_LOAD:
                button.click()
                expect(loc("#capture-notice")).to_contain_text("교체되었거나")
            expect(loc("#capture-update")).to_be_visible()
            expect(loc("#capture-data")).not_to_contain_text("SYNTHETIC-V2")
            if command == AP_LOAD:
                expect(loc("#capture-meta")).to_contain_text(v1.run_id)
            loc("#capture-latest").click()
            expect(loc("#capture-meta")).to_contain_text(run)
            expect(loc("#capture-data")).to_contain_text("SYNTHETIC-V2")
            p.keyboard.press("Escape")
            expect(button).to_be_focused()
        # Capture publication can precede the monitor frame. This is a fresh render, not an old row.
        command = "show ap radio-summary"
        run, _, _ = monitor.publish_recent("WLC-1", command, marker="BEFORE-FRAME")
        p.evaluate("window.awqmRefreshDevices()")
        loc("#diag-wlc-filter").select_option("WLC-1")
        expect(row(command).locator(".diag-raw-open")).to_be_disabled()
        row(command).get_by_role("button", name="다른 회차 원문 보기").click()
        expect(loc("#capture-meta")).to_contain_text(run)
        expect(loc("#capture-meta")).to_contain_text("다른 회차")
        expect(loc("#capture-data")).to_contain_text("BEFORE-FRAME")
        p.keyboard.press("Escape")
        assert before == monitor.requests and shell.calls == [MEMBERSHIP, AP_LOAD, CLIENT_LOAD]
    finally:
        dg.close_writer()


def missing_capture_editor(browser, url):
    """A failed editor asset must not interrupt the observation-to-overview transition."""
    page = browser.new_page()
    loc = page.locator
    errors, private_requests = [], []
    page.on("pageerror", lambda error: errors.append(type(error).__name__))
    page.on("request", lambda req: private_requests.append(req.method)
            if req.url.endswith("/api/desktop/local-capture") else None)
    page.route("**/capture-editor.js", lambda route: route.abort())
    try:
        with page.expect_event("requestfailed", predicate=lambda r: r.url.endswith("/capture-editor.js")):
            page.goto(url)
        loc("#nav [data-view=observations]").click()
        expect(loc("#heading")).to_have_text("AP 장애 분석")
        loc("#nav [data-view=overview]").click()
        expect(loc("#current-location")).to_have_text("종합 현황")
        expect(loc("#heading")).to_have_text("종합 현황")
        expect(loc("#observations")).to_be_hidden()
        expect(loc("#content .ui-kpi").first).to_be_visible()
        open_secondary(page, "diagnostics")
        expect(loc("#diag-wlc-filter")).to_have_value("")
        loc("#diag-all-commands > summary").click()
        opener = loc('#diag-source-results [data-slot="WLC-1"][data-command="show cpuload"] .diag-raw-open')
        expect(opener).to_be_visible()
        expect(opener).to_be_enabled()
        opener.click()
        expect(loc("#capture-notice")).to_be_visible()
        expect(loc("#capture-notice")).to_contain_text("새로고침")
        expect(loc("#capture-data")).to_be_empty()
        expect(loc("#capture-command")).to_be_disabled()
        page.keyboard.press("Escape")
        expect(loc("#capture-view")).to_be_hidden()
        loc("#nav [data-view=overview]").click()
        expect(loc("#content .ui-kpi").first).to_be_visible()
        assert not private_requests and not errors, (private_requests, errors)
    finally:
        page.close()


def verify():
    with TemporaryDirectory() as tmp, sync_playwright() as pw, server(Path(tmp) / "desktop", core_only=False) as (base, token, devices):
        devices.dispatch(dict(action="configure", username="fixture", password="fixture-only-password",
                              remember=False, hosts=["192.0.2.11", "192.0.2.12"]))
        devices.dispatch({"action": "start_all"})
        browser = pw.chromium.launch()
        try:
            p = browser.new_page(viewport={"width": 1366, "height": 768})
            p.set_default_timeout(6000)
            errors = []
            p.on("pageerror", lambda e: errors.append(type(e).__name__))
            source = Path(tmp) / "records"
            source.mkdir()
            view = fixture(source)
            with patch.object(devices.operations.diagnostics, "view", return_value=view):
                before = list(devices.monitor.requests)
                missing_capture_editor(browser, base + "#settings=" + token)
                assert devices.monitor.requests == before
                p.goto(base + "#settings=" + token)
                incidents(p, view)
            diagnostics(p, devices)
            assert not errors, errors
        finally:
            browser.close()
    print("PASS scoped incidents, manual race, expanded focus/history, CLI capture identity and cluster switching")


if __name__ == "__main__":
    verify()
