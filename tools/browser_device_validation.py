"""Actual Chromium exercise of the localhost settings UI with a deterministic collector."""
from contextlib import contextmanager
from concurrent.futures import Future
import json
from pathlib import Path
import tempfile
import threading

from playwright.sync_api import sync_playwright, expect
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
                sources=[dict(command="show ap radio-summary", label="Radio", status="parse_error", rows=None,
                              last_success_at=1700000000, next_due_at=1700000060)])
            page.locator("#refresh").click()
            expect(page.locator("#observed")).to_contain_text("무선 명령 5개 해석 실패")
            expect(page.locator("#source-results")).to_contain_text("응답 해석 실패 · 이전 값")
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
            page.locator("#device-nav [data-view=overview]").click()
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
            page.locator("#device-nav [data-view=overview]").click()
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
                      "approved_service_navigation":True}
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
