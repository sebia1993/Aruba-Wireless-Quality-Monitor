"""Exercise AP trend expansion against the same selected Radio on each host."""
from urllib.parse import parse_qs, urlsplit

from playwright.sync_api import expect


def check_ap_trend(page, output, host):
    drawer = page.get_by_role("dialog", name="DEMO-BROWSER-0001")
    launch = drawer.get_by_role("button", name="크게 보기", exact=True)
    preview_height = drawer.locator(".history-chart svg").bounding_box()["height"]
    original_size = page.viewport_size
    initial_scroll = page.evaluate("document.scrollingElement.scrollTop")
    graph_button = drawer.get_by_role("button", name="채널 사용률·간섭률 그래프 크게 보기")
    graph_button.locator("svg").click()
    full = page.get_by_role("dialog", name="품질 추세 크게 보기", exact=True)
    expect(full).to_be_visible()
    full.get_by_role("button", name="미리보기로 돌아가기").click()
    expect(graph_button).to_be_focused()
    launch.focus()
    launch.press("Enter")
    chart = full.locator("svg")
    slider = full.get_by_role("slider", name="관측 시점 선택")
    expect(slider).to_be_visible()
    assert chart.bounding_box()["height"] > preview_height * 1.5
    assert chart.locator(".chart-text").first.evaluate(
        "el => parseFloat(getComputedStyle(el).fontSize) * el.getScreenCTM().a"
    ) >= 12
    expect(full.locator(".trend-readout")).to_contain_text("사용률 40%")
    anchor = full.get_by_role("link", name="상세 이력 열기")

    def query(request):
        if host == "desktop":
            if not request.url.endswith("/api/desktop/analysis"):
                return {}
            url = request.post_data_json.get("source", "")
        else:
            url = request.url
        path = urlsplit(url)
        return parse_qs(path.query) if path.path == "/api/history" else {}

    # Hold a prior request and then replay a bounded sequence with a missing
    # interference reading, a mid-interval gap and a legitimate measured zero.
    pending, ranges = [], []
    route_pattern = "**/api/desktop/analysis" if host == "desktop" else "**/api/history?*"

    def ranges_response(route):
        q = query(route.request)
        if not q:
            route.continue_()
            return
        start, end = int(q["start"][0]), int(q["end"][0])
        if end - start == 21600:
            pending.append(route)
        elif end - start == 900:
            ranges.append(q)
            rows = [{"observed_at": end+offset, "utilization": util, "interference": interf,
                     "context_id": "fixture"} for offset, util, interf in
                    ((-850, 0, 0), (-780, 71, None), (-350, 45, 4), (-1, 40, 5))]
            route.fulfill(json={"radio_id": q["id"][0], "start": start, "end": end,
                                "resolution": "raw", "rows": rows})
        else:
            route.continue_()

    page.route(route_pattern, ranges_response)
    try:
        full.get_by_role("button", name="6시간", exact=True).click()
        expect(full.locator(".trend-plot")).to_contain_text("저장 이력 조회 중")
        full.get_by_role("button", name="15분", exact=True).click()
        expect(slider).to_have_value("3")
        assert len(pending) == len(ranges) == 1
        with page.expect_response(lambda response: query(response.request).get("start") == query(pending[0].request)["start"]):
            pending[0].fulfill(status=503, json={})
        expect(slider).to_have_value("3")
        assert chart.locator("path.chart-util").first.get_attribute("d").count("M") == 2
        assert chart.locator("path.chart-interf").first.get_attribute("d").count("M") == 2
        slider.focus()
        slider.press("Home")
        expect(full.locator(".trend-readout")).to_contain_text("사용률 0% · 간섭률 0%")
        slider.press("ArrowRight")
        expect(full.locator(".trend-readout")).to_contain_text("사용률 71% · 간섭률 미측정")
        chart.click(position={"x": 50, "y": 50})
        expect(slider).to_have_value("0")
        # Between disconnected line segments only a real stored timestamp can
        # be selected. The status reads its actual value and original time.
        svg_width = chart.bounding_box()["width"]
        chart.click(position={"x": 44 + (svg_width - 56) * .27, "y": 80})
        expect(slider).to_have_value("1")
        expect(full.locator(".trend-readout")).to_contain_text("사용률 71% · 간섭률 미측정")
        sample_kst = page.evaluate("(ts) => new Date(ts * 1000).toLocaleString('ko-KR', {timeZone:'Asia/Seoul'})",
                                   int(ranges[0]["end"][0]) - 780)
        expect(full.locator(".trend-readout")).to_contain_text(sample_kst)
        page.screenshot(path=output / ("ap-trend-expanded-" + host + ".png"), animations="disabled")

        # The linked page retrieves actual history using the selected Radio and
        # end instant down to seconds. Opening the page keeps the drawer intact.
        linked = []
        def track(request):
            q = query(request)
            if q:
                linked.append(q)
        page.context.on("request", track)
        try:
            with page.expect_popup() as popup_event:
                anchor.click()
            popup = popup_event.value
            try:
                expect(popup.locator("#detailBody .history-chart svg")).to_be_visible()
                expect(popup.get_by_label("조회 기간", exact=True)).to_have_value("0.25")
                assert ranges[0] in linked
            finally:
                popup.close()
        finally:
            page.context.remove_listener("request", track)
        if original_size:
            page.set_viewport_size({"width": 390, "height": 844})
            expect(slider).to_be_visible()
            assert full.evaluate("el => el.scrollWidth <= el.clientWidth + 1")
            assert chart.bounding_box()["height"] >= 195
            assert chart.locator(".chart-text").first.evaluate(
                "el => parseFloat(getComputedStyle(el).fontSize) * el.getScreenCTM().a"
            ) >= 12
    finally:
        page.unroute(route_pattern, ranges_response)
        if original_size:
            page.set_viewport_size(original_size)
        page.keyboard.press("Escape")
    expect(full).to_have_count(0)
    expect(launch).to_be_focused()
    expect(drawer.get_by_role("button", name="품질 추세")).to_have_attribute("aria-pressed","true")
    assert abs(page.evaluate("document.scrollingElement.scrollTop") - initial_scroll) <= 1
