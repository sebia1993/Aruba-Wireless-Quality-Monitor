"""Verify actual AP retention settings preview/save on synthetic records; never run cleanup."""
import os
import json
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
    shortcuts=page.get_by_role("navigation", name="설정 바로가기")
    if shortcuts.count():
        shortcuts.get_by_role("button", name="장비 관리", exact=True).click()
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


def exercise_paired(page, store, devices):
    panel=page.locator("#availability-retention")
    receipt=page.get_by_role("status",name="보관 정책 저장 결과")
    choices=page.locator("#raw-history-options")
    save_radio=page.locator("#save-raw-history-days")
    cancel_radio=page.locator("#cancel-raw-history-days")
    save_ap=panel.get_by_role("button",name="AP 보관 정책 저장")
    preview_ap=panel.get_by_role("button",name="정리 미리보기")
    history=panel.get_by_label("장애 이력 보존일")
    reason=panel.get_by_label("변경 사유")
    ap=store.stability
    writes=[]
    def requests(req):
        if req.method!="POST" or not req.post_data or not req.url.endswith(("/api/desktop/devices","/api/desktop/analysis")):
            return
        data=json.loads(req.post_data)
        if data.get("action")=="raw_history_days":
            writes.append(data["action"])
        elif data.get("source")=="/api/ap-availability" and data.get("fields",{}).get("payload"):
            if json.loads(data["fields"]["payload"]).get("action")=="settings":
                writes.append("settings")
    page.on("request",requests)
    history.fill("59")
    reason.fill("synthetic paired retention only")
    preview_ap.click()
    expect(panel.get_by_role("status")).to_contain_text("미리보기 완료")
    fourteen=choices.get_by_role("button",name="14일",exact=True)
    fourteen.press("Enter")
    expect(fourteen).to_have_attribute("aria-pressed","true")
    assert devices.raw_history_choice.get() is None and not writes
    cancel_radio.press("Enter")
    original=choices.get_by_role("button",name="기존 정책 유지",exact=True)
    expect(original).to_have_attribute("aria-pressed","true")
    expect(original).to_be_focused()
    expect(save_radio).to_be_disabled()
    expect(cancel_radio).to_be_disabled()
    assert devices.raw_history_choice.get() is None and not writes
    fourteen.press("Space")
    save_radio.click()
    expect(receipt).to_contain_text("Radio 원시 이력 — 저장 확인 · 다시 저장할 필요 없음")
    assert devices.raw_history_choice.get()==14
    with ap.write() as tx:
        tx.add("events","paired-late-candidate",{"at":NOW-70*DAY,"kind":"synthetic"})
    save_ap.click()
    expect(receipt).to_contain_text("AP 장애 데이터 — 기존 값 유지 확인 · 이 항목만 다시 시도")
    expect(receipt).to_contain_text("Radio 원시 이력 — 저장 확인 · 다시 저장할 필요 없음")
    expect(save_radio).to_be_disabled()
    with ap.read() as tx:
        assert tx.settings()["history_days"]==60
    save_ap.click()
    expect(panel.get_by_role("status")).to_contain_text("미리보기가 필요")
    assert writes==["raw_history_days","settings"]
    preview_ap.click()
    expect(panel.get_by_role("status")).to_contain_text("미리보기 완료")
    save_ap.click()
    expect(receipt).to_contain_text("AP 장애 데이터 — 저장 확인 · 다시 저장할 필요 없음")
    assert writes==["raw_history_days","settings","settings"]
    with ap.read() as tx:
        assert tx.settings()["history_days"]==59

    choices.get_by_role("button",name="30일",exact=True).click()
    with patch.object(devices.raw_history_choice,"set",side_effect=ValueError("synthetic Radio save failed")):
        save_radio.click()
        expect(receipt).to_contain_text("Radio 원시 이력 — 기존 값 유지 확인 · 이 항목만 다시 시도")
    expect(receipt).to_contain_text("AP 장애 데이터 — 저장 확인 · 다시 저장할 필요 없음")
    assert devices.raw_history_choice.get()==14
    save_radio.click()
    expect(receipt).to_contain_text("Radio 원시 이력 — 저장 확인 · 다시 저장할 필요 없음")
    assert devices.raw_history_choice.get()==30
    assert writes==["raw_history_days","settings","settings","raw_history_days","raw_history_days"]
    with ap.read() as tx:
        assert tx.settings()["history_days"]==59
        assert tx.get("events","paired-late-candidate") and tx.get("events","fixture-held")
    # The backend commits, but the response never reaches the browser. The
    # local receipt must not invite a repeated save on an unknown outcome.
    history.fill("58")
    preview_ap.click()
    expect(panel.get_by_role("status")).to_contain_text("미리보기 완료")
    lost=[]
    def drop_committed_response(route):
        data=json.loads(route.request.post_data or "{}")
        fields=data.get("fields",{})
        if data.get("source")=="/api/ap-availability" and fields.get("payload") and json.loads(fields["payload"]).get("action")=="settings":
            response=route.fetch()
            lost.append(response.status)
            route.abort()
        else:
            route.continue_()
    page.route("**/api/desktop/analysis",drop_committed_response)
    save_ap.click()
    expect(receipt).to_contain_text("AP 장애 데이터 — 저장 미확인 · 새로고침 후 이 항목만 다시 확인")
    expect(receipt).to_contain_text("Radio 원시 이력 — 저장 확인 · 다시 저장할 필요 없음")
    expect(save_ap).to_be_disabled()
    assert lost==[200]
    assert writes[-2:]==["raw_history_days","settings"] and len(writes)==6
    with ap.read() as tx:
        assert tx.settings()["history_days"]==58
        assert tx.get("events","paired-late-candidate") and tx.get("events","fixture-held")
    page.unroute("**/api/desktop/analysis",drop_committed_response)
    page.remove_listener("request",requests)


def main():
    exe=os.environ.get("AWQM_TEST_CHROMIUM")
    with TemporaryDirectory() as tmp, sync_playwright() as pw:
        root=Path(tmp)
        with Store(root/"deskstore") as store, server(root/"desktop") as (url,key,devices), pw.chromium.launch(executable_path=exe) as browser:
            d=devices.operations.diagnostics
            view=DiagnosticView(store,lambda:NOW)
            fixture=SimpleNamespace(engine=SimpleNamespace(store=store,workers={}),
                                    maintenance=SimpleNamespace(maintenance=SimpleNamespace(hold_reason=None)))
            with patch.object(d,"view",return_value=view), patch.object(d,"_runtime",fixture), patch.object(d,"check_ready",return_value=None):
                page=browser.new_page()
                page.goto(url+"#settings="+key)
                retention(page)
                advanced=page.locator("#desktop-storage-advanced")
                expect(advanced).to_have_js_property("open",False)
                expect(page.locator("#raw-history-options")).to_be_visible()
                expect(page.locator("#storage-policy")).to_be_hidden()
                advanced.locator("summary").press("Enter")
                expect(page.locator("#storage-policy")).to_be_visible()
                advanced.locator("summary").press("Enter")
                expect(page.locator("#storage-policy")).to_be_hidden()
                page.locator('[data-settings-tab="devices"]').click()
                exercise(page,store)
                exercise_paired(page,store,devices)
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
    print("Retention moved to Data: Desktop/HTTPS preview expiry, changed candidates, backup failure, no-delete save, independent flags, paired scoped retries, committed response loss and operator read-only verified")


if __name__=="__main__":
    main()
