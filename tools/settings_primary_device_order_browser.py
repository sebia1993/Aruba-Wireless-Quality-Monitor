"""Desktop device list before edit controls; first setup before advanced tools."""
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from playwright.sync_api import expect,sync_playwright
from tools.browser_device_validation import server
from tools.ui3_settings_three_tabs import verify

def main():
    with TemporaryDirectory() as tmp,sync_playwright() as pw,server(Path(tmp)) as (url,token,devices),pw.chromium.launch(executable_path=os.environ.get("AWQM_TEST_CHROMIUM")) as br:
        page=br.new_page(viewport={"width":1366,"height":768})
        page.goto(url+"#settings="+token)
        verify(page)
        expect(page.locator("#first-controller-wizard")).to_be_visible()
        expect(page.locator("#v15-control-account-slot")).to_be_hidden()
        devices.dispatch({"action":"configure","hosts":["192.0.2.11","192.0.2.12"],"username":"fixture","password":"fixture-only","remember":False})
        page.reload()
        verify(page)
        rows=page.locator("#test-results tr[data-id]")
        expect(rows).to_have_count(2)
        expect(rows.first).to_be_in_viewport(ratio=.95)
        assert page.locator("#device-health").evaluate("""node=>{
            const config=document.querySelector('#device-configuration');
            return node.parentElement===config &&
              !!(node.compareDocumentPosition(document.querySelector('#account-inputs'))&Node.DOCUMENT_POSITION_FOLLOWING);
        }""")
        expect(page.locator("#v15-control-account-slot")).to_be_hidden()
        page.locator("#settings-control-account").get_by_role("button").count()
        page.locator("#settings-control-account > summary").click()
        expect(page.locator("#v15-control-account-slot")).to_be_visible()
        before=devices.profiles.list()
        endpoint="**/api/desktop/devices"
        def deny_read(status):
            def handle(route):
                if route.request.post_data_json.get("action")=="read":
                    route.fulfill(status=status,json={"error":"synthetic status failure"})
                else:
                    route.continue_()
            return handle
        transient=deny_read(503)
        page.route(endpoint,transient)
        with page.expect_response(lambda response: response.status==503 and
                                  response.url.endswith("/api/desktop/devices")):
            page.evaluate("window.awqmRefreshDevices()")
        expect(page.locator("#first-controller-wizard")).to_be_hidden()
        expect(rows).to_have_count(2)
        assert devices.profiles.list()==before
        page.unroute(endpoint,transient)
        page.evaluate("window.awqmRefreshDevices()")
        expect(rows).to_have_count(2)
        auth=deny_read(403)
        page.route(endpoint,auth)
        page.evaluate("window.awqmRefreshDevices()")
        expect(page.locator("#content")).to_contain_text("인증 만료")
        expect(page.locator("#first-controller-wizard")).to_be_hidden()
        assert devices.profiles.list()==before
        assert not devices.monitor.requests
    print("S01: zero-device wizard, existing roster, transient status failure/recovery and expiry; zero device requests")

if __name__=="__main__": main()
