"""Legacy backup/cleanup settings are reference-only; explicit date review remains."""
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from playwright.sync_api import expect,sync_playwright
from tools.desktop_http_fixture import server
from tools.ui3_routes import expand_observation_backup, open_settings_category

from contextlib import contextmanager
from awqm.retention import RawHistoryChoice
@contextmanager
def legacy_profile():
    with TemporaryDirectory() as root:
        RawHistoryChoice(Path(root)).set(14)
        yield root

def main():
    with legacy_profile() as tmp,sync_playwright() as pw,server(Path(tmp)) as (base,token,devices),pw.chromium.launch(
            executable_path=os.environ.get("AWQM_TEST_CHROMIUM")) as browser:
        page=browser.new_page(viewport={"width":1366,"height":768})
        page.goto(base+"#settings="+token)
        open_settings_category(page,"데이터 관리")
        storage=page.locator("#settings-storage-details")
        expect(storage.locator(":scope > summary")).to_be_visible()
        expect(storage).not_to_have_attribute("open", "")
        backup=page.locator("#settings-backup-primary")
        expect(backup).not_to_have_attribute("open", "")
        storage.locator(":scope > summary").click()
        expect(storage).to_have_attribute("open", "")
        expect(page.locator("#raw-history-policy-reference")).to_be_visible()
        expect(page.locator("#raw-history-policy-reference")).to_contain_text("자동 정리하지 않습니다")
        expect(page.locator("#raw-history-policy-reference")).to_contain_text("14일")
        expect(page.locator("#raw-history-options")).to_have_count(0)
        expect(page.locator("#save-raw-history-days")).to_have_count(0)
        page.locator("#settings-retention-reference > summary").click()
        panel=page.locator("#availability-retention")
        expect(panel).to_contain_text("자동 정리하지 않습니다")
        expect(panel.get_by_label("장애 데이터 자동 정리")).to_have_count(0)
        expect(panel.get_by_role("button",name="AP 보관 정책 저장")).to_have_count(0)
        expect(storage.locator("#local-manual-history")).to_be_visible()
        expect(storage.locator("#desktop-storage-threshold")).to_be_visible()
        observation=expand_observation_backup(page)
        expect(observation.locator("#desktop-backup-location")).to_be_visible()
        expect(observation.locator("#desktop-collection-location")).to_be_visible()
        expect(backup).not_to_have_attribute("open", "")
        expect(page.locator("#local-manual-history")).to_have_count(1)
        expect(storage.get_by_role("button",name="다음 저장소 보호 중지 한 번만 자동 재개")).to_be_visible()
        # The native disclosure lives outside the dynamically rendered content.
        # A tab round-trip must dispose of the old controls and rebuild exactly one.
        open_settings_category(page,"모니터링")
        expect(page.locator("#settings-storage-actions")).to_have_count(0)
        open_settings_category(page,"데이터 관리")
        expect(storage).not_to_have_attribute("open", "")
        storage.locator(":scope > summary").click()
        expect(storage.locator("#local-manual-history")).to_be_visible()
        expect(page.locator("#local-manual-history")).to_have_count(1)
        assert devices.raw_history_choice.get()==14 and not devices.monitor.requests
    print("Manual-only policy visible, old Radio preference preserved, no legacy cleanup controls or SSH")
if __name__=="__main__":main()
