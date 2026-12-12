"""Verify read-only UI cues on a private, synthetic loopback service."""
import re
import time
from dataclasses import replace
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
        base=int(time.time())
        now=base
        rows=[]
        for i in range(1,51):
            ap=f"fixture:02:00:00:00:00:{i:02x}"
            rows.append(Radio(ap+":0",ap,f"AP-3F-{i:02d}","WLC-1","5GHz",44 if i!=50 else 40,
                              now,40,2,-96,3,source="aos8-cli-unvalidated"))
        view=DiagnosticView(store,lambda:now)
        def publish(changes):
            nonlocal now,rows
            now+=1
            rows=[replace(r, observed_at=now,utilization=changes.get(i,r.utilization)) for i,r in enumerate(rows)]
            store.save_batch(rows)
            view.publish({}, [(r.radio_id,now) for r in rows])
        publish({})
        with service_fixture(root/"service",view) as (url,cert):
            with pw.chromium.launch(args=["--ignore-certificate-errors-spki-list="+fixture_spki(cert)]) as browser:
                page=browser.new_page(viewport={"width":1366,"height":900})
                page.set_default_timeout(6000)
                errors=[]
                page.on("pageerror",lambda e:errors.append(str(e)))
                # Keep each first/automatic request pending until assertions inspect the old DOM.
                held_overview=[];held_aps=[]
                page.route("**/api/events/updates",lambda r:r.abort())  # drive the timer path deterministically
                page.route(re.compile(r"/api/operations/overview\?"), lambda r:held_overview.append(r))
                page.route(re.compile(r"/api/observations/aps\?"),lambda r:held_aps.append(r))
                page.clock.install()
                login(page,url,"operator")
                def take(held, expected):
                    for _ in range(18):
                        if held: return held.pop(0)
                        page.wait_for_timeout(15)
                    raise AssertionError(expected)
                skeleton=page.locator("#content .operator-skeleton")
                first=take(held_overview,"initial overview request")
                expect(skeleton).to_have_count(0)
                page.clock.run_for(160)
                expect(skeleton).to_be_visible()
                expect(skeleton.locator(".operator-skeleton-cards span")).to_have_count(4)
                expect(skeleton.locator(".operator-skeleton-row")).to_have_count(6)
                first.continue_()
                expect(page.locator(".operator-summary")).to_be_visible()
                expect(skeleton).to_have_count(0)
                page.unroute(re.compile(r"/api/operations/overview\?"))
                page.locator("#nav [data-view=observations]").click()
                page.locator("#obs-tab-ap").click()
                first=take(held_aps,"initial AP request")
                page.clock.run_for(160)
                expect(skeleton).to_be_visible()
                first.continue_()
                names=page.locator("#content [data-physical-ap]")
                expect(names).to_have_count(25)
                page.locator("#obs-ap-page-size").select_option("50")
                take(held_aps,"requested 50 AP page").continue_()
                expect(names).to_have_count(50)
                expect(skeleton).to_have_count(0)
                expect(page.locator("mark.awqm-hl")).to_have_count(0)

                def background():
                    page.evaluate("automaticRefresh(true)")
                    return take(held_aps,"background AP request")

                # A live update never replaces the already-visible table with a skeleton.
                publish({1:60})
                next_request=background()
                page.clock.run_for(160)
                expect(skeleton).to_have_count(0)
                expect(names).to_have_count(50)
                expect(page.locator("#operator-collection-status")).to_contain_text("화면 갱신 중")
                next_request.continue_()
                flash=page.locator("tr.awqm-row-flash")
                expect(flash).to_have_count(1)
                expect(flash).to_contain_text("AP-3F-02")
                page.clock.run_for(1100)
                expect(flash).to_have_count(0)
                # Exactly fifty qualifying changes are intentionally suppressed.
                publish({i:95 for i in range(50)})
                mass=background();mass.continue_()
                expect(page.locator("tr").filter(has_text="AP-3F-02")).to_contain_text("95%")
                expect(flash).to_have_count(0)
                page.emulate_media(reduced_motion="reduce")
                publish({1:42})
                reduced=background();reduced.continue_()
                expect(page.locator("tr").filter(has_text="AP-3F-02")).to_contain_text("42%")
                expect(flash).to_have_count(0)
                page.emulate_media(reduced_motion="no-preference")
                freeze=page.locator("#operator-display-freeze")
                freeze.click()
                publish({1:78})
                page.evaluate("automaticRefresh(true)")
                page.clock.run_for(200)
                expect(page.locator("tr").filter(has_text="AP-3F-02")).to_contain_text("42%")
                expect(flash).to_have_count(0)
                assert not held_aps
                page.unroute(re.compile(r"/api/observations/aps\?"))
                freeze.click()
                expect(page.locator("tr").filter(has_text="AP-3F-02")).to_contain_text("78%")

                q=page.locator("#obs-hub-query")
                q.fill("3f");q.press("Enter")
                expect(page.locator("mark.awqm-hl").first).to_have_text("3F")
                q.fill("ch44");q.press("Enter")
                expect(names).to_have_count(49)
                expect(page.locator("mark.awqm-hl").first).to_have_text("44")
                page.screenshot(path=str(output/"search-channel.png"))
                q.fill("");q.press("Enter")
                expect(names).to_have_count(50)
                expect(page.locator("mark.awqm-hl")).to_have_count(0)
                page.locator("#global-search-advanced summary").click()
                page.locator("#global-query").fill("ch44")
                page.locator("#global-query").press("Enter")
                result=page.locator(".search-group").filter(has_text="AP / Radio")
                expect(result.locator("mark.awqm-hl").first).to_have_text("44")
                assert not errors,errors
                page.close()


if __name__=="__main__":
    import argparse
    parser=argparse.ArgumentParser()
    parser.add_argument("--output",type=Path,required=True)
    args=parser.parse_args()
    args.output.mkdir(parents=True,exist_ok=True)
    with sync_playwright() as pw:
        exercise(pw,args.output)
    print("Delayed skeleton, background preservation, bounded row cues and literal highlights: PASS")
