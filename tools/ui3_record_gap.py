"""Check restart evidence through Desktop loopback and authenticated Service UI."""
from datetime import datetime, timedelta, timezone
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch

from playwright.sync_api import expect, sync_playwright

from awqm.collection_restart import begin_history
from awqm.diagnostic_view import DiagnosticView
from awqm.model import Radio
from awqm.storage import Store
from tools.browser_validation import fixture_spki, login
from tools.desktop_http_fixture import server
from tools.ui3_incident_rf_filters import service_fixture


AT = int(datetime(2025, 10, 20, 14, tzinfo=timezone(timedelta(hours=9))).timestamp())


def journey(page, url, view, *, token=None, storage=None):
    page.set_default_timeout(6000)
    def refresh():
        page.evaluate("() => window.awqmRefreshOverview()" if token else "() => refresh(true)")

    errors = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    store = view.store
    owner = "desktop" if token else "service"
    begin_history(store, owner, (AT, 1, AT+540), AT+600, 60)
    view.publish({"expected_controllers": 1})
    if token:
        page.goto(url+"#settings="+token)
    else:
        login(page, url, "operator")
    panel = page.locator("#operator-restart-gap")
    summary = panel.locator("summary")
    expect(summary).to_contain_text("새 기록 확인 중")
    expect(summary).to_contain_text("자세히 보기")
    expect(panel.locator("ul")).to_be_hidden()
    summary.press("Enter")
    expect(panel.locator("ul")).to_be_visible()
    expect(panel).to_contain_text("14:00:00 KST")
    expect(panel).to_contain_text("14:10:00 KST")
    expect(panel).to_contain_text("새로 저장된 첫 측정 미확인")
    expect(panel).to_contain_text("대기 자료 1건 재처리 확인")
    expect(panel).not_to_contain_text("새 기록 저장 확인")
    ap = "fixture:02:00:00:00:00:01"
    store.save(Radio(ap+":0", ap, "Fixture", "WLC-1", "5GHz", 44, AT+660, 45, 2, -94,
                     source="aos8-cli-unvalidated"))
    view.publish({"expected_controllers": 1})
    refresh()
    expect(summary).to_contain_text("새 기록 저장 확인 · 이전 기록 일부 미확인")
    expect(panel.locator("ul")).to_be_visible()
    expect(panel).to_contain_text("14:11:00 KST")
    expect(panel.locator("time")).to_have_count(4)
    page.set_viewport_size({"width": 390, "height": 760})
    assert panel.evaluate("(node) => node.scrollWidth <= node.clientWidth+1")
    page.set_viewport_size({"width": 1366, "height": 768})
    page.locator("#global-wlc").select_option("WLC-1")
    expect(panel).to_be_hidden()
    expect(panel).not_to_contain_text("14:11:00")
    page.locator("#global-wlc").select_option("")
    expect(summary).to_be_visible()
    expect(panel.locator("ul")).to_be_hidden()
    with patch.object(store, "snapshot", return_value=dict(store.snapshot(), pending_writes=1)):
        view.publish({"expected_controllers": 1})
    refresh()
    expect(summary).to_contain_text("저장 대기 중")
    view.publish({"paused": True}, available=False)
    refresh()
    expect(summary).to_contain_text("수집 일시 중지")
    view.publish({"paused": True, "storage_error": "synthetic-private"}, available=False)
    refresh()
    expect(summary).to_contain_text("저장 중단")
    expect(panel).not_to_contain_text("synthetic-private")
    page.locator("#noc-mode").click()
    expect(panel).to_be_hidden()
    expect(panel).not_to_contain_text("14:11:00")
    page.locator("#noc-mode").click()
    refresh()
    expect(summary).to_be_visible()
    expect(panel.locator("ul")).to_be_hidden()
    if token:
        storage.update(suspended=True, failure={"reason":"storage_recovery_conflict"})
        store.restart_gap = None
        refresh()
        expect(summary).to_contain_text("저장 중단 · 이전 기록 복구 미확인")
        expect(panel).not_to_contain_text("14:11:00")
        summary.press("Space")
        expect(panel).to_contain_text("기존 기록을 보존")
    else:
        page.context.clear_cookies()
        refresh()
        expect(panel).to_be_hidden()
        expect(panel).not_to_contain_text("14:11:00")
    assert not errors, errors


def main():
    executable = os.environ.get("AWQM_TEST_CHROMIUM")
    with TemporaryDirectory() as directory, sync_playwright() as pw:
        root = Path(directory).resolve()
        with Store(root/"local-db") as store, server(root/"local") as (url, token, devices):
            view = DiagnosticView(store, lambda: AT+720)
            devices.profiles.configure_shared("fixture", "fixture-only", False, ["192.0.2.1"])
            diagnostics = devices.operations.diagnostics
            snapshot = diagnostics.overview_snapshot
            storage = {"suspended":False}
            def health():
                status, panel = snapshot()
                return status, dict(panel, restart_gap=store.restart_gap, history_storage=dict(storage))

            with patch.object(diagnostics, "view", return_value=view), \
                 patch.object(diagnostics, "overview_snapshot", health), \
                 pw.chromium.launch(executable_path=executable) as browser:
                journey(browser.new_page(), url, view, token=token, storage=storage)
                assert not devices.monitor.requests
        targets = [SimpleNamespace(id="WLC-1", ip="192.0.2.2")]
        with Store(root/"service-db") as store:
            view = DiagnosticView(store, lambda: AT+720)
            with service_fixture(root/"service", view, service_targets=targets) as (url, cert), \
                 pw.chromium.launch(executable_path=executable,
                                    args=["--ignore-certificate-errors-spki-list="+fixture_spki(cert)]) as browser:
                journey(browser.new_page(), url, view)
        print("PASS Desktop and HTTPS Service restart evidence, synthetic data only")


if __name__ == "__main__":
    main()
