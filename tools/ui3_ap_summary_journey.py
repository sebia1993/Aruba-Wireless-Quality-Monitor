"""D03 AP summary joined Desktop and authenticated Service browser journey."""
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from urllib.parse import urlsplit

from playwright.sync_api import Error,expect,sync_playwright

from awqm.user_interests import UserInterests
from tools.browser_device_validation import server
from tools.browser_validation import login
from tools.ui3_ap_alias_search import open_ap
from tools.ui3_incident_rf_filters import service_fixture
from tools.ui3_routes import open_ap_equipment
from tools.ui3_wlc_scope_tabs import synthetic_view


def verify(page,desktop):
    rows=open_ap(page)
    first=rows.get_by_role("button",name="TEST-FIRST-AP",exact=True)
    second=rows.get_by_role("button",name="TEST-SECOND-AP",exact=True)
    drawer=page.locator("#detailBody")
    first.click()
    expect(drawer.get_by_role("heading",name="TEST-FIRST-AP · AP 요약")).to_be_visible()
    expect(drawer.locator(".ap-summary-radio")).to_be_visible()
    expect(drawer.locator(".ap-summary-links")).to_be_visible()
    open_ap_equipment(page)
    editor=drawer.locator(".operator-ap-note-editor")
    field=editor.get_by_label("현장 메모")
    field.fill("first saved")
    editor.get_by_role("button",name="메모 저장").click()
    expect(editor.get_by_role("status")).to_contain_text("저장했어요")
    field.fill("unsaved first")
    drawer.locator(".ap-summary-equipment > summary").focus()
    page.keyboard.press("Escape")
    expect(first).to_be_focused()
    second.click()
    expect(drawer.get_by_role("heading",name="TEST-SECOND-AP · AP 요약")).to_be_visible()
    open_ap_equipment(page)
    expect(field).not_to_have_value("unsaved first")
    page.keyboard.press("Escape")
    expect(second).to_be_focused()
    first.click()
    open_ap_equipment(page)
    expect(field).to_have_value("unsaved first")
    editor.get_by_role("button",name="미저장 입력 취소").click()
    expect(field).to_have_value("first saved")
    if desktop:
        location=drawer.get_by_label("설치 위치",exact=True)
        location.fill("fixture equipment")
        drawer.get_by_role("button",name="설치 위치 저장",exact=True).click()
        expect(drawer).to_contain_text("설치 위치를 저장했습니다.")
        location.fill("draft equipment")
        location.locator("xpath=ancestor::form").get_by_role("button",name="미저장 입력 취소").click()
        expect(location).to_have_value("fixture equipment")
    else:
        expect(drawer.get_by_role("button",name="설치 위치 저장",exact=True)).to_have_count(0)
        drawer.get_by_role("button",name="내 위치 별칭 편집").click()
        alias=drawer.get_by_label("내 위치 별칭",exact=True)
        alias.fill("operator private fixture")
        drawer.get_by_role("button",name="내 위치 별칭 저장",exact=True).click()
        expect(drawer).to_contain_text("내 위치 별칭을 저장했습니다.")
    maintenance=drawer.get_by_label("점검 중 숨김")
    maintenance.select_option("hour")
    expect(rows.filter(has_text="TEST-FIRST-AP")).to_contain_text("점검 중")
    history=drawer.get_by_role("button",name="장애 이력·조치",exact=True)
    history.click()
    expect(drawer.get_by_role("heading",name="장애 이력·조치")).to_be_focused()
    drawer.get_by_role("button",name="AP 요약으로 돌아가기").click()
    expect(history).to_be_focused()
    page.keyboard.press("Escape")
    expect(first).to_be_focused()

    # Real detail response is delayed while the UI switches to a different
    # AP. Fetch underneath the transport, but do not fabricate a payload.
    deferred=[]
    def delay(route):
        src=(route.request.post_data_json.get("source","") if desktop and route.request.method=="POST"
             else route.request.url)
        if not deferred and urlsplit(src).path=="/api/observations/ap":
            deferred.append((route,route.fetch()))
        else:route.continue_()
    pattern="**/api/desktop/analysis" if desktop else "**/api/observations/ap?*"
    page.route(pattern,delay)
    first.click()
    for _ in range(50):
        if deferred:break
        page.wait_for_timeout(20)
    assert deferred,"real first AP request was not delayed"
    page.keyboard.press("Escape")
    second.click()
    expect(drawer.get_by_role("heading",name="TEST-SECOND-AP · AP 요약")).to_be_visible()
    route,response=deferred[0]
    try:route.fulfill(response=response)
    except Error:pass  # AbortController may already have rejected this detail.
    expect(drawer.get_by_role("heading",name="TEST-FIRST-AP · AP 요약")).to_have_count(0)
    page.keyboard.press("Escape")
    expect(second).to_be_focused()
    print(("Desktop" if desktop else "Service")+" D03 joined journey passed")


def main():
    with TemporaryDirectory() as tmp,sync_playwright() as pw:
        root=Path(tmp)
        view=synthetic_view(root/"records")
        with pw.chromium.launch(executable_path=os.environ.get("AWQM_TEST_CHROMIUM")) as browser:
            with server(root/"desktop") as (url,token,devices), \
                 patch.object(devices.operations.diagnostics,"view",return_value=view):
                page=browser.new_page()
                page.goto(url+"#settings="+token)
                verify(page,True)
                page.close()
            interests=UserInterests(root/"interests.db")
            with service_fixture(root/"service",view,interests=interests) as (url,_):
                page=browser.new_page(ignore_https_errors=True)
                login(page,url,"operator")
                verify(page,False)
                page.close()


if __name__=="__main__":
    main()
