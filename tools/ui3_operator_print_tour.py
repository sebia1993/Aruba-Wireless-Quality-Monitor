"""Inspect saved-observation summaries, opt-in guidance and actual A4 PDF output."""
from tools.ui3_routes import open_ap_equipment
from tools.ui3_routes import open_ap_mode
import re
import shutil
import subprocess
import time
from pathlib import Path
from tempfile import TemporaryDirectory

from playwright.sync_api import expect, sync_playwright

from awqm.diagnostic_view import DiagnosticView
from awqm.model import Radio
from awqm.radio_observation_status import RADIO_COMMAND
from awqm.storage import Store
from tools.browser_validation import fixture_spki, login
from tools.ui3_incident_rf_filters import service_fixture


def exercise(pw, output):
    with TemporaryDirectory() as d:
        root=Path(d)
        store=Store(root/"records",mode="diagnostic")
        end=int(time.time())-1
        now=end-3660
        view=DiagnosticView(store,lambda:now)
        def publish(at,usage=25,ready=True):
            nonlocal now
            prior=now;now=at
            ap="fixture:02:00:00:00:00:01"
            sample=Radio(ap+":0",ap,"AP-3F-01","WLC-1","5GHz",44,at,usage,2,-96,3,
                         source="aos8-cli-unvalidated",epoch="tutorial-fixture")
            store.save_batch([sample])
            info={"strict_fresh":ready,"identified_count":1,"unidentified_count":0,"raw_service_count":1,
                  "last_db_commit_at":at,"db_status":"committed",
                  "pipeline":{"connected":ready,"generation":1,"radio_worker_instance":"tutorial-fixture",
                     "commands":{RADIO_COMMAND:{"status":"success","last_success_at":at,"last_success_generation":1,
                     "previous_success_at":prior,"sample_interval":60,"scheduled_interval":60}}}}
            view.publish({"coherent_controllers":1 if ready else 0,"expected_controllers":1,
                          "radio_observation":{"controllers":{"WLC-1":info}}},
                         [(sample.radio_id,at)])
        for i in range(61):
            publish(end-3600+i*60,usage=84 if i==35 else 25)
        with service_fixture(root/"service",view) as (url,cert):
            with pw.chromium.launch(args=["--ignore-certificate-errors-spki-list="+fixture_spki(cert)]) as browser:
                page=browser.new_page(viewport={"width":1366,"height":900},color_scheme="dark")
                errors=[]
                page.on("pageerror",lambda e:errors.append(str(e)))
                login(page,url,"operator")
                quiet=page.locator(".operator-quiet-summary")
                expect(quiet).to_contain_text("최근 1시간 내 기준선 복귀 1건")
                expect(quiet).to_contain_text("마지막 공통 확인")
                page.locator(".wlc-coverage-detail > summary").click()
                expect(quiet).to_be_visible()
                guide=page.locator("#operator-tour-open")
                dialog=page.locator("#operator-tour")
                expect(dialog).to_have_count(0)
                guide.click()
                expect(dialog.get_by_role("heading")).to_contain_text("1/4")
                expect(page.locator(".wlc-coverage")).to_have_class(
                    re.compile("operator-tour-target"))
                dialog.get_by_role("button",name="다음",exact=True).click()
                expect(dialog.get_by_role("heading")).to_contain_text("2/4")
                page.locator("#nav [data-view=observations]").click()
                open_ap_mode(page, "ap")
                ap=page.locator("#content").get_by_role("button",name="AP-3F-01",exact=True)
                expect(ap).to_be_visible()
                ap.click()
                dialog.get_by_role("button",name="다음",exact=True).click()
                expect(dialog.get_by_role("heading")).to_contain_text("3/4")
                expect(page.locator("#detailBody .operator-share-copy")).to_have_class(
                    re.compile("operator-tour-target"))
                page.screenshot(path=str(output/"tour-desktop.png"))
                dialog.get_by_role("button",name="다음",exact=True).click()
                expect(dialog.get_by_role("heading")).to_contain_text("4/4")
                dialog.get_by_role("button",name="완료",exact=True).click()
                expect(dialog).to_have_count(0)
                expect(guide).to_be_focused()
                expect(page.locator(".operator-tour-target")).to_have_count(0)
                # A printed page never copies over a private note or control surface.
                open_ap_equipment(page)
                page.locator(".operator-ap-note-editor input").fill("PRINT-FIXTURE-PRIVATE")
                page.emulate_media(media="print")
                page.evaluate('window.dispatchEvent(new Event("beforeprint"))')
                expect(page.locator("#operator-print-header")).to_be_visible()
                expect(page.locator(".sidebar")).to_be_hidden()
                expect(page.locator("#detail")).to_be_hidden()
                expect(page.locator("#obs-hub-query")).to_be_hidden()
                assert page.locator("table[data-column-schema=obs-ap] thead th").evaluate_all(
                    "(cells)=>cells.filter(x=>getComputedStyle(x).display!=='none').length===6"
                )
                for landscape in (False,True):
                    name=output/("ap-landscape.pdf" if landscape else "ap-portrait.pdf")
                    page.pdf(path=str(name),format="A4",landscape=landscape)
                    if shutil.which("pdftotext"):
                        raw=subprocess.check_output(["pdftotext",str(name),"-"],text=True)
                        assert "AP-3F-01" in raw and "KST" in raw,raw
                        assert "PRINT-FIXTURE-PRIVATE" not in raw and "화면 안내" not in raw,raw
                page.emulate_media(media="screen")
                page.keyboard.press("Escape")
                page.locator("#nav [data-view=overview]").click()
                page.locator(".wlc-coverage-detail > summary").click()
                expect(quiet).to_be_visible()
                publish(end+1,ready=False)
                page.evaluate('document.dispatchEvent(new Event("visibilitychange"))')
                expect(quiet).to_have_count(0)
                assert not errors,errors
                page.close()
                mobile=browser.new_page(viewport={"width":390,"height":844},color_scheme="dark")
                login(mobile,url,"operator")
                mobile.get_by_role("button",name="화면 안내").click()
                mobile_dialog=mobile.locator("#operator-tour")
                expect(mobile_dialog).to_be_visible()
                rect=mobile_dialog.bounding_box()
                assert rect["x"]>=0 and rect["x"]+rect["width"]<=390
                mobile.screenshot(path=str(output/"tour-mobile.png"))
                mobile.keyboard.press("Escape")
                expect(mobile_dialog).to_have_count(0)
                expect(mobile.get_by_role("button",name="화면 안내")).to_be_focused()
                mobile.close()


if __name__=="__main__":
    import argparse
    parser=argparse.ArgumentParser()
    parser.add_argument("--output",type=Path,required=True)
    args=parser.parse_args()
    args.output.mkdir(parents=True,exist_ok=True)
    with sync_playwright() as pw:
        exercise(pw,args.output)
    print("A4 PDF, optional focus guide and evidence-gated one-hour summary: PASS")
