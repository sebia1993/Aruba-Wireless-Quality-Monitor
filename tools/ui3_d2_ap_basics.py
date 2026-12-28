"""Verify the AP D-2 disclosure and page-size placement with a synthetic Desktop."""
from tools.ui3_routes import open_secondary
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from time import time
from unittest.mock import patch

from playwright.sync_api import expect, sync_playwright

from tools.browser_device_validation import server
from tools.browser_validation import fixture_spki, login
from tools.ui3_incident_rf_filters import service_fixture
from tools.ui3_ap_area_health_cards import sample_view


def check(page, base, token, width):
    page.goto(base + "#settings=" + token)
    page.locator("#nav [data-view=observations]").click()
    page.locator(".obs-hub-body table").first.wait_for()
    extra = page.locator("#ap-secondary-tools")
    summary = extra.locator(":scope > summary")
    expect(summary).to_have_text("도구")
    toolbar=page.get_by_role("group",name="AP 목록 도구줄")
    expect(toolbar.get_by_label("AP 찾기",exact=True)).to_be_visible()
    assert toolbar.locator(":scope > *").evaluate_all(
        "(items)=>items.map(x=>x.id||x.querySelector('input').id)"
    )==["obs-hub-query","ap-pins-only","obs-radio-filter-details","ap-secondary-tools"]
    expect(page.locator("#obs-open-down")).to_be_hidden()
    expect(page.locator("#ap-client-mode")).to_be_hidden()
    expect(page.get_by_role("button", name="새로고침", exact=True)).to_be_visible()
    expect(page.locator("#obs-hub-query")).to_be_visible()
    mode=page.get_by_role("combobox",name="보기 방식",exact=True)
    expect(mode).to_have_value("list")
    expect(mode.locator("option")).to_have_text(["목록 보기","구역별 묶기"])
    metadata = page.locator(".ap-metadata-filters")
    metadata_summary = metadata.locator(":scope > summary")
    expect(metadata_summary).to_have_text("상세 옵션")
    area = page.get_by_role("region", name="AP 이름 기준 빠른 구역 필터")
    expect(area).to_be_hidden()
    metadata_summary.focus()
    page.keyboard.press("Enter")
    expect(area).to_be_visible()
    page.locator(".obs-hub-top").get_by_role("button", name="새로고침", exact=True).click()
    expect(area).to_be_visible()
    metadata_summary.focus()
    page.keyboard.press("Enter")
    expect(area).to_be_hidden()


    expect(page.locator("#obs-panel .ap-list-options #obs-ap-page-size")).to_be_visible()
    summary.focus()
    page.keyboard.press("Enter")
    expect(page.locator("#obs-open-down")).to_be_visible()
    expect(page.locator("#ap-interest-menu")).to_be_visible()
    expect(page.locator("#ap-client-mode")).to_be_visible()
    page.keyboard.press("Enter")
    expect(page.locator("#obs-open-down")).to_be_hidden()
    assert page.locator(".obs-hub-top").evaluate("e => e.scrollWidth <= e.clientWidth + 1"), width
    cards = page.get_by_role("group", name="AP 상태별 조회")
    expect(cards.get_by_role("button", name="전체 AP", exact=False)).to_contain_text("5대")
    expect(cards.get_by_role("button")).to_have_count(4)
    for label in ("확인 필요 AP","정상 AP","판단 불가 AP"):
        expect(cards.get_by_role("button",name=label,exact=True)).to_be_visible()
    down=page.locator("#obs-open-down")
    summary.press("Enter")
    expect(down).not_to_contain_text("0대")
    down.click()
    expect(page.locator("#obs-down-dialog")).to_be_visible()
    page.keyboard.press("Escape")
    expect(page.locator("#obs-down-dialog")).to_have_count(0)
    expect(down).to_be_focused()
    summary.press("Enter")
    filter_summary = page.locator("#obs-radio-filter-details > summary")
    expect(filter_summary).to_have_text("필터")
    band = page.locator('[data-operator-band="5GHz"]')
    expect(band).to_be_hidden()
    filter_summary.focus()
    page.keyboard.press("Enter")
    expect(band).to_be_visible()
    band.click()
    expect(filter_summary).to_have_text("필터 (1)")
    page.get_by_role("button", name="대역: 5 GHz 해제").click()
    expect(filter_summary).to_have_text("필터")
    from tools.ui3_routes import open_all_ap
    open_all_ap(page)
    query=page.locator("#obs-hub-query")
    ap_rows=page.locator('table[data-column-schema="obs-ap"] tbody tr')
    query.fill("02:00:00:00:00:02")
    expect(ap_rows).to_have_count(1)
    expect(ap_rows).to_contain_text("AP-3F-02")
    query.fill("")
    query.evaluate("""(input,value)=>{
        const clip=new DataTransfer();
        clip.setData("text/plain",value);
        input.dispatchEvent(new ClipboardEvent("paste",{bubbles:true,cancelable:true,clipboardData:clip}));
    }""","AP-3F-01\n02:00:00:00:00:03")
    expect(ap_rows).to_have_count(2)
    expect(page.get_by_role("button",name="AP-3F-01",exact=True)).to_be_visible()
    expect(page.get_by_role("button",name="AP-3F-03",exact=True)).to_be_visible()
    query.fill("")
    expect(ap_rows).to_have_count(5)
    page.get_by_role("button", name="AP-3F-01", exact=True).click()
    detail = page.locator(".ap-detail-heading")
    expect(detail.get_by_role("heading", name="AP-3F-01 · AP 요약")).to_be_visible()
    expect(detail.locator(".operator-rf-brief")).to_be_visible()
    assert detail.evaluate("""e => !!(e.querySelector('.operator-rf-brief')
        .compareDocumentPosition(e.querySelector(':scope > .obs-detail-actions'))
        & Node.DOCUMENT_POSITION_FOLLOWING)""")
    page.locator("#detail #close").click()
    expect(page.locator("#detail")).to_be_hidden()
    # The search suspends local pins and band filters but preserves WLC.
    band.click()
    page.locator("#global-wlc").select_option("WLC-1")
    toolbar.get_by_role("button", name="관심 AP", exact=True).press("Enter")
    expect(toolbar.get_by_role("button", name="관심 AP", exact=True)).to_have_attribute("aria-pressed","true")
    expect(page.locator(".obs-applied-filters")).to_contain_text("관심 AP")
    expect(filter_summary).to_have_text("필터 (2)")  # one band + one pin toggle, not three
    expect(page.locator(".obs-hub-body")).to_contain_text("현재 조건에 해당하는 AP가 없습니다.")
    query.fill("AP-3F")
    expect(page.locator("#ap-search-notice")).to_contain_text("WLC-1")
    expect(page.locator("#ap-pins-only")).to_be_hidden()
    expect(cards).to_be_hidden()
    expect(ap_rows).to_have_count(4)
    query.fill("")
    expect(page.locator("#ap-pins-only")).to_have_attribute("aria-pressed","true")
    expect(filter_summary).to_have_text("필터 (2)")
    expect(ap_rows).to_have_count(0)
    cards.get_by_role("button", name="전체 AP", exact=False).press("Enter")
    expect(cards.get_by_role("button", name="전체 AP", exact=False)).to_have_attribute("aria-pressed","true")
    expect(query).to_have_value("")
    expect(page.locator("#global-wlc")).to_have_value("WLC-1")
    expect(page.locator("#obs-hub-band")).to_have_value("5GHz")
    expect(ap_rows).to_have_count(5)
    if not page.locator("#obs-radio-filter-details").evaluate("e=>e.open"):
        page.locator("#obs-radio-filter-details > summary").press("Enter")
    page.get_by_role("button",name="서비스 영향 확인 AP",exact=True).press("Enter")
    expect(page.get_by_role("button",name="서비스 영향 확인 AP",exact=True)).to_have_attribute("aria-pressed","true")
    summary.press("Enter")
    page.locator("#nav [data-view=overview]").click()
    open_secondary(page, "incidents")
    page.locator("#incident-index").get_by_role("button",name="서비스 영향 확인 사건만",exact=True).click()
    expect(page.locator("#incident-index")).to_contain_text("장애 AP · 서비스 영향 확인 기록")
    expect(page.locator("#incidents-hub").get_by_role("button", name="새로고침", exact=True)).to_be_visible()
    expect(page.get_by_role("tab", name="미종결 기록")).to_have_attribute("aria-selected","true")
    expect(page.locator("#incident-index")).to_be_visible()
    expect(page.get_by_role("tab", name="기간별 기록")).to_be_visible()




def check_http_failure(page):
    page.locator('#nav [data-view=observations]').click()
    cards=page.get_by_role('group',name='AP 상태별 조회')
    expect(cards.get_by_role('button',name='전체 AP',exact=False)).to_contain_text('5대')
    page.route("**/api/observations/aps?*", lambda route: route.fulfill(status=503))
    page.locator(".obs-hub-top").get_by_role("button", name="새로고침", exact=True).click()
    expect(cards.get_by_role("button", name="전체 AP", exact=False)).to_contain_text("대수 미확인")
    expect(page.locator(".obs-hub-body")).to_contain_text("현재 관측 조회 실패")
    page.unroute("**/api/observations/aps?*")
    page.locator("#global-wlc").select_option("WLC-1")
    now=int(time())
    hit={"id":"fixture-confirmed","physical":"fixture:02:00:00:00:00:01",
         "controller":"WLC-1","started":now-100,"updated":now-10,"impact":True,"state":"OPEN"}
    pending=dict(hit,id="fixture-suspected",physical="fixture:02:00:00:00:00:02",impact=False,suspected=True)
    outside=dict(hit,id="fixture-outside",controller="WLC-2",name="WRONG-WLC-AP")
    with patch("awqm.incident_workspace._hang",return_value=[hit,pending,outside]):
        page.locator("#ap-secondary-tools > summary").click()
        page.locator("#nav [data-view=overview]").click()
        open_secondary(page, "incidents")
        with page.expect_response(lambda res: "/api/incidents/cases?" in res.url and
                                  "section=current" in res.url and "impact=confirmed" in res.url and
                                  "controller=WLC-1" in res.url) as response:
            page.locator("#incident-index").get_by_role("button",name="서비스 영향 확인 사건만",exact=True).click()
        assert [(row["id"],row["impact"]) for row in response.value.json()["rows"]]==[("fixture-confirmed",True)]
        expect(page.get_by_role("tab",name="미종결 기록")).to_have_attribute("aria-selected","true")
        index=page.locator("#incident-index")
        expect(index.locator("tbody tr")).to_have_count(1)
        expect(index.locator("tbody tr")).to_contain_text("AP-3F-01")
        expect(index.locator("tbody tr")).not_to_contain_text("AP-3F-02")
        expect(index.locator("tbody tr")).not_to_contain_text("WRONG-WLC-AP")
        expect(index).to_contain_text("영향 확인 1건")


def main():
    with TemporaryDirectory() as tmp, sync_playwright() as pw:
        root = Path(tmp)
        view = sample_view(root / "fixture")
        executable = os.environ.get("AWQM_TEST_CHROMIUM")
        with server(root / "desktop") as (base, token, devices), pw.chromium.launch(
            **({"executable_path": executable} if executable else {})
        ) as browser:
            devices.profiles.configure_shared("fixture", "fixture-only", False, ["192.0.2.1"])
            with patch.object(devices.operations.diagnostics, "view", return_value=view):
                for width in (390, 1280):
                    page = browser.new_page(viewport={"width": width, "height": 900})
                    try:
                        check(page, base, token, width)
                    finally:
                        page.close()
            assert not devices.monitor.requests
            print("D-2 AP controls: Desktop Chromium PASS (390/1280px, keyboard, zero SSH):", browser.version)

        with service_fixture(root/"service",view) as (url,cert), pw.chromium.launch(
            args=["--ignore-certificate-errors-spki-list="+fixture_spki(cert)],
            **({"executable_path": executable} if executable else {})
        ) as browser:
            page=browser.new_page()
            login(page,url,"operator")
            check_http_failure(page)
            print("D-2 AP HTTP 503: authenticated Service count becomes unknown (not zero)")


if __name__ == "__main__":
    main()
