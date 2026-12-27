"""Display saved AP popup gates without mutating consent or emitting a notification."""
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


def check(page, text):
    open_settings_category(page,"감시 및 알림")
    expect(page.locator("#ap-popup-readiness")).to_contain_text(text)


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
                    page.goto(url+"#settings="+key)
                    check(page,"AWQM 전체 알림이 꺼져 있습니다.")
                    draft=page.locator("#alerts-save-state")
                    change=page.get_by_role("checkbox",name="AWQM 전체 알림",exact=True)
                    save=page.locator("#save-alerts")
                    cancel=page.locator("#cancel-alerts")
                    expect(cancel).to_be_disabled()
                    expect(save).to_be_disabled()
                    change.check()
                    expect(draft).to_contain_text("저장하지 않은 변경")
                    expect(page.locator("#ap-popup-readiness")).to_contain_text("AWQM 전체 알림이 꺼져 있습니다.")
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
                    change.check()
                    save.click()
                    expect(draft).to_contain_text("저장했습니다")
                    expect(page.locator("#ap-popup-readiness")).to_contain_text("‘기록만 남기고 팝업 끄기’를 해제하세요.")
                    with stability.read() as tx:
                        assert tx.settings()==initial
                        assert not tx.rows("notifications")
                    previous=stability.configure({"shadow":False},version=initial["version"],**opts)
                    page.reload()
                    check(page,"‘AP 장애·복구 팝업 받기’를 켜세요.")
                    expected=stability.configure({"tray":True},version=previous["version"],**opts)
                    page.reload()
                    check(page,"수신 설정 조건 충족 · 실제 Windows 팝업 표시는 미확인")
                    with stability.read() as tx:
                        assert tx.settings()==expected and not tx.rows("notifications")
                    assert devices._accept_stability_notice("synthetic before global off")
                    assert len(devices._stability_notices)==1
                    page.locator("#alerts-enabled").uncheck()
                    expect(page.locator("#ap-popup-readiness")).to_contain_text("수신 설정 조건 충족")
                    page.locator("#save-alerts").click()
                    expect(page.locator("#ap-popup-readiness")).to_contain_text("AWQM 전체 알림이 꺼져 있습니다.")
                    assert devices.profiles.alerts_enabled() is False
                    assert not devices._stability_notices and not devices.poll_alerts()
                    assert not devices._accept_stability_notice("synthetic during global off")
                    page.reload()
                    check(page,"AWQM 전체 알림이 꺼져 있습니다.")
                    expect(page.locator("#alerts-enabled")).not_to_be_checked()
                    with stability.read() as tx:
                        assert tx.settings()==expected and not tx.rows("notifications")
                    page.locator("#alerts-enabled").check()
                    page.locator("#save-alerts").click()
                    expect(page.locator("#ap-popup-readiness")).to_contain_text("수신 설정 조건 충족")
                    assert not devices.poll_alerts()
                    assert devices._accept_stability_notice("synthetic after global on")
                    assert [item["status"] for item in devices.poll_alerts()]==["synthetic after global on"]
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
    print("AP popup saved Windows/AP consent and silent mode wording verified without runtime or native notification claims")


if __name__=="__main__":
    main()
