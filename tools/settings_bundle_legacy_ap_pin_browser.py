"""Read an old AP pin backup without writes until explicit scoped application."""
import json
import os
import re
from pathlib import Path
from tempfile import TemporaryDirectory

from playwright.sync_api import expect, sync_playwright

from awqm.user_interests import UserInterests
from tools.browser_validation import fixture_spki, login
from tools.settings_bundle_service_browser import settings
from tools.ui3_incident_rf_filters import service_fixture
from tools.ui3_wlc_scope_tabs import synthetic_view


def main():
    with TemporaryDirectory() as tmp, sync_playwright() as pw:
        root = Path(tmp)
        interests = UserInterests(root / "account.db")
        view = synthetic_view(root / "observations")
        anchors = [row["id"] for row in view.rows if view.current_physical_alias_target(row["id"])]
        groups = list(dict.fromkeys(view.ap_radios(ap, ap_fingerprint=interests.ap_fingerprint)["group_id"] for ap in anchors))
        assert len(groups) >= 2
        owner, other = "fixture-operator", "fixture-admin"
        interests.add_ap(owner, groups[0], anchors[0], view)
        with service_fixture(root / "service", view, interests=interests) as (url, cert), pw.chromium.launch(
                executable_path=os.environ.get("AWQM_TEST_CHROMIUM"),
                args=["--ignore-certificate-errors-spki-list=" + fixture_spki(cert)]) as browser:
            page = browser.new_page()
            login(page, url, "operator")
            panel = settings(page)
            with page.expect_download() as download:
                panel.get_by_role("button", name="통합 백업 다운로드").click()
            doc = json.loads(download.value.path().read_bytes())["sections"]["apPins"]["payload"]
            pin = doc["apPins"][0]
            interests.remove(owner, groups[0], view)
            second = next(ap for ap in anchors if view.ap_radios(ap, ap_fingerprint=interests.ap_fingerprint)["group_id"] == groups[1])
            interests.add_ap(owner, groups[1], second, view)
            status = panel.get_by_role("status")
            preview = panel.get_by_role("button", name="선택한 설정 미리보기")
            apply = panel.get_by_role("button", name="미리 본 설정 복원")
            def choose(where, raw):
                where.get_by_label("통합 설정 파일").set_input_files(
                    {"name":"legacy-ap-pins.json","mimeType":"application/json","buffer":raw})
            raw = json.dumps(doc).encode()
            for rejected in (json.dumps(dict(doc, password="FIXTURE_SECRET")).encode(),
                             json.dumps(dict(doc, apPins=[pin, pin])).encode(),
                             raw + b" " * (4097 - len(raw))):
                choose(panel, rejected)
                expect(status).to_contain_text("지원되는 통합 설정 파일이 아닙니다")
                expect(apply).to_be_disabled()
            choose(panel, raw)
            expect(status).to_contain_text("구버전 AP 핀")
            box = panel.get_by_role("checkbox", name=re.compile("AP 핀"))
            expect(box).not_to_be_checked()
            expect(apply).to_be_disabled()
            assert interests.list(owner, view)["total"] == 1
            box.check()
            preview.click()
            expect(status).to_contain_text("AP 핀 추가 1건")
            assert interests.list(owner, view)["total"] == 1
            apply.click()
            expect(status).to_contain_text("AP 핀 1개 추가")
            assert interests.list(owner, view)["total"] == 2
            admin = browser.new_page()
            login(admin, url, "admin")
            alien = settings(admin)
            choose(alien, raw)
            alien.get_by_role("checkbox", name=re.compile("AP 핀")).check()
            alien.get_by_role("button", name="선택한 설정 미리보기").click()
            expect(alien.get_by_role("status")).to_contain_text("AP 핀 추가 0건 · 미확인 1건")
            expect(alien.get_by_role("button", name="미리 본 설정 복원")).to_be_disabled()
            assert interests.list(other, view)["total"] == 0
    print("Legacy AP pins: explicit selection, preview no-write, additive apply, scope and byte limits verified")


if __name__ == "__main__":
    main()
