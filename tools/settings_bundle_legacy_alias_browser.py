"""Use old AP alias backups with explicit per-row, account-scoped restoration."""
import json
import os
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
        view = synthetic_view(root / "observations")
        interests = UserInterests(root / "interests.db")
        anchors = [r["id"] for r in view.rows if view.current_physical_alias_target(r["id"])]
        first, second = anchors[:2]
        owner, other = "fixture-operator", "fixture-admin"
        interests.set_ap_alias(owner, first, "복원할 합성 별칭", view)
        interests.set_ap_alias(owner, second, "선택하지 않을 합성 별칭", view)
        legacy = json.loads(interests.export_ap_aliases(owner, view))
        assert set(legacy) == {"version", "aliases"}
        interests.set_ap_alias(owner, first, "", view)
        interests.set_ap_alias(owner, second, "이대로 유지", view)
        before = json.loads(interests.export_ap_aliases(owner, view))
        with service_fixture(root / "service", view, interests=interests) as (url, cert), pw.chromium.launch(
                executable_path=os.environ.get("AWQM_TEST_CHROMIUM"),
                args=["--ignore-certificate-errors-spki-list=" + fixture_spki(cert)]) as browser:
            operator = browser.new_page()
            login(operator, url, "operator")
            panel = settings(operator)
            status = panel.get_by_role("status")
            preview = panel.get_by_role("button", name="선택한 설정 미리보기")
            apply = panel.get_by_role("button", name="미리 본 설정 복원")
            picker = panel.get_by_label("통합 설정 파일")
            bad = dict(legacy, password="FIXTURE_SECRET")
            picker.set_input_files({"name":"legacy.json","mimeType":"application/json","buffer":json.dumps(bad).encode()})
            expect(status).to_contain_text("지원되는 통합 설정 파일이 아닙니다")
            expect(apply).to_be_disabled()
            assert json.loads(interests.export_ap_aliases(owner, view)) == before
            picker.set_input_files({"name":"legacy.json","mimeType":"application/json",
                                    "buffer":json.dumps(legacy).encode()})
            expect(status).to_contain_text("구버전 AP 위치 별칭")
            group = panel.get_by_role("checkbox", name="AP 위치 별칭", exact=False)
            pick = panel.get_by_role("checkbox", name="복원할 합성 별칭", exact=True)
            omit = panel.get_by_role("checkbox", name="선택하지 않을 합성 별칭", exact=True)
            expect(group).not_to_be_checked()
            expect(pick).to_be_disabled()
            group.check()
            expect(pick).not_to_be_checked()
            pick.check()
            expect(omit).not_to_be_checked()
            assert json.loads(interests.export_ap_aliases(owner, view)) == before
            preview.click()
            expect(status).to_contain_text("AP 별칭 변경 1건")
            expect(apply).to_be_enabled()
            assert json.loads(interests.export_ap_aliases(owner, view)) == before
            apply.click()
            expect(status).to_contain_text("AP 별칭 1개 적용")
            final = json.loads(interests.export_ap_aliases(owner, view))["aliases"]
            assert set(final.values()) == {"복원할 합성 별칭", "이대로 유지"}
            admin = browser.new_page()
            login(admin, url, "admin")
            alien = settings(admin)
            alien.get_by_label("통합 설정 파일").set_input_files({"name":"legacy.json","mimeType":"application/json",
                                                                   "buffer":json.dumps(legacy).encode()})
            alien.get_by_role("checkbox",name="AP 위치 별칭",exact=False).check()
            alien.get_by_role("checkbox",name="복원할 합성 별칭",exact=True).check()
            alien.get_by_role("button",name="선택한 설정 미리보기").click()
            expect(alien.get_by_role("status")).to_contain_text("AP 별칭 변경 0건 · 미확인 1건")
            expect(alien.get_by_role("button",name="미리 본 설정 복원")).to_be_disabled()
            assert json.loads(interests.export_ap_aliases(other, view))["aliases"] == {}
    print("Legacy aliases: explicit selected AP only, account-bound lookup and secret rejection")


if __name__ == "__main__":
    main()
