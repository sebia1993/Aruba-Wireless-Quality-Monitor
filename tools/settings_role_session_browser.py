"""S14 and narrow-screen S15 probes against the real synthetic HTTPS application."""
import os
from pathlib import Path
from tempfile import TemporaryDirectory

from playwright.sync_api import expect, sync_playwright

from tools.browser_validation import fixture_spki, login, submit_form
from tools.ui3_incident_rf_filters import service_fixture
from tools.ui3_wlc_scope_tabs import synthetic_view


def settings(page):
    entry=page.locator("#nav [data-view=settings]")
    expect(entry).to_be_enabled()
    entry.press("Enter")
    from tools.ui3_routes import SETTINGS_LABELS, expand_settings_backup
    tabs = page.locator("#settings-tabs")
    expect(tabs.get_by_role("tab")).to_have_text(SETTINGS_LABELS)
    expect(page.locator("#header-collection-action")).to_have_count(0)
    expect(page.locator("#username, #password, #hosts")).to_have_count(0)
    tabs.get_by_role("tab", name="데이터 및 백업", exact=True).press("Enter")
    expand_settings_backup(page)
    expect(page.locator("#operator-unified-settings-bundle")).to_be_visible()



def audit_status(page, view=None):
    return page.evaluate("""async view => (await fetch('/api/admin/settings-audit', {
        headers:{'X-AWQM-View':view||document.body.dataset.sessionView},cache:'no-store'
    })).status""", view)


def run():
    with TemporaryDirectory() as tmp, sync_playwright() as pw:
        root = Path(tmp)
        view = synthetic_view(root/"observations")
        with service_fixture(root/"service", view) as (url, cert), pw.chromium.launch(
                executable_path=os.environ.get("AWQM_TEST_CHROMIUM"),
                args=["--ignore-certificate-errors-spki-list="+fixture_spki(cert)]) as browser:
            # An administrator's view ID alone must never grant an operator access.
            admin_context = browser.new_context(viewport={"width":1366,"height":768})
            admin = admin_context.new_page()
            login(admin, url, "admin")
            settings(admin)
            assert audit_status(admin) == 200
            view_id = admin.locator("body").get_attribute("data-session-view")
            assert view_id
            operator = browser.new_page(viewport={"width":768,"height":740})
            login(operator, url, "operator")
            settings(operator)
            expect(operator.locator("[data-open-offline-analysis]")).to_have_count(0)
            assert audit_status(operator) == 403
            assert audit_status(operator, view_id) in (401, 403)

            # Same authenticated browser session in two tabs; real server logout.
            second = admin.context.new_page()
            second.goto(url)
            expect(second.locator("#role")).to_have_text("권한: admin")
            settings(second)
            second_view = second.locator("body").get_attribute("data-session-view")
            assert second_view and audit_status(second) == 200
            submit_form(admin, url, "/auth/logout", admin.get_by_role("button", name="로그아웃", exact=True))
            expect(second.locator("#role")).to_have_text("인증 만료", timeout=8000)
            expect(second.locator("body")).not_to_have_attribute("data-session-view", second_view)
            expect(second.locator("#operator-unified-settings-bundle")).to_have_count(0)
            assert audit_status(second, second_view) in (401, 403)
    print("Synthetic HTTPS: role and view binding; server logout revokes both settings tabs; 1366/768 CSS keyboard navigation")


if __name__ == "__main__":
    run()
