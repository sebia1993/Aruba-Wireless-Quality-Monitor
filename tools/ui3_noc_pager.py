"""N03: real Desktop board with exact synthetic AP pagination boundaries."""
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from time import time
from unittest.mock import patch

from playwright.sync_api import expect, sync_playwright

from awqm.diagnostic_view import DiagnosticView
from awqm.model import Radio
from awqm.storage import Store
from tools.desktop_http_fixture import server


def main():
    with TemporaryDirectory() as tmp, sync_playwright() as pw:
        root=Path(tmp)
        epoch=int(time())-30
        step=0
        with Store(root/"data",mode="diagnostic") as store, server(root/"desktop") as (url,key,devices), \
             pw.chromium.launch(executable_path=os.environ.get("AWQM_TEST_CHROMIUM")) as browser:
            devices.profiles.configure_shared("fixture","fixture-only",False,["192.0.2.1"])
            view=DiagnosticView(store,lambda:epoch+step)
            def publish(count, page=None):
                nonlocal step
                step=max(step+1,int(page.evaluate("Date.now()/1000"))-epoch-15) if page else step+1
                at=epoch+step
                # 14 APs, duplicate strong Radio for the first when a candidate.
                rows=[]
                for i in range(14):
                    ap=f"test:02:00:00:00:00:{i:02x}"
                    for j,band,channel in ((0,"5GHz",44),(1,"2.4GHz",1)):
                        rows.append(Radio(f"{ap}:{j}",ap,f"TEST-AP-{i:02}", "WLC-1",band,
                                          channel,at,90 if i<count and (i==0 or j==0) else 20,
                                          2,-96,3,source="aos8-cli-unvalidated"))
                store.save_batch(rows)
                pipeline={"mode":"standard","generation":1,"connected":True,"commands":{
                    "show ap radio-summary":{"status":"success","last_success_at":at,
                                             "last_success_generation":1,"sample_interval":60,"scheduled_interval":60}}}
                view.publish({"coherent_controllers":1,"expected_controllers":1,"radio_observation":{
                    "controllers":{"WLC-1":{"pipeline":pipeline,"strict_fresh":True,
                                               "identified_count":len(rows),"last_db_commit_at":at}}}},
                             [(r.radio_id,at) for r in rows])
                if page:
                    page.evaluate("() => window.awqmRefreshOverview()")
            with patch.object(devices.operations.diagnostics,"view",return_value=view):
                publish(0)
                page=browser.new_page(viewport={"width":1366,"height":768})
                page.clock.install()
                page.goto(url+"#settings="+key)
                page.locator("#noc-mode").click()
                panel=page.locator(".operator-noc")
                cards=panel.locator(".operator-noc-card")
                controls=panel.locator(".operator-noc-controls")
                auto=panel.locator('[data-focus-key="noc-auto-turn"]')
                interval=panel.get_by_label("자동 넘김 간격",exact=True)
                expect(panel).to_be_visible()
                overview=panel.locator(".operator-noc-counts")
                expect(overview.locator("dt")).to_have_text(["수집 WLC","연결 / 감시 AP","AP 끊김","Hang 의심","RF 후보","연결 확인 불가"])
                expect(overview.locator("div").filter(has=page.locator("dt",has_text="연결 / 감시 AP")).locator("dd")).to_have_text("미확인")
                expect(cards).to_have_count(0)
                expect(controls).to_be_hidden()
                for count in (1,12):
                    publish(count,page)
                    expect(cards).to_have_count(count)
                    expect(overview.locator("div").filter(has=page.locator("dt",has_text="RF 후보")).locator("dd")).to_have_text(f"{count}대")
                    expect(controls).to_be_hidden()
                publish(13,page)
                expect(controls).to_be_visible()
                expect(cards).to_have_count(12)
                evidence = cards.filter(has_text="TEST-AP-00").locator("details")
                expect(evidence.locator("summary")).to_have_text("Radio 관측 근거 2건")
                auto.click()
                evidence.locator("summary").press("Enter")
                expect(evidence).to_have_attribute("open", "")
                expect(evidence.locator("li")).to_have_count(2)
                page.clock.fast_forward(15050)
                expect(panel).to_have_attribute("data-page", "0")
                evidence.locator("summary").press("Enter")
                page.keyboard.press("ArrowRight")
                expect(cards).to_have_count(1)
                publish(14,page)
                expect(cards).to_have_count(2)
                page.keyboard.press("ArrowLeft")
                expect(cards).to_have_count(12)
                first_names=cards.locator("strong").all_text_contents()
                for seconds in (15,30):
                    interval.select_option(str(seconds*1000))
                    auto.click()
                    expect(auto).to_have_attribute("aria-pressed","true")
                    page.clock.fast_forward(seconds*1000+50)
                    expect(cards).to_have_count(2)
                    assert len(set(first_names+cards.locator("strong").all_text_contents()))==14
                    page.keyboard.press("ArrowLeft")
                    expect(cards).to_have_count(12)
                    expect(auto).to_have_attribute("aria-pressed","false")
                auto.click()
                page.clock.fast_forward(30050)
                expect(cards).to_have_count(2)
                publish(12,page)
                expect(panel).to_have_attribute("data-page","0")
                expect(cards).to_have_count(12)
                expect(controls).to_be_hidden()
                publish(13,page)
                expect(auto).to_have_attribute("aria-pressed","false")
            assert not devices.monitor.requests
    print("NOC 0/1/12/13/14, deduplication, manual and auto page turns, and live shrink verified")


if __name__=="__main__":
    main()
