"""Exact source only; unavailable evidence status without any device calls."""
import os
from playwright.sync_api import expect,sync_playwright
from tools.ui3_topology_validation import STATIC,fixture


def check(page,desktop):
    page.set_content('<main id="content"></main>')
    page.evaluate("desktop=>document.body.dataset.host=desktop?'desktop':'service'",desktop)
    for name in ("diagnostic.css","unified.css"):
        page.add_style_tag(path=str(STATIC/name))
    page.add_script_tag(path=str(STATIC/"unified.js"))
    data=fixture((1,1))
    labels=[("show cpu","available","same_attempt"),("show absent","not_collected","same_attempt"),
            ("show old","available","previous_attempt"),("show expired","evicted","same_attempt"),
            ("show revoked","revoked","same_attempt"),("show denied","available","same_attempt")]
    rows=[dict(label=cmd,command=cmd,status="permission_denied" if cmd=="show denied" else "parsed",display_state="ok",run_id="fixture-run",
               capture=dict(availability=av,relation=rel,snapshot_id=f"fixture-{i}",run_id="fixture-run"))
          for i,(cmd,av,rel) in enumerate(labels)]
    for i,role in enumerate(("wlc","mm")):
        data["controllers"][i].update(device_role=role,sources=rows,command_summary={"active":6,"ok":5,"failed":1})
    data["controllers"][1]["mm_details"]={"show cpu":{"observed_at":1800000000,
                                  "rows":[{"member":"WLC-fixture","state":"UP"}]}}
    page.evaluate("""data=>{
      window.seen=[];
      window.fixtureSnapshot={slots:data.controllers.map(row=>({id:row.id,sources:structuredClone(row.sources)}))};
      window.awqmDiagnosticsHelpers={getSnapshot:()=>window.fixtureSnapshot};
      window.localCapture={openDiagnosticCapture:(id,cmd,src)=>seen.push([id,cmd,src.capture.snapshot_id])};
      document.querySelector("#content").append(AwqmUnified.controllers(data,()=>{}));
    }""",data)
    dlg=page.locator("#awqm-cmd-diag-modal")
    def raw(cmd):
        return dlg.locator(f'tr[data-command="{cmd}"] td').last
    for slot in (1,2):
        target=page.locator(f'[data-controller="WLC-{slot:02d}"] .cmd-status-bar')
        target.press("Enter")
        expect(dlg).to_be_visible()
        if not desktop:
            expect(raw("show cpu")).to_contain_text("로컬에서만 열람")
            expect(dlg.get_by_role("button",name="원문 보기")).to_have_count(0)
            page.keyboard.press("Escape")
            continue
        expect(raw("show absent")).to_contain_text("원문 미보관")
        expect(raw("show old")).to_contain_text("다른 회차")
        expect(raw("show expired")).to_contain_text("원문 만료")
        expect(raw("show revoked")).to_contain_text("원문 열람 불가")
        expect(raw("show denied")).to_contain_text("조회 권한 없음")
        expect(raw("show denied").get_by_role("button")).to_have_count(0)
        btn=raw("show cpu").get_by_role("button",name="원문 보기")
        expect(btn).to_be_enabled()
        if slot==1:
            page.evaluate("fixtureSnapshot.slots[0].sources[0].capture.snapshot_id='newer'")
            btn.click()
            expect(dlg).to_be_visible()
            expect(btn).to_be_disabled()
            expect(raw("show cpu")).to_contain_text("해당 회차 원문 만료")
            expect(raw("show cpu").locator(".cmd-diag-cell-caption")).to_have_text("원문")
            assert page.evaluate("seen.length")==0
            page.keyboard.press("Escape")
        else:
            expect(dlg).to_contain_text("WLC-fixture")
            btn.click()
            expect(dlg).to_be_hidden()
            assert page.evaluate("seen")==[["WLC-02","show cpu","fixture-0"]]
    assert page.evaluate("seen.length")==int(desktop)


if __name__=="__main__":
    with sync_playwright() as pw,pw.chromium.launch(executable_path=os.environ.get("AWQM_VALIDATION_CHROMIUM")) as browser:
        for role in (True,False):
            page=browser.new_page(viewport={"width":390,"height":844})
            check(page,role)
            page.close()
        print("Desktop/MM and Service capture state PASS")
