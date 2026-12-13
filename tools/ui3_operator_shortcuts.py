"""Real Chromium contract for display-only keyboard shortcuts."""
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from playwright.sync_api import expect, sync_playwright

from tools.browser_device_validation import server
from tools.browser_validation import fixture_spki, login
from tools.ui3_incident_rf_filters import service_fixture
from tools.ui3_overview_history_lazy import path_of
from tools.ui3_wlc_scope_tabs import synthetic_view


def exercise(page):
    page.set_default_timeout(6500)
    freeze = page.locator("#operator-display-freeze")
    theme = page.locator("#theme-toggle")
    workspace = page.locator("#workspace")
    find = page.locator("#global-query")
    expect(freeze).to_be_visible()
    workspace.focus()
    page.keyboard.press("/")
    expect(find).to_be_focused()
    page.keyboard.type("afrd/?")
    expect(find).to_have_value("afrd/?")
    expect(freeze).to_have_attribute("aria-pressed","false")
    expect(theme).to_have_text("테마: 다크")
    find.fill("")
    workspace.focus()
    page.keyboard.press("f")
    expect(freeze).to_have_attribute("aria-pressed","true")
    page.keyboard.press("f")
    expect(freeze).to_have_attribute("aria-pressed","false")
    with page.expect_response(lambda r: path_of(r.request)=="/api/operations/overview"):
        page.keyboard.press("r")
    for flags in ({"isComposing": True}, {"repeat": True}, {"ctrlKey": True}, {"altKey": True}):
        workspace.dispatch_event("keydown", {"key":"d", "bubbles":True, **flags})
    expect(theme).to_have_text("테마: 다크")
    page.keyboard.press("d")
    expect(theme).to_have_text("테마: 라이트")
    page.keyboard.press("?")
    help_box = page.locator("#operator-shortcut-help")
    expect(help_box).to_be_visible()
    page.keyboard.press("d")
    expect(theme).to_have_text("테마: 라이트")
    page.keyboard.press("Escape")
    expect(help_box).to_have_count(0)
    expect(workspace).to_be_focused()
    nav = page.locator("#nav")
    nav.locator("[data-view=observations]").click()
    page.locator("#obs-tab-ap").click()
    attention = page.locator('button[data-radio-quick="attention"]')
    expect(attention).to_have_attribute("aria-pressed","false")
    workspace.focus()
    page.keyboard.press("a")
    expect(attention).to_have_attribute("aria-pressed","true")
    page.keyboard.press("a")
    expect(attention).to_have_attribute("aria-pressed","false")
    page.keyboard.press("/")
    expect(page.locator("#obs-hub-query")).to_be_focused()
    workspace.focus()
    ap = page.locator("button[data-physical-ap]").first
    ap.focus()
    ap.press("Enter")
    expect(page.locator("#detail")).to_be_visible()
    page.keyboard.press("Escape")
    expect(page.locator("#detail")).to_be_hidden()
    expect(ap).to_be_focused()
    nav.locator("[data-view=settings]").click()
    page.locator("[data-settings-tab=display]").click()
    enabled=page.get_by_label("문자 단축키 사용")
    expect(enabled).to_be_checked()
    enabled.uncheck()
    page.reload()
    nav.locator("[data-view=settings]").click()
    page.locator("[data-settings-tab=display]").click()
    expect(enabled).not_to_be_checked()
    workspace.focus()
    page.keyboard.press("d")
    expect(theme).to_have_text("테마: 라이트")
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth+1")


def main():
    with TemporaryDirectory() as tmp, sync_playwright() as pw:
        root=Path(tmp)
        view=synthetic_view(root/"records")
        with server(root/"desktop") as (url,token,devices), pw.chromium.launch() as browser:
            with patch.object(devices.operations.diagnostics,"view",return_value=view):
                page=browser.new_page(viewport={"width":390,"height":840})
                page.goto(url+"#settings="+token)
                exercise(page)
                assert not devices.monitor.requests
                print(f"Desktop shortcut PASS: Chromium {browser.version}",flush=True)
        with service_fixture(root/"service",view) as (url,cert), pw.chromium.launch(args=[
            "--ignore-certificate-errors-spki-list="+fixture_spki(cert)
        ]) as browser:
            page=browser.new_page(viewport={"width":1200,"height":850})
            login(page,url,"operator")
            exercise(page)
            print(f"Authenticated Service shortcut PASS: Chromium {browser.version}",flush=True)


if __name__=="__main__":
    main()
