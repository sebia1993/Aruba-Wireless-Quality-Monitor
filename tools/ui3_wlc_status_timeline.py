"""Exercise 20-bin status strips in Desktop and authenticated Service on loopback."""
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch

from playwright.sync_api import expect, sync_playwright

from awqm.collection_success import CollectionSuccessWindow
from tools.browser_device_validation import server
from tools.browser_validation import fixture_spki, login
from tools.ui3_incident_rf_filters import sample_view, service_fixture


def samples(now):
    window = CollectionSuccessWindow()
    window.record(now - 361, "success")
    window.record(now - 181, "parsed", delayed=True)
    window.record(now - 5, "parsed", delayed=True)
    window.record(now, "partial")
    return window.timeline(now)


def check(card):
    expect(card.locator(".cmd-status-bar")).to_be_visible()
    expect(card.locator(".wlc-collection-timeline")).to_be_visible()
    bins = card.locator(".wlc-collection-bin")
    expect(bins).to_have_count(20)
    assert card.evaluate("""card => {
        const rect = card.getBoundingClientRect();
        return [...card.querySelectorAll(".wlc-collection-bin")].every(bin => {
            const b = bin.getBoundingClientRect();
            return b.width > 0 && b.height > 0 && b.left >= rect.left && b.right <= rect.right
                && b.top >= rect.top && b.bottom <= rect.bottom;
        });
    }""")
    expect(bins.nth(16)).to_have_attribute("data-state", "unknown")
    expect(bins.nth(17)).to_have_attribute("data-state", "success")
    expect(bins.nth(18)).to_have_attribute("data-state", "delayed")
    expect(bins.nth(19)).to_have_attribute("data-state", "failed")
    expect(bins.nth(19)).to_have_attribute("title", "3분 전~현재: 수집 실패")
    assert "최근 1시간 수집 상태" in card.get_attribute("aria-description")
    card.focus()
    expect(card).to_be_focused()
    assert not card.locator(".wlc-collection-bin[tabindex]").count()


def wlc(page, idx=1):
    return page.locator(f'.controller-card[data-controller="WLC-{idx}"]')


def run(root, pw):
    view = sample_view(root / "records")
    with server(root / "desktop") as (base, token, devices), pw.chromium.launch() as browser:
        devices.profiles.configure_shared("fixture", "fixture-only", False, ["192.0.2.1", "192.0.2.2"])
        def synthetic_metadata(ids):
            return tuple(dict(id=scope, running=True, connection="연결 성공",
                              collection_timeline=samples(4000) if scope == "WLC-1" else None)
                         for scope in ids)
        with patch.object(devices.monitor, "tray_metadata", synthetic_metadata), patch.object(
                devices.operations.diagnostics, "view", return_value=view):
            page = browser.new_page(viewport={"width": 390, "height": 760})
            page.goto(base + "#settings=" + token)
            page.locator("#nav [data-view=overview]").click()
            check(wlc(page))
            expect(wlc(page, 2).locator(".wlc-collection-bin")).to_have_count(0)
            assert not devices.monitor.requests
            version = browser.version
    status = SimpleNamespace(radio_pipeline_snapshot={"connected": True},
                             collection_timeline=lambda: samples(4000))
    with service_fixture(root / "service", view, service_targets=[
        SimpleNamespace(id="WLC-1", ip="192.0.2.1")
    ], workers={"WLC-1": status}) as (base, cert):
        with pw.chromium.launch(args=["--ignore-certificate-errors-spki-list="+fixture_spki(cert)]) as browser:
            page = browser.new_page(viewport={"width": 1366, "height": 768})
            login(page, base, "operator")
            page.locator("#nav [data-view=overview]").click()
            check(wlc(page))
            status.radio_pipeline_snapshot["paused"] = True
            page.reload()
            expect(wlc(page)).to_be_visible()
            expect(wlc(page).locator(".wlc-collection-bin")).to_have_count(0)
            assert "최근 1시간 수집 상태" not in wlc(page).get_attribute("aria-description")
    return version


if __name__ == "__main__":
    with TemporaryDirectory() as temp, sync_playwright() as pw:
        print("Synthetic WLC timeline Desktop and authenticated Service PASS:", run(Path(temp), pw))
