"""Real Chromium contract for display-only keyboard shortcuts."""
from tools.ui3_routes import open_ap_mode, open_display_options, expand_ap_filters
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from playwright.sync_api import expect, sync_playwright

from tools.browser_device_validation import server
from tools.browser_validation import fixture_spki, login
from tools.ui3_incident_rf_filters import service_fixture
from tools.ui3_wlc_scope_tabs import synthetic_view


def exercise(page):
    page.set_default_timeout(6500)
    removed = page.locator("#operator-display-freeze,#operator-apply-update,#refresh")
    theme = page.locator("#theme-toggle")
    workspace = page.locator("#workspace")
    find = page.locator("#global-query")
    expect(removed).to_have_count(0)
    workspace.focus()
    page.keyboard.press("/")
    expect(find).to_be_focused()
    page.keyboard.type("afrd/?")
    expect(find).to_have_value("afrd/?")
    expect(theme).to_have_text("테마: 다크")
    find.fill("")
    workspace.focus()
    for key in ("f", "r"):
        assert workspace.evaluate("""(node,key)=>node.dispatchEvent(
            new KeyboardEvent("keydown",{key,bubbles:true,cancelable:true}))""",key)
    expect(removed).to_have_count(0)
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
    open_ap_mode(page, "ap")
    expand_ap_filters(page)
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
    open_display_options(page)
    enabled=page.locator("#v15-display-shortcuts")
    expect(enabled.locator('[data-setting-value="true"]')).to_have_attribute("aria-pressed","true")
    enabled.locator('[data-setting-value="false"]').click()
    page.reload()
    nav.locator("[data-view=settings]").click()
    open_display_options(page)
    expect(enabled.locator('[data-setting-value="false"]')).to_have_attribute("aria-pressed","true")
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
