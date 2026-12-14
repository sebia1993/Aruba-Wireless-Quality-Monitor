"""Synthetic UI clock verification for opt-in kiosk slides."""
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from playwright.sync_api import expect, sync_playwright

from tools.browser_device_validation import server
from tools.browser_validation import fixture_spki, login
from tools.ui3_incident_rf_filters import sample_view, service_fixture
from tools.ui3_overview_history_lazy import path_of


def check(page, url):
    # Advance only the app's monotonic presentation deadlines while retaining
    # real timers, HTTPS fetches and auth expiry. Running the entire browser
    # clock at once creates synthetic authentication timeouts in Service.
    page.add_init_script("""(() => {
      let tick=0;
      Object.defineProperty(performance,"now",{value:()=>tick});
      window.fixtureAdvanceKiosk=ms=>{tick+=ms;};
    })()""")
    def advance(ms):
        page.evaluate("ms=>window.fixtureAdvanceKiosk(ms)",ms)
        page.wait_for_timeout(1100)  # one actual presentation ticker wake

    page.set_default_timeout(5500)
    requested=[]
    page.on("request",lambda req: requested.append(path_of(req)))
    page.goto(url)
    content=page.locator("#content")
    speed=page.get_by_label("키오스크 화면 순환")
    next_page=page.get_by_role("button",name="다음 키오스크 화면",exact=True)
    expect(speed).to_have_value("0")
    expect(content).to_have_attribute("data-kiosk-slide","risk")
    next_page.click()
    expect(content.get_by_role("heading",name="WLC 수집 현황")).to_be_visible()
    next_page.click()
    expect(content.get_by_role("heading",name="클러스터 RF 요약")).to_be_visible()
    next_page.click()
    expect(content).to_have_attribute("data-kiosk-slide","risk")
    advance(61_000)
    expect(content).to_have_attribute("data-kiosk-slide","risk")
    speed.select_option("30")
    advance(29_000)
    expect(content).to_have_attribute("data-kiosk-slide","risk")
    advance(2_000)
    expect(content).to_have_attribute("data-kiosk-slide","wlc")
    expect(content.get_by_role("heading",name="WLC 수집 현황")).to_be_visible()
    advance(30_000)
    expect(content).to_have_attribute("data-kiosk-slide","rf")
    expect(content.get_by_role("heading",name="클러스터 RF 요약")).to_be_visible()
    next_page.click()
    expect(speed).to_have_value("0")
    expect(content).to_have_attribute("data-kiosk-slide","risk")
    speed.select_option("60")
    advance(59_000)
    expect(content).to_have_attribute("data-kiosk-slide","risk")
    advance(2_000)
    expect(content).to_have_attribute("data-kiosk-slide","wlc")
    page.evaluate("""() => {
        Object.defineProperty(document,'hidden',{configurable:true,value:true});
        document.dispatchEvent(new Event('visibilitychange'));
    }""")
    expect(speed).to_have_value("0")
    advance(62_000)
    expect(content).to_have_attribute("data-kiosk-slide","wlc")
    page.evaluate("""() => { delete document.hidden; document.dispatchEvent(new Event('visibilitychange')); }""")
    expect(speed).to_have_value("0")
    page.reload()
    expect(speed).to_have_value("0")
    expect(content).to_have_attribute("data-kiosk-slide","risk")
    page.get_by_role("button",name="키오스크 나가기",exact=True).click()
    expect(speed).to_be_hidden()
    assert not set(requested)&{"/api/history","/api/rf/rankings","/api/rf/groups","/api/rf/hourly"},requested
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth+1")


def main():
    with TemporaryDirectory() as tmp, sync_playwright() as pw:
        root=Path(tmp)
        view=sample_view(root/"records")
        with server(root/"desktop") as (base,token,devices), pw.chromium.launch() as br:
            with patch.object(devices.operations.diagnostics,"view",return_value=view):
                page=br.new_page(viewport={"width":1200,"height":850})
                check(page,base.rstrip("/")+"/?kiosk=1#settings="+token)
            assert not devices.monitor.requests
            print("Desktop kiosk rotation PASS",br.version,flush=True)
        with service_fixture(root/"service",view) as (url,cert), pw.chromium.launch(args=[
            "--ignore-certificate-errors-spki-list="+fixture_spki(cert)
        ]) as br:
            page=br.new_page(viewport={"width":390,"height":850})
            login(page,url,"operator")
            check(page,url.rstrip("/")+"/?kiosk=1")
            print("Authenticated Service kiosk rotation PASS",br.version,flush=True)


if __name__=="__main__":
    main()
