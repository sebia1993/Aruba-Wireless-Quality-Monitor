"""Legacy backup/cleanup settings are reference-only; explicit date review remains."""
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from playwright.sync_api import expect,sync_playwright
from tools.desktop_http_fixture import server
from tools.ui3_routes import open_settings_category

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
        expect(page.locator("#raw-history-policy-reference")).to_contain_text("자동 정리하지 않습니다")
        expect(page.locator("#raw-history-policy-reference")).to_contain_text("14일")
        expect(page.locator("#raw-history-options")).to_have_count(0)
        expect(page.locator("#save-raw-history-days")).to_have_count(0)
        panel=page.locator("#availability-retention")
        expect(panel).to_contain_text("자동 정리하지 않습니다")
        expect(panel.get_by_label("장애 데이터 자동 정리")).to_have_count(0)
        expect(panel.get_by_role("button",name="AP 보관 정책 저장")).to_have_count(0)
        expect(page.locator("#local-manual-history")).to_be_visible()
        assert devices.raw_history_choice.get()==14 and not devices.monitor.requests
    print("Manual-only policy visible, old Radio preference preserved, no legacy cleanup controls or SSH")
if __name__=="__main__":main()
