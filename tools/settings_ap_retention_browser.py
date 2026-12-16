"""Verify actual AP retention settings preview/save on synthetic records; never run cleanup."""
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch

from playwright.sync_api import expect, sync_playwright

from awqm.diagnostic_view import DiagnosticView
from awqm.storage import Store
from tools.browser_device_validation import server
from tools.browser_validation import fixture_spki, login
from tools.ui3_incident_rf_filters import service_fixture

NOW=1800000000
DAY=86400


def retention(page):
    page.set_default_timeout(7000)
    page.locator('#nav [data-view="settings"]').click()
    page.locator('[data-settings-tab="data"]').click()
    panel=page.locator("#availability-retention")
    expect(panel).to_be_visible()
    return panel


def changes(panel):
    panel.get_by_label("장애 이력 보존일").fill("60")
    panel.get_by_label("상세 진단 보존일").fill("14")
    panel.get_by_label("변경 사유").fill("synthetic retention only")


def exercise(page, store):
    policy=store.stability
    with policy.write() as tx:
        tx.add("events","fixture-candidate",{"at":NOW-75*DAY,"kind":"synthetic"})
        tx.add("events","fixture-held",{"at":NOW-75*DAY,"kind":"synthetic","hold":True})
    panel=retention(page)
    expect(panel.get_by_label("장애 이력 보존일")).to_have_value("90")
    expect(panel.get_by_label("상세 진단 보존일")).to_have_value("30")
    expect(panel.get_by_label("장애 데이터 자동 정리")).not_to_be_checked()
    expect(page.locator("#availability-settings")).to_have_count(0)
    save=panel.get_by_role("button",name="AP 보관 정책 저장")
    preview=panel.get_by_role("button",name="정리 미리보기")
    status=panel.get_by_role("status")
    changes(panel)
    expect(panel).to_contain_text("90일 → 60일")
    expect(panel).to_contain_text("30일 → 14일")
    save.click()
    expect(status).to_contain_text("자동 정리가 꺼져 있어도")
    with policy.read() as tx:
        assert tx.settings()["history_days"]==90 and tx.settings()["evidence_days"]==30
    preview.click()
    expect(status).to_contain_text("미리보기 완료")
    expect(panel).to_contain_text("후보 1건")
    expect(panel).to_contain_text("보호 1건")
    page.evaluate("Object.defineProperty(performance,'now',{configurable:true,value:()=>Number.MAX_SAFE_INTEGER})")
    save.click()
    expect(status).to_contain_text("미리보기 유효 시간이 지났습니다")
    page.evaluate("delete performance.now")
    preview.click()
    expect(status).to_contain_text("미리보기 완료")
    with policy.write() as tx:
        tx.add("events","fixture-new-candidate",{"at":NOW-73*DAY,"kind":"synthetic"})
    save.click()
    expect(status).to_contain_text("저장을 확인하지 못했습니다")
    with policy.read() as tx:
        assert tx.settings()["history_days"]==90 and tx.settings()["evidence_days"]==30
    preview.click()
    expect(status).to_contain_text("미리보기 완료")
    expect(panel).to_contain_text("후보 2건")
    save.click()
    expect(status).to_contain_text("AP 보관 정책 저장 확인")
    with policy.read() as tx:
        saved=tx.settings()
        assert (saved["history_days"],saved["evidence_days"],saved["retention"])==(60,14,False)
        assert (saved["enabled"],saved["shadow"],saved["deep"],saved["auto"],saved["tray"],saved["scopes"])==(False,True,False,False,False,[])
        assert all(tx.get("events",key) for key in ("fixture-candidate","fixture-held","fixture-new-candidate"))
    page.reload()
    panel=retention(page)
    expect(panel.get_by_label("장애 이력 보존일")).to_have_value("60")
    expect(panel.get_by_label("상세 진단 보존일")).to_have_value("14")
    panel.get_by_label("장애 데이터 자동 정리").check()
    panel.get_by_label("변경 사유").fill("synthetic backup failure only")
    panel.get_by_role("button",name="정리 미리보기").click()
    expect(panel.get_by_role("status")).to_contain_text("미리보기 완료")
    with patch.object(policy,"backup",side_effect=RuntimeError("synthetic backup failure")) as backup:
        panel.get_by_role("button",name="AP 보관 정책 저장").click()
        expect(panel.get_by_role("status")).to_contain_text("저장을 확인하지 못했습니다")
        assert backup.call_count==1
    with policy.read() as tx:
        assert tx.settings()==saved
        assert all(tx.get("events",key) for key in ("fixture-candidate","fixture-held","fixture-new-candidate"))


def main():
    exe=os.environ.get("AWQM_TEST_CHROMIUM")
    with TemporaryDirectory() as tmp, sync_playwright() as pw:
        root=Path(tmp)
        with Store(root/"deskstore") as store, server(root/"desktop") as (url,key,devices), pw.chromium.launch(executable_path=exe) as browser:
            d=devices.operations.diagnostics
            view=DiagnosticView(store,lambda:NOW)
            fixture=SimpleNamespace(engine=SimpleNamespace(store=store))
            with patch.object(d,"view",return_value=view), patch.object(d,"_runtime",fixture), patch.object(d,"check_ready",return_value=None):
                page=browser.new_page()
                page.goto(url+"#settings="+key)
                exercise(page,store)
                assert not devices.monitor.requests
        with Store(root/"svcstate"/"data") as store:
            with service_fixture(root/"https",DiagnosticView(store,lambda:NOW)) as (url,cert), pw.chromium.launch(
                    executable_path=exe,args=["--ignore-certificate-errors-spki-list="+fixture_spki(cert)]) as browser:
                page=browser.new_page()
                login(page,url,"admin")
                exercise(page,store)
                viewer=browser.new_page()
                login(viewer,url,"operator")
                panel=retention(viewer)
                expect(panel.get_by_label("상세 진단 보존일")).to_have_value("14")
                expect(panel.get_by_label("상세 진단 보존일")).to_be_disabled()
                expect(panel.get_by_role("button",name="AP 보관 정책 저장")).to_have_count(0)
    print("Retention moved to Data: Desktop/HTTPS preview expiry, changed candidates, backup failure, no-delete save, independent flag preservation and operator read-only verified")


if __name__=="__main__":
    main()
