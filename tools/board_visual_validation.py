"""Inspect both operational boards with measured, missing and explicitly zero values."""
from playwright.sync_api import expect

from tools.browser_navigation import open_view


def check_board_visuals(page, output=None):
    """Exercise the real shell and drilldowns with controlled overview API fields."""
    def board_reply(route):
        request = route.request
        if request.method != "POST" or not request.post_data_json["source"].startswith("/api/operations/overview"):
            route.continue_()
            return
        reply = route.fetch()
        data = reply.json()
        data["controllers"] = [
            {"id": name, "status": "observed", "cpu": cpu}
            for name, cpu in (("WLC-1", 0), ("WLC-2", 72), ("WLC-3", None))
        ]
        data["topology"]["links"] = [
            {"from": "WLC-1", "to": "WLC-2", "state": "connected_observed", "observed_at": 10},
            {"from": "WLC-2", "to": "WLC-3", "state": "peer_only", "observed_at": 10},
        ]
        data.update(expected_controllers=3, coherent_controllers=2, total=10, association_coverage=None)
        data["kpis"].update(wlcs=3, radios=8, clients=None)
        data["load"]["ap"] = {"active_total": 4, "status": "crosschecked", "rows": [
            {"controller": "WLC-1", "active": 1, "standby": 0},
            {"controller": "WLC-2", "active": 3, "standby": 0},
        ]}
        data["rf"]["states"] = {"NORMAL": 7, "WATCH": 1, "stale_or_unconfirmed": 2}
        data["rf"]["channel_utilization"] = [
            {"band": "5GHz", "channel": channel, "percent": percent, "samples": int(percent is not None), "observed": 1}
            for channel, percent in ((36, 0), (40, 64.9), (44, 65), (48, None))
        ]
        route.fulfill(response=reply, json=data)

    page.route("**/api/desktop/analysis", board_reply)
    try:
        for view in ("noc", "overview"):
            open_view(page, view)
            board = page.locator("#content")
            expect(board.locator(".ui-kpi svg")).to_have_count(5)
            coverage = board.get_by_role("meter", name="전체 Radio 중 최근 관측 비율")
            expect(coverage).to_have_attribute("value", "8")
            expect(coverage).to_have_attribute("max", "10")
            expect(board.get_by_role("meter", name="등록 WLC 중 단말 집계 출처 확보 비율")).to_have_count(0)
            share = board.get_by_role("meter", name="WLC-2 Active AP 점유 비율")
            expect(share).to_have_attribute("value", "3")
            expect(share).to_have_attribute("max", "4")
            expect(board.locator(".radio-donut")).to_have_attribute("aria-label", "전체 Radio 10개")
            expect(board.locator(".radio-donut circle[data-state]")).to_have_count(3)
            assert board.locator('.radio-donut circle[data-state="WATCH"]').get_attribute("stroke-dasharray") == "10 90"
            expect(board.locator(".logical-links li")).to_have_count(1)
            expect(board.locator(".logical-links li")).not_to_contain_text("WLC-3")
            expect(board.locator(".membership-line")).to_have_count(1)
            expect(board.locator(".membership-node")).to_have_count(2)
            expect(board.get_by_role("meter", name="WLC-1 CPU 사용률")).to_have_attribute("value", "0")
            expect(board.get_by_role("meter", name="WLC-2 CPU 사용률")).to_have_attribute("value", "72")
            expect(board.get_by_role("meter", name="WLC-3 CPU 사용률")).to_have_count(0)
            tiles = board.locator(".board-heat")
            expect(tiles.locator('[data-heat="high"]')).to_have_count(1)
            expect(tiles.locator('[data-heat="high"]')).to_contain_text("CH 44")
            border = "(button) => getComputedStyle(button).borderTopColor"
            assert tiles.locator('[data-heat="high"]').evaluate(border) != tiles.locator('[data-heat="measured"]').first.evaluate(border)
            expect(tiles.get_by_role("button", name="5GHz 채널 48 Radio 관측")).to_contain_text("미측정")
            if output is not None:
                page.evaluate("window.scrollTo(0, 0)")
                page.screenshot(path=output / f"{view}-board-details.png", animations="disabled", full_page=True)
        with page.expect_request(lambda req: req.method == "POST" and "/api/desktop/analysis" in req.url
                                 and "risk_status=WATCH" in req.post_data_json["source"]):
            page.locator('[data-focus-key="status-WATCH"]').click()
    finally:
        page.unroute("**/api/desktop/analysis", board_reply)
        open_view(page, "overview")
