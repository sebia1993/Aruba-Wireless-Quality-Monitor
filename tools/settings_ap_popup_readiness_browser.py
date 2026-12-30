"""Global notification preferences must not resurrect the old AP popup path."""
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from playwright.sync_api import expect, sync_playwright

from awqm.diagnostic_view import DiagnosticView
from awqm.storage import Store
from tools.browser_device_validation import server
from tools.browser_validation import fixture_spki, login
from tools.ui3_routes import open_settings_category
from tools.ui3_incident_rf_filters import service_fixture


def check(page):
    open_settings_category(page,"감시 및 알림")
    expect(page.locator("#alerts-enabled")).to_be_visible()
    expect(page.locator("#ap-popup-readiness,#ap-watch-conditions,#settings-watch-link")).to_have_count(0)
    expect(page.locator("#alerts-settings")).to_contain_text("정기 수집 후 AP 상태")
    expect(page.locator("body")).not_to_contain_text("AP 장애·복구 팝업")


def main():
    executable = os.environ.get("AWQM_TEST_CHROMIUM")
    with TemporaryDirectory() as tmp, sync_playwright() as pw:
        root=Path(tmp)
        with server(root/"desktop") as (url,key,devices), pw.chromium.launch(executable_path=executable) as browser:
            devices.profiles.configure_shared("fixture","fixture-only",False,["192.0.2.1"])
            profile=devices.profiles.list()[0]
            diagnostics=devices.operations.diagnostics
            responses=diagnostics.status
            with Store(root/"fixture-store", mode="diagnostic") as store:
                view=DiagnosticView(store,lambda:1797422400)
                stability=store.stability
                opts=dict(now=1797422400,actor="synthetic",reason="fixture only")
                scope={"site":"synthetic","scope":"one","controllers":[profile.id],"skew":60,"uptime_verified":True}
                initial=stability.configure({"enabled":True,"shadow":True,"tray":False,"scopes":[scope]},version=0,**opts)
                devices.dispatch({"action":"alerts","enabled":False})
                baseline_collection=(devices.profiles.poll_interval(), devices.profiles.list())
                page=browser.new_page()
                with patch.object(diagnostics,"view",return_value=view), patch.object(
                        diagnostics,"status",side_effect=lambda:{**responses(),"writer_active":True}):
                    # Opening the tab may win the race against the initial device read.
                    pending = []
                    def hold_initial_read(route):
                        if route.request.post_data_json.get("action") == "read":
                            pending.append(route)
                        else:
                            route.continue_()
                    page.route("**/api/desktop/devices", hold_initial_read)
                    with page.expect_request(lambda r: r.url.endswith("/api/desktop/devices")
                                             and r.method == "POST" and r.post_data_json.get("action") == "read"):
                        page.goto(url+"#settings="+key)
                        check(page)
                    draft=page.locator("#alerts-save-state")
                    change=page.get_by_role("checkbox",name="AWQM 전체 알림",exact=True)
                    save=page.locator("#save-alerts")
                    cancel=page.locator("#cancel-alerts")
                    expect(cancel).to_be_disabled()
                    expect(save).to_be_disabled()
                    expect(change).to_be_disabled()
                    assert pending, "The initial device read must still be in flight"
                    for route in pending:
                        route.continue_()
                    page.unroute("**/api/desktop/devices", hold_initial_read)
                    expect(change).to_be_enabled()
                    expect(change).not_to_be_checked()
                    change.check()
                    expect(draft).to_contain_text("저장하지 않은 변경")
                    with patch.object(devices.profiles,"set_alerts_enabled",side_effect=OSError("synthetic write")):
                        save.click()
                        expect(draft).to_contain_text("저장 확인 불가")
                        expect(change).to_be_checked()
                        assert not devices.profiles.alerts_enabled()
                        assert (devices.profiles.poll_interval(),devices.profiles.list())==baseline_collection
                        with stability.read() as tx:
                            assert tx.settings()==initial and not tx.rows("notifications")
                        assert not devices.monitor.requests
                    cancel.click()
                    expect(change).not_to_be_checked()
                    expect(draft).to_contain_text("변경 취소")
                    expect(save).to_be_disabled()
                    # A successful write may lose its response. Reconcile only
                    # from a subsequent read, never by silently writing again.
                    writes = []
                    block_read = False
                    def lose_confirmation(route):
                        action = route.request.post_data_json.get("action")
                        if action == "alerts":
                            response = route.fetch()
                            assert response.ok and response.json()["ok"]
                            writes.append(route.request.post_data_json["enabled"])
                            route.abort("failed")
                        elif action == "read" and block_read:
                            route.fulfill(status=503, json={"error":"synthetic read failure"})
                        else:
                            route.continue_()
                    page.route("**/api/desktop/devices", lose_confirmation)
                    try:
                        for enabled, label in ((True, "켜짐"), (False, "꺼짐")):
                            change.set_checked(enabled)
                            save.click()
                            expect(draft).to_contain_text("현재 알림 상태를 확인했습니다 · " + label)
                            expect(change).to_be_enabled()
                            expect(change).to_be_checked(checked=enabled)
                            expect(save).to_be_disabled()
                            expect(cancel).to_be_disabled()
                            assert not page.evaluate("window.awqmDesktopDeviceDraft()")
                            assert devices.profiles.alerts_enabled() is enabled
                            expect(page.locator("#notice")).not_to_contain_text("Failed to fetch")
                        block_read = True
                        change.check()
                        save.click()
                        expect(draft).to_contain_text("저장 확인 불가")
                        expect(cancel).to_be_enabled()
                        expect(save).to_be_enabled()
                        assert page.evaluate("window.awqmDesktopDeviceDraft()")
                        block_read = False
                        expect(draft).to_contain_text("현재 알림 상태를 확인했습니다 · 켜짐", timeout=10000)
                        expect(save).to_be_disabled()
                        # Discarding an unconfirmed draft never rolls back a
                        # write at the server. Restore the actual value on read.
                        block_read = True
                        change.uncheck()
                        save.click()
                        expect(cancel).to_be_enabled()
                        cancel.click()
                        expect(draft).to_contain_text("저장 결과를 아직 확인하지 못했습니다")
                        expect(change).to_be_checked()
                        block_read = False
                        expect(draft).to_contain_text("현재 알림 상태를 확인했습니다 · 꺼짐", timeout=10000)
                        expect(change).not_to_be_checked()
                        assert writes == [True, False, True, False]
                    finally:
                        page.unroute("**/api/desktop/devices", lose_confirmation)
                    # Commit succeeds, but the refresh following it fails. Exercise
                    # both directions, including the next change before recovery.
                    reads = []
                    def fail_refresh(route):
                        if route.request.post_data_json.get("action") == "read":
                            reads.append(True)
                            route.fulfill(status=503, json={"error":"synthetic read failure"})
                        else:
                            route.continue_()
                    page.route("**/api/desktop/devices", fail_refresh)
                    try:
                        for enabled in (True, False):
                            change.set_checked(enabled)
                            expect(save).to_be_enabled()
                            reads.clear()
                            save.click()
                            expect(draft).to_contain_text("저장했습니다")
                            expect(change).to_be_enabled()
                            assert reads and devices.profiles.alerts_enabled() is enabled
                            expect(change).to_be_checked(checked=enabled)
                            expect(save).to_be_disabled()
                            expect(cancel).to_be_disabled()
                    finally:
                        page.unroute("**/api/desktop/devices", fail_refresh)
                    change.check()
                    save.click()
                    expect(draft).to_contain_text("저장했습니다")
                    with stability.read() as tx:
                        assert tx.settings()==initial
                        assert not tx.rows("notifications")
                    previous=stability.configure({"shadow":False},version=initial["version"],**opts)
                    page.reload()
                    check(page)
                    expect(change).to_be_enabled()
                    expected=stability.configure({"tray":True},version=previous["version"],**opts)
                    page.reload()
                    check(page)
                    expect(change).to_be_enabled()
                    with stability.read() as tx:
                        assert tx.settings()==expected and not tx.rows("notifications")
                    assert not devices._accept_hang_notice({"kind":"ap_stability"})
                    hang = dict(kind="hang_suspect",expires_at=2**32)
                    assert devices._accept_hang_notice(hang)
                    assert len(devices._hang_notices)==1
                    page.locator("#alerts-enabled").uncheck()
                    page.locator("#save-alerts").click()
                    expect(draft).to_contain_text("저장했습니다")
                    assert devices.profiles.alerts_enabled() is False
                    assert not devices._hang_notices and not devices.poll_alerts()
                    assert not devices._accept_hang_notice(hang)
                    page.reload()
                    check(page)
                    expect(change).to_be_enabled()
                    expect(page.locator("#alerts-enabled")).not_to_be_checked()
                    with stability.read() as tx:
                        assert tx.settings()==expected and not tx.rows("notifications")
                    page.locator("#alerts-enabled").check()
                    page.locator("#save-alerts").click()
                    expect(draft).to_contain_text("저장했습니다")
                    assert not devices.poll_alerts()
                    assert devices._accept_hang_notice(hang)
                    assert devices.poll_alerts()==[hang]
                    with stability.read() as tx:
                        assert tx.settings()==expected and not tx.rows("notifications")
                    assert not devices.monitor.requests
        with Store(root/"svcstate"/"data",mode="diagnostic") as store:
            with service_fixture(root/"https",DiagnosticView(store,lambda:1797422400)) as (url,cert), pw.chromium.launch(
                    executable_path=executable,args=["--ignore-certificate-errors-spki-list="+fixture_spki(cert)]) as browser:
                page=browser.new_page()
                login(page,url,"admin")
                open_settings_category(page,"감시 및 알림")
                expect(page.locator("#ap-popup-readiness")).to_have_count(0)
                expect(page.locator("#alerts-enabled")).to_have_count(0)
                result=page.evaluate("""async () => (await (await fetch("/api/ap-availability?view=popup_readiness",
                    {headers:{"X-AWQM-View":document.body.dataset.sessionView}})).json())""")
                assert result=={"popup_readiness":"service_unsupported"}, result
    print("Global notification drafts, saved preferences, legacy isolation and fresh Hang delivery verified")


if __name__=="__main__":
    main()
