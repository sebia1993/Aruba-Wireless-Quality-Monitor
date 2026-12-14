"""Browser-to-collector disconnect and recovery using disposable synthetic data."""
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace

from playwright.sync_api import expect, sync_playwright

from tools.ui2_local_scale import local_server


def verify():
    with TemporaryDirectory() as tmp, local_server(Path(tmp)/"profile") as (web,wires,url,token):
        web.operations.diagnostics._usage=lambda _:SimpleNamespace(total=500*2**30,free=100*2**30)
        p=web.profiles.list()[0]
        web.monitor.start(p,"fixture")
        with sync_playwright() as pw:
            browser=pw.chromium.launch()
            try:
                page=browser.new_page()
                errors=[]
                page.on("pageerror",lambda e:errors.append(str(e)))
                mode=["normal"]
                def handle(route):
                    body=route.request.post_data_json or {}
                    if not str(body.get("source","")).startswith("/api/operations/overview?"):
                        route.continue_()
                    elif mode[0]=="disconnect":
                        route.abort("failed")
                    elif mode[0]=="denied":
                        route.fulfill(status=403,content_type="application/json",body='{"error":"denied"}')
                    else:
                        route.continue_()
                page.route("**/api/desktop/analysis",handle)
                page.goto(url+"/#settings="+token)
                view=page.locator("#content .operator-summary")
                expect(view).to_be_visible()
                expect(view).not_to_have_attribute("data-state","unknown",timeout=12000)
                banner=page.locator("#operator-browser-link-status")
                expect(banner).to_be_hidden()
                refresh=page.locator("#refresh")
                notice=page.locator("#notice")
                mode[0]="disconnect"
                refresh.evaluate("(node)=>node.click()")
                expect(notice).to_contain_text("직전 정상 데이터 유지 중")
                expect(banner).to_contain_text("연결을 확인")
                expect(view).to_be_visible()
                refresh.evaluate("(node)=>node.click()")
                expect(banner).to_contain_text("브라우저와 수집기 연결이 끊겼습니다")
                expect(banner).to_contain_text("장비 장애 판정이 아닙니다")
                assert len(wires)==1 and web.monitor.state(p.id)["running"]
                mode[0]="normal"
                # Let existing automatic refresh recover, without an operator click.
                expect(banner).to_contain_text("다시 확인했습니다",timeout=17000)
                expect(notice).not_to_contain_text("직전 정상 데이터 유지 중")
                mode[0]="denied"
                refresh.evaluate("(node)=>node.click()")
                expect(banner).to_be_hidden()
                expect(notice).to_contain_text("권한 부족")
                assert not errors,errors
            finally:
                browser.close()
    print("PASS: browser connection warning, exact-scope retained data, automatic recovery, access denial kept separate")


if __name__=="__main__":
    verify()
