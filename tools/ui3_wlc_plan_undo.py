"""Synthetic browser acceptance of WLC planned-maintenance undo."""
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch

from playwright.sync_api import expect, sync_playwright

from awqm.worker import ControllerWorker
from tools.browser_device_validation import server
from tools.browser_validation import fixture_spki, login
from tools.ui3_incident_rf_filters import service_fixture
from tools.ui3_wlc_scope_tabs import synthetic_view


def open_wlc(page):
    from tools.ui3_routes import open_settings_category
    open_settings_category(page,"모니터링")
    advanced=page.locator("#settings-device-collection-advanced > summary")
    if advanced.count(): advanced.click()
    page.locator("#v15-per-wlc-select").select_option("WLC-1")
    expect(page.locator("#v15-wlc-collection-settings")).to_be_visible()


def verify(page, remaining):
    open_wlc(page)
    page.locator('#v15-wlc-collection-settings [data-plan-mode="1h"]').click()
    undo=page.get_by_role("button",name="WLC 계획 점검 실행 취소")
    expect(undo).to_be_visible()
    assert 3595 <= remaining() <= 3600
    page.locator('#v15-wlc-collection-settings [data-plan-mode="off"]').click()
    expect(undo).to_be_visible()
    assert remaining()==0
    undo.click()
    expect(page.locator("#notice")).to_contain_text("WLC 계획 점검을 이전 상태로")
    assert 3590 <= remaining() <= 3600
    expect(undo).to_have_count(0)


def main():
    with TemporaryDirectory() as tmp, sync_playwright() as pw:
        root=Path(tmp)
        view=synthetic_view(root/"records")
        with server(root/"desktop") as (base,token,devices), pw.chromium.launch() as b:
            devices.profiles.configure_shared("fixture","fixture-only",False,["192.0.2.1","192.0.2.2"])
            profile=devices.profiles.list()[0]
            with devices.profiles._database() as db:
                db.execute("INSERT INTO ssh_host_keys(host,port,fingerprint) VALUES(?,22,?)",
                           (profile.host,"fixture-key"))
            # The shared fixture monitor intentionally stubs collection. Keep
            # its request recorder but route display-only planning to the real model.
            from awqm.device_monitor import DeviceMonitor
            planner=DeviceMonitor(lambda *_args: None)
            devices.monitor.set_planned_maintenance=planner.set_planned_maintenance
            devices.monitor.undo_planned_maintenance=planner.undo_planned_maintenance
            devices.monitor.planned_maintenance_remaining=planner.planned_maintenance_remaining
            with patch.object(devices.operations.diagnostics,"view",return_value=view):
                page=b.new_page(viewport={"width":1366,"height":768})
                page.goto(base+"#settings="+token)
                verify(page,lambda:planner.planned_maintenance_remaining(profile))
            assert not devices.monitor.requests
        targets=[SimpleNamespace(id="WLC-1",ip="192.0.2.1"),SimpleNamespace(id="WLC-2",ip="192.0.2.2")]
        workers={t.id:ControllerWorker(t.id,lambda:None) for t in targets}
        with service_fixture(root/"service",view,service_targets=targets,workers=workers) as (base,cert), pw.chromium.launch(
                args=["--ignore-certificate-errors-spki-list="+fixture_spki(cert)]) as b:
            admin=b.new_page()
            login(admin,base,"admin")
            verify(admin,workers["WLC-1"].planned_maintenance_remaining)
            operator=b.new_page()
            login(operator,base,"operator")
            open_wlc(operator)
            expect(operator.locator("#v15-wlc-collection-settings [data-plan-mode]")).to_have_count(0)
            assert workers["WLC-2"].planned_maintenance_remaining()==0
        print("WLC planned maintenance undo: Desktop, TLS admin, read-only operator PASS")


if __name__=="__main__":
    main()
