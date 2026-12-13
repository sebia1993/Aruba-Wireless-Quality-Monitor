"""Read-only quick navigation and response scoping in local synthetic browser."""
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from types import SimpleNamespace
from urllib.parse import parse_qs, urlsplit

from playwright.sync_api import expect, sync_playwright

from tools.browser_device_validation import server
from tools.browser_validation import fixture_spki, login
from tools.ui3_incident_rf_filters import sample_view, service_fixture
from tools.ui3_overview_history_lazy import path_of


def scoped_query(req):
    url=urlsplit(req.url)
    if url.path=="/api/desktop/analysis" and req.method=="POST":
        body=req.post_data_json
        url=urlsplit(body.get("source","") if isinstance(body,dict) else "")
    return parse_qs(url.query) if url.path=="/api/observations/aps" else {}


def check(page, *, desktop):
    page.set_default_timeout(6000)
    workspace=page.locator("#workspace")
    expect(page.locator("#global-query")).to_be_visible()
    q=page.locator("#global-query")
    q.focus()
    page.keyboard.press("Control+k")
    form=page.get_by_role("dialog",name="빠른 이동")
    expect(form).to_have_count(0)
    scope=page.locator("#wlc-quick-scope")
    wlc=scope.get_by_role("button",name="WLC-1",exact=False)
    wlc.click()
    expect(wlc).to_have_attribute("aria-pressed","true")
    workspace.focus()
    observed=[]
    page.on("request",lambda req: observed.append(path_of(req)))
    page.keyboard.press("Control+k" if desktop else "Meta+k")
    expect(form).to_be_visible()
    expect(form.get_by_role("searchbox")).to_be_focused()
    assert "/api/observations/aps" not in observed
    find=form.get_by_role("searchbox")
    find.fill("DEMO-RF")
    area=form.get_by_role("button",name="구역 DEMO-RF · WLC-1")
    expect(area).to_be_visible()
    with page.expect_request(lambda req: "chip" in scoped_query(req) and scoped_query(req).get("controller")==["WLC-1"]):
        area.click()
    expect(page.locator("#obs-hub-query")).to_have_value("DEMO-RF")
    workspace.focus()
    page.keyboard.press("Control+k")
    find.fill("WLC-1")
    expect(form.get_by_role("button",name="WLC WLC-1",exact=False)).to_be_visible()
    held=[]
    def hold_one(route):
        if scoped_query(route.request).get("q")==["DEMO-RF-1"]:
            held.append(route)
        else:route.continue_()
    pattern="**/api/**"
    page.route(pattern,hold_one)
    with page.expect_request(lambda req:scoped_query(req).get("q")==["DEMO-RF-1"]):
        find.fill("DEMO-RF-1")
    find.fill("west-fixture" if desktop else "DEMO-RF-2")
    target=form.get_by_role("button",name="AP DEMO-RF-2",exact=False)
    expect(target).to_be_visible()
    assert len(held)==1
    with page.expect_response(lambda r:scoped_query(r.request).get("q")==["DEMO-RF-1"]):
        held.pop().continue_()
    expect(form.get_by_role("button",name="AP DEMO-RF-1",exact=False)).to_have_count(0)
    page.unroute(pattern,hold_one)
    page.keyboard.press("ArrowDown")
    expect(target).to_be_focused()
    page.keyboard.press("Enter")
    expect(form).to_have_count(0)
    expect(page.locator("#detail")).to_be_visible()
    expect(page.locator("#detailBody")).to_contain_text("DEMO-RF-2")
    page.keyboard.press("Escape")
    expect(workspace).to_be_focused()
    page.keyboard.press("Control+k")
    find.fill("설정")
    settings=form.get_by_role("button",name="화면 설정",exact=True)
    expect(settings).to_be_visible()
    settings.click()
    expect(page.get_by_label("화면 테마",exact=True)).to_be_visible()


def main():
    with TemporaryDirectory() as tmp, sync_playwright() as pw:
        root=Path(tmp)
        view=sample_view(root/"records")
        with server(root/"desktop") as (url,token,devices), pw.chromium.launch() as br:
            devices.profiles.configure_shared("fixture","fixture-only",False,["192.0.2.91"])
            d=devices.operations
            d.focus.set_location(d.interests.ap_fingerprint("fixture:02:00:00:00:00:02"),"west-fixture")
            with patch.object(d.diagnostics,"view",return_value=view):
                page=br.new_page(viewport={"width":390,"height":850})
                page.goto(url+"#settings="+token)
                check(page,desktop=True)
            assert not devices.monitor.requests
            print("Desktop AP alias, area and safe navigation PASS",br.version,flush=True)
        with service_fixture(root/"service",view,service_targets=[SimpleNamespace(id="WLC-1")]) as (url,cert), pw.chromium.launch(args=[
            "--ignore-certificate-errors-spki-list="+fixture_spki(cert)
        ]) as br:
            page=br.new_page(viewport={"width":1200,"height":850})
            login(page,url,"operator")
            check(page,desktop=False)
            print("Authenticated Service palette PASS",br.version,flush=True)


if __name__=="__main__":
    main()
