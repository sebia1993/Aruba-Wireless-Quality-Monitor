"""Actual ordinary Desktop/HTTPS cadence reads, saved-state confirmation, partial failure."""
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from urllib.parse import urlsplit

from playwright.sync_api import expect, sync_playwright

from awqm.collection_policy import CollectionPolicy, policy_summary, read_saved_collection_policy, save_collection_policy
from awqm.diagnostic_view import DiagnosticView
from awqm.storage import Store
from tools.browser_device_validation import server
from tools.browser_validation import fixture_spki, login
from tools.ui3_incident_rf_filters import service_fixture


def panel(page):
    page.set_default_timeout(7000)
    page.locator('#nav [data-view="settings"]').click()
    if urlsplit(page.url).scheme == "https":
        # Service retains its legacy settings hub and existing privileges.
        page.get_by_role("navigation", name="설정 바로가기").get_by_role(
            "button", name="장비 관리", exact=True).click()
        name = "수집 관리"
    else:
        # The local Desktop fixture must not fall back to the previous hub.
        expect(page.get_by_role("navigation", name="설정 바로가기")).to_have_count(0)
        name = "수집 및 알림"
    page.get_by_role("tablist", name="환경 설정 분류").get_by_role(
        "tab", name=name, exact=True).click()
    value=page.locator("#v15-collection-policy-panel")
    expect(value).to_be_visible()
    manual=value.locator("#settings-manual-cadence")
    if not manual.evaluate("element => element.open"):
        manual.locator(":scope > summary").click()
    return value


def main():
    chrome=os.environ.get("AWQM_TEST_CHROMIUM")
    with TemporaryDirectory() as tmp, sync_playwright() as pw:
        root=Path(tmp)
        with server(root/"desktop") as (url,key,devices), pw.chromium.launch(executable_path=chrome) as browser:
            devices.dispatch({"action":"collection_policy","policy":{
                "business_interval":60,"offhours_interval":120,"differentiated":True,"cadence_profile":"safe"}})
            with patch.object(devices,"collection_cadence",return_value={"base_seconds":60,"effective_seconds":120,"active":True}):
                page=browser.new_page()
                page.goto(url+"#settings="+key)
                section=panel(page)
                note=section.get_by_role("status")
                expect(note).to_contain_text("예상 기본 주기 120초")
                expect(note).to_contain_text("수집기 적용은 확인되지 않았습니다.")
                expect(note).not_to_contain_text("현재 적용:")
                section.get_by_label("업무 주기",exact=True).select_option("120")
                section.get_by_label("비업무 주기",exact=True).select_option("180")
                section.get_by_role("button",name="수집 정책 저장").click()
                expect(note).to_contain_text("수집 정책 저장 확인")
                saved=read_saved_collection_policy(devices.profiles.root)
                assert saved.business_interval==120 and saved.cadence_profile=="safe"
                assert devices.profiles.collection_preference_rows()==(120,1)
                section.get_by_label("업무 주기",exact=True).select_option("180")
                section.get_by_label("비업무 주기",exact=True).select_option("300")
                with patch.object(devices.profiles,"set_poll_interval",side_effect=OSError("synthetic partial write")):
                    section.get_by_role("button",name="수집 정책 저장").click()
                    expect(note).to_contain_text("Desktop 설정 저장소와 값이 다릅니다")
                assert read_saved_collection_policy(devices.profiles.root).business_interval==180
                assert devices.profiles.collection_preference_rows()==(120,1)
                expect(note).not_to_contain_text("수집 정책 저장 확인")
                page.reload()
                section=panel(page)
                note=section.get_by_role("status")
                expect(note).to_contain_text("일부 저장 상태만 확인")
                section.get_by_label("업무 주기",exact=True).select_option("120")
                external=save_collection_policy(devices.profiles.root,CollectionPolicy(business_interval=60,
                    offhours_interval=300,cadence_profile="safe"))
                section.get_by_role("button",name="수집 정책 저장").click()
                expect(note).to_contain_text("다른 화면에서 수집 정책이 바뀌었습니다")
                assert read_saved_collection_policy(devices.profiles.root)==external
                assert not devices.monitor.requests
        service_root=root/"svcstate"
        save_collection_policy(service_root,CollectionPolicy(cadence_profile="safe"))
        with Store(service_root/"data",mode="diagnostic") as store:
            view=DiagnosticView(store,lambda:1797422400)
            from datetime import datetime
            offhours=int(datetime.fromisoformat("2026-12-14T02:00:00+09:00").timestamp())
            with service_fixture(root/"https",view) as (url,cert), pw.chromium.launch(
                    executable_path=chrome,args=["--ignore-certificate-errors-spki-list="+fixture_spki(cert)]) as browser:
                with patch("awqm.collection_policy.policy_summary",side_effect=lambda _,policy:policy_summary(offhours,policy)):
                    page=browser.new_page()
                    login(page,url,"admin")
                    section=panel(page)
                    note=section.get_by_role("status")
                    expect(note).to_contain_text("예상 기본 주기 120초")
                    section.get_by_label("비업무 주기",exact=True).select_option("180")
                    section.get_by_role("button",name="수집 정책 저장").click()
                    expect(note).to_contain_text("수집 정책 저장 확인")
                    expect(note).to_contain_text("예상 기본 주기 180초")
                    expect(note).to_contain_text("수집기 적용은 확인되지 않았습니다.")
                    saved=read_saved_collection_policy(service_root)
                    assert saved.offhours_interval==180 and saved.cadence_profile=="safe"
                    viewer=browser.new_page()
                    login(viewer,url,"operator")
                    other=panel(viewer)
                    expect(other.get_by_role("status")).to_contain_text("예상 기본 주기 180초")
                    expect(other.get_by_role("button",name="수집 정책 저장")).to_be_disabled()
    print("Ordinary policy cadence/confirmed readback, Desktop partial write, and real HTTPS account scope verified")


if __name__=="__main__":
    main()
