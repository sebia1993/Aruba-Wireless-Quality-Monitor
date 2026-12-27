"""Real loopback TLS, shared cookies, two roles, no production credentials."""
import os
from tools.ui3_routes import open_ap_mode
from tools.ui3_routes import expand_advanced_settings, expand_observation_backup
import tempfile
import threading
from ipaddress import IPv4Network
from pathlib import Path
from types import SimpleNamespace

from playwright.sync_api import expect, sync_playwright

from awqm.audit import AuditLog
from tools.fixtures.https.auth import Auth
from tools.fixtures.https.diagnostic_web import RestrictedTLS, handler_for
from tools.fixtures.https.operations import Operations
from awqm.user_interests import UserInterests
from tools.fixtures.https.web_config import WebConfig, cert_expiry, tls_context
from tools.browser_validation import (PASSWORD, ROLES, certificate, fixture, fixture_spki,
                                      login, open_advanced, submit_form, verified_get)


def logout(page, url):
    submit_form(page, url, "/auth/logout", page.get_by_role("button", name="로그아웃", exact=True))
    expect(page.locator('input[name="username"]')).to_be_visible()


def assert_revoked(page):
    expect(page.locator("#content")).to_contain_text("인증 만료")
    expect(page.locator("#role")).not_to_contain_text("admin")
    expect(page.locator("#role")).not_to_contain_text("operator")
    expect(page.locator("#cl02-history, .column-editor, #obs-hub-query")).to_have_count(0)
    expect(page.locator("#global-query")).to_have_value("")
    expect(page.locator("#theme-toggle")).to_be_disabled()
    expect(page.locator("#detailBody")).to_be_empty()


def radio(page):
    page.locator("#nav [data-view=observations]").click()
    open_ap_mode(page, "radios")
    page.locator("table[data-column-schema=obs-radios]").wait_for()


def exercise(context, url, cert, auth):
    errors = []
    context.on("page", lambda p: p.on("pageerror", lambda e: errors.append(type(e).__name__)))
    old = context.new_page()
    login(old, url, "admin")
    old.locator("#global-query").fill("private-query")
    old.locator("#nav [data-view=settings]").click()
    expand_advanced_settings(old)
    old.locator("[data-settings-tab=data]").click()
    expand_observation_backup(old)
    expect(old.locator("#service-storage")).to_contain_text("합성 크기 기준")
    expect(old.locator("#service-storage dd").first).not_to_have_text("확인 불가")
    old.get_by_role("button", name="백업 상태 및 보존 정책 조회").click()
    expect(old.locator("#content")).to_contain_text("DB 백업 및 데이터 보존")
    open_advanced(old)
    old.get_by_role("button", name="관리자 상태 조회", exact=True).click()
    expect(old.locator("#content")).to_contain_text("인증서 잔여")
    history = old.locator("#cl02-history")
    history.get_by_label("CL02 종료 기준 며칠 전").fill("1")
    history.get_by_label("CL02 조회 기간").select_option("7")
    history.get_by_role("button", name="CL02 이력 조회", exact=True).click()
    expect(history.locator("tbody tr")).to_have_count(20)
    expect(old.locator("#global-query")).to_be_hidden()
    expect(old.locator("#global-query")).to_have_value("private-query")
    # A temporarily unavailable session probe must conceal an already
    # loaded privileged screen until the original session is confirmed.
    old.route("**/api/ui-session", lambda r: r.fulfill(status=503))
    assert not old.evaluate("window.awqmCheckSession()")
    expect(history).to_be_hidden()
    expect(old.locator("#global-query")).to_be_hidden()
    old.unroute("**/api/ui-session")
    assert old.evaluate("window.awqmCheckSession()")
    expect(history.locator("tbody tr")).to_have_count(20)
    expect(history).to_be_visible()
    other = context.new_page()
    other.goto(url)
    expect(other.locator("#role")).to_contain_text("admin")
    logout(other, url)
    assert_revoked(old)
    login(other, url, "operator")
    assert verified_get(context, url, "/api/admin/status", cert)[0] == 403
    assert_revoked(old)
    other.locator("#nav [data-view=settings]").click()
    expand_advanced_settings(other)
    other.locator("[data-settings-tab=data]").click()
    expect(other.locator("#content")).to_contain_text("관리자만 조회")
    expect(other.locator("#service-storage")).to_have_count(0)
    expect(other.get_by_role("button", name="백업 상태 및 보존 정책 조회")).to_have_count(0)
    old.reload()
    radio(old)
    old.locator(".column-settings[data-schema=obs-radios]").click()
    expect(old.locator(".column-editor")).to_be_visible()
    logout(other, url)
    login(other, url, "admin")
    assert_revoked(old)
    # Cookie replacement without a DOM logout or a storage event. This also
    # verifies that a stale page cannot commit changes to its old profile.
    old.reload()
    radio(old)
    old.locator(".column-settings[data-schema=obs-radios]").click()
    editor = old.locator(".column-editor")
    editor.get_by_role("checkbox", name="NF dBm", exact=True).check()
    before = old.evaluate("JSON.stringify(localStorage)")
    cookie = context.cookies(url)[0]
    cookie["value"] = auth.login("fixture-operator", PASSWORD)
    context.add_cookies([cookie])
    touched = auth.session(cookie["value"], touch=False).touched
    status = old.evaluate("""async () => (await fetch('/api/admin/status', {
        headers:{'X-AWQM-View':document.body.dataset.sessionView}})).status""")
    assert status == 401 and auth.session(cookie["value"], touch=False).touched == touched
    status = old.evaluate("""async () => (await fetch('/api/admin/collection', {
        method:'POST', headers:{'X-AWQM-View':document.body.dataset.sessionView},
        body:new URLSearchParams({csrf:'stale'})})).status""")
    assert status == 401 and auth.session(cookie["value"], touch=False).touched == touched
    editor.get_by_role("button", name="적용", exact=True).click()
    assert_revoked(old)
    assert old.evaluate("JSON.stringify(localStorage)") == before
    other.bring_to_front()
    other.evaluate("window.dispatchEvent(new Event('focus'))")
    assert_revoked(other)
    other.reload()
    expect(other.locator("#role")).to_contain_text("operator")
    # Session probes must not extend the idle lifetime.
    token = context.cookies(url)[0]["value"]
    touched = auth.session(token, touch=False).touched
    assert other.evaluate("window.awqmCheckSession()")
    assert auth.session(token, touch=False).touched == touched
    auth.logout(token, auth.session(token, touch=False).csrf)
    other.evaluate("document.dispatchEvent(new Event('visibilitychange'))")
    assert_revoked(other)
    assert not errors, errors
    print("PASS TLS admin/operator session replacement, CL02 purge, stale writes blocked, admin 403")


def run():
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        view, audit = fixture(root), AuditLog(root / "audit.db")
        auth = Auth(ROLES, lambda u, p: p == PASSWORD, audit_sink=audit.auth_event)
        cert, key = certificate(root)
        cfg = SimpleNamespace(**vars(WebConfig("127.0.0.1", "127.0.0.1:0", 0,
            (IPv4Network("127.0.0.1/32"),), "fixture", cert, key, ROLES, cert_expiry(cert, "127.0.0.1"))))
        stop = threading.Event()
        server = RestrictedTLS(cfg, handler_for(view, auth, audit, cfg, stop=stop,
            operations=Operations(root / "operations.db", ("WLC-1", "WLC-2"), "fixture"),
            interests=UserInterests(root / "interests.db")), tls_context(cert, key))
        cfg.authority = f"127.0.0.1:{server.server_port}"
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            with sync_playwright() as pw:
                browser = pw.chromium.launch(executable_path=os.environ.get("AWQM_TEST_CHROMIUM"),args=["--ignore-certificate-errors-spki-list=" + fixture_spki(cert)])
                try:
                    exercise(browser.new_context(), "https://" + cfg.authority, cert, auth)
                finally:
                    browser.close()
        finally:
            stop.set()
            server.shutdown()
            thread.join()
            server.server_close()


if __name__ == "__main__":
    run()
