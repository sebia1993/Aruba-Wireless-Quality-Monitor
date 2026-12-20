"""End-to-end explicit WLC rollup reads with synthetic, loopback-only telemetry."""
from pathlib import Path
from tempfile import TemporaryDirectory
from time import time
from types import SimpleNamespace
from unittest.mock import Mock, patch

from playwright.sync_api import expect, sync_playwright

from awqm.daily_collection import DailyCollection
from tools.browser_device_validation import server
from tools.browser_validation import fixture_spki, login
from tools.ui3_incident_rf_filters import service_fixture
from tools.ui3_wlc_scope_tabs import synthetic_view
from tools.ui3_routes import open_secondary

ROUTE = "/api/observations/wlc-daily-collection"


def validate(page, desktop, snap):
    page.set_default_timeout(7000)
    open_secondary(page, "diagnostics")
    expect(page.locator("#content").get_by_role("button", name="새로고침", exact=True)).to_be_visible()
    choices = page.get_by_role("group", name="수집 상태별 조회")
    expect(choices.get_by_role("button", name="전체", exact=False)).to_have_attribute("aria-pressed", "true")
    picker = page.locator("#diag-wlc-filter")
    picker.select_option("WLC-1")
    panel = page.locator("#wlc-daily-collection")
    expect(panel.get_by_role("button", name="오늘 수집 집계 보기")).to_be_visible()
    assert not snap.called
    panel.get_by_role("button", name="오늘 수집 집계 보기").click()
    expect(panel).to_contain_text("완료한 수집 시도 3회")
    expect(panel).to_contain_text("평균 응답 60 ms")
    expect(panel).to_contain_text("시간 확인 2회")
    expect(panel).to_contain_text("관측 기간")
    expect(panel.locator("meter")).to_have_count(2)
    assert panel.locator("meter").evaluate_all("meters => meters.map(m => m.value)") == [0, 120]
    assert snap.call_count == 1
    assert "192.0.2." not in panel.inner_text()
    week=panel.get_by_role("button",name="최근 7일 수집 추이 보기")
    expect(week).to_be_visible()
    week.click()
    trend=panel.get_by_role("region",name="최근 7일 수집 성공률과 평균 응답")
    expect(trend.locator("tbody tr")).to_have_count(7)
    expect(trend.locator("tbody tr").nth(4)).to_contain_text("0%")
    expect(trend.locator("tbody tr").nth(4)).to_contain_text("미측정")
    expect(trend.locator("tbody tr").nth(5)).to_contain_text("미측정")
    expect(trend.locator("tbody tr").last).to_contain_text("66.7%")
    expect(trend.locator("tbody tr").last).to_contain_text("60 ms")
    assert snap.call_args.kwargs["days"]==7
    assert snap.call_count==2
    picker.select_option("WLC-2")
    panel.get_by_role("button", name="오늘 수집 집계 보기").click()
    expect(panel).to_contain_text("오늘 수집 집계 자료 없음")
    expect(panel.locator("meter")).to_have_count(0)
    status = page.evaluate("""async ({route,desktop}) => {
      const prepared = route+"?id=WLC-999";
      const response = desktop?await AwqmUnified.localResponse(prepared):
        await fetch(prepared,{headers:{"X-AWQM-View":document.body.dataset.sessionView}});
      return {status:response.status,cache:response.headers.get("cache-control")};
    }""",{"route":ROUTE,"desktop":desktop})
    assert status == {"status":404,"cache":"no-store"},status
    invalid = page.evaluate("""async ({route,desktop}) => {
      const paths=[route+"?id=WLC-1&id=WLC-2",route+"?id=",route+"?id=WLC-1&extra=1",route+"?id=WLC-1&days=6"];
      return Promise.all(paths.map(async path=>(desktop?await AwqmUnified.localResponse(path):
        await fetch(path,{headers:{"X-AWQM-View":document.body.dataset.sessionView}})).status));
    }""",{"route":ROUTE,"desktop":desktop})
    assert invalid == [400,400,400,400], invalid
    if not desktop:
        assert page.evaluate("route => fetch(route+'?id=WLC-1').then(r=>r.status)",ROUTE) == 403
    assert snap.call_count == (3 if desktop else 2)


def main():
    with TemporaryDirectory() as tmp, sync_playwright() as pw:
        root = Path(tmp)
        view = synthetic_view(root/"records")
        nightly = DailyCollection(["show cpuload", "show ap radio-summary"])
        now=int(time())
        nightly.record(now-2*86400,"show cpuload","transport_error",320)
        def snapshot(*, days=1, **_):
            return nightly.weekly_snapshot(now) if days==7 else nightly.snapshot(now)
        for cmd, state, duration in (("show cpuload", "success", 0), ("show ap radio-summary", "parsed", 120),
                                      ("show ap radio-summary", "transport_error", None)):
            nightly.record(now,cmd,state,duration)
        with server(root/"desktop") as (base, token, devices), pw.chromium.launch() as browser:
            devices.profiles.configure_shared("fixture","fixture-only",False,["192.0.2.1","192.0.2.2"])
            snap = Mock(side_effect=lambda device_id, **kwargs: snapshot(**kwargs) if device_id=="WLC-1" else None)
            devices.monitor.daily_collection_snapshot = snap
            with patch.object(devices.operations.diagnostics,"view",return_value=view):
                page = browser.new_page(viewport={"width":390,"height":820})
                page.goto(base+"#settings="+token)
                validate(page,True,snap)
            assert not devices.monitor.requests
        snap = Mock(side_effect=snapshot)
        targets = [SimpleNamespace(id="WLC-1",ip="192.0.2.1"),SimpleNamespace(id="WLC-2",ip="192.0.2.2")]
        with service_fixture(root/"service",view,service_targets=targets,workers={
            "WLC-1":SimpleNamespace(daily_collection_snapshot=snap),
        }) as (url,cert), pw.chromium.launch(args=["--ignore-certificate-errors-spki-list="+fixture_spki(cert)]) as browser:
            page = browser.new_page()
            assert page.goto(url+ROUTE+"?id=WLC-1").status == 401
            login(page,url,"operator")
            validate(page,False,snap)
    print("Daily WLC collection PASS: explicit Desktop and authenticated HTTPS reads, no device actions")


if __name__=="__main__":
    main()
