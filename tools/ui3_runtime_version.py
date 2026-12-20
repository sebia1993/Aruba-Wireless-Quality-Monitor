"""Synthetic Chromium check of existing theme persistence and the runtime version."""
import argparse
from pathlib import Path
from tools.ui3_routes import open_display_options
from tempfile import TemporaryDirectory

from playwright.sync_api import expect, sync_playwright

from awqm import __version__
from tools.browser_device_validation import server
from tools.browser_validation import fixture_spki, login
from tools.ui3_incident_rf_filters import service_fixture
from tools.ui3_wlc_scope_tabs import synthetic_view


def exercise(page, verify_version):
    theme = page.locator("#theme-toggle")
    expect(theme).to_have_text("테마: 다크")
    if verify_version:
        expect(page.locator("#awqm-runtime-version")).to_have_text("AWQM v" + __version__)
        expect(page.locator("#awqm-runtime-version")).to_be_visible()
        expect(page.locator("#awqm-settings-version")).to_be_hidden()
    page.locator("#nav [data-view=settings]").click()
    settings = open_display_options(page)
    chooser = settings.locator("#v15-display-theme")
    expect(chooser.locator('[data-setting-value="dark"]')).to_have_attribute("aria-pressed","true")
    if verify_version:
        expect(page.locator("#awqm-settings-version")).to_have_text("현재 AWQM 버전: v" + __version__)
        expect(page.locator("#awqm-settings-version")).to_be_visible()
        expect(page.locator("#awqm-runtime-version")).to_be_visible()
    chooser.locator('[data-setting-value="light"]').click()
    expect(theme).to_have_text("테마: 라이트")
    page.wait_for_function("""() => Object.keys(localStorage).some(k=>k.startsWith("awqm_ui_prefs_v1-")
      && JSON.parse(localStorage.getItem(k)).theme==="light")""")
    page.reload()
    expect(theme).to_have_text("테마: 라이트")
    expect(page.locator("html")).to_have_attribute("data-theme","light")
    expect(theme).to_have_attribute("aria-checked", "false")
    theme.press("Space")
    expect(theme).to_have_text("테마: 다크")
    expect(theme).to_have_attribute("aria-checked", "true")
    theme.press("Enter")
    expect(theme).to_have_text("테마: 라이트")
    page.locator("#nav [data-view=settings]").click()
    chooser = open_display_options(page).locator("#v15-display-theme")
    chooser.locator('[data-setting-value="system"]').click()
    expect(theme).to_have_text("테마: 시스템")
    page.emulate_media(color_scheme="dark")
    expect(theme).to_have_attribute("aria-checked", "true")
    page.emulate_media(color_scheme="light")
    expect(theme).to_have_attribute("aria-checked", "false")
    theme.click()
    expect(theme).to_have_text("테마: 다크")
    expect(chooser.locator('[data-setting-value="dark"]')).to_have_attribute("aria-pressed","true")
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth+1")


def main():
    args = argparse.ArgumentParser()
    args.add_argument("--verify-version", action="store_true")
    verify_version = args.parse_args().verify_version
    with TemporaryDirectory() as tmp, sync_playwright() as pw:
        root = Path(tmp)
        with server(root/"desktop") as (url, token, devices), pw.chromium.launch() as browser:
            page = browser.new_page(viewport={"width":390, "height":840})
            page.goto(url+"#settings="+token)
            exercise(page,verify_version)
            assert not devices.monitor.requests
            print("Desktop 390px PASS", browser.version, flush=True)
        view = synthetic_view(root/"records")
        with service_fixture(root/"service",view) as (url,cert), pw.chromium.launch(args=[
            "--ignore-certificate-errors-spki-list="+fixture_spki(cert)
        ]) as browser:
            page = browser.new_page(viewport={"width":1200, "height":850})
            login(page,url,"operator")
            exercise(page,verify_version)
            print("Authenticated Service PASS",browser.version,flush=True)


if __name__ == "__main__":
    main()
