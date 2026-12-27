"""Verify persisted contrast, non-color cues and unchanged RF evidence."""
from tools.ui3_routes import open_ap_mode, open_display_options, open_all_ap
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from playwright.sync_api import expect, sync_playwright

from tools.browser_device_validation import server
from tools.browser_validation import fixture_spki, login
from tools.ui3_incident_rf_filters import sample_view, service_fixture


def check(page):
    root = page.locator("html")
    nav = page.locator("#nav")
    opt = page.locator("#v15-display-contrast")
    def display():
        nav.locator("[data-view=settings]").click()
        open_display_options(page)
    def grades():
        nav.locator("[data-view=observations]").click()
        open_ap_mode(page, "ap")
        # Compare all grades, including normal and one-time caution, by
        # explicitly entering the full inventory under the new review default.
        open_all_ap(page)
    def badge(i):
        return page.locator('table[data-column-schema="obs-ap"] tbody tr').filter(
            has_text=f"DEMO-RF-{i}").locator(".ap-rf-grade")
    def style_figure(node):
        return node.evaluate("(node)=>getComputedStyle(node,'::before').content")
    def ratio(node):
        return node.evaluate(r"""e=>{
          const rgb=s=>s.match(/\d+(?:\.\d+)?/g).slice(0,3).map(c=>{
            const v=Number(c)/255;
            return v<=.04045?v/12.92:((v+.055)/1.055)**2.4;
          });
          const luminance=s=>rgb(s).reduce((a,x,i)=>a+x*[.2126,.7152,.0722][i],0);
          const f=luminance(getComputedStyle(e).color);
          let p=e, b;
          while(p){
            const x=getComputedStyle(p).backgroundColor;
            if(x!=="rgba(0, 0, 0, 0)"){b=luminance(x);break;}
            p=p.parentElement;
          }
          return (Math.max(f,b)+.05)/(Math.min(f,b)+.05);
        }""")
    display()
    expect(opt.locator('[data-setting-value="false"]')).to_have_attribute("aria-pressed","true")
    opt.locator('[data-setting-value="true"]').click()
    grades()
    expect(root).to_have_attribute("data-contrast","high")
    for i, label, figure in ((1,"기준 이내","●"),(2,"무선 위험 기준 도달","◆"),(3,"주의 기준 도달","▲")):
        node=badge(i)
        expect(node).to_have_text(label)
        assert figure in style_figure(node)
        assert ratio(node)>=7, (label,ratio(node))
    display()
    page.locator("#v15-display-theme").locator('[data-setting-value="light"]').click()
    grades()
    expect(root).to_have_attribute("data-theme","light")
    for i in (1,2,3):
        assert ratio(badge(i))>=7
    page.reload()
    grades()
    expect(root).to_have_attribute("data-contrast","high")
    expect(root).to_have_attribute("data-theme","light")
    assert "◆" in style_figure(badge(2))
    display()
    opt.locator('[data-setting-value="false"]').click()
    grades()
    expect(root).not_to_have_attribute("data-contrast","high")
    expect(badge(2)).to_have_text("무선 위험 기준 도달")
    assert "◆" not in style_figure(badge(2))
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth+1")


def main():
    with TemporaryDirectory() as tmp, sync_playwright() as pw:
        root=Path(tmp)
        view=sample_view(root/"records")
        with server(root/"desktop") as (base,token,devices), pw.chromium.launch() as br:
            devices.profiles.configure_shared("fixture","fixture-only",False,["192.0.2.1"])
            with patch.object(devices.operations.diagnostics,"view",return_value=view):
                page=br.new_page(viewport={"width":390,"height":840})
                page.goto(base+"#settings="+token)
                check(page)
            assert not devices.monitor.requests
            print("Desktop 390px high contrast PASS",br.version,flush=True)
        with service_fixture(root/"service",view) as (url,cert), pw.chromium.launch(args=[
            "--ignore-certificate-errors-spki-list="+fixture_spki(cert)
        ]) as br:
            page=br.new_page(viewport={"width":1200,"height":850})
            login(page,url,"operator")
            check(page)
            print("Authenticated Service high contrast PASS",br.version,flush=True)


if __name__=="__main__":
    main()
