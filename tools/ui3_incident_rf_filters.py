"""Check actual browser search and read-only RF reference filtering via the local API."""
from contextlib import contextmanager
from ipaddress import IPv4Network
from pathlib import Path
from threading import Event, Thread
from types import SimpleNamespace
from tempfile import TemporaryDirectory
from time import time
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

from playwright.sync_api import expect, sync_playwright

from awqm.audit import AuditLog
from tools.fixtures.https.auth import Auth
from awqm.diagnostic_view import DiagnosticView
from tools.fixtures.https.diagnostic_web import RestrictedTLS, handler_for
from awqm.model import Radio
from awqm.storage import Store
from tools.fixtures.https.web_config import WebConfig, cert_expiry, tls_context
from tools.browser_device_validation import server
from tools.browser_validation import PASSWORD, ROLES, fixture_spki, login
from tools.https_validation import certificate
from tools.ui3_routes import open_secondary, expand_incident_tools


def sample_view(root):
    now = int(time())
    store = Store(root, mode="diagnostic")
    for idx, (band, util, clients, offset) in enumerate([
        ("5GHz", 28, 19, 0), ("5GHz", 75, 2, 0), ("5GHz", 62, 10, 0),
        ("2.4GHz", 98, 4, 0), ("5GHz", 99, 120, -1)
    ], 1):
        ap_id = f"fixture:02:00:00:00:00:{idx:02x}"
        store.save(Radio(ap_id + ":0", ap_id, f"DEMO-RF-{idx}", "WLC-1", band,
                         44 if band == "5GHz" else 6, now + offset, util, 2, -95, clients,
                         source="aos8-cli-unvalidated"))
    view = DiagnosticView(store, lambda: now, key=b"ux-incident-rf-browser")
    pipeline = {"mode": "standard", "generation": 1, "connected": True,
                "commands": {"show ap radio-summary": {"status": "success",
                "last_success_at": now, "last_success_generation": 1,
                "sample_interval": 60, "scheduled_interval": 60}}}
    view.publish({"radio_observation": {"controllers": {"WLC-1": dict(
        pipeline=pipeline, strict_fresh=True, identified_count=4, last_db_commit_at=now)}},
        "coherent_controllers": 1, "expected_controllers": 1}, current=[])
    return view


@contextmanager
def service_fixture(root, view, *, interests=None, service_targets=None, workers=None,
                    wlc_site_names=None, wlc_site_error=False, wlc_note_proofs=None, maintenance_status=None,
                    command_timeline=None, ap_intermittent_events=None):
    root.mkdir()
    audit = AuditLog(root / "audit.db")
    auth = Auth(ROLES, lambda username, password: password == PASSWORD, audit_sink=audit.auth_event)
    cert, key = certificate(root)
    cfg = SimpleNamespace(**vars(WebConfig("127.0.0.1", "127.0.0.1:0", 0,
        (IPv4Network("127.0.0.1/32"),), "fixture", cert, key, ROLES, cert_expiry(cert, "127.0.0.1"))))
    stop = Event()
    http = RestrictedTLS(cfg, handler_for(view, auth, audit, cfg, stop=stop, interests=interests,
                                            service_targets=service_targets, workers=workers,
                                            wlc_site_names=wlc_site_names, wlc_site_error=wlc_site_error,
                                            wlc_note_proofs=wlc_note_proofs, command_timeline=command_timeline,
                                            maintenance_status=maintenance_status,
                                            ap_intermittent_events=ap_intermittent_events), tls_context(cert, key))
    cfg.authority = "127.0.0.1:" + str(http.server_port)
    thread = Thread(target=http.serve_forever, daemon=True)
    thread.start()
    try:
        yield "https://" + cfg.authority, cert
    finally:
        stop.set()
        http.shutdown()
        http.server_close()
        thread.join(5)


def check(browser, url, *, service=False):
    page = browser.new_page(viewport={"width": 1366, "height": 768})
    page.set_default_timeout(6000)
    if service:
        login(page, url, "operator")
    else:
        page.goto(url)
    tile = page.locator("[data-focus-key=overview-quality]")
    expect(tile).to_be_visible()
    expect(tile).to_contain_text("확인 필요 AP")
    tile.click()
    expect(page.locator('[data-ap-review-mode="review"]')).to_have_attribute("aria-pressed","true")
    page.locator("#ap-secondary-tools > summary").click()
    page.locator("#ap-review-rf").click()
    expect(page.get_by_role("list", name="무선 품질 주의·위험 AP 상세 목록")).to_be_visible()
    page.locator('#nav [data-view="observations"]').click()
    status_cards=page.get_by_role("group",name="AP 상태별 조회")
    page.locator("#nav [data-view=overview]").click()
    open_secondary(page, "incidents")
    current = page.locator("[data-inc-tab=current]")
    expect(current).to_be_focused()
    expand_incident_tools(page)
    if current.get_attribute("aria-selected") != "true":
        current.click()
    panel = page.locator("#inc-current-candidates")
    formal = page.locator("#inc-current-formal")
    filters = page.locator("#incident-rf-filters")
    rows = panel.locator("tbody tr")
    grouped = panel.get_by_role("list", name="무선 품질 주의·위험 AP 상세 목록")
    expect(grouped.locator(":scope > li")).to_have_count(3)
    expect(grouped.get_by_role("button", name="Radio 상세")).to_have_count(3)
    expect(panel.locator(".attention-summary")).to_contain_text("무선 품질 주의·위험 AP 3대")
    expect(filters).to_be_visible()
    expect(page.locator("#global-query")).to_be_hidden()
    expect(rows).to_have_count(4)
    expect(panel).not_to_contain_text("DEMO-RF-5")
    expect(panel).to_contain_text("조건 일치 4건")
    expect(panel).to_contain_text("기준 이내")
    formal_before = formal.inner_text()

    filters.get_by_role("button", name="사용률 75%↑").click()
    expect(rows).to_have_count(2)
    expect(rows.first).to_contain_text("DEMO-RF-4")
    filters.locator("summary").click()
    filters.get_by_label("대역").select_option("5GHz")
    expect(rows).to_have_count(1)
    expect(rows.first).to_contain_text("DEMO-RF-2")
    filters.get_by_role("button", name="단말 많은 순").click()
    expect(rows).to_have_count(3)
    expect(rows.first).to_contain_text("DEMO-RF-1")
    query = filters.get_by_role("searchbox")
    def incident_path(request):
        if service:
            path = request.url
        elif request.url.endswith("/api/desktop/analysis"):
            path = request.post_data_json.get("source", "")
        else:
            return False
        return urlsplit(path).path == "/api/incidents"
    with page.expect_request(incident_path) as pending:
        query.fill("DEMO-RF-3")
    request = pending.value
    path = request.url if service else request.post_data_json["source"]
    assert not ({"q", "band", "candidate_mode"} & parse_qs(urlsplit(path).query).keys())
    expect(rows).to_have_count(1)
    expect(rows.first).to_contain_text("DEMO-RF-3")
    expect(query).to_be_focused()
    assert formal.inner_text() == formal_before
    filters.get_by_role("button", name="이 검색 초기화").click()
    expect(rows).to_have_count(4)
    expect(query).to_have_value("")
    page.locator("[data-inc-tab=history]").click()
    expand_incident_tools(page)
    expect(page.locator("#incidents-history-host")).to_be_visible()
    expect(filters).to_have_count(0)
    page.close()


if __name__ == "__main__":
    with TemporaryDirectory() as tmp, sync_playwright() as pw, server(Path(tmp) / "desktop") as (base, token, devices):
        view = sample_view(Path(tmp) / "data")
        devices.dispatch(dict(action="configure", username="fixture", password="fixture-only-password",
                              remember=False, hosts=["192.0.2.11"]))
        with pw.chromium.launch() as browser, patch.object(devices.operations.diagnostics, "view", return_value=view):
            check(browser, base + "#settings=" + token)
        assert not devices.monitor.requests
        with service_fixture(Path(tmp) / "service", view) as (url, cert):
            # Test-only ephemeral SPKI, no trust changes for any other site.
            with pw.chromium.launch(args=["--ignore-certificate-errors-spki-list=" + fixture_spki(cert)]) as browser:
                check(browser, url, service=True)
    print("Incident RF filters Chromium: PASS (read-only scope, stale exclusion, sorting and separate incident ledger)")
