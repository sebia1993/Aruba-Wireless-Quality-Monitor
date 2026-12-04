"""Exercise the observation list, drawer and scoped download on a real fixture host."""
import csv

from playwright.sync_api import expect

from tools.browser_navigation import open_view


def check_observation_console(page, output, host):
    open_view(page, "observations")
    work = page.locator(".observation-console")
    results = work.locator(".observation-results")
    tabs = work.locator("[data-observation-tab]")
    expect(tabs).to_have_count(4 if host == "desktop" else 3)
    expect(results.locator("tbody tr")).to_have_count(50)
    expect(results).to_contain_text("102건")
    work.get_by_role("button", name="다음 페이지").click()
    expect(results).to_contain_text("2 / 3")
    work.get_by_role("button", name="이전 페이지").click()
    work.get_by_label("관측 정렬").select_option("utilization")
    # The highest-utilization stored row is on page three of the plain name list.
    expect(results.locator("tbody tr").first).to_contain_text("DEMO-BROWSER-0102")
    work.get_by_label("관측 AP 또는 WLC 검색").fill("DEMO-BROWSER-0001")
    work.get_by_role("button", name="검색 적용").click()
    expect(results.locator("tbody tr")).to_have_count(1)
    page.screenshot(path=output / ("observations-" + host + ".png"), animations="disabled")
    with page.expect_download() as download:
        work.get_by_text("Radio CSV", exact=True).click()
    assert download.value.suggested_filename == "awqm-observed-radios.csv"
    with download.value.path().open(encoding="utf-8-sig", newline="") as stream:
        data = list(csv.DictReader(stream))
    assert [row["AP"] for row in data] == ["DEMO-BROWSER-0001"]
    results.get_by_role("button", name="DEMO-BROWSER-0001").click()
    drawer = page.get_by_role("dialog", name="DEMO-BROWSER-0001")
    expect(drawer.get_by_text("사용률 (%)")).to_be_visible()
    drawer.get_by_role("button", name="품질 추세").click()
    expect(drawer.locator(".history-chart svg")).to_be_visible()
    page.screenshot(path=output / ("radio-drawer-" + host + ".png"), animations="disabled")
    drawer.get_by_role("button", name="CLI 원문").click()
    expect(drawer).to_contain_text("최근 보관 원문" if host == "desktop" else "보관하지 않습니다.")
    drawer.get_by_role("button", name="닫기").click()
    work.locator("[data-observation-tab=ap]").click()
    expect(results).to_contain_text("관측된 물리 AP")
    expect(results.locator("tbody tr")).to_have_count(1)
    work.locator("[data-observation-tab=commands]").click()
    if host == "desktop":
        expect(page.locator("#table")).to_have_value("명령 결과")
        expect(page.locator("#local-observation-pane")).to_have_attribute("open", "")
    else:
        expect(results).to_contain_text("명령별 수집 상태")
    return {"filtered_csv_rows": len(data), "drawer_history": True}
