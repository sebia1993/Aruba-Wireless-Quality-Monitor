"""Desktop overview and AP list must share one authorized, deduplicated cohort."""
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from time import time
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

from playwright.sync_api import expect, sync_playwright

from awqm.diagnostic_view import DiagnosticView
from awqm.incidents import Incidents
from awqm.model import Radio
from awqm.storage import Store
from tools.browser_device_validation import server


def open_review_overview(page, base, token, expected):
    """Check the first scoped AP response separately from the resulting DOM."""
    def is_review(response):
        req = response.request
        if req.method != "POST" or urlsplit(req.url).path != "/api/desktop/analysis":
            return False
        url = urlsplit(req.post_data_json.get("source", ""))
        params = parse_qs(url.query)
        return (url.path == "/api/observations/aps" and params.get("review") == ["review"]
                and params.get("size") == ["3"])

    # The page load event does not wait for the desktop session and its AP
    # request. Subscribe before navigation, including when loopback is fast.
    with page.expect_response(is_review, timeout=15000) as first:
        page.goto(base+"#settings="+token)
    response = first.value
    assert response.ok, ("First AP summary response", response.status)
    observed = response.json()["review_summary"]["review"]
    assert observed == expected, ("Scoped AP count", expected, observed)


def check(browser, root, count):
    now = int(time())
    store = Store(root / "data", mode="diagnostic")
    view = DiagnosticView(store, lambda: now, incidents=Incidents(store))
    wlcs = ["WLC-1", "WLC-2"]
    rows = []
    for i in reversed(range(8)):
        physical = f"site:02:00:00:00:00:{i+1:02x}"
        for slot, (band, channel) in enumerate((("5GHz", 44), ("2.4GHz", 6))):
            rows.append(Radio(f"{physical}:{slot}", physical, f"AP-{101+i}", wlcs[i // 4],
                              band, channel, now, 92 if i < count else 10, 2, -94, 7,
                              source="aos8-cli-unvalidated"))
    store.save_batch(rows)
    pipeline = {"mode": "standard", "generation": 1, "connected": True,
                "commands": {"show ap radio-summary": {"status": "success",
                             "last_success_at": now, "last_success_generation": 1,
                             "sample_interval": 60, "scheduled_interval": 60}}}
    view.publish({"radio_observation": {"controllers": {
        wlc: dict(pipeline=pipeline, strict_fresh=True, identified_count=8, last_db_commit_at=now)
        for wlc in wlcs}}, "coherent_controllers": 2, "expected_controllers": 2,
        "registered_controllers": wlcs}, current=[(r.radio_id, now) for r in rows])
    try:
        with server(root) as (base, token, devices):
            devices.profiles.configure_shared("fixture", "fixture-only", False,
                                              ["192.0.2.1", "192.0.2.2"])
            for wlc in wlcs:
                devices.monitor.states[wlc] = dict(running=True,connection="연결 성공",stale=False,
                                                   observed_at=now,next_poll_at=now+60)
            with patch.object(devices.operations.diagnostics, "view", return_value=view):
                page = browser.new_page(viewport={"width": 1366, "height": 768})
                page.set_default_timeout(6000)
                errors, reads = [], []
                def capture(req):
                    if req.method == "POST" and urlsplit(req.url).path == "/api/desktop/analysis":
                        url = urlsplit(req.post_data_json.get("source", ""))
                        if url.path == "/api/observations/aps":
                            reads.append(parse_qs(url.query))
                page.on("pageerror", lambda exc: errors.append(str(exc)))
                page.on("request", capture)
                open_review_overview(page, base, token, count)
                quality = page.locator("[data-focus-key=overview-quality]")
                preview = page.locator("#overview-review-preview")
                expect(quality.locator("strong")).not_to_have_text("조회 중")
                if count:
                    expect(quality.locator("strong")).to_have_text(f"{count}대")
                expect(preview.locator("button")).to_have_text([f"AP-{101+i}" for i in range(min(count, 3))])
                expect(preview.locator(".review-remaining")).to_have_count(int(count > 3))
                if count > 3:
                    expect(preview).to_contain_text(f"나머지 {count-3}대")
                    expect(preview).to_contain_text(f"무선 품질 이상 {count-3}대")
                if count == 7:
                    assert len(reads) == 1 and reads[0]["size"] == ["3"], reads
                    if capture_dir := os.environ.get("AWQM_PREVIEW_OUTPUT"):
                        expect(preview).to_be_in_viewport(ratio=0.95)
                        page.screenshot(path=Path(capture_dir)/"overview.png")
                    preview.locator("button").first.click()
                    expect(page.locator("#detail")).to_contain_text("AP-101")
                    page.locator("#close").click()
                    page.set_viewport_size({"width": 390, "height": 844})
                    expect(preview).to_be_visible()
                    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth + 1")
                    page.set_viewport_size({"width": 1366, "height": 768})
                    quality.click()
                    expect(page.locator("#quality-suspect-count")).to_contain_text("7대")
                    expect(page.locator("button[data-physical-ap]")).to_have_count(7)
                if not count:
                    expect(preview).to_be_hidden()
                assert not errors, errors
                page.close()
            assert not devices.monitor.requests
    finally:
        store.close()


def run():
    with sync_playwright() as pw:
        browser = pw.chromium.launch(executable_path=os.environ.get("AWQM_TEST_CHROMIUM"))
        try:
            for count in (7, 0, 1, 3, 4):
                with TemporaryDirectory() as work:
                    check(browser, Path(work), count)
        finally:
            browser.close()


if __name__ == "__main__":
    run()
