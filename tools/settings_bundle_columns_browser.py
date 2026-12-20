"""Integrated unified-settings column restore, Desktop and authenticated Service."""
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory

from playwright.sync_api import expect, sync_playwright
from tools.browser_device_validation import server
from tools.browser_validation import fixture_spki, login
from tools.ui3_settings_backup_preview import service_fixture, synthetic_view


def check(page, desktop=False):
    page.locator('#nav [data-view="settings"]').click()
    page.get_by_role("navigation", name="설정 바로가기").get_by_role("button", name="장비 관리", exact=True).click()
    page.locator('[data-settings-tab="data"]').click()
    panel=page.locator("#operator-unified-settings-bundle")
    expect(panel).to_be_visible()
    source=page.evaluate("""() => {
      const store=window.AwqmUnified.desktop?window.awqmDisplayPreferences:window.AwqmDiagnosticDom.serviceColumnBackup;
      return store.backupColumns().then(s=>s.columns);
    }""")
    ap=["ap","wlc","bands","utilization","interference","clients","status","radios","approval","model","time"]
    wlc=["wlc","name","role","ssh","resources","membership","apload","clients","radio","schedule"]
    desired={"obs-ap":{"version":1,"order":ap,"hidden":["model"]},
             "obs-wlc":{"version":1,"order":wlc,"hidden":["schedule"]}}
    raw=page.evaluate("""columns=>AwqmPortableBackup.encodeBundle({display:{settings:{columns,display:{theme:"light"}}}},
              {createdAt:1700000000,appVersion:"1.0.44"})""",desired)
    panel.locator('input[type=file]').set_input_files({"name":"table.json","mimeType":"application/json","buffer":raw.encode()})
    panel.get_by_role("checkbox",name="화면 설정",exact=False).uncheck()
    panel.get_by_label("복원 방식").select_option("replace")
    choice=panel.get_by_label("복원할 관측 표")
    expect(choice).to_have_value("")
    choice.select_option("obs-ap")
    preview=panel.get_by_role("button",name="선택한 설정 미리보기")
    apply=panel.get_by_role("button",name="미리 본 설정 복원")
    preview.click()
    expect(panel.get_by_role("status")).to_contain_text("AP 관측 표 1개 변경")
    if not desktop:
        page.evaluate("""(value) => {
          const key="awqm-columns-v1-"+document.body.dataset.preferenceScope+":obs-wlc";
          localStorage.setItem(key,JSON.stringify(value));
        }""",desired["obs-wlc"])
        apply.click()
        expect(panel.get_by_role("status")).to_contain_text("다시 미리보기 필요")
        expect(apply).not_to_be_enabled()
        preview.click()
        expect(apply).to_be_enabled()
    apply.click()
    expect(panel.get_by_role("status")).to_contain_text("AP 관측 표 저장")
    actual=page.evaluate("""() => {
      const store=window.AwqmUnified.desktop?window.awqmDisplayPreferences:window.AwqmDiagnosticDom.serviceColumnBackup;
      return store.backupColumns().then(s=>s.columns);
    }""")
    assert actual["obs-ap"]==desired["obs-ap"], actual
    assert actual.get("obs-wlc")== (source.get("obs-wlc") if desktop else desired["obs-wlc"]),actual
    with page.expect_download() as result:
        panel.get_by_role("button",name="통합 백업 다운로드").click()
    exported=json.loads(result.value.path().read_bytes())
    assert exported["sections"]["display"]["payload"]["settings"]["columns"]["obs-ap"]==desired["obs-ap"]


def main():
    with TemporaryDirectory() as tmp, sync_playwright() as pw:
        root=Path(tmp)
        executable=os.environ.get("AWQM_TEST_CHROMIUM")
        with server(root/"desktop") as (url,token,devices),pw.chromium.launch(executable_path=executable) as b:
            page=b.new_page()
            page.goto(url+"#settings="+token)
            check(page,desktop=True)
            assert not devices.monitor.requests
        with service_fixture(root/"service",synthetic_view(root/"records")) as (url,cert), pw.chromium.launch(
            executable_path=executable,args=["--ignore-certificate-errors-spki-list="+fixture_spki(cert)]
        ) as b:
            page=b.new_page()
            login(page,url,"operator")
            check(page)
    print("Unified columns: Desktop and authenticated Service restore; explicit one table, stale revision rejection, unrelated table unchanged, download readback")


if __name__=="__main__":
    main()
