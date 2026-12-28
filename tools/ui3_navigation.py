"""Cross-view scope, keyboard, focus, theme and logout checks on the actual desktop shell."""
from tools.ui3_routes import expand_advanced_settings, open_secondary, expand_incident_tools, open_settings_category
import json
from pathlib import Path
import os
import re
from tempfile import TemporaryDirectory
import time
from unittest.mock import Mock
from urllib.parse import parse_qs, urlsplit

from playwright.sync_api import expect, sync_playwright
from tools.browser_device_validation import server


def verify_kpi_scope(p):
    # The AP menu opens the review list without stale Radio filters. A KPI opens its own population.
    p.locator("#global-wlc").select_option("WLC-1")
    expect(p.locator('.controller-card[data-filter-match="false"]')).to_have_count(1)
    overview = p.locator("#nav [data-view=overview]")
    radio = p.locator('[data-focus-key="kpi-radios"]')
    radio.click()
    p.locator("#obs-radio-filter-details > summary").click()
    for key, value in (("band", "5GHz"), ("freshness", "observed"), ("risk", "WATCH")):
        p.locator("#obs-hub-" + key).select_option(value)
    overview.click()
    p.locator("#nav [data-view=observations]").click()
    expect(p.locator("#obs-hub-risk")).to_have_value("")
    expect(p.locator("#ap-mode-ap")).to_have_attribute("aria-pressed", "true")
    overview.click()
    with p.expect_request(lambda r: r.url.endswith("/api/desktop/analysis")
                          and r.post_data_json["source"].startswith("/api/radios?")) as request:
        radio.click()
    params = parse_qs(urlsplit(request.value.post_data_json["source"]).query)
    assert params == {"page": ["1"], "size": ["50"], "controller": ["WLC-1"], "sort": ["severity"], "service_scope": ["all"]}, params
    for key in ("band", "freshness", "risk"):
        expect(p.locator("#obs-hub-" + key)).to_have_value("")
    open_secondary(p, "incidents")
    p.locator("[data-inc-tab=history]").click()
    expand_incident_tools(p)
    p.locator("[data-inc-panel=manual]").click()
    overview.click()
    open_secondary(p, "incidents")
    expect(p.locator("[data-inc-tab=current]")).to_have_attribute("aria-selected", "true")
    expect(p.locator("#global-wlc")).to_have_value("WLC-1")
    overview.click()
    p.locator("#global-wlc").select_option("")
    expect(p.locator('.controller-card[data-filter-match="true"]')).to_have_count(2)
    p.locator('[data-focus-key="kpi-wlc"]').click()
    expect(p.locator('.controller-card[data-controller="WLC-1"]')).to_be_visible()
    expect(p.locator('.controller-card[data-controller="WLC-2"]')).to_be_visible()
    overview.click()


def verify_operator_collection(page, devices):
    now = time.time()
    monitor = devices.monitor
    healthy = dict(running=True, connection="연결 성공", stale=False, observed_at=now-2, next_poll_at=now+35)
    monitor.states.update({"WLC-1": healthy.copy(), "WLC-2": healthy.copy()})
    page.evaluate("window.awqmRefreshDevices()")
    badge = page.locator("#operator-collection-status")
    expect(badge).to_have_text("2대 수집 중")
    expect(badge).to_have_attribute("title", re.compile(r"다음 수집 \d+초 후"))
    monitor.states["WLC-2"]["current_command"] = "fixture-command"
    page.evaluate("window.awqmRefreshDevices()")
    expect(badge).to_have_text("2대 수집 중")
    expect(badge).to_have_attribute("title", "")
    monitor.states["WLC-2"] = healthy | {"connection":"연결 끊김"}
    page.evaluate("window.awqmRefreshDevices()")
    alert = page.locator("#operator-collection-alert")
    expect(alert).to_contain_text("WLC-2 · 수집 연결 끊김")
    assert "fixture-command" not in alert.inner_text()
    def sample_arrives(slot):
        monitor.states[slot] = healthy | {"observed_at":time.time()}
        return "requested"
    monitor.request_poll = Mock(side_effect=sample_arrives)
    assert monitor.request_poll.call_count == 0
    with page.expect_request(lambda r: r.url.endswith("/api/desktop/devices") and
                             r.post_data_json.get("action") == "retry_collection") as submitted:
        alert.get_by_role("button", name="지금 다시 연결: WLC-2").click()
    assert submitted.value.post_data_json == {"action":"retry_collection","id":"WLC-2",
        "running_only":True,"header_revision":devices.observation_scope_revision}
    expect(alert).to_be_hidden()
    monitor.request_poll.assert_called_once_with("WLC-2")
    monitor.states.clear()
    page.evaluate("window.awqmRefreshDevices()")
    expect(badge).to_have_text("수집 시작 전")


def verify():
    with TemporaryDirectory() as tmp, sync_playwright() as pw, server(Path(tmp).resolve()) as (base, token, devices):
        profile = {"action":"configure", "username":"fixture", "password":"fixture-only", "remember":False,
                   "hosts":["192.0.2.11", "192.0.2.12"]}
        configured=devices.dispatch(profile)
        browser = pw.chromium.launch(executable_path=os.environ.get("AWQM_TEST_CHROMIUM"))
        try:
            p = browser.new_page(viewport={"width":1366, "height":768}, color_scheme="light")
            p.set_default_timeout(5000)
            errors = []
            p.on("pageerror", lambda e: errors.append(e.message))
            started=time.monotonic()
            startup=[]
            def route(request):
                path=urlsplit(request.url).path
                if path=="/api/desktop/devices":
                    return "devices"
                if path=="/api/desktop/analysis":
                    try:
                        source=urlsplit(request.post_data_json.get("source","")).path
                        return "overview" if source in ("/api/overview","/api/operations/overview") else "other_analysis"
                    except (AttributeError,TypeError,ValueError):
                        return "other_analysis"
                if request.resource_type=="script":
                    return "script"
                return None
            def record(request,event,status=None):
                kind=route(request)
                if kind is not None and len(startup)<80:
                    startup.append({"kind":kind,"event":event,"status":status,
                                    "ms":round((time.monotonic()-started)*1000)})
            p.on("request",lambda request:record(request,"request"))
            p.on("response",lambda response:record(response.request,"response",response.status))
            p.on("requestfailed",lambda request:record(request,"failed"))
            document=p.goto(base + "#settings=" + token)
            cards = p.locator(".controller-card")
            try:
                expect(cards).to_have_count(2)
            except AssertionError:
                # Fixture state/category only; never print raw request,
                # body, URL/token, configuration, or JavaScript error text.
                print("SYNTHETIC_OVERVIEW_STARTUP "+json.dumps({
                    "configured_ok":configured.get("ok") is True if isinstance(configured,dict) else False,
                    "document_status":document.status if document is not None else None,
                    "script_count":p.locator("script[src]").count(),
                    "cards":cards.count(),"ready":p.locator("#nav").count(),
                    "content_busy":p.locator("#content").get_attribute("aria-busy"),
                    "js_error_count":len(errors),"events":startup},sort_keys=True),flush=True)
                raise
            expect(p.locator("html")).to_have_attribute("data-theme", "dark")
            p.locator("#nav [data-view=observations]").click()
            expect(p.locator("#ap-mode-ap")).to_have_attribute("aria-pressed", "true")
            expect(p.locator("#obs-ap-page-size")).to_have_value("25")
            p.locator("#nav [data-view=overview]").click()
            verify_operator_collection(p, devices)
            verify_kpi_scope(p)
            second = p.locator(".controller-card[data-controller=WLC-2]")
            second.click()
            expect(p.locator("#close")).to_be_focused()
            with p.expect_response(lambda r: r.url.endswith("/api/desktop/analysis")
                                   and "overview" in r.request.post_data_json["source"]):
                p.evaluate("window.awqmRefreshOverview()")
            expect(p.locator("#content")).to_have_attribute("aria-busy", "false")
            p.keyboard.press("Escape")
            expect(second).to_be_focused()
            p.locator("#nav [data-view=observations]").click()
            p.locator("#global-wlc").select_option("WLC-1")
            expect(p.locator("#global-wlc")).to_have_value("WLC-1")
            p.locator("#global-wlc").select_option("WLC-2")
            expect(p.locator("#detail")).to_be_hidden()
            expect(p.locator("#global-wlc")).to_have_value("WLC-2")
            p.locator("#nav [data-view=settings]").click()
            open_settings_category(p, "장비 관리")
            columns = p.locator("#device-health .column-settings")
            expect(columns).to_be_enabled()
            columns.focus()
            p.evaluate("window.awqmRefreshDevices()")
            expect(columns).to_be_focused()
            p.locator("[data-settings-tab=collection]").click()
            p.go_back()
            expect(p.locator("[data-settings-tab=devices]")).to_have_attribute("aria-pressed", "true")
            p.go_forward()
            expect(p.locator("[data-settings-tab=collection]")).to_have_attribute("aria-pressed", "true")
            assert p.evaluate("Object.keys(history.state).sort().join(',')") == "awqm,tab"
            expect(p.locator("#operator-display-settings-btn,#operator-palette-open,#refresh")).to_have_count(0)
            panel = p.locator("#operator-display-settings")
            p.locator("[data-settings-tab=display]").press("Enter")
            expect(panel.locator("#v15-display-theme")).to_be_visible()
            panel.locator("#v15-display-density").locator('[data-setting-value="roomy"]').click()
            panel.locator('#v15-display-contrast [data-setting-value="true"]').click()
            expect(p.locator("html")).to_have_attribute("data-row-density", "roomy")
            expect(p.locator("html")).to_have_attribute("data-contrast", "high")
            panel.locator("summary").first.press("Enter")
            expect(panel.locator("#v15-display-theme")).to_be_hidden()
            assert p.evaluate("""() => ['ctrlKey','metaKey'].every(key => document.body.dispatchEvent(
                new KeyboardEvent("keydown", {key:"k", [key]:true, bubbles:true, cancelable:true})))""")
            devices.dispatch(profile | {"hosts":[]})
            p.evaluate("window.awqmRefreshDevices()")
            p.locator("#nav [data-view=overview]").click()
            expect(p.locator("#content")).to_have_attribute("aria-busy", "false")
            expect(cards).to_have_count(0)
            expect(p.locator("#global-wlc option")).to_have_count(1)
            p.evaluate("() => {Element.prototype.requestFullscreen=()=>Promise.reject(new Error('fixture'));}")
            p.locator("#noc-mode").click()
            expect(p.locator("body")).to_have_attribute("data-screen", "noc")
            p.keyboard.press("Escape")
            expect(p.locator("#noc-mode")).to_be_focused()
            expect(p.locator("body")).to_have_attribute("data-screen", "overview")
            p.locator("#nav [data-view=settings]").click()
            expand_advanced_settings(p)
            p.locator("[data-settings-tab=data]").click()
            storage = p.locator("#desktop-storage")
            # Exact no-history fixture: forecast unavailable is separate from
            # synthetic Radio sizing. No unmeasured prediction is shown.
            expect(storage.locator("dt")).to_have_text([
                "진단 이력 저장 위치", "현재 파일 사용량", "남은 디스크",
                "수집 볼륨", "현재 수집 저장 상태", "보호 중지 기준", "용량 재개 조건",
                "수집 중지·소진 예상", "백업 볼륨", "합성 기준 Radio 이력 크기", "합성 크기 기준",
            ])
            expect(storage.locator("dd")).to_have_count(11)
            for label in ("수집 볼륨", "백업 볼륨"):
                measurement = storage.get_by_text(label, exact=True).locator("xpath=following-sibling::*[1]")
                expect(measurement).to_have_text(re.compile(r"^전체 .+ GB · 사용 .+ GB · 여유 .+ GB \(.+%\) · .+$"))
            expect(storage.get_by_text("보호 중지 기준", exact=True).locator(
                "xpath=following-sibling::*[1]")).to_have_text(re.compile(r"^여유 .+ GB 이하$"))
            expect(storage.get_by_text("용량 재개 조건", exact=True).locator(
                "xpath=following-sibling::*[1]")).to_have_text(
                    re.compile(r"^여유 .+ GB 초과 · 저장소와 쓰기 상태 별도 확인$"))
            p.route("**/api/desktop/devices", lambda r: r.fulfill(status=403, json={"error":"expired"}))
            p.evaluate("window.awqmRefreshDevices()")
            expect(p.locator("#desktop-storage")).to_be_hidden()
            expect(p.locator("#desktop-storage")).to_be_empty()
            assert not errors, errors
            assert not devices.monitor.requests, devices.monitor.requests
            print("PASS UI3 navigation, focus, controller removal, fullscreen fallback, history, SSH=0")
        finally:
            browser.close()


if __name__ == "__main__":
    verify()
