"""Synthetic HTTPS browser exercise of AP drawer selection, dismissal and resize."""
from tools.ui3_routes import open_all_ap, open_ap_equipment, open_ap_mode
import re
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
                    drawer=page.locator("#detail")
                    handle=page.locator("#operator-drawer-resize")
                    def ap(name):
                        return page.locator("#content").get_by_role("button",name=name,exact=True)
                    def row(name):
                        return ap(name).locator("xpath=ancestor::tr")
                    def open_ap(name):
                        ap(name).click()
                        expect(out.locator("h3").first).to_contain_text(name)
                        expect(row(name)).to_have_class(re.compile(r"\bawqm-row-selected\b"))
                        expect(ap(name)).to_have_attribute("aria-expanded","true")
                    open_ap("AP-3F-01")
                    if width>820:
                        expect(handle).to_be_visible()
                        assert round(drawer.bounding_box()["width"])==420
                        key=handle.bounding_box()
                        point=(key["x"]+key["width"]/2,key["y"]+35)
                        page.mouse.move(*point);page.mouse.down()
                        page.mouse.move(point[0]-450,point[1],steps=8);page.mouse.up()
                        expect(handle).to_have_attribute("aria-valuenow","680")
                        assert round(drawer.bounding_box()["width"])==680
                        key=handle.bounding_box()
                        point=(key["x"]+key["width"]/2,key["y"]+35)
                        page.mouse.move(*point);page.mouse.down()
                        page.mouse.move(point[0]+500,point[1],steps=8);page.mouse.up()
                        expect(handle).to_have_attribute("aria-valuenow","340")
                        handle.focus();page.keyboard.press("ArrowLeft")
                        expect(handle).to_have_attribute("aria-valuenow","360")
                        storage=page.evaluate("""() => Object.keys(localStorage).filter(k=>k.startsWith('awqm_ui_prefs_v1-'))
                         .map(k=>[k,JSON.parse(localStorage[k]).drawerWidth])""")
                        assert len(storage)==1, storage
                        page.wait_for_function("""() => Object.keys(localStorage).some(k=>k.startsWith('awqm_ui_prefs_v1-')
                          &&JSON.parse(localStorage[k]).drawerWidth===360)""")
                        page.reload()
                        if page.locator("#ap-mode-ap").get_attribute("aria-pressed")!="true":
                            open_ap_mode(page, "ap")
                        open_all_ap(page)
                        open_ap("AP-3F-01")
                        assert round(drawer.bounding_box()["width"])==360
                        handle.dblclick(position={"x":3,"y":40})
                        expect(handle).to_have_attribute("aria-valuenow","420")
                        assert round(drawer.bounding_box()["width"])==420
                        page.wait_for_function("""() => Object.keys(localStorage).some(k=>k.startsWith('awqm_ui_prefs_v1-')
                          &&JSON.parse(localStorage[k]).drawerWidth===420)""")
                    else:
                        expect(handle).to_be_hidden()
                        assert round(drawer.bounding_box()["width"])==width
                    neighbors=out.locator(".operator-area-neighbors")
                    more=neighbors.locator("xpath=ancestor::details[1]").locator(":scope > summary")
                    expect(more).to_have_text("더보기")
                    if not neighbors.is_visible():
                        more.press("Enter")
                    neighbors.get_by_role("button",name="AP-3F-02").click()
                    expect(out.locator("h3").first).to_contain_text("AP-3F-02")
                    expect(row("AP-3F-01")).not_to_have_class(re.compile(r"\bawqm-row-selected\b"))
                    expect(row("AP-3F-02")).to_have_class(re.compile(r"\bawqm-row-selected\b"))
                    if width>820:
                        with page.expect_response(lambda r:"/api/observations/aps?" in r.url) as refreshed:
                            page.evaluate('document.dispatchEvent(new Event("visibilitychange"))')
                        assert refreshed.value.ok and refreshed.value.json().get("rows")
                        expect(page.locator(".obs-hub-body")).to_have_attribute("aria-busy","false")
                        expect(row("AP-3F-02")).to_have_class(re.compile(r"\bawqm-row-selected\b"))
                        expect(drawer).to_be_visible()
                    page.screenshot(path=str(output/f"drawer-{width}.png"))
                    if width>820:
                        open_ap_equipment(page)
                        edit=out.locator(".operator-ap-note-editor input")
                        edit.focus()
                        blank=page.evaluate("""() => {
                          const allowed="#workspace,.workspace-body,.workspace-heading,#content,.obs-hub,.obs-hub-body";
                          const workspace=document.querySelector("#workspace").getBoundingClientRect();
                          for(let y=Math.max(0,workspace.top)+4;y<Math.min(innerHeight,workspace.bottom);y+=6)
                            for(let x=Math.max(0,workspace.left)+4;x<Math.min(innerWidth,workspace.right);x+=6)
                              if(document.elementFromPoint(x,y)?.matches(allowed))return [x,y];
                          return null;
                        }""")
                        assert blank, "visible blank workspace area"
                        page.mouse.click(*blank)
                        expect(drawer).to_be_visible()
                        expect(edit).not_to_be_focused()
                        page.mouse.click(*blank)
                        expect(drawer).to_be_hidden()
                        open_ap("AP-3F-01")
                        ap("AP-3F-01").click()
                        expect(drawer).to_be_hidden()
                        open_ap("AP-3F-02")
                        drawer.get_by_role("button",name="전체 분석 열기").click()
                        expect(drawer).to_have_attribute("aria-modal","true")
                        expect(handle).to_be_hidden()
                    page.keyboard.press("Escape")
                    expect(drawer).to_be_hidden()
                    expect(page.locator(".awqm-row-selected")).to_have_count(0)
                    assert not errors, errors
                    page.close()


def exercise_scope_and_scroll(pw):
    """A long, filtered list stays on the same screen and at the same offset."""
    with TemporaryDirectory() as d:
        root=Path(d)
        store=Store(root/"records", mode="diagnostic")
        now=int(time.time())
        rows=[]
        for i in range(1, 49):
            ap=f"fixture:02:00:00:00:00:{i:02x}"
            rows.append(Radio(ap+":0", ap, f"LAB-KEEP-{i:02d}", "WLC-1", "5GHz", 44, now,
                              35, 2, -96, 3, source="aos8-cli-unvalidated"))
        outside="fixture:02:00:00:00:00:ee"
        rows.append(Radio(outside+":0", outside, "LAB-DROP-01", "WLC-1", "5GHz", 44, now,
                          35, 2, -96, 3, source="aos8-cli-unvalidated"))
        store.save_batch(rows)
        view=DiagnosticView(store, lambda: now)
        view.publish({}, [(r.radio_id, now) for r in rows])
        with service_fixture(root/"service", view) as (url, cert):
            with pw.chromium.launch(args=["--ignore-certificate-errors-spki-list="+fixture_spki(cert)]) as browser:
                page=browser.new_page(viewport={"width":1440,"height":820})
                page.set_default_timeout(6500)
                login(page,url,"operator")
                page.locator("#nav [data-view=observations]").click()
                open_ap_mode(page, "ap")
                open_all_ap(page)
                page.locator("#obs-ap-page-size").select_option("50")
                query=page.locator("#obs-hub-query")
                query.fill("LAB-KEEP")
                table=page.locator('table[data-column-schema="obs-ap"]')
                expect(table.locator("tbody tr")).to_have_count(48)
                target=table.get_by_role("button",name="LAB-KEEP-24",exact=True)
                target.scroll_into_view_if_needed()
                wrap=table.locator("xpath=ancestor::div[contains(@class,'table-wrap')][1]")
                initial=wrap.evaluate("(node)=>node.scrollTop")
                assert initial>0, "fixture must actually scroll"
                same_page=page.url
                target.press("Enter")
                drawer=page.locator("#detail")
                expect(drawer).to_be_visible()
                expect(page.locator("#detailBody h3").first).to_contain_text("LAB-KEEP-24")
                assert page.url==same_page
                page.keyboard.press("Escape")
                expect(drawer).to_be_hidden()
                expect(query).to_have_value("LAB-KEEP")
                expect(target).to_be_focused()
                expect(table.locator("tbody tr")).to_have_count(48)
                assert wrap.evaluate("(node)=>node.scrollTop")==initial
                assert page.url==same_page
                row=target.locator("xpath=ancestor::tr")
                expect(row).to_have_class(re.compile(r"\bawqm-row-last-viewed\b"))
                expect(row.get_by_text("방금 본 AP", exact=True)).to_be_visible()
                expect(target).to_have_attribute("aria-expanded","false")
                expect(table.locator(".awqm-row-selected")).to_have_count(0)
                with page.expect_response(lambda r:"/api/observations/aps?" in r.url) as refreshed:
                    page.evaluate('document.dispatchEvent(new Event("visibilitychange"))')
                assert refreshed.value.ok and len(refreshed.value.json().get("rows",[])) == 48
                expect(page.locator(".obs-hub-body")).to_have_attribute("aria-busy","false")
                expect(row).to_have_class(re.compile(r"\bawqm-row-last-viewed\b"))
                expect(table.locator(".awqm-row-last-viewed")).to_have_count(1)
                query.fill("LAB-DROP")
                expect(table.locator("tbody tr")).to_have_count(1)
                expect(table.locator(".awqm-row-last-viewed")).to_have_count(0)
                query.fill("LAB-KEEP")
                expect(table.locator("tbody tr")).to_have_count(48)
                expect(table.locator(".awqm-row-last-viewed")).to_have_count(0)


if __name__=="__main__":
    import argparse
    parser=argparse.ArgumentParser()
    parser.add_argument("--output",type=Path,required=True)
    args=parser.parse_args()
    args.output.mkdir(parents=True,exist_ok=True)
    with sync_playwright() as pw:
        exercise(pw,args.output)
        exercise_scope_and_scroll(pw)
    print("Operator AP drawer: PASS (synthetic HTTPS Chromium, desktop/mobile)")
