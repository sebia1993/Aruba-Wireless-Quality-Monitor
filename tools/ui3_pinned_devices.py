"""Read-only dedicated view for AP stars and session WLC stars."""
from tools.ui3_routes import open_interest, open_wlc_card
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch

from playwright.sync_api import expect, sync_playwright

from awqm.user_interests import UserInterests
from tools.browser_device_validation import server
from tools.browser_validation import fixture_spki, login
from tools.ui3_incident_rf_filters import sample_view, service_fixture
from tools.ui3_operator_pins import add_from_list


def check(page):
    page.set_default_timeout(6500)
    add_from_list(page)
    pin = open_wlc_card(page).locator(".operator-wlc-pin")
    expect(pin).to_have_attribute("aria-pressed", "false")
    pin.click()
    expect(pin).to_have_attribute("aria-pressed", "true")
    page.keyboard.press("Escape")
    open_interest(page, pinned=True)
    panel=page.get_by_role("region",name="내 관심 장비")
    expect(panel.get_by_role("heading",name="고정 WLC")).to_be_visible()
    expect(panel.get_by_role("heading",name="고정 물리 AP")).to_be_visible()
    expect(panel.get_by_role("button",name="WLC-1",exact=True)).to_be_visible()
    expect(panel.get_by_role("button",name="DEMO-RF-1",exact=True)).to_be_visible()
    expect(panel.get_by_text("DEMO-RF-2",exact=True)).to_have_count(0)
    panel.get_by_role("button",name="DEMO-RF-1",exact=True).click()
    expect(page.locator("#detailBody")).to_contain_text("동일 물리 AP의 Radio")
    page.keyboard.press("Escape")
    expect(panel.get_by_role("button",name="DEMO-RF-1",exact=True)).to_be_focused()
    scope=page.locator("#global-wlc")
    scope.select_option("WLC-2")
    expect(panel.get_by_text("선택 WLC에서 확인된 고정 AP가 없습니다.")).to_be_visible()
    expect(panel.get_by_role("button",name="DEMO-RF-1",exact=True)).to_have_count(0)
    scope.select_option("")
    expect(panel.get_by_role("button",name="DEMO-RF-1",exact=True)).to_be_visible()


def main():
    with TemporaryDirectory() as tmp, sync_playwright() as pw:
        root=Path(tmp)
        view=sample_view(root/"records")
        # Prove scope using fresh matching anchors, not the base RF fixture's
        # deliberately retained publication rows.
        current=[(view.index[r["id"]],r["observed_at"]) for r in view.rows
                 if r["observed_at"]==view.clock()]
        view.publish({"coherent_controllers":1,"expected_controllers":1},current)

        with server(root/"desktop") as (base,token,devices), pw.chromium.launch() as br:
            devices.profiles.configure_shared("fixture","fixture-only",False,["192.0.2.1","192.0.2.2"])
            with patch.object(devices.operations.diagnostics,"view",return_value=view):
                page=br.new_page(viewport={"width":390,"height":850})
                page.goto(base+"#settings="+token)
                check(page)
            assert not devices.monitor.requests
            print("Desktop pinned device view PASS",br.version,flush=True)
        interests=UserInterests(root/"interests.db")
        targets=[SimpleNamespace(id="WLC-1"),SimpleNamespace(id="WLC-2")]
        with service_fixture(root/"service",view,interests=interests,service_targets=targets) as (url,cert), pw.chromium.launch(args=[
            "--ignore-certificate-errors-spki-list="+fixture_spki(cert)]) as br:
            operator=br.new_page(viewport={"width":1200,"height":850})
            login(operator,url,"operator")
            check(operator)
            admin=br.new_page()
            login(admin,url,"admin")
            open_interest(admin, pinned=True)
            own=admin.get_by_role("region",name="내 관심 장비")
            expect(own.get_by_text("등록한 AP가 없습니다.")).to_be_visible()
            expect(own.get_by_text("DEMO-RF-1")).to_have_count(0)
            print("Authenticated Service per-account pin isolation PASS",br.version,flush=True)


if __name__=="__main__":
    main()
