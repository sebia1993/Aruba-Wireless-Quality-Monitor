"""AP review list at default zoom. Only synthetic observations on Desktop loopback."""
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from time import time
from unittest.mock import patch

from playwright.sync_api import expect, sync_playwright

from awqm.diagnostic_view import DiagnosticView
from awqm.incidents import Incidents
from awqm.model import Radio
from awqm.storage import Store
from tools.browser_device_validation import server


def sample(store, devices):
    """Two risky bands per AP and incomplete coverage. The fourth WLC is missing."""
    now = int(time())
    slots = [f"WLC-{n}" for n in range(1, 5)]
    devices.profiles.configure_shared("fixture", "fixture-only", False,
                                      [f"192.0.2.{n}" for n in range(1, 5)])
    rows = []
    for i in range(30):
        ap = f"site:02:00:00:00:00:{i+1:02x}"
        for k, (band, channel) in enumerate((("5GHz", 44), ("2.4GHz", 6))):
            rows.append(Radio(f"{ap}:{k}", ap, f"AP-{201+i}", slots[i//10], band, channel,
                              now, 88 if k == 0 else 21, 39 if k == 1 else 2, -94, 7,
                              source="aos8-cli-unvalidated"))
    store.save_batch(rows)
    view = DiagnosticView(store, lambda: now, incidents=Incidents(store))
    pipeline = {"mode": "standard", "generation": 1, "connected": True,
                "commands": {"show ap radio-summary": {"status": "success",
                             "last_success_at": now, "last_success_generation": 1,
                             "sample_interval": 60, "scheduled_interval": 60}}}
    controllers = {slot: dict(pipeline=pipeline, strict_fresh=True, identified_count=20,
                              last_db_commit_at=now) for slot in slots[:3]}
    view.publish({"radio_observation": {"controllers": controllers},
                  "coherent_controllers": 3, "expected_controllers": 4,
                  "registered_controllers": slots}, current=[(r.radio_id, now) for r in rows])
    return view


def capture(page, label):
    if folder := os.environ.get("AWQM_UX_EVIDENCE"):
        page.screenshot(path=str(Path(folder) / ("ap-list-" + label + ".png")))


def check(page):
    page.locator("#nav [data-view=observations]").click()
    rows = page.locator('table[data-column-schema="obs-ap"] tbody tr')
    expect(rows).to_have_count(25)
    expect(page.locator("#quality-suspect-count")).to_have_text("30대")
    expect(page.locator("#quality-unknown-count")).to_have_text("0대")
    expect(page.locator("#quality-normal-count")).to_have_text("0대")
    expect(page.locator("#quality-confirmed-count")).to_have_text("0대")
    summary = page.locator(".ap-result-summary")
    expect(summary).to_contain_text("확인 필요 AP 30대 · 이 페이지 25대")
    expect(page.locator("#quality-all-count")).to_have_text("30대")
    expect(summary).to_contain_text("통신 정지 판별 가능 0/25대")
    expect(summary).to_contain_text("소속 미확인 4대")
    assert page.locator("#obs-hub").inner_text().count("일부 자료 부족") == 1
    expect(page.locator("#ap-review-overlap")).to_have_count(0)
    expect(page.locator("#obs-radio-filter-details")).to_have_js_property("open", False)
    options = page.locator(".ap-metadata-filters")
    expect(options).to_have_js_property("open", False)
    expect(options.locator("summary")).to_have_text("상세 옵션")
    expect(options.locator(".column-settings")).to_be_hidden()
    expect(options.locator("[data-all-readings]")).to_be_hidden()
    expect(page.locator("#ap-time-search")).to_be_in_viewport(ratio=1)
    query = page.locator("#obs-hub-query")
    expect(query).to_be_in_viewport(ratio=1)
    for i in range(4):
        row = rows.nth(i)
        expect(row).to_be_in_viewport(ratio=1)
        for text in ("사용률 88%", "간섭률 39%", "연결 상태 미확인"):
            expect(row.locator(".ap-row-status")).to_contain_text(text)
        expect(row.locator(".ap-row-status time.ap-metric-time")).to_have_count(2)
        expect(row.locator("[data-ap-readings]")).to_be_in_viewport(ratio=1)
    assert rows.first.evaluate("""n=>!window.scrollY && !n.closest('.table-wrap').scrollTop &&
        document.documentElement.scrollWidth <= innerWidth && n.closest('.table-wrap').scrollWidth <=
        n.closest('.table-wrap').clientWidth + 1""")
    print("AP review: fully visible fourth row ends at", round(rows.nth(3).evaluate(
        "n=>n.getBoundingClientRect().bottom")), "of 768 CSS pixels")
    capture(page, "1366")
    review = page.locator("[data-ap-review-mode=review]")
    impact = page.locator("[data-ap-review-mode=confirmed]")
    review.focus()
    page.keyboard.press("Tab")
    expect(page.locator("[data-ap-review-mode=normal]")).to_be_focused()
    filters = page.locator("#obs-radio-filter-details > summary")
    filters.press("Enter")
    impact.focus()
    expect(impact).to_be_focused()
    page.keyboard.press("Space")
    expect(page.locator("#obs-empty-result")).to_contain_text("서비스 영향이 확인된 AP가 없습니다")
    expect(impact).to_have_attribute("aria-pressed", "true")
    expect(review).to_have_attribute("aria-pressed", "true")
    expect(rows).to_have_count(0)
    impact.press("Enter")
    expect(rows).to_have_count(25)
    expect(impact).to_have_attribute("aria-pressed", "false")
    filters.press("Enter")
    query.fill("AP-229")
    expect(rows).to_have_count(1)
    expect(rows).to_contain_text("AP-229")
    expect(impact).to_be_hidden()
    query.fill("")
    expect(rows).to_have_count(25)
    expect(review).to_have_attribute("aria-pressed", "true")
    page.set_viewport_size({"width": 390, "height": 824})
    query.scroll_into_view_if_needed()
    expect(impact).to_be_hidden()
    capture(page, "390")
    for selector in ("#obs-radio-filter-details", ".ap-metadata-filters"):
        toggle = page.locator(selector + " > summary")
        toggle.press("Enter")
        expect(page.locator(selector)).to_have_js_property("open", True)
        if selector == ".ap-metadata-filters":
            expect(options.locator(".column-settings")).to_be_visible()
            expect(options.locator("[data-all-readings]")).to_be_visible()
            capture(page, "390-expanded")
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        toggle.press("Enter")
        expect(page.locator(selector)).to_have_js_property("open", False)


def main():
    with TemporaryDirectory() as tmp, sync_playwright() as pw:
        root = Path(tmp)
        with (Store(root / "data", mode="diagnostic") as store,
              server(root / "desktop") as (url, token, devices),
              pw.chromium.launch(executable_path=os.environ.get("AWQM_TEST_CHROMIUM")) as browser):
            view = sample(store, devices)
            with patch.object(devices.operations.diagnostics, "view", return_value=view):
                page = browser.new_page(viewport={"width": 1366, "height": 768})
                errors = []
                page.on("pageerror", lambda error: errors.append(str(error)))
                page.goto(url + "#settings=" + token)
                check(page)
                assert not errors and not devices.monitor.requests, errors
                print(f"AP list density, counts, keyboard, mobile PASS · Chromium {browser.version}")


if __name__ == "__main__":
    main()
