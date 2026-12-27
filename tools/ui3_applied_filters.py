"""Browser acceptance for applied observation filters (synthetic local records only)."""
from tools.ui3_routes import open_all_ap
from tools.ui3_routes import open_ap_mode, expand_ap_filters
import tempfile
import time
from pathlib import Path
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

from playwright.sync_api import expect, sync_playwright

from awqm.diagnostic_view import DiagnosticView
from awqm.model import Radio
from awqm.storage import Store
from tools.browser_device_validation import server
from tools.browser_validation import fixture_spki, login
from tools.ui3_incident_rf_filters import service_fixture


def exercise(page, *, service=False):
    page.set_default_timeout(5000)
    errors = []
    page.on("pageerror", lambda exc: errors.append(str(exc)))
    page.locator("#nav [data-view=observations]").click()
    open_ap_mode(page, "ap")
    open_all_ap(page)
    chips = page.get_by_role("group", name="적용 중인 필터")
    query = page.locator("#obs-hub-query")
    table = page.locator('table[data-column-schema="obs-ap"] tbody tr')
    expect(table).to_have_count(3)
    expect(chips).to_be_hidden()

    # Real paste-handler conditions: the explicit 20-token budget must never
    # turn an over-limit paste into an unfiltered or silently broadened view.
    def paste(text):
        query.focus()
        query.select_text()
        query.evaluate("""(node,text)=>{
            const data=new DataTransfer();data.setData("text/plain",text);
            node.dispatchEvent(new ClipboardEvent("paste",{clipboardData:data,bubbles:true,cancelable:true}));
        }""",text)

    paste("TEST-AP-01\n02:00:00:00:00:03")
    expect(query).to_have_value("TEST-AP-01,02:00:00:00:00:03")
    expect(table).to_have_count(2)
    expect(table.get_by_role("button",name="TEST-AP-01",exact=True)).to_be_visible()
    expect(table.get_by_role("button",name="TEST-AP-03",exact=True)).to_be_visible()
    paste("\n".join("TEST-AP-%02d"%i for i in range(1,21)))
    expect(table).to_have_count(3)
    submitted=query.input_value()
    paste("\n".join("TEST-AP-%02d"%i for i in range(1,22)))
    expect(query).to_have_value(submitted)
    expect(page.locator("p.obs-hub-status")).to_contain_text("최대 20개")
    expect(table).to_have_count(3)
    query.fill("")
    expect(chips).to_be_hidden()

    page.locator("#obs-radio-filter-details summary").click()
    page.locator("#global-wlc").select_option("WLC-1")
    paste("TEST-AP-01\n02:00:00:00:00:03")
    expect(table).to_have_count(1)
    expect(table.get_by_role("button",name="TEST-AP-01",exact=True)).to_be_visible()
    expect(table.get_by_role("button",name="TEST-AP-03",exact=True)).to_have_count(0)
    expect(chips.get_by_role("button",name="WLC: WLC-1 해제")).to_be_visible()
    query.fill("")
    expect(table).to_have_count(2)
    expand_ap_filters(page)
    page.locator('#obs-hub [data-operator-band="5GHz"]').click()
    query.fill("no matching AP")
    expect(chips.get_by_role("button", name="검색: no matching AP 해제")).to_be_visible()
    expect(table).to_have_count(0)

    def request_params(action):
        if not service:
            action()
            return None
        with page.expect_request(lambda req: "/api/observations/aps?" in req.url) as req:
            action()
        return parse_qs(urlsplit(req.value.url).query)

    empty = page.locator("#obs-empty-result")
    reset = empty.get_by_role("button", name="검색어 지우고 이전 목록 보기")
    expect(empty.get_by_role("status")).to_contain_text("일치하는 관측 항목이 없습니다")
    reset.focus()
    params = request_params(lambda: reset.press("Enter"))
    if service:
        assert "q" not in params and params["band"] == ["5GHz"] and params["controller"] == ["WLC-1"], params
    expect(query).to_be_focused()
    expect(table).to_have_count(1)
    expect(empty).to_be_hidden()
    expect(chips.get_by_role("button", name="WLC: WLC-1 해제")).to_be_visible()
    expand_ap_filters(page)
    page.locator('#obs-hub [data-operator-band="5GHz"]').click()
    query.fill("no matching AP")
    expect(reset).to_be_visible()

    remove_query = chips.get_by_role("button", name="검색: no matching AP 해제")
    remove_query.focus()
    params = request_params(lambda: remove_query.press("Enter"))
    if service:
        assert "q" not in params and params["controller"] == ["WLC-1"] and params["band"] == ["5GHz"], params
    band = chips.get_by_role("button", name="대역: 5 GHz 해제")
    expect(chips.get_by_role("button", name="WLC: WLC-1 해제")).to_be_focused()
    expect(query).to_have_value("")
    expect(table).to_have_count(1)
    params = request_params(lambda: band.click())
    if service:
        assert "band" not in params and params["controller"] == ["WLC-1"], params
    expect(table).to_have_count(2)
    query.fill("TEST-AP")
    expect(chips.get_by_role("button", name="검색: TEST-AP 해제")).to_be_visible()
    open_ap_mode(page, "radios")
    expect(chips.get_by_role("button", name="WLC: WLC-1 해제")).to_be_visible()
    expect(chips.get_by_role("button", name="검색: TEST-AP 해제")).to_have_count(0)
    policy = page.locator("#obs-hub-risk")
    policy.select_option("WATCH")
    page.locator("#obs-radio-filter-details summary").click()
    chips.get_by_role("button", name="정책 상태: 주의 관측 해제").click()
    expect(policy).to_have_value("")
    expect(chips.get_by_role("button", name="WLC: WLC-1 해제")).to_be_visible()
    open_ap_mode(page, "ap")
    expect(page.locator("#ap-search-notice")).to_be_visible()
    expect(chips.get_by_role("button", name="검색: TEST-AP 해제")).to_be_visible()
    params = request_params(lambda: chips.get_by_role("button", name="모두 초기화").click())
    if service:
        assert not ({"band", "q"} & params.keys()) and params["controller"] == ["WLC-1"], params
    expect(query).to_be_focused()
    expect(page.locator("#global-wlc")).to_have_value("WLC-1")
    expect(table).to_have_count(2)
    chips.get_by_role("button", name="WLC: WLC-1 해제").click()
    expect(page.locator("#global-wlc")).to_have_value("")
    expect(table).to_have_count(3)
    expect(chips).to_be_hidden()

    expand_ap_filters(page)
    quick = page.locator('[data-radio-quick="high_utilization"]')
    quick.click()
    expect(chips.get_by_role("button", name="빠른 필터: 사용률 75%↑ 해제")).to_be_visible()
    expect(table).to_have_count(0)
    # Malformed-looking search text must remain text, never DOM markup.
    query.fill("<b>sample</b>")
    expect(chips.get_by_role("button", name="검색: <b>sample</b> 해제")).to_be_visible()
    expect(chips.locator("b")).to_have_count(0)
    expect(chips.get_by_role("button", name="빠른 필터: 사용률 75%↑ 해제")).to_have_count(0)
    chips.get_by_role("button", name="검색: <b>sample</b> 해제").click()
    chips.get_by_role("button", name="빠른 필터: 사용률 75%↑ 해제").click()
    expect(quick).to_have_attribute("aria-pressed", "false")
    expect(chips).to_be_hidden()
    expect(table).to_have_count(3)
    if service:
        route_pattern = "**/api/observations/aps?*"
        reason = {"available": False, "paused": False, "published_at": None}

        with page.expect_response(lambda response: "/api/observations/aps?" in response.url) as current:
            page.get_by_role("button", name="새로고침").click()
        data = current.value.json()

        def empty_response(route):
            route.fulfill(json={**data, "rows": [], "total": 0, **reason})

        page.route(route_pattern, empty_response)
        query.fill("no matching AP")
        expect(empty.get_by_role("status")).to_contain_text("게시된 관측 자료가 없습니다")
        expect(reset).to_have_count(0)
        reason["published_at"] = int(time.time()) - 120
        page.get_by_role("button", name="새로고침").click()
        expect(empty.get_by_role("status")).to_contain_text("갱신 지연")
        expect(reset).to_have_count(0)
        reason["paused"] = True
        page.get_by_role("button", name="새로고침").click()
        expect(empty.get_by_role("status")).to_contain_text("수집 일시 정지")
        expect(reset).to_have_count(0)
        reason.update(available=True, paused=False, published_at=int(time.time()))
        page.get_by_role("button", name="새로고침").click()
        expect(reset).to_be_visible()
        reset.click()
        expect(empty.get_by_role("status")).to_contain_text("현재 확인된 관측 자료")
        expand_ap_filters(page)
        page.locator("#global-wlc").select_option("WLC-1")
        scope_reset = empty.get_by_role("button", name="전체 WLC에서 다시 보기")
        expect(scope_reset).to_be_visible()
        assert "controller" not in request_params(scope_reset.click)
        expect(empty.get_by_role("status")).to_contain_text("현재 확인된 관측 자료")
        page.unroute(route_pattern, empty_response)
        open_ap_mode(page, "ssids")
        expect(page.get_by_text("서비스 공개 관측에는 원시 SSID/BSSID", exact=False)).to_be_visible()
        expect(empty).to_be_hidden()
    assert not errors, errors


def main():
    with tempfile.TemporaryDirectory() as tmp, sync_playwright() as pw:
        root = Path(tmp)
        now = int(time.time())
        store = Store(root/"records", mode="diagnostic")
        rows = []
        for ident, wlc, band, channel in ((1,"WLC-1","5GHz",36),(2,"WLC-1","2.4GHz",1),
                                          (3,"WLC-2","5GHz",44)):
            ap = f"site:02:00:00:00:00:{ident:02x}"
            rows.append(Radio(ap+":0",ap,f"TEST-AP-{ident:02d}",wlc,band,channel,now,
                              35,5,-96,3,source="aos8-cli-unvalidated"))
        store.save_batch(rows)
        view = DiagnosticView(store,lambda: now)
        view.publish({},[(r.radio_id,now) for r in rows])
        with server(root/"desktop") as (url,token,devices), patch.object(devices.operations.diagnostics,"view",return_value=view):
            with pw.chromium.launch() as browser:
                page = browser.new_page(viewport={"width":390,"height":840})
                page.goto(url+"#settings="+token)
                exercise(page)
                assert not devices.monitor.requests
                print(f"Chromium {browser.version}: Desktop 390px applied filters, reset and scope")
        with service_fixture(root/"service",view) as (url,cert):
            with pw.chromium.launch(args=["--ignore-certificate-errors-spki-list="+fixture_spki(cert)]) as browser:
                page = browser.new_page(viewport={"width":1200,"height":850})
                login(page,url,"operator")
                exercise(page, service=True)
                print("Authenticated Service applied filters, reset and scope")


if __name__ == "__main__":
    main()
