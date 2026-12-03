"""Exercise the presentation of pinned synthetic captures in the actual local browser assets."""
from playwright.sync_api import expect


def verify_normalized(browser, url):
    page = browser.new_page(viewport={"width":1280, "height":800})
    try:
        page.goto(url)
        page.wait_for_function("typeof captureEditor !== 'undefined'")
        page.evaluate("document.querySelector('#capture-view').showModal()")
        cols = ["name", "band", "mode"]
        heading, ruler = "Name    Band    Mode", "----    ----    ----"
        notes = ('AP followed by "^" indicates that spctrum monitoring is enable on the radio in AP mode',
                 'AP followed by "?" indicates that spctrum monitoring is enable on a radio that does not support it')
        data = "sample  5       AP"
        text = "\n".join(["APs Radios information", "----------------------", *notes, heading, ruler,
                          data, "", *notes, heading, ruler, data, "<img onerror=1>", "Total Radios:2", ""])
        result = {"normalized":text, "command":"show ap radio-summary", "status":"parsed",
                  "table":{"blocks":[{"kind":k, "columns":cols, "rows":[["sample","5","AP"]]}
                                     for k in ("selected","repeated")]}}
        def mount(payload):
            page.evaluate("""r => document.querySelector('#capture-data').replaceChildren(
                captureEditor.renderNormalizedText(r))""", payload)

        def body_text():
            return page.locator(".normalized-body").evaluate_all("nodes=>nodes.map(n=>n.textContent).join('')")

        mount(result)
        markers = page.locator(".normalized-viewport button")
        expect(markers).to_have_count(2)
        assert body_text().count(data) == 2 and "Total Radios:2" in body_text()
        page.get_by_role("button", name="모두 펼치기").click()
        assert body_text() == text
        assert not page.locator(".normalized-body img").count()
        page.get_by_role("button", name="확인된 반복 구간 접기").click()
        search = page.locator(".normalized-tools input")
        search.fill("spctrum")
        expect(page.locator(".normalized-tools output")).to_have_text("1 / 4")
        search.press("Enter")
        search.press("Enter")
        expect(page.locator(".normalized-tools output")).to_have_text("3 / 4")
        expect(markers.first).to_have_attribute("aria-expanded","true")
        expect(markers.last).to_have_attribute("aria-expanded","false")
        search.press("Shift+Enter")
        expect(page.locator(".normalized-tools output")).to_have_text("2 / 4")
        search.fill(".*?")
        expect(page.locator(".normalized-tools output")).to_have_text("0 / 0")
        search.fill("SAMPLE")
        page.get_by_role("button", name="줄바꿈").click()
        mount(dict(result, status="partial"))
        expect(search).to_have_value("SAMPLE")
        expect(page.get_by_role("button", name="줄바꿈")).to_have_attribute("aria-pressed","true")
        assert body_text() == text and markers.count() == 0
        for override in ({"table":dict(result["table"], truncated=True)}, {"incomplete":True},
                         {"normalized":text.replace(
                             heading+"\n"+ruler+"\n"+data+"\n<img", "Name     Band    Mode\n----     ----    ----\n"+data+"\n<img")}):
            mount(dict(result, **override))
            assert markers.count() == 0
        huge = "x" * 130990 + " [끝]\n\n"
        page.evaluate("captureEditor.reset()")
        mount(dict(result, normalized=huge))
        expect(search).to_have_value("")
        expect(page.get_by_role("button", name="줄바꿈")).to_have_attribute("aria-pressed","false")
        search.fill("[끝]")
        expect(page.locator(".normalized-tools output")).to_have_text("1 / 1")
        assert body_text() == huge and page.locator(".normalized-viewport *").count() < 20
        assert page.evaluate("CSS.highlights.has('normalized-current')")
        page.evaluate("captureEditor.reset()")
        assert not page.evaluate("CSS.highlights.has('normalized-current')")
    finally:
        page.close()
