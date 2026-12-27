"""Loopback bookmark never supplies, exposes, or changes the desktop grant."""
from tools.ui3_routes import open_ap_mode, open_all_ap
from pathlib import Path
import re
from tempfile import TemporaryDirectory
from unittest.mock import patch
from urllib.parse import parse_qs,urlsplit

from playwright.sync_api import expect,sync_playwright

from tools.browser_device_validation import server
from tools.ui3_ap_area_health_cards import sample_view


def main():
    with TemporaryDirectory() as tmp,sync_playwright() as pw:
        root=Path(tmp);view=sample_view(root/"records")
        with server(root/"desktop") as (url,token,devices),pw.chromium.launch() as browser:
            devices.profiles.configure_shared("fixture","fixture-only",False,["192.0.2.1"])
            with devices.profiles._database() as db:
                db.execute("INSERT INTO ssh_host_keys VALUES (?,22,?)",("192.0.2.1","SHA256:"+"A"*43))
            with patch.object(devices.operations.diagnostics,"view",return_value=view):
                ctx=browser.new_context();page=ctx.new_page()
                page.goto(url+"#settings="+token)
                wlc = page.locator("#global-wlc")
                wlc.select_option("WLC-1")
                expect(page).to_have_url(re.compile(r"#settings=[^&]+&bm="),timeout=4000)
                page.locator("#nav [data-view=observations]").click()
                open_ap_mode(page, "ap")
                open_all_ap(page)
                page.get_by_role("combobox", name="보기 방식", exact=True).select_option("area")
                group=page.locator(".operator-area-group").filter(has_text="AP-4F")
                group.locator("summary").click()
                expect(group.locator("tbody tr")).to_have_count(1)
                expect(page).to_have_url(re.compile(r"%26area%3D[a-f0-9]{32}$"))
                saved=parse_qs(urlsplit(page.url).fragment)
                assert saved["settings"]==[token] and set(saved)=={"settings","bm"}
                assert "WLC-1" not in saved["bm"][0] and "AP-4F" not in saved["bm"][0]
                page.reload()
                expect(page.locator("#scope-summary")).to_contain_text("WLC 한정 WLC-1")
                expect(group.locator("tbody tr")).to_contain_text("AP-4F-01")
                expect(page.locator("#operator-current-page-link")).to_have_count(0)
                encoded=urlsplit(page.url).fragment.split("&bm=",1)[1]
                unauth=ctx.new_page()
                seen=[]
                unauth.on("request",lambda req:seen.append(req)
                          if req.url.endswith("/api/desktop/analysis") else None)
                unauth.goto(url+"#bm="+encoded)
                expect(unauth.locator(".operator-area-group")).to_have_count(0)
                assert not seen

                # A new fragment with a changed grant is not an in-app
                # bookmark traversal. Require normal document reload plus
                # failure to restore the previously authorized observations.
                page.evaluate("document.body.dataset.testBookmarkDocument='original'")
                with page.expect_event("request", predicate=lambda req: req.is_navigation_request()):
                    page.evaluate("""encoded => {
                        setTimeout(() => { location.hash = "settings=changed-fixture-grant&bm=" + encoded; }, 0);
                    }""", encoded)
                expect(page.locator("body")).not_to_have_attribute("data-test-bookmark-document","original")
                expect(page.locator(".operator-area-group")).to_have_count(0)
                assert not devices.monitor.requests
    print("Desktop bookmark keeps its existing launch grant; scoped WLC+area reload and no-grant rejection PASS")


if __name__=="__main__":
    main()
