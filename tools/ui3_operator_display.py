"""Exercise display-only freezing and aging using an isolated Desktop Chromium session."""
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
        old, hold, empty_evidence = False, False, False
        overview_reads, held = [], []

        def serve_board(route):
            source = route.request.post_data_json.get("source", "")
            if not source.startswith("/api/operations/overview?"):
                route.continue_()
                return
            overview_reads.append(source)
            if hold:
                held.append(route)
                return
            response = route.fetch()
            payload = response.json()
            if empty_evidence:
                payload["radio_observation"]["controllers"]["items"] = []
            if old:
                stamp = int(time()) - 245
                payload["published_at"] = stamp
                for controller in payload["radio_observation"]["controllers"]["items"]:
                    controller["last_radio_success_at"] = stamp
            route.fulfill(response=response, json=payload)

        page.route("**/api/desktop/analysis", serve_board)
        with patch.object(devices.operations.diagnostics, "view", return_value=view):
            page.goto(base + "#settings=" + token)
            panel = page.locator("#content")
            freeze = page.locator("#operator-display-freeze")
            apply = page.locator("#operator-apply-update")
            stale = page.locator("#operator-display-stale")
            first = panel.locator(".ui-kpi").first
            expect(first).to_be_visible()
            expect(stale).to_be_hidden()
            first.evaluate("node=>node.dataset.testAnchor='original'")

            hold = True
            with page.expect_request(lambda r: r.url.endswith("/api/desktop/analysis") and
                                     r.post_data_json.get("source", "").startswith("/api/operations/overview?")):
                page.clock.run_for(10_050)
            freeze.click()
            expect(freeze).to_have_attribute("aria-pressed", "true")
            hold = False
            with page.expect_response(lambda r: r.url.endswith("/api/desktop/analysis")):
                held.pop().continue_()
            expect(panel).to_have_attribute("aria-busy", "false")
            expect(first).to_have_attribute("data-test-anchor", "original")
            count = len(overview_reads)
            page.clock.run_for(10_100)
            assert len(overview_reads) == count
            expect(apply).to_be_hidden()

            # A published observer timestamp, not a retry message or stale poll, drives the prompt.
            page.evaluate("""() => {
                const now=Date.now()/1000;
                window.awqmOperatorLocalCollection({seenAt:now,interval:60,slots:[
                    {id:"WLC-1",running:true,stale:true,observed_at:now-1}]});
            }""")
            expect(apply).to_be_hidden()
            page.evaluate("""() => {
                const now=Date.now()/1000;
                window.awqmOperatorLocalCollection({seenAt:now,interval:60,slots:[
                    {id:"WLC-1",running:true,stale:false,observed_at:now-1}]});
            }""")
            expect(apply).to_be_visible()
            old = True
            apply.click()
            expect(stale).to_contain_text("4분 전 화면 데이터")
            expect(stale).to_contain_text("화면 고정 중")
            expect(freeze).to_have_attribute("aria-pressed", "true")
            expect(apply).to_be_hidden()
            assert first.get_attribute("data-test-anchor") is None
            with page.expect_response(lambda r: r.url.endswith("/api/desktop/analysis") and
                                      r.request.post_data_json.get("source", "").startswith("/api/operations/overview?")):
                stale.get_by_role("button").click()
            expect(panel).to_have_attribute("aria-busy", "false")
            expect(stale).to_be_visible()
            old = False
            empty_evidence = True
            with page.expect_response(lambda r: r.url.endswith("/api/desktop/analysis") and
                                      r.request.post_data_json.get("source", "").startswith("/api/operations/overview?")):
                stale.get_by_role("button").click()
            expect(panel).to_have_attribute("aria-busy", "false")
            expect(stale).to_be_visible()
            empty_evidence = False
            stale.get_by_role("button").click()
            expect(stale).to_be_hidden()
            freeze.click()
            expect(freeze).to_have_attribute("aria-pressed", "false")
            expect(panel).to_have_attribute("aria-busy", "false")
            old = True
            page.locator("#refresh").click()
            expect(stale).to_contain_text("자동 갱신 지연 중")
            old = False
            with page.expect_request(lambda r: r.url.endswith("/api/desktop/analysis") and
                                     r.post_data_json.get("source", "").startswith("/api/operations/overview?")):
                page.evaluate('document.dispatchEvent(new Event("visibilitychange"))')
            expect(stale).to_be_hidden()
            page.locator("#nav [data-view=settings]").click()
            expect(freeze).to_be_hidden()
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
                freeze=page.locator("#operator-display-freeze")
                apply=page.locator("#operator-apply-update")
                freeze.click()
                expect(apply).to_be_hidden()
                # Advance the synthetic in-memory publication and let native SSE deliver it.
                with view.lock:
                    view.publication_revision+=1
                expect(apply).to_be_visible(timeout=8000)
                # Exercise the normal periodic authorization check while the view is frozen.
                page.route("**/api/ui-session",lambda route:route.fulfill(status=401,body="fixture expiry"))
                page.clock.run_for(11_000)
                expect(page.locator("#content")).to_contain_text("인증 만료")
                expect(freeze).to_be_hidden()
                expect(apply).to_be_hidden()
                expect(page.locator("#content .ui-kpi")).to_have_count(0)
                page.close()


if __name__ == "__main__":
    with sync_playwright() as playwright:
        with playwright.chromium.launch() as browser:
            verify(browser)
        verify_service(playwright)
    print("Display freeze/stale Chromium: PASS (automatic/in-flight guard, actual arrival, stale retained until fresh)")
