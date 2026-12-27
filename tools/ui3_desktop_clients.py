"""Synthetic cache, verified AP token and Desktop-only POST, with no live SSH."""
from tools.ui3_routes import expand_ap_secondary
from pathlib import Path
from tempfile import TemporaryDirectory
from time import time
from unittest.mock import patch

from playwright.sync_api import expect, sync_playwright

from awqm.desktop_clients import AssociationIndex
from awqm.diagnostic_view import DiagnosticView
from awqm.model import Radio
from awqm.storage import Store
from tools.browser_device_validation import server

CLIENT = "02:00:43:ac:00:f9"


def exercise():
    with TemporaryDirectory() as tmp, sync_playwright() as pw:
        root = Path(tmp)
        now = int(time())
        store = Store(root / "records", mode="diagnostic")
        ap = "site:02:00:00:00:00:01"
        radio = Radio(ap+":0", ap, "LAB-AP", "WLC-1", "5GHz", 44, now, 38, 5, -96, 3,
                      source="aos8-cli-unvalidated")
        store.save_batch([radio])
        view = DiagnosticView(store, lambda: now, selected_controllers=["WLC-1"])
        client_views = [dict(id=view.token(f"test-{i}"), ap_name=radio.ap_name, controller="WLC-1",
                             band="5GHz", observed_at=now, valid_until=now+90, station_retry=ratio,
                             station_start=now-65, station_end=now-5, station_until=now+3)
                        for i, ratio in enumerate((15, 0, 0.01, None))]
        view.publish({}, [(radio.radio_id, now)], client_enabled=True, client_views=client_views)
        row = dict(ap_name="LAB-AP", client_mac=CLIENT, ssid="DEMO", bssid="02:10:00:00:00:01",
                   active=True, authenticated=False, band="5GHz")
        index = AssociationIndex.build([row], now-182, 300, [row])
        with server(root / "desktop") as (url, token, devices), patch.object(
                devices.operations.diagnostics, "view", return_value=view), pw.chromium.launch() as browser:
            devices.dispatch({"action":"configure", "username":"fixture", "password":"fixture-only",
                              "hosts":["192.0.2.1"], "remember":False})
            devices.monitor.client_indexes = lambda *_: {"WLC-1":(index, False)}
            errors, urls, actions = [], [], []
            page = browser.new_page(viewport={"width":1200, "height":800})
            page.set_default_timeout(5500)
            page.on("pageerror", lambda e: errors.append(e.name))
            def track(req):
                urls.append(req.url)
                if req.url.endswith("/api/desktop/clients"):
                    actions.append(req.post_data_json["action"])
            page.on("request", track)
            page.goto(url + "#settings=" + token)
            page.locator("#nav [data-view=observations]").click()
            expect(page.locator("#quality-client")).to_have_count(0)
            expand_ap_secondary(page)
            page.locator("#obs-client-find > summary").click()
            address = page.locator("#client-mac")
            go = page.get_by_role("button", name="마지막 관측 찾기")
            address.fill("00:11")
            go.click()
            expect(page.locator("#obs-client-find")).to_contain_text("12자리")
            assert not actions
            address.fill(CLIENT.upper())
            go.click()
            expect(address).to_have_value("")
            expect(page.locator(".client-match")).to_contain_text("인증 안 됨")
            expect(page.locator(".client-match")).to_contain_text("5GHz")
            page.locator(".client-match button").click()
            expect(page.locator(".client-selected")).to_contain_text("**:**:**:**:00:f9")
            expect(page.get_by_role("region", name="AP 요약",exact=True)).to_be_visible()
            expect(page.locator(".client-diagnostic, #ap-traffic-evidence")).to_have_count(0)
            assert actions == ["lookup"], actions
            page.get_by_role("button", name="연결 단말·사용량",exact=True).click()
            expect(page.locator(".client-diagnostic")).to_contain_text("기본 수집 모드")
            expect(page.locator("#ap-traffic-evidence")).to_be_visible()
            evidence = page.locator(".ap-client-evidence")
            expect(evidence).to_contain_text("Station Stats 구간 KST")
            for value in ("15.0", "0.0", "0.1 미만", "산출 불가"):
                expect(evidence.get_by_role("cell", name=value, exact=True)).to_have_count(1)
            interval = page.evaluate("""t=>window.AwqmDiagnosticDom.kst(t-65)+" ~ "+window.AwqmDiagnosticDom.kst(t-5)""", now)
            expect(evidence).to_contain_text(interval)
            page.emulate_media(media="print")
            for selector in ("#obs-client-find", ".client-selected", ".client-diagnostic", ".ap-client-evidence"):
                expect(page.locator(selector)).to_be_hidden()
            page.emulate_media(media="screen")
            expect(page.locator(".client-selected")).to_be_visible()
            expect(evidence).to_contain_text("관측 만료")
            expect(evidence.locator("table")).to_have_count(0)
            assert actions == ["lookup","status"], actions
            assert all(CLIENT not in s.lower() and CLIENT.replace(":", "%3a") not in s.lower() for s in urls)
            assert CLIENT not in page.evaluate("JSON.stringify([localStorage, sessionStorage, history.state])").lower()
            assert not devices.monitor.requests
            page.locator("#obs-client-find").evaluate("box => {box.open=false;}")
            expect(page.locator(".client-match,.client-selected")).to_have_count(0)
            page.keyboard.press("Escape")
            expand_ap_secondary(page)
            page.locator("#obs-client-find > summary").click()
            # Isolate button behavior from the separate scheduled collector tests.
            # Use the real scoped POST and publication token, fake the dispatch result only.
            devices.core_only = False
            def respond(action, token, **_):
                assert token == view.token("obs-ap\0"+next(iter(view.ap_index.values())))
                return dict(controller="WLC-1", ap_name="LAB-AP", command_count=0, reason=None,
                            status={"request":"pending", "cancel":"cancelled", "status":"ready"}[action])
            with patch.object(devices.operations.diagnostics, "client_table", side_effect=respond):
                address.fill(CLIENT)
                go.click()
                page.locator(".client-match button").click()
                page.get_by_role("button", name="연결 단말·사용량",exact=True).click()
                request = page.get_by_role("button", name="단말 표 조회 요청")
                expect(request).to_be_visible()
                page.once("dialog", lambda d: d.dismiss())
                request.click()
                assert actions[-2:] == ["lookup", "status"]
                page.once("dialog", lambda d: d.accept())
                request.evaluate("b => { b.click(); b.click(); }")
                page.get_by_role("button", name="요청 취소", exact=True).click()
                expect(page.locator(".client-diagnostic")).to_contain_text("취소됨")
                assert actions[-3:] == ["status", "request", "cancel"] and actions.count("request") == 1
                assert not devices.monitor.requests
            devices.core_only = True
            page.keyboard.press("Escape")
            page.locator("#obs-client-find").evaluate("box => {box.open=false;}")
            expect(page.locator(".client-match,.client-selected")).to_have_count(0)
            expand_ap_secondary(page)
            page.locator("#obs-client-find > summary").click()
            # Do not repopulate a changed session from a delayed response.
            def delay(route):
                fetched = route.fetch()
                page.evaluate("window.awqmDeviceScopeChanged(false)")
                route.fulfill(response=fetched)
            page.route("**/api/desktop/clients",delay)
            address.fill(CLIENT)
            with page.expect_response("**/api/desktop/clients"):
                go.click()
            expect(page.locator(".client-match,.client-selected")).to_have_count(0)
            expect(address).to_have_value("")
            assert not errors, errors
            page.close()
        for path in root.rglob("*"):
            if path.is_file():
                assert CLIENT.encode() not in path.read_bytes(), path.name


if __name__=="__main__":
    exercise()
    print("PASS Desktop association lookup, AP evidence, core lock, session change, no additional SSH")
