"""Synthetic HTTPS sharing: current screen, scoped safe filters, no privileged links."""
from tools.ui3_routes import open_ap_mode, expand_ap_filters
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.parse import parse_qs, urlsplit

from playwright.sync_api import expect, sync_playwright

from tools.browser_validation import fixture_spki, login
from tools.ui3_incident_rf_filters import service_fixture
from tools.ui3_routes import open_secondary, expand_incident_tools
from tools.ui3_wlc_scope_tabs import synthetic_view


def verify(page, new_page, base):
    control = page.locator(".topbar #operator-current-page-link")
    expect(control).to_be_visible()

    def copy():
        control.click()
        expect(control).to_have_text("링크 복사됨 ✓")
        value = page.evaluate("navigator.clipboard.readText()")
        assert urlsplit(value).path == "/" and not urlsplit(value).query
        assert urlsplit(value).netloc == urlsplit(base).netloc
        return value, parse_qs(urlsplit(value).fragment)

    _, state = copy()
    assert state == {"share": ["1"], "view": ["overview"]}
    assert urlsplit(page.url).fragment=="share=1&view=overview"
    page.locator('#nav [data-view="observations"]').click()
    open_ap_mode(page, "radios")
    page.wait_for_function("new URLSearchParams(location.hash.slice(1)).get('tab')==='radios'")
    page.locator("#wlc-quick-scope").get_by_role("button", name="WLC-2", exact=True).click()
    expand_ap_filters(page)
    page.locator('[data-operator-band="5GHz"]').click()
    page.wait_for_function("new URLSearchParams(location.hash.slice(1)).get('band')==='5GHz'")
    assert "WLC-2" not in page.url
    page.reload()
    expect(page.locator("#ap-mode-radios")).to_have_attribute("aria-pressed","true")
    expect(page.locator("#obs-hub-band")).to_have_value("5GHz")
    page.go_back()
    expect(page.locator("#content [data-overview-region]")).to_have_count(3)
    page.go_forward()
    expect(page.locator("#ap-mode-radios")).to_have_attribute("aria-pressed","true")
    expect(page.locator("#obs-hub-band")).to_have_value("5GHz")
    page.evaluate("history.replaceState(history.state,'','/?private=FIXTURE#credentials=NEVER_COPY')")
    copied, state = copy()
    assert state["view"] == ["observations"] and state["tab"] == ["radios"]
    assert state["band"] == ["5GHz"]
    assert all(x not in copied for x in ("WLC-2","private","FIXTURE","credentials","NEVER_COPY"))
    login(new_page, base, "admin", "#" + urlsplit(copied).fragment)
    expect(new_page.locator("#ap-mode-radios")).to_have_attribute("aria-pressed","true")
    expect(new_page.locator("#obs-hub-band")).to_have_value("5GHz")
    expect(new_page.locator("#global-wlc")).to_have_value("")
    open_secondary(page, "incidents")
    page.locator('[data-inc-tab="history"]').click()
    expand_incident_tools(page)
    page.locator('[data-inc-panel="manual"]').click()
    expect(control).to_be_hidden()
    page.locator('[data-inc-tab="history"]').click()
    expect(control).to_be_visible()
    _, state = copy()
    assert state == {"share": ["1"], "view": ["incidents"], "tab": ["history"]}
    page.locator('#nav [data-view="settings"]').click()
    page.get_by_role("navigation", name="설정 바로가기").get_by_role("button", name="장비 관리", exact=True).click()
    expect(control).to_be_hidden()
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth+1")


def main():
    with TemporaryDirectory() as tmp, sync_playwright() as pw:
        root = Path(tmp)
        view = synthetic_view(root/"records")
        with service_fixture(root/"service", view) as (base, cert), pw.chromium.launch(
            args=["--ignore-certificate-errors-spki-list=" + fixture_spki(cert)]
        ) as browser:
            with browser.new_context(viewport={"width":390,"height":840},
                                     permissions=["clipboard-read","clipboard-write"]) as ctx:
                page=ctx.new_page()
                login(page, base, "operator")
                verify(page, browser.new_page(), base)
    print("Authenticated Service current page share: PASS")


if __name__ == "__main__":
    main()
