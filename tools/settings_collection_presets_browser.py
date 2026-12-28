"""Collection preset preview is no-write and persisted values retain hidden/custom settings."""
import os
from datetime import datetime
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory

from playwright.sync_api import expect, sync_playwright

from awqm.collection_policy import CollectionPolicy, active_base_interval, read_saved_collection_policy, save_collection_policy
from awqm.diagnostic_view import DiagnosticView
from awqm.storage import Store
from tools.browser_device_validation import server
from tools.browser_validation import fixture_spki, login
from tools.settings_policy_readback_browser import panel
from tools.ui3_incident_rf_filters import service_fixture


def run(page, root, enable_differentiated):
    section = panel(page)
    persisted = section.locator("[data-cadence-persisted]")
    saved = read_saved_collection_policy(root)
    expect(persisted).to_contain_text("사용자 지정")
    original = saved.to_dict()
    holiday = section.get_by_label("휴무일",exact=True)
    start = section.get_by_label("업무 시작",exact=True)
    stop = section.get_by_label("업무 종료",exact=True)
    active = section.get_by_label("업무 주기",exact=True)
    inactive = section.get_by_label("비업무 주기",exact=True)
    preview = section.locator("[data-cadence-preview]")
    expect(active).to_have_value("75")
    expect(inactive).to_have_value("900")
    expect(section.locator("#quiet-collection")).not_to_be_checked()
    expect(page.locator("#interval, #save-interval, #save-quiet-collection")).to_have_count(0)
    section.get_by_role("button",name="항상 5분",exact=True).click()
    expect(preview).to_contain_text("300초 / 300초")
    preview.get_by_role("button",name="입력에 반영").click()
    expect(active).to_have_value("300")
    expect(inactive).to_have_value("300")
    section.get_by_role("button",name="수집 정책 입력 버리기").click()
    expect(active).to_have_value("75")
    expect(inactive).to_have_value("900")
    expect(section.locator("#quiet-collection")).not_to_be_checked()
    assert read_saved_collection_policy(root).to_dict() == original
    active.fill("601")
    expect(section.get_by_role("button",name="수집 정책 저장")).to_be_disabled()
    active.fill("75")
    inactive.fill("74")
    expect(section.get_by_role("button",name="수집 정책 저장")).to_be_disabled()
    inactive.fill("900")
    holiday.fill("2026-02-30")
    expect(section.get_by_role("button",name="수집 정책 저장")).to_be_disabled()
    holiday.fill("2026-12-25, 2026-12-28")
    section.get_by_role("button",name="표준 (권장)",exact=True).click()
    expect(preview).to_contain_text("60초 / 120초")
    expect(preview).to_contain_text("09:00~18:00 KST")
    expect(preview).to_contain_text("휴무일 2일")
    expect(preview).to_contain_text("시간대별 주기 구분이 꺼져 있어 저장 후 예상 기본 주기는 상시 60초")
    expect(section.get_by_role("button",name="수집 정책 저장")).to_be_disabled()
    expect(active).to_have_value("75")
    assert read_saved_collection_policy(root).to_dict() == original
    preview.get_by_role("button",name="미리보기 취소").click()
    expect(preview).to_be_hidden()
    expect(inactive).to_have_value("900")
    expect(holiday).to_have_value("2026-12-25, 2026-12-28")

    section.get_by_role("button",name="항상 1분",exact=True).click()
    expect(preview).to_contain_text("60초 / 60초")
    preview.get_by_role("button",name="입력에 반영").click()
    expect(active).to_have_value("60")
    expect(inactive).to_have_value("60")
    assert read_saved_collection_policy(root).to_dict() == original
    section.get_by_role("button",name="항상 3분",exact=True).click()
    expect(preview).to_contain_text("180초 / 180초")
    preview.get_by_role("button",name="입력에 반영").click()
    expect(start).to_have_value("9")
    expect(stop).to_have_value("18")
    expect(active).to_have_value("180")
    expect(inactive).to_have_value("180")
    expect(persisted).to_contain_text("사용자 지정")
    assert read_saved_collection_policy(root).to_dict() == original
    section.get_by_role("button",name="수집 정책 저장").click()
    expect(section.get_by_role("status")).to_contain_text("수집 주기를 저장했습니다.")
    expect(persisted).to_contain_text("항상 3분")
    saved = read_saved_collection_policy(root)
    assert (saved.business_start_hour,saved.business_end_hour)==(9,18)
    assert saved.holidays==("2026-12-25","2026-12-28")
    assert saved.cadence_profile=="safe" and saved.differentiated is False
    assert (saved.business_interval,saved.offhours_interval)==(180,180)
    assert all(active_base_interval(int(datetime.fromisoformat(stamp).timestamp()),saved)==180
               for stamp in ("2026-12-14T08:59:00+09:00","2026-12-14T09:00:00+09:00",
                             "2026-12-14T18:00:00+09:00","2026-12-25T12:00:00+09:00"))
    page.reload()
    section = panel(page)
    expect(section.locator("[data-cadence-persisted]")).to_contain_text("항상 3분")

    # Enable the existing schedule policy in the fixture, then edit the normal screen.
    enable_differentiated()
    page.reload()
    section=panel(page)
    section.get_by_label("업무 시작",exact=True).select_option("8")
    section.get_by_label("업무 종료",exact=True).select_option("17")
    section.get_by_label("업무 주기",exact=True).fill("75")
    section.get_by_label("비업무 주기",exact=True).fill("900")
    section.get_by_role("button",name="수집 정책 저장").click()
    expect(section.get_by_role("status")).to_contain_text("수집 주기를 저장했습니다.")
    saved=read_saved_collection_policy(root)
    assert (saved.business_interval,saved.offhours_interval)==(75,900)
    assert saved.cadence_profile=="safe" and saved.differentiated is True
    section.get_by_label("업무 주기",exact=True).fill("300")
    section.get_by_label("비업무 주기",exact=True).fill("600")
    section.get_by_role("button",name="수집 정책 저장").click()
    expect(section.get_by_role("status")).to_contain_text("수집 주기를 저장했습니다.")
    saved = read_saved_collection_policy(root)
    assert saved.holidays==("2026-12-25","2026-12-28")
    assert saved.cadence_profile=="safe" and saved.differentiated is True
    times={"2026-12-14T07:59:00+09:00":600,"2026-12-14T08:00:00+09:00":300,
           "2026-12-14T16:59:00+09:00":300,"2026-12-14T17:00:00+09:00":600,
           "2026-12-19T13:00:00+09:00":600,"2026-12-25T13:00:00+09:00":600}
    for stamp,expected in times.items():
        assert active_base_interval(int(datetime.fromisoformat(stamp).timestamp()),saved)==expected
    page.reload()
    section=panel(page)
    expect(section.locator("[data-cadence-persisted]")).to_contain_text("사용자 지정")
    expect(section.get_by_label("업무 주기",exact=True)).to_have_value("300")
    expect(section.get_by_label("비업무 주기",exact=True)).to_have_value("600")


def main():
    exe=os.environ.get("AWQM_TEST_CHROMIUM")
    custom=CollectionPolicy(business_start_hour=9,business_end_hour=18,business_interval=75,
                            offhours_interval=900,holidays=("2026-12-25",),differentiated=False,cadence_profile="safe")
    with TemporaryDirectory() as tmp, sync_playwright() as pw:
        root=Path(tmp)
        with server(root/"desktop") as (url,key,devices), pw.chromium.launch(executable_path=exe) as browser:
            devices.dispatch({"action":"collection_policy","policy":custom.to_dict()})
            page=browser.new_page()
            page.goto(url+"#settings="+key)
            def enable_differentiated():
                current=read_saved_collection_policy(devices.profiles.root)
                devices.dispatch({"action":"collection_policy","policy":replace(current,differentiated=True).to_dict()})
            run(page,devices.profiles.root,enable_differentiated)
            assert devices.profiles.collection_preference_rows()==(300,1)
            assert not devices.monitor.requests
        service=root/"svcstate"
        save_collection_policy(service,custom)
        with Store(service/"data",mode="diagnostic") as store:
            with service_fixture(root/"https",DiagnosticView(store,lambda:1797422400)) as (url,cert), pw.chromium.launch(
                    executable_path=exe,args=["--ignore-certificate-errors-spki-list="+fixture_spki(cert)]) as browser:
                page=browser.new_page()
                login(page,url,"admin")
                run(page,service,lambda:save_collection_policy(service,replace(read_saved_collection_policy(service),differentiated=True)))
                viewer=browser.new_page()
                login(viewer,url,"operator")
                readonly=panel(viewer)
                expect(readonly.locator("[data-cadence-persisted]")).to_contain_text("사용자 지정")
                expect(readonly.get_by_role("button",name="항상 3분",exact=True)).to_be_disabled()
    print("Desktop and HTTPS collection presets: no-write preview/cancel, explicit readback, preserved KST/holiday/custom data and read-only Service operator")


if __name__=="__main__":
    main()
