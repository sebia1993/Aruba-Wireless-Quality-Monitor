"""Check WLC concentration bars in the shared renderer without any WLC or network call."""
from playwright.sync_api import expect, sync_playwright

from tools.ui3_topology_validation import STATIC, fixture


def main():
    data = fixture((4, 2))
    ids = [row["id"] for row in data["controllers"]]

    def group(slots, values, at):
        return {"registration_scope": "complete", "observed_at": at,
                "active_total": sum(values), "standby_total": 0,
                "rows": [{"controller": slot, "active": value, "standby": 0}
                         for slot, value in zip(slots, values)]}

    data["load"] = {
        "ap": {"data_source": "cluster_load", "groups": [
            group(ids[:4], [7, 3, 0, 0], 1800000000), group(ids[4:], [0, 0], 1800000000)]},
        "client": {"data_source": "cluster_load", "groups": [
            group(ids[:4], [6996, 1004, 1000, 1000], 1800000040),
            group(ids[4:], [1, 9], 1800000040)]},
    }
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        for width, host in ((390, "desktop"), (1300, "service")):
            page = browser.new_page(viewport={"width": width, "height": 850})
            errors, requests = [], []
            page.on("pageerror", lambda error: errors.append(str(error)))
            page.on("request", lambda request: requests.append(request.url))
            page.set_content(f'<body data-host="{host}"><main id="content"></main></body>')
            page.add_style_tag(path=str(STATIC / "unified.css"))
            page.add_script_tag(path=str(STATIC / "unified.js"))
            page.evaluate("""data => {
              window.snapshot = data;
              const expanded = new Set();
              window.draw = (noc=false) => document.getElementById('content').replaceChildren(
                AwqmUnified.controllers(snapshot,()=>{},()=>{},{noc,expanded}));
              draw();
            }""", data)
            first = page.locator(".wlc-group").filter(has=page.locator('[data-controller="WLC-01"]'))
            second = page.locator(".wlc-group").filter(has=page.locator('[data-controller="WLC-05"]'))
            expect(first.locator("meter").first).to_be_hidden()
            first.get_by_text("부하 상세", exact=True).click()
            second.get_by_text("부하 상세", exact=True).click()
            row1 = first.locator("tbody tr").filter(has_text="WLC-01")
            expect(row1.locator("td").nth(0)).to_have_text("7대 (70%) 편중 주의")
            expect(row1.locator("td").nth(2)).to_have_text("6,996대 (69.96%)")
            expect(row1.locator("meter").nth(0)).to_be_visible()
            assert row1.locator("meter").nth(0).evaluate("(meter) => meter.value") == 70
            expect(first.locator(".group-load-concentrated")).to_have_count(1)
            expect(first).to_contain_text("단말 부하 시각 차이 있음")
            expect(second.locator("meter")).to_have_count(2)
            expect(second.locator(".group-load-concentrated")).to_have_count(1)
            expect(second).to_contain_text("0대 · 비율 없음")
            assert page.evaluate("document.documentElement.scrollWidth <= innerWidth+1")
            page.evaluate("draw()")
            expect(first.locator("meter").first).to_be_visible()
            page.evaluate("snapshot.load.ap.groups[0].active_total=11; draw()")
            expect(first.locator("meter")).to_have_count(4)  # Clients remain independent.
            expect(first.locator(".group-load-concentrated")).to_have_count(0)
            page.evaluate("draw(true)")
            expect(page.locator(".group-load-details")).to_have_count(0)
            assert not errors and not requests, (errors, requests)
            page.close()
        browser.close()
    print("WLC concentration PASS: shared Desktop/Service renderer, 4+2, mobile/wide, no requests")


if __name__ == "__main__":
    main()
