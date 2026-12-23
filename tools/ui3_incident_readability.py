"""B02/C03: actual synthetic AP/incident text contrast and non-color status labels."""
from playwright.sync_api import expect
from tools import ui3_ap_incident_noc_baseline as baseline
from tools.ui3_routes import open_all_ap,open_secondary


ratio_js=r'''node=>{
    const rgb=s=>s.match(/\d+(?:\.\d+)?/g).slice(0,3).map(c=>{
      const v=Number(c)/255;return v<=.04045?v/12.92:((v+.055)/1.055)**2.4;
    });
    const lum=s=>rgb(s).reduce((a,x,i)=>a+x*[.2126,.7152,.0722][i],0);
    const foreground=lum(getComputedStyle(node).color);
    let p=node,bg;
    while(p){ const raw=getComputedStyle(p).backgroundColor;
      if(raw!=="rgba(0, 0, 0, 0)"){bg=lum(raw);break;} p=p.parentElement;
    }
    return (Math.max(foreground,bg)+.05)/(Math.min(foreground,bg)+.05);
}'''


def exercise(page,evidence=None,confirmed_case=None,view=None):
    page.set_default_timeout(15000)
    page.locator("#nav [data-view=observations]").click()
    open_all_ap(page)
    normal=page.get_by_role("button",name="AP-3F-03",exact=True)
    normal.click()
    summary=page.locator(".ap-incident-summary")
    expect(summary).to_have_attribute("data-tone","ok")
    expect(summary.get_by_role("heading",name="현재 문제 · 현재 확인 사유 없음")).to_be_visible()
    for theme,high in (("light",False),("dark",False),("light",True),("dark",True)):
        minimum=7 if high else 4.5
        page.evaluate("([theme,high])=>{document.documentElement.dataset.theme=theme;if(high)document.documentElement.dataset.contrast='high';else delete document.documentElement.dataset.contrast}",[theme,high])
        # An actual border must use the same normal semantic color token as
        # the rest of the application, not an undefined variable/current text.
        colors=summary.evaluate('''e=>{
          let probe=document.createElement('span');probe.style.color='var(--good)';e.append(probe);
          let result=[getComputedStyle(e).borderInlineStartColor,getComputedStyle(probe).color];probe.remove();return result;
        }''')
        assert colors[0]==colors[1],(theme,colors)
        assert summary.get_by_role("heading").evaluate(ratio_js)>=minimum
    page.keyboard.press("Escape")
    open_secondary(page,"incidents")
    confirmed=page.locator(".incident-stage-badge[data-impact=true]")
    expect(confirmed).to_be_visible()
    expect(confirmed).to_contain_text("장애 확인")
    for theme,high in (("light",False),("dark",False),("light",True),("dark",True)):
        minimum=7 if high else 4.5
        page.evaluate("([theme,high])=>{document.documentElement.dataset.theme=theme;if(high)document.documentElement.dataset.contrast='high';else delete document.documentElement.dataset.contrast}",[theme,high])
        value=confirmed.evaluate(ratio_js)
        assert value>=minimum,(theme,high,value)
        stages=page.locator('.incident-stage-badge');ratios=[]
        for node in stages.all():
            assert node.inner_text().strip()
            value=node.evaluate(ratio_js);ratios.append(value)
            assert value>=minimum,(theme,high,node.get_attribute('data-stage'),value)
        print(f"B02/C03 {theme}, high={high}: {len(ratios)} labelled incident stages, min contrast {min(ratios):.2f}",flush=True)
    print("B02/C03 normal tone and actual current incident label contrast >=7 in light/dark high contrast PASS",flush=True)


if __name__=="__main__":
    baseline.exercise=exercise
    baseline.main()
