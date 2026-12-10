"""Synthetic HTTPS browser exercise of AP drawer selection, dismissal and resize."""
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
                    page.locator("#obs-tab-ap").click()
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
                        if page.locator("#obs-tab-ap").get_attribute("aria-selected")!="true":
                            page.locator("#obs-tab-ap").click()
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
                    out.locator(".operator-area-neighbors").get_by_role("button",name="AP-3F-02").click()
                    expect(out.locator("h3").first).to_contain_text("AP-3F-02")
                    expect(row("AP-3F-01")).not_to_have_class(re.compile(r"\bawqm-row-selected\b"))
                    expect(row("AP-3F-02")).to_have_class(re.compile(r"\bawqm-row-selected\b"))
                    if width>820:
                        prior=row("AP-3F-02").element_handle()
                        with page.expect_response(lambda r:"/api/observations/aps?" in r.url):
                            page.locator("#refresh").evaluate("(button)=>button.click()")
                        page.wait_for_function("(row)=>!row.isConnected",arg=prior)
                        expect(row("AP-3F-02")).to_have_class(re.compile(r"\bawqm-row-selected\b"))
                        expect(drawer).to_be_visible()
                    page.screenshot(path=str(output/f"drawer-{width}.png"))
                    if width>820:
                        edit=out.locator(".operator-ap-note-editor input")
                        edit.focus()
                        background=page.locator(".workspace-heading")
                        blank=background.evaluate("""(node)=>{
                          const box=node.getBoundingClientRect();
                          for(let y=box.top+3;y<box.bottom;y+=4)
                            for(let x=box.left+3;x<box.left+box.width/2;x+=4)
                              if(document.elementFromPoint(x,y)===node)return [x,y];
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


if __name__=="__main__":
    import argparse
    parser=argparse.ArgumentParser()
    parser.add_argument("--output",type=Path,required=True)
    args=parser.parse_args()
    args.output.mkdir(parents=True,exist_ok=True)
    with sync_playwright() as pw:
        exercise(pw,args.output)
    print("Operator AP drawer: PASS (synthetic HTTPS Chromium, desktop/mobile)")
