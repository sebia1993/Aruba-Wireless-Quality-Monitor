"""Private AP area is revalidated from current account-scoped observations."""
from tools.ui3_routes import open_all_ap, open_ap_mode
from pathlib import Path
import re
from tempfile import TemporaryDirectory
from urllib.parse import parse_qs,urlsplit

from playwright.sync_api import expect,sync_playwright

from tools.browser_validation import fixture_spki,login
from tools.ui3_ap_area_health_cards import sample_view
from tools.ui3_incident_rf_filters import service_fixture


def main():
    with TemporaryDirectory() as tmp,sync_playwright() as pw:
        root=Path(tmp);view=sample_view(root/"records")
        with service_fixture(root/"service",view) as (url,cert),pw.chromium.launch(
            args=["--ignore-certificate-errors-spki-list="+fixture_spki(cert)]) as browser:
            page=browser.new_context().new_page()
            login(page,url,"operator")
            page.locator("#nav [data-view=observations]").click()
            open_ap_mode(page, "ap")
            open_all_ap(page)
            page.get_by_role("combobox", name="보기 방식", exact=True).select_option("area")
            group=page.locator(".operator-area-group").filter(has_text="AP-4F")
            group.locator("summary").click()
            expect(group.locator("tbody tr")).to_have_count(1)
            expect(page).to_have_url(re.compile(r"#bookmark=1&.*&area=[a-f0-9]{32}$"),timeout=3500)
            saved=page.url
            query=parse_qs(urlsplit(saved).fragment)
            assert set(query)=={"bookmark","screen","area"} and "AP-4F" not in saved
            page.reload()
            expect(group.locator("tbody tr")).to_contain_text("AP-4F-01")
            expect(page.locator(".operator-area-group").filter(has_text="AP-3F").locator("tbody tr")).to_have_count(0)
            changed=saved.rsplit("=",1)[0]+"="+("b"*32)
            assert changed!=saved
            stale=page.context.new_page()
            stale.goto(changed)
            expect(stale.locator("#scope-note")).to_contain_text("저장된 구역을 복원할 수 없습니다")
            expect(stale.locator(".operator-area-group").filter(has_text="AP-4F").locator("tbody tr")).to_have_count(0)
    print("HTTPS AP area: opaque URL, reload and stale-scope rejection PASS")


if __name__=="__main__":
    main()
