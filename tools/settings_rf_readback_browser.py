"""Real ordinary RF editor: preview/cancel, narrow save, stale tabs and HTTPS roles."""
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory

from playwright.sync_api import expect, sync_playwright

from awqm.diagnostic_view import DiagnosticView
from awqm.rf_quality_policy import RFQualityPolicy, load_rf_quality_policy, save_rf_quality_policy
from awqm.storage import Store
from tools.browser_device_validation import server
from tools.browser_validation import fixture_spki, login
from tools.ui3_incident_rf_filters import service_fixture


def panel(page):
    page.set_default_timeout(7000)
    page.locator('#nav [data-view="settings"]').click()
    from tools.ui3_routes import open_settings_category
    open_settings_category(page, "감시 및 알림")
    page.locator("#settings-collection-quality > summary").click()
    section = page.locator("#v15-quality-policy-panel")
    expect(section.get_by_role("status")).to_contain_text("저장된 공통 기준")
    return section


def save(section):
    section.get_by_role("button", name="품질 평가 정책 저장").click()


def is_write(request):
    if request.method != "POST":
        return False
    if request.url.endswith("/api/v15/rf-policy"):
        return True
    if request.url.endswith("/api/desktop/analysis"):
        try:
            body = json.loads(request.post_data or "{}")
        except (TypeError, ValueError):
            return False
        return body.get("source") == "/api/v15/rf-policy" and "fields" in body
    return False


def main():
    chrome = os.environ.get("AWQM_TEST_CHROMIUM")
    with TemporaryDirectory() as tmp, sync_playwright() as pw:
        root = Path(tmp)
        custom = RFQualityPolicy(util_watch=57, zone_watch_pct=7, noise_watch=-100,
                                 long_sustained_seconds=800, repeated_episodes_threshold=5)
        with server(root/"desktop") as (url,key,devices), pw.chromium.launch(executable_path=chrome) as browser:
            state = devices.profiles.root
            before = save_rf_quality_policy(state, custom, now=100)
            sections = []
            for _ in range(2):
                page = browser.new_page()
                page.goto(url+"#settings="+key)
                sections.append(panel(page))
            current, stale = sections
            util = current.locator('input[name="util_watch"]')
            posts = []
            current.page.on("request", lambda request: posts.append(request.url)
                            if is_write(request) else None)
            discard = current.get_by_role("button", name="편집 취소", exact=True)
            expect(discard).to_be_disabled()
            util.fill("54")
            expect(discard).to_be_enabled()
            discard.press("Enter")
            expect(util).to_have_value("57")
            expect(current.get_by_role("status")).to_contain_text("저장하지 않은 입력을 취소했습니다")
            assert load_rf_quality_policy(state) == before and not posts
            util.fill("54")
            current.get_by_role("button", name="공통 기본값 미리보기").click()
            expect(current.get_by_text("54 → 50", exact=False)).to_be_visible()
            current.get_by_role("button", name="기본값 미리보기 취소").click()
            expect(util).to_have_value("54")
            assert load_rf_quality_policy(state) == before
            current.get_by_role("button", name="공통 기본값 미리보기").click()
            current.get_by_role("button", name="입력에만 반영").click()
            expect(util).to_have_value("50")
            assert load_rf_quality_policy(state) == before
            util.fill("")
            save(current)
            assert load_rf_quality_policy(state) == before
            util.fill("50")
            save(current)
            expect(current.get_by_role("status")).to_contain_text("품질 기준 저장 확인 · 표준")
            after = load_rf_quality_policy(state)
            assert (after.util_watch, after.noise_watch, after.zone_watch_pct) == (50, -90, 7)
            assert (after.long_sustained_seconds, after.repeated_episodes_threshold) == (800, 5)
            assert len(after.history) == 1
            stale.locator('input[name="util_watch"]').fill("56")
            save(stale)
            expect(stale.get_by_role("status")).to_contain_text("저장하지 않았습니다")
            assert load_rf_quality_policy(state) == after
            assert not devices.monitor.requests
        service_root = root/"svcstate"
        save_rf_quality_policy(service_root, custom)
        with Store(service_root/"data", mode="diagnostic") as store:
            with service_fixture(root/"https", DiagnosticView(store, lambda:1797422400)) as (url,cert), pw.chromium.launch(
                    executable_path=chrome,args=["--ignore-certificate-errors-spki-list="+fixture_spki(cert)]) as browser:
                page = browser.new_page()
                login(page,url,"admin")
                section = panel(page)
                service_posts = []
                page.on("request", lambda request: service_posts.append(request.url) if is_write(request) else None)
                noise = section.locator('input[name="noise_watch"]')
                noise.fill("-125")
                section.get_by_role("button", name="편집 취소", exact=True).click()
                expect(noise).to_have_value("-100")
                assert not service_posts and load_rf_quality_policy(service_root).noise_watch == -100
                noise.fill("-130")
                save(section)
                expect(section.get_by_role("status")).to_contain_text("품질 기준 저장 확인")
                saved = load_rf_quality_policy(service_root)
                assert saved.noise_watch == -130 and saved.zone_watch_pct == 7
                assert saved.long_sustained_seconds == 800 and saved.history[-1]["actor"] == "fixture-admin"
                viewer = browser.new_page()
                login(viewer,url,"operator")
                other = panel(viewer)
                expect(other.locator('input[name="noise_watch"]')).to_have_value("-130")
                expect(other.get_by_role("button", name="품질 평가 정책 저장")).to_be_disabled()
                expect(other.get_by_role("button", name="편집 취소", exact=True)).to_be_disabled()
                code = viewer.evaluate("""async () => {
                    const headers = {"X-AWQM-View": document.body.dataset.sessionView};
                    const url = "/api/v15/rf-policy";
                    const state = await (await fetch(url, {headers})).json();
                    const csrf = document.querySelector("input[name=csrf]").value;
                    const body = new URLSearchParams({csrf, payload: JSON.stringify({
                        expected_revision: state.revision, threshold_changes: {util_watch: 58}
                    })});
                    return (await fetch(url, {method: "POST", body, headers})).status;
                }""")
                assert code == 403 and load_rf_quality_policy(service_root) == saved
    print("Desktop/HTTPS RF preview, cancel, persisted narrow patch, stale-tab rejection and operator read-only verified")


if __name__ == "__main__":
    main()
