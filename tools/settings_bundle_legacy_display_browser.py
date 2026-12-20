"""Load one old display-only backup through the combined restore, no network writes."""
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.parse import urlsplit

from playwright.sync_api import expect, sync_playwright

from awqm.portable_settings_backup import encode_backup
from tools.desktop_http_fixture import server


def main():
    with TemporaryDirectory() as tmp, sync_playwright() as pw, server(Path(tmp)) as (
            url, key, devices), pw.chromium.launch(
            executable_path=os.environ.get("AWQM_TEST_CHROMIUM")) as browser:
        page = browser.new_page()
        page.set_default_timeout(5000)
        page.goto(url + "#settings=" + key)
        page.locator('#nav [data-view="settings"]').click()
        page.get_by_role("navigation", name="설정 바로가기").get_by_role("button", name="장비 관리", exact=True).click()
        page.locator('[data-settings-tab="data"]').click()
        panel = page.locator("#operator-unified-settings-bundle")
        picker = panel.get_by_label("통합 설정 파일")
        preview = panel.get_by_role("button", name="선택한 설정 미리보기")
        apply = panel.get_by_role("button", name="미리 본 설정 복원")
        status = panel.get_by_role("status")
        changes = []
        page.on("request", lambda req: changes.append((urlsplit(req.url).path, req.post_data or ""))
                if req.method != "GET" else None)

        def select(content):
            picker.set_input_files({"name": "AWQM-display-settings.json",
                                    "mimeType": "application/json", "buffer": content})

        before = page.evaluate("JSON.stringify({...localStorage})")
        for malformed in (
            b'{"version":1,"version":1,"settings":{"display":{"density":"roomy"}}}',
            b'{"version":1,"settings":{"display":{"password":"FIXTURE_SECRET"}}}',
            b'{"version":1,"settings":{"display":{"density":"roomy"},"presets":[]}}',
            b'{"version":1,"settings":{"display":{}}}',
        ):
            select(malformed)
            expect(status).to_contain_text("지원되는 통합 설정 파일이 아닙니다")
            expect(preview).to_be_disabled()
            expect(apply).to_be_disabled()
            assert page.evaluate("JSON.stringify({...localStorage})") == before
        select(b"AWQMDATA\0" + bytes(64))
        expect(status).to_contain_text("수집 데이터 분석 파일입니다")
        expect(apply).to_be_disabled()

        select(encode_backup({"display": {"density": "roomy", "font": "lg"}}))
        expect(status).to_contain_text("구버전 화면 설정")
        expect(apply).to_be_disabled()
        expect(preview).to_be_enabled()
        assert page.evaluate("JSON.stringify({...localStorage})") == before
        panel.get_by_label("복원 방식").select_option("replace")
        preview.click()
        expect(apply).to_be_enabled()
        assert page.evaluate("JSON.stringify({...localStorage})") == before
        apply.click()
        expect(page.locator("html")).to_have_attribute("data-row-density", "roomy")
        assert not devices.monitor.requests
        assert all(path == "/api/desktop/analysis" and "density" not in body and
                   "FIXTURE_SECRET" not in body for path, body in changes), changes
    print("Legacy display in unified selector: strict classification, local preview and explicit apply")


if __name__ == "__main__":
    main()
