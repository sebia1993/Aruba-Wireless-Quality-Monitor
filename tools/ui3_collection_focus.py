"""Native desktop web focus action using synthetic registers and existing session."""
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace

from playwright.sync_api import expect, sync_playwright

from tools.ui2_local_scale import local_server


def verify():
    with TemporaryDirectory() as tmp, local_server(Path(tmp)/"profile") as (web,wires,url,token):
        web.operations.diagnostics._usage=lambda _:SimpleNamespace(total=500*2**30,free=100*2**30)
        # Keep this fixture eligible during weekends as well as business hours.
        web.monitor.configure_collection_policy(replace(web.collection_policy,differentiated=False))
        p=web.profiles.list()[0]
        with sync_playwright() as pw:
            browser=pw.chromium.launch()
            try:
                page=browser.new_page()
                errors=[]
                page.on("pageerror",lambda err:errors.append(str(err)))
                page.goto(url+"/#settings="+token)
                page.locator("#nav [data-view=settings]").click()
                page.locator("#slot").select_option(p.id)
                page.locator("#settings-device-overview").click()
                expect(page.locator("#collection-slot")).to_have_value(p.id)
                button=page.locator("#collection-focus")
                status=page.locator("#collection-focus-status")
                expect(button).to_be_disabled()
                web.monitor.start(p,"fixture")
                expect(button).to_be_enabled(timeout=16000)
                button.click()
                expect(button).to_have_text("선택 WLC 집중 관찰 종료")
                expect(status).to_contain_text("CPU·Radio 집중 관찰 중")
                page.locator("#collection-slot").select_option("WLC-2")
                expect(button).to_be_disabled()
                page.locator("#collection-slot").select_option(p.id)
                button.click()
                expect(button).to_have_text("선택 WLC 15분 집중 관찰")
                assert not web.monitor.state(p.id)["collection_focus"]["active"]
                assert len(wires)==1,len(wires)
                assert not errors,errors
            finally:
                browser.close()
    print("PASS: WLC focus visible only for eligible owned session; start/end without new SSH")


if __name__=="__main__":
    verify()
