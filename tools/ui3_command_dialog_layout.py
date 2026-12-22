"""Responsive command evidence rendering with synthetic Desktop WLC/MM rows."""

import os
from time import time

from playwright.sync_api import expect, sync_playwright

from tools.ui3_topology_validation import STATIC, fixture


def verify(page, width, height):
    page.set_content('<main id="content"></main>')
    page.evaluate("document.body.dataset.host='desktop'")
    for name in ("diagnostic.css", "unified.css"):
        page.add_style_tag(path=str(STATIC/name))
    page.add_script_tag(path=str(STATIC/"unified.js"))
    now = int(time())
    detail = "긴수집지연사유"*30
    data = fixture((1, 1))
    for slot, role in enumerate(("wlc", "mm")):
        rows = [dict(label="확인 항목 "+str(i), command="show "+("syntheticcommand"*12)+str(i),
                     status="permission_denied", display_state="failed", attempted_in_run=True,
                     reason_code=detail, last_attempt_at=now, last_success_at=now-86400, next_due_at=now+60)
                for i in range(9)]
        data["controllers"][slot].update(device_role=role, sources=rows, command_summary={"active":9,"failed":9})
    page.evaluate("data=>document.querySelector('#content').append(AwqmUnified.controllers(data,()=>{}))",data)
    for slot in (1, 2):
        target=page.locator(f'[data-controller="WLC-{slot:02d}"] .cmd-status-bar')
        target.press("Enter")
        dialog=page.locator("#awqm-cmd-diag-modal")
        expect(dialog).to_be_visible()
        rows=dialog.locator("tbody tr")
        expect(rows).to_have_count(9)
        expect(rows.first.locator("td")).to_have_count(8)
        expect(rows.first).to_contain_text(detail)
        expect(rows.first.locator("td").nth(6)).to_contain_text("KST")
        sizes=dialog.evaluate("""d=>{
            const b=d.querySelector('.cmd-diag-body');
            const row=b.querySelector('tbody tr');
            const r=d.getBoundingClientRect();
            const rect=row.lastElementChild.getBoundingClientRect();
            return {window:d.scrollWidth-d.clientWidth,body:b.scrollWidth-b.clientWidth,
                row:row.scrollWidth-row.clientWidth, rawRight:rect.right, modalRight:r.right,
                width:rect.width, viewport:innerWidth};
        }""")
        assert max(sizes["window"],sizes["body"],sizes["row"])<=1, (width,height,slot,sizes)
        assert sizes["rawRight"]<=sizes["modalRight"]<=sizes["viewport"] and sizes["width"]>=50,sizes
        title=dialog.locator(".cmd-diag-head")
        y=title.bounding_box()["y"]
        dialog.evaluate("d=>d.scrollTop=180")
        assert dialog.evaluate("d=>d.scrollTop")>0
        assert abs(title.bounding_box()["y"]-y)<=1, (width,height,slot)
        dialog.get_by_role("button", name="닫기",exact=True).click()
        expect(target).to_be_focused()
    print(width,height,"both layouts PASS",flush=True)


def main():
    with sync_playwright() as pw, pw.chromium.launch(executable_path=os.environ.get("AWQM_VALIDATION_CHROMIUM")) as browser:
        for screen_w,screen_h,scale,touch in ((360,720,1,True),(768,1024,1,True),
               *((w,h,s,False) for w,h in ((1366,768),(1920,1080)) for s in (1,1.25,1.5))):
            w,h=int(screen_w/scale),int(screen_h/scale)
            page=browser.new_page(viewport={"width":w,"height":h},device_scale_factor=scale,
                                  has_touch=touch)
            verify(page,w,h)
            page.close()


if __name__=="__main__":
    main()
