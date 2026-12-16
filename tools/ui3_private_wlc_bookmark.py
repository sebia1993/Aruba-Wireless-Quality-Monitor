"""Actual HTTPS same-account private WLC bookmark; public links stay neutral."""
from pathlib import Path
import re
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from urllib.parse import parse_qs,urlsplit

from playwright.sync_api import expect,sync_playwright

from awqm.user_interests import UserInterests
from tools.browser_validation import fixture_spki,login
from tools.ui3_incident_rf_filters import service_fixture
from tools.ui3_wlc_scope_tabs import synthetic_view


def main():
    with TemporaryDirectory() as tmp,sync_playwright() as pw:
        root=Path(tmp)
        view=synthetic_view(root/"data")
        targets=tuple(SimpleNamespace(id=f"WLC-{i}",ip=f"192.0.2.{i}") for i in (1,2))
        interests=UserInterests(root/"interests.db")
        proofs={item.id:"verified-"+item.id for item in targets}
        with service_fixture(root/"service",view,interests=interests,service_targets=targets,
                             wlc_note_proofs=proofs) as (url,cert),pw.chromium.launch(
            args=["--ignore-certificate-errors-spki-list="+fixture_spki(cert)]) as browser:
            ctx=browser.new_context(permissions=["clipboard-read","clipboard-write"])
            page=ctx.new_page();login(page,url,"operator")
            second=page.locator("#wlc-quick-scope").get_by_role("button",name="WLC-2",exact=True)
            second.click()
            expect(second).to_have_attribute("aria-pressed","true")
            expect(page).to_have_url(re.compile(r'#bookmark=1&.*'),timeout=3500)
            saved=page.url
            query=parse_qs(urlsplit(saved).fragment)
            assert set(query)=={"bookmark","screen","wlc"} and len(query["wlc"][0])==32
            assert "WLC-2" not in saved and "192.0.2.2" not in saved
            page.get_by_role("button",name="현재 화면 링크 복사").click()
            copied=page.evaluate("navigator.clipboard.readText()")
            assert "share=1" in copied and "bookmark" not in copied and query["wlc"][0] not in copied
            page.reload()
            expect(second).to_have_attribute("aria-pressed","true")
            expect(page.locator("#scope-summary")).to_contain_text("선택 WLC WLC-2")
            page.locator('#nav [data-view="observations"]').click()
            expect(page.locator("#scope-summary")).to_contain_text("선택 WLC WLC-2")
            page.evaluate("() => history.back()")
            expect(page.locator("body")).to_have_attribute("data-screen","overview")
            expect(second).to_have_attribute("aria-pressed","true")
            page.evaluate("() => history.forward()")
            expect(page.locator("body")).to_have_attribute("data-screen","observations")
            expect(page.locator("#scope-summary")).to_contain_text("선택 WLC WLC-2")
            page.evaluate("() => history.back()")
            expect(page.locator("body")).to_have_attribute("data-screen","overview")
            expect(second).to_have_attribute("aria-pressed","true")

            page.locator("#wlc-quick-scope").get_by_role("button",name="전체 WLC",exact=True).click()
            expect(page).to_have_url(re.compile(r'#share=1&.*'),timeout=3500)
            page.close()
            ctx.clear_cookies()
            reopened=ctx.new_page()
            login(reopened,url,"operator","#"+urlsplit(saved).fragment)
            expect(reopened.locator("#scope-summary")).to_contain_text("선택 WLC WLC-2")
            reopened.close()
            ctx.clear_cookies()
            other=ctx.new_page()
            login(other,url,"admin","#"+urlsplit(saved).fragment)
            expect(other.locator("#scope-note")).to_contain_text("저장된 WLC를 복원할 수 없습니다")
            other.close()
            ctx.clear_cookies()
            logged=ctx.new_page()
            login(logged,url,"operator")
            proofs["WLC-2"]="changed-identity"
            stale=ctx.new_page()
            stale.goto(saved)
            expect(stale.locator("#scope-note")).to_contain_text("저장된 WLC를 복원할 수 없습니다")
            expect(stale.locator(".controller-card")).to_have_count(0)
            stale.locator("#bookmark-scope-check button").click()
            expect(stale.locator("#wlc-quick-scope").get_by_role("button",name="WLC-2",exact=True)
                   ).to_have_attribute("aria-pressed","false")
            ctx.close()
    print("HTTPS WLC bookmark: opaque URL, public copy, reload, clear and changed proof PASS")


if __name__=="__main__":
    main()
