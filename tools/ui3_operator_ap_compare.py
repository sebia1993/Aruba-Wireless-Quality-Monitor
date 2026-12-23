"""Synthetic, HTTPS browser exercise of operator AP compare and area shortcuts."""
from tools.ui3_ap_failure_diagnostics import ap_failure_diagnostics
from tools.ui3_routes import open_all_ap
from tools.ui3_routes import open_ap_mode
import time
from pathlib import Path
from tempfile import TemporaryDirectory

from playwright.sync_api import expect, sync_playwright

from awqm.diagnostic_view import DiagnosticView
from awqm.model import Radio
from awqm.storage import Store
from tools.browser_validation import fixture_spki, login
from tools.ui3_incident_rf_filters import service_fixture


def exercise(pw, output):
    with TemporaryDirectory() as d:
        root=Path(d)
        store=Store(root/"records",mode="diagnostic")
        now=int(time.time())
        rows=[]
        for i, (site,wlc,chan,usage) in enumerate((
                ("fixture","WLC-1",44,91),("fixture","WLC-1",44,53),
                ("fixture","WLC-1",48,10),("private-fixture","WLC-1",44,98),
                ("fixture","WLC-2",44,97),("fixture","WLC-1",36,10)),1):
            ap=f"{site}:02:00:00:00:00:{i:02x}"
            name=f"AP-3F-{i:02d}" if i<6 else "AP-5F-06"
            rows.append(Radio(ap+":0",ap,name,wlc,"5GHz",chan,now,usage,2,-96,3,
                              source="aos8-cli-unvalidated"))
        store.save_batch(rows)
        view=DiagnosticView(store,lambda:now)
        view.publish({}, [(r.radio_id,now) for r in rows])
        with service_fixture(root/"service",view) as (url,cert):
            with pw.chromium.launch(args=["--ignore-certificate-errors-spki-list="+fixture_spki(cert)]) as browser:
                for width,height,scheme in ((1920,1080,"light"),(390,844,"dark")):
                    page=browser.new_page(viewport={"width":width,"height":height},color_scheme=scheme)
                    with ap_failure_diagnostics(page, "operator-ap-compare", True):
                        errors=[]
                        page.on("pageerror",lambda e:errors.append(str(e)))
                        page.set_default_timeout(6500)
                        login(page,url,"operator")
                        theme=page.locator("#theme-toggle")
                        expect(theme).to_be_enabled()
                        for _ in range(3):
                            if page.locator("html").get_attribute("data-theme")==scheme:
                                break
                            theme.click()
                        expect(page.locator("html")).to_have_attribute("data-theme",scheme)
                        page.locator("#nav [data-view=observations]").click()
                        open_ap_mode(page, "ap")
                        open_all_ap(page)
                        out=page.locator("#detailBody")
                        chip=out.locator(".operator-area-neighbors")
                        btn=out.get_by_role("button",name="비교 담기",exact=True)
                        panel=page.locator("#operator-ap-comparison")
                        ap=lambda name: page.locator("#content").get_by_role("button",name=name,exact=True)
                        def open_more():
                            summary=out.locator("details > summary").filter(has_text="더보기")
                            expect(summary).to_have_count(1)
                            expect(summary).to_have_text("더보기")
                            if not summary.evaluate("(node)=>node.parentElement.open"):
                                summary.click()
                        ap("AP-3F-01").click()
                        open_more()
                        # Same-site area membership includes WLC-2, never private-fixture.
                        expect(chip.get_by_role("button")).to_have_count(3)
                        expect(chip.get_by_role("button").first).to_contain_text("AP-3F-05")
                        expect(chip).not_to_contain_text("AP-3F-04")
                        btn.click()
                        expect(panel).to_contain_text("비교 대기: AP-3F-01")
                        chip.get_by_role("button",name="AP-3F-02",exact=False).click()
                        expect(out.locator("h3").first).to_contain_text("AP-3F-02")
                        open_more()
                        btn.click()
                        expect(panel.get_by_role("columnheader",name="AP-3F-01")).to_be_visible()
                        expect(panel.get_by_role("columnheader",name="AP-3F-02")).to_be_visible()
                        expect(panel.locator(".operator-ap-compare-worse")).to_have_text("91%")
                        assert panel.locator("table").evaluate("(t)=>t.scrollWidth<=t.clientWidth+1")
                        page.screenshot(path=str(output/f"ap-compare-{width}.png"))
                        page.keyboard.press("Escape")
                        ap("AP-3F-03").click()
                        open_more()
                        btn.click()
                        expect(panel.get_by_role("columnheader",name="AP-3F-01")).to_have_count(0)
                        expect(panel.get_by_role("columnheader",name="AP-3F-03")).to_be_visible()
                        expect(panel.locator(".operator-ap-compare-worse")).to_have_count(0)
                        panel.get_by_role("button",name="비교 닫기",exact=True).click()
                        expect(panel).to_have_count(0)
                        btn.click()
                        panel.get_by_role("button",name="취소",exact=True).click()
                        expect(panel).to_have_count(0)
                        page.keyboard.press("Escape")
                        ap("AP-5F-06").click()
                        open_more()
                        expect(btn).to_be_visible()
                        expect(chip).to_have_count(0)
                        btn.click()
                        expect(panel).to_be_visible()
                        page.keyboard.press("Escape")
                        page.locator("#nav [data-view=overview]").click()
                        expect(panel).to_have_count(0)
                        page.locator("#nav [data-view=observations]").click()
                        open_ap_mode(page, "ap")
                        open_all_ap(page)
                        stats=page.locator('[data-ap-selection="true"]')
                        compare=stats.get_by_role("button",name="선택한 AP 2대 비교",exact=True)
                        expect(stats).to_be_hidden()
                        first=page.get_by_label("AP-3F-01 선택",exact=True)
                        second=page.get_by_label("AP-3F-02 선택",exact=True)
                        third=page.get_by_label("AP-3F-03 선택",exact=True)
                        first.check()
                        expect(compare).to_be_disabled()
                        second.check()
                        expect(compare).to_be_enabled()
                        third.check()
                        expect(compare).to_be_disabled()
                        third.uncheck()
                        compare.click()
                        expect(panel.get_by_role("columnheader",name="AP-3F-01")).to_be_visible()
                        expect(panel.get_by_role("columnheader",name="AP-3F-02")).to_be_visible()
                        expect(panel.locator(".operator-ap-compare-worse")).to_have_text("91%")
                        expect(page.locator("#detail")).to_be_hidden()
                        assert not errors, errors
                    page.close()


if __name__=="__main__":
    import argparse
    parser=argparse.ArgumentParser()
    parser.add_argument("--output",type=Path,required=True)
    args=parser.parse_args()
    args.output.mkdir(parents=True,exist_ok=True)
    with sync_playwright() as pw:
        exercise(pw,args.output)
    print("Operator AP comparison and area shortcuts: PASS (synthetic HTTPS Chromium, desktop/mobile)")
