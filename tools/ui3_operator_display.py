"""Exercise automatic display aging and recovery using an isolated Desktop Chromium session."""
from pathlib import Path
from tempfile import TemporaryDirectory
from time import time
from unittest.mock import patch

from playwright.sync_api import expect, sync_playwright

from tools.browser_device_validation import server
from tools.browser_validation import fixture_spki, login
from tools.ui3_incident_rf_filters import sample_view, service_fixture


def verify(browser):
    with TemporaryDirectory() as tmp, server(Path(tmp) / "desktop") as (base, token, devices):
        devices.dispatch(dict(action="configure", username="fixture", password="fixture-only",
                              remember=False, hosts=["192.0.2.1"]))
        view = sample_view(Path(tmp) / "observations")
        page = browser.new_page(viewport={"width": 1366, "height": 768})
        page.clock.install()
        errors = []
        page.on("pageerror", lambda error: errors.append(error.message))
        responses = []
        mode = "current"

        def serve_board(route):
            source = route.request.post_data_json.get("source", "")
            if not source.startswith("/api/operations/overview"):
                route.continue_()
                return
            responses.append(mode)
            if mode == "offline":
                route.abort("failed")
                return
            response = route.fetch()
            payload = response.json()
            if mode == "empty":
                payload["radio_observation"]["controllers"]["items"] = []
            elif mode == "recovered":
                stamp = int(page.evaluate("Date.now() / 1000")) - 1
                payload["published_at"] = stamp
                for controller in payload["radio_observation"]["controllers"]["items"]:
                    controller["last_radio_success_at"] = stamp
            route.fulfill(response=response, json=payload)

        page.route("**/api/desktop/analysis", serve_board)
        with patch.object(devices.operations.diagnostics, "view", return_value=view):
            page.goto(base + "#settings=" + token)
            panel = page.locator("#content")
            stale = page.locator("#operator-display-stale")
            expect(panel.locator(".ui-kpi").first).to_be_visible()
            expect(page.locator("#operator-display-freeze,#operator-apply-update,#refresh")).to_have_count(0)
            expect(stale).to_be_hidden()
            expect(panel).to_have_attribute("aria-busy", "false")
            mode = "offline"
            page.clock.fast_forward(250_000)
            expect(panel).to_have_attribute("aria-busy", "false")
            expect(stale).to_contain_text("마지막 유효 관측")
            expect(stale).to_contain_text("4분 전")
            assert "offline" in responses
            for mode in ["offline", "empty", "current", "recovered"]:
                before = len(responses)
                page.locator("#operator-stale-refresh").click()
                expect(page.locator("#operator-stale-refresh")).to_be_enabled()
                expect(panel).to_have_attribute("aria-busy", "false")
                assert responses[before:] == [mode], responses
                if mode != "recovered":
                    expect(stale).to_be_visible()
                    expect(stale).to_contain_text("4분 전")
                else:
                    expect(stale).to_be_hidden()
            page.locator("#nav [data-view=settings]").click()
            expect(stale).to_be_hidden()
            assert not devices.monitor.requests and not errors, errors
        page.close()


def verify_service(playwright):
    with TemporaryDirectory() as tmp:
        root=Path(tmp)
        view=sample_view(root / "records")
        with service_fixture(root / "service", view) as (url, cert):
            with playwright.chromium.launch(args=["--ignore-certificate-errors-spki-list=" + fixture_spki(cert)]) as browser:
                page=browser.new_page(viewport={"width":1366,"height":768})
                page.clock.install()
                login(page,url,"operator")
                expect(page.locator("#ws-status")).to_contain_text("연결됨")
                expect(page.locator("#content .ui-kpi").first).to_be_visible()
                removed=page.locator("#operator-display-freeze,#operator-apply-update,#refresh")
                expect(removed).to_have_count(0)
                # Native SSE must still trigger an overview read. No manual control is used.
                with page.expect_response(lambda r: "/api/operations/overview" in r.url, timeout=8000):
                    with view.lock:
                        view.publication_revision+=1
                expect(page.locator("#content")).to_have_attribute("aria-busy","false")
                page.route("**/api/ui-session",lambda route:route.fulfill(status=401,body="fixture expiry"))
                page.clock.run_for(11_000)
                expect(page.locator("#content")).to_contain_text("인증 만료")
                expect(removed).to_have_count(0)
                expect(page.locator("#content .ui-kpi")).to_have_count(0)
                page.close()


if __name__ == "__main__":
    with sync_playwright() as playwright:
        with playwright.chromium.launch() as browser:
            verify(browser)
        verify_service(playwright)
    print("Automatic stale display and recovery: PASS (offline, empty, old, fresh, SSE and expiry)")
