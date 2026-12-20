"""Exercise the real HTTPS backup routes and per-account storage on synthetic APs."""
import json
import os
import re
from pathlib import Path
from tempfile import TemporaryDirectory

from playwright.sync_api import expect, sync_playwright

from awqm.user_interests import UserInterests
from tools.browser_validation import fixture_spki, login
from tools.ui3_incident_rf_filters import service_fixture
from tools.ui3_wlc_scope_tabs import synthetic_view


def settings(page):
    page.locator('#nav [data-view="settings"]').click()
    page.get_by_role("navigation", name="설정 바로가기").get_by_role("button", name="장비 관리", exact=True).click()
    page.locator('[data-settings-tab="data"]').click()
    panel=page.locator("#operator-unified-settings-bundle")
    expect(panel).to_be_visible()
    return panel


def stage(panel, raw):
    panel.locator("input[type=file]").set_input_files({"name":"settings.json","mimeType":"application/json","buffer":raw})
    panel.get_by_role("checkbox",name=re.compile("AP 위치 별칭")).check()
    panel.get_by_role("checkbox",name="내 합성 별칭",exact=True).check()
    panel.get_by_role("checkbox",name=re.compile("AP 핀")).check()
    panel.get_by_role("checkbox",name=re.compile("화면 설정")).uncheck()
    panel.get_by_role("button",name="선택한 설정 미리보기").click()


def main():
    with TemporaryDirectory() as tmp, sync_playwright() as pw:
        root=Path(tmp)
        interests=UserInterests(root/"account.db")
        view=synthetic_view(root/"observations")
        anchors=[r["id"] for r in view.rows if view.current_physical_alias_target(r["id"])]
        assert len(anchors)>=2
        owner,other="fixture-operator","fixture-admin"
        group=view.ap_radios(anchors[0],ap_fingerprint=interests.ap_fingerprint)["group_id"]
        interests.set_ap_alias(owner,anchors[0],"내 합성 별칭",view)
        interests.set_ap_alias(owner,anchors[1],"선택 제외 합성 별칭",view)
        interests.add_ap(owner,group,anchors[0],view)
        with service_fixture(root/"service",view,interests=interests) as (url,cert), pw.chromium.launch(
             executable_path=os.environ.get("AWQM_TEST_CHROMIUM"),
             args=["--ignore-certificate-errors-spki-list="+fixture_spki(cert)]) as browser:
            page=browser.new_page()
            login(page,url,"operator")
            panel=settings(page)
            with page.expect_download() as result:
                panel.get_by_role("button",name="통합 백업 다운로드").click()
            raw=result.value.path().read_bytes()
            exported=json.loads(raw)
            labels=exported["sections"]["aliases"]["payload"]["aliases"]
            assert set(labels.values())=={"내 합성 별칭","선택 제외 합성 별칭"}
            assert len(exported["sections"]["apPins"]["payload"]["apPins"])==1
            assert group.encode() not in raw
            interests.set_ap_alias(owner,anchors[0],"",view)
            interests.set_ap_alias(owner,anchors[1],"변경 후 유지할 합성 별칭",view)
            interests.remove(owner,group,view)
            stage(panel,raw)
            outcome=panel.get_by_role("status")
            expect(outcome).to_contain_text("AP 별칭 변경 1건")
            expect(outcome).to_contain_text("AP 핀 추가 1건")
            assert interests.list(owner,view)["total"]==0
            panel.get_by_role("button",name="미리 본 설정 복원").click()
            expect(outcome).to_contain_text("AP 별칭 1개 적용")
            expect(outcome).to_contain_text("AP 핀 1개 추가")
            assert set(json.loads(interests.export_ap_aliases(owner,view))["aliases"].values())=={"내 합성 별칭","변경 후 유지할 합성 별칭"}
            assert interests.list(owner,view)["total"]==1
            second=browser.new_page()
            login(second,url,"admin")
            other_panel=settings(second)
            stage(other_panel,raw)
            expect(other_panel.get_by_role("status")).to_contain_text("AP 별칭 변경 0건 · 미확인 1건")
            expect(other_panel.get_by_role("status")).to_contain_text("AP 핀 추가 0건 · 미확인 1건")
            expect(other_panel.get_by_role("button",name="미리 본 설정 복원")).not_to_be_enabled()
            assert json.loads(interests.export_ap_aliases(other,view))["aliases"]=={} and interests.list(other,view)["total"]==0
    print("HTTPS authenticated real aliases and AP pin round-trip; account scope and unchecked alias preserved")


if __name__=="__main__":
    main()
