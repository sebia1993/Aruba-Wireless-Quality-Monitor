"""Verify AP-scoped reads through a live local capture grant and a synthetic controller."""
from playwright.sync_api import expect


def repeated_radio_capture(text, name):
    title, ruler, header, columns, first, second, _ = text.splitlines()
    # Include a name that shares the complete selected name as a prefix.
    other = second.replace(name+" ", name+"0", 1).replace("192.0.2.11", "192.0.2.12")
    return "\n".join([title, ruler, header, columns, first, other,
                      title, ruler, header, columns, second, "Total Radios:3"])


def check_ap_source(page, drawer, capture, shell, output):
    command = "show ap radio-summary"
    other = shell.ap+"0"
    only = capture.get_by_role("button", name="선택 AP만", exact=True)
    full = capture.get_by_role("button", name="보관된 전체 응답", exact=True)
    next_hit = capture.get_by_role("button", name="다음 일치 행")
    parsed = capture.locator("details").nth(2)
    raw = capture.locator("pre.cli-raw-output")
    expect(only).to_have_attribute("aria-pressed", "true")
    expect(parsed.locator("tbody tr")).to_have_count(2)
    expect(parsed.locator("tr.capture-selected-radio")).to_have_count(1)
    expect(parsed.locator("tr.capture-selected-radio")).to_contain_text("선택 Radio")
    expect(raw).not_to_contain_text(other)
    expect(raw).not_to_contain_text("Total Radios")
    expect(raw.locator(".capture-source-current")).to_contain_text("AP:44+")
    expect(raw.locator(".capture-source-header").first).to_be_visible()
    expect(capture.locator(".capture-normalized-excerpt")).not_to_contain_text(other)
    page.screenshot(path=output / "ap-scoped-capture.png", animations="disabled")
    capture.get_by_role("button",name="③ 파싱된 표로 이동").click()
    expect(parsed.locator("summary")).to_be_focused()
    page.screenshot(path=output / "ap-scoped-table.png", animations="disabled")
    next_hit.click()
    expect(raw.locator(".capture-source-current")).to_contain_text("AP:6")
    second = parsed.locator("tbody tr").filter(has_text="AP:6")
    second.get_by_role("button", name="① 원문에서 이 행 보기").click()
    expect(full).to_have_attribute("aria-pressed","true")
    expect(raw).to_have_text(shell.responses[command])
    expect(parsed.locator("tbody tr")).to_have_count(3)
    expect(raw.locator(".capture-source-current")).to_have_attribute("data-source-line","11")
    expect(raw.locator(".capture-source-header").first).to_be_visible()
    only.click()
    second.get_by_role("button", name="② 정규화에서 이 행 보기").click()
    expect(capture.locator(".normalized-viewport")).to_be_focused()
    highlights = page.evaluate("() => [...CSS.highlights.get('normalized-source-row')].map(r=>r.toString())")
    assert len(highlights)==1 and "AP:6" in highlights[0] and other not in highlights[0]
    expect(page.locator("#capture-command")).to_be_disabled()
    page.screenshot(path=output / "channel-radio-source.png", animations="disabled")
    page.locator("#capture-close").click()
    expect(drawer).to_be_visible()
    expect(capture).to_be_empty()
    assert page.evaluate("!CSS.highlights.has('normalized-source-row')")

    # Only the scope proof is dropped; the grant and original snapshot are real.
    missing_raw = True
    def limited_scope(route):
        data = route.request.post_data_json
        if data["action"]!="view":
            return route.continue_()
        assert set(data["selection"])=={"radio_id","observed_at"}
        response = route.fetch()
        body = response.json()
        if missing_raw:
            rows = body["capture"]["ap_scope"]["rows"]
            next(row for row in rows if row["selected"])["raw"] = None
        else:
            body["capture"]["ap_scope"]={"status":"retention_limited","ap_name":None,
                                         "columns":[],"rows":[],"partial":True}
        route.fulfill(response=response,json=body)

    page.route("**/api/desktop/local-capture",limited_scope)
    try:
        drawer.get_by_role("button",name="이 시점의 원문 열기",exact=True).click()
        expect(raw).not_to_contain_text("AP:44+")
        expect(capture.locator(".capture-normalized-excerpt")).to_contain_text("AP:44+")
        expect(capture.locator("details").first).to_contain_text("줄 위치를 확인할 수 없습니다")
        page.locator("#capture-close").click()
        missing_raw = False
        drawer.get_by_role("button",name="이 시점의 원문 열기",exact=True).click()
        expect(parsed).to_contain_text("보관 한도")
        expect(parsed.locator("tbody tr")).to_have_count(0)
        expect(raw).to_be_empty()
        full.click()
        expect(raw).to_have_text(shell.responses[command])
        page.locator("#capture-close").click()
    finally:
        page.unroute("**/api/desktop/local-capture",limited_scope)
