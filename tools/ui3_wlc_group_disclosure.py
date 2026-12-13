"""Exercise WLC group disclosure with synthetic observed and configured groups."""
from copy import deepcopy

from playwright.sync_api import expect, sync_playwright

from tools.ui3_topology_validation import STATIC, fixture


def main():
    data = fixture((4, 2, 1))
    for row in data["controllers"][:4]:
        row["display_group"] = {"type":"cluster", "id":"fixture-site-a", "name":"합성 같은 건물"}
    for row in data["controllers"][4:6]:
        row["display_group"]["name"] = "합성 같은 건물"
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        for width in (390, 1300):
            page = browser.new_page(viewport={"width":width,"height":850})
            page.set_default_timeout(4000)
            errors = []
            page.on("pageerror",lambda error: errors.append(str(error)))
            page.set_content('<main id="content"></main>')
            page.add_style_tag(path=str(STATIC/"unified.css"))
            page.add_script_tag(path=str(STATIC/"unified.js"))
            page.evaluate("""data => {
                const collapsed=new Set();
                window.draw = () => document.getElementById("content").replaceChildren(
                    AwqmUnified.controllers(data,id=>{window.selected=id},()=>{},
                      {collapsedGroups:collapsed}));
                draw();
            }""",data)
            groups = page.locator(".wlc-group")
            expect(groups).to_have_count(3)
            cluster = groups.filter(has=page.locator('[data-controller="WLC-01"]'))
            ha = groups.filter(has=page.locator('[data-controller="WLC-05"]'))
            first = cluster.get_by_role("button", name="합성 같은 건물 카드 접기")
            expect(first).to_be_visible()
            first = cluster.locator(".wlc-group-toggle")
            first.focus()
            first.press("Enter")
            expect(first).to_have_attribute("aria-expanded","false")
            expect(first).to_be_focused()
            expect(cluster.locator(".controller-card").first).to_be_hidden()
            expect(ha.locator(".controller-card").first).to_be_visible()
            expect(page.locator('[data-controller="WLC-07"]')).to_be_visible()
            page.evaluate("draw()")
            reopened = cluster.get_by_role("button", name="합성 같은 건물 카드 펼치기")
            expect(reopened).to_have_attribute("aria-expanded","false")
            expect(cluster.locator(".wlc-summary")).to_be_visible()
            reopened.click()
            expect(cluster.locator(".controller-card").first).to_be_visible()
            cluster.locator('[data-controller="WLC-01"]').click()
            assert page.evaluate("selected") == "WLC-01"
            assert page.evaluate("document.documentElement.scrollWidth <= innerWidth+1")
            grouped = deepcopy(data)
            for index, row in enumerate(grouped["controllers"]):
                row["group_name"] = "본관" if index < 4 or index == 6 else ("별관" if index == 4 else "연구동")
            grouped["wlc_site_summaries"] = [{"name":"본관", "slots":[row["id"] for row in grouped["controllers"]
                                                                         if row["group_name"]=="본관"],
                                               "wlc":5, "ap":0, "clients":None, "warnings":2}]
            page.evaluate("""next => {
                const collapsed=new Set();
                window.siteData=next;
                window.draw = () => document.getElementById("content").replaceChildren(
                    AwqmUnified.controllers(next,id=>{window.selected=id},()=>{},
                      {collapsedGroups:collapsed}));
                draw();
            }""",grouped)
            site=page.locator(".wlc-site")
            expect(site).to_have_count(1)
            expect(site.locator(".wlc-group")).to_have_count(2)
            expect(site.locator(".controller-card")).to_have_count(5)
            mixed=page.locator(".wlc-group[data-type=ha]")
            expect(mixed).to_contain_text("지점·건물 혼합")
            expect(mixed.locator(".controller-card")).to_have_count(2)
            site.get_by_role("button", name="본관 지점·건물 접기").click()
            expect(site.locator(".controller-card").first).to_be_hidden()
            expect(site.locator(".wlc-site-totals")).to_have_text("WLC 5대 · AP 0대 · 단말 미확인 · 이상 Radio 2건")
            expect(mixed.locator(".controller-card").first).to_be_visible()
            page.evaluate("draw()")
            site.get_by_role("button", name="본관 지점·건물 펼치기").click()
            expect(site.locator(".controller-card").first).to_be_visible()
            page.evaluate("siteData.wlc_site_summaries[0].slots.push('WLC-05'); draw()")
            expect(site.locator(".wlc-site-totals")).to_have_text(
                "WLC 5대 · AP 미확인 · 단말 미확인 · 이상 Radio 미확인")
            assert page.evaluate("document.documentElement.scrollWidth <= innerWidth+1")
            assert not errors, errors
            page.close()
        print("WLC configured group disclosure PASS (390px, 1300px; no devices)")


if __name__ == "__main__":
    main()
