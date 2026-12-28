"""A05/A06: actual AP-entry default must not automatically include normal APs.

Synthetic saved observations only. Before/after captures are optional and use
the identical scope. No extra SSH, fabricated API results, or operating data.
"""
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from playwright.sync_api import expect, sync_playwright

from tools.browser_device_validation import server
from tools.ui3_ap_area_health_cards import sample_view
from tools.ui3_routes import open_secondary


def exercise(page, evidence=None, confirmed_case=None, view=None):
    page.set_default_timeout(12000)
    page.locator("#nav [data-view=observations]").click()
    cards = page.get_by_role("group", name="AP 상태별 조회")
    expect(cards).to_be_visible()
    listing = page.locator('table[data-column-schema="obs-ap"] tbody')
    expect(listing).to_be_visible()
    # Snapshot the entry before switching views; normal rows may not be in
    # future default result. Explicit full-list retrieval must retain them.
    labels = cards.get_by_role("button").all_text_contents()
    expect(cards.get_by_role("button")).to_have_count(4)
    for mode, count in (("review",3),("normal",1),("unknown",2),("all",6)):
        expect(cards.locator(f"[data-ap-review-mode={mode}] [data-quality-count]")).to_have_text(f"{count}대")
    # Service impact is a subset of the three APs to review.
    filters = page.locator("#obs-radio-filter-details > summary")
    filters.press("Enter")
    impact_filter = page.get_by_role("button", name="서비스 영향 확인 AP", exact=True)
    expect(impact_filter).to_be_visible()
    expect(impact_filter.locator("[data-quality-count]")).to_have_text("1대")
    filters.press("Enter")
    initial = listing.inner_text()
    suspected=listing.get_by_role("row").filter(has_text="AP-3F-02")
    expect(suspected).to_contain_text("통신 정지 의심(Hang)")
    expect(suspected).to_contain_text("유효 관측 11분")

    ledger=listing.get_by_role("row").filter(has_text="Ledger fixture Down")
    expect(ledger).to_have_count(1)
    expect(ledger).to_contain_text("AP 연결 끊김")
    expect(ledger).to_contain_text("미측정")
    link=ledger.get_by_role("button",name="Ledger fixture Down",exact=True)
    expect(link).to_be_visible()
    link.click()
    historical=page.locator("#detailBody #availability-detail")
    expect(historical).to_contain_text("Ledger fixture Down")
    expect(historical).to_contain_text("현재 RF 관측")
    page.locator("#close").click()
    expect(link).to_be_focused()
    def capture(name):
        if evidence:
            page.screenshot(path=str(evidence / (name+".png")),full_page=True)
    capture("app-01")
    full = cards.get_by_role("button", name="전체 AP", exact=False)
    full.click()
    normal = listing.get_by_role("button", name="AP-3F-03", exact=True)
    expect(normal).to_be_visible()
    normal.click()
    drawer = page.locator("#detailBody")
    expect(drawer.get_by_role("heading", name="AP-3F-03 · AP 요약")).to_be_visible()
    summary=drawer.get_by_role("region",name="현재 문제와 판단 근거")
    expect(summary).to_be_visible()
    expect(summary).to_contain_text("다음 확인:")
    expect(summary).to_contain_text("서비스 영향")
    expect(summary).not_to_contain_text("서비스 영향 확인 상태")
    capture("app-02")
    page.keyboard.press("Escape")
    listing.get_by_role("button",name="AP-3F-01",exact=True).click()
    expect(drawer.get_by_role("heading",name="AP-3F-01 · AP 요약")).to_be_visible()
    expect(summary).to_contain_text("AP 연결 끊김")
    expect(summary).to_contain_text("아직 회복이 관측되지 않았습니다")
    expect(summary).not_to_contain_text("영향 확인 시각 미확인")
    expect(summary).to_contain_text("미측정")
    capture("app-02-composite")
    page.keyboard.press("Escape")
    open_secondary(page,"incidents")
    expect(page.get_by_role("tab",name="미종결 기록")).to_be_visible()
    expect(page.locator("#incident-index")).to_be_visible()
    index=page.locator("#incident-index")
    expect(index.get_by_role("columnheader",name="다음 조치 · 당시 근거")).to_be_visible()
    expect(index.get_by_role("row").filter(has_text="fixture-closed-check")).to_have_count(0)
    index.locator("#incident-open-followup").click()
    expect(page.get_by_role("tab",name="기간별 기록")).to_have_attribute("aria-selected","true")
    expect(index.get_by_role("row").filter(has_text="종료 · 남은 점검")).to_have_count(1)
    expect(index.get_by_role("row").filter(has_text="종료 · 남은 점검")).to_contain_text("fixture-operator")
    capture("app-03-follow-up")
    page.get_by_role("tab",name="미종결 기록").click()
    expect(page.get_by_role("tab",name="미종결 기록")).to_have_attribute("aria-selected","true")
    capture("app-03")
    page.locator("#nav [data-view=observations]").click()
    cards.get_by_role("button",name="전체 AP",exact=False).click()
    area=page.locator('[data-focus-key^="operator-ap-area-chip-"]').filter(has_text="AP-3F")
    expect(area).to_have_count(1)
    metadata=page.locator(".ap-metadata-filters")
    if metadata.get_attribute("open") is None:
        metadata.locator("summary").click()
    area.click()
    expect(area).to_have_attribute("aria-pressed","true")
    model=page.locator('[data-focus-key^="operator-ap-model-"]').filter(has_text="AP-535")
    expect(model).to_be_visible()
    model.click()
    expect(model).to_have_attribute("aria-pressed","true")
    expect(page.locator('[data-focus-key="operator-ap-model-all"]')).to_have_attribute("aria-pressed","false")
    expect(listing.get_by_role("row").filter(has_text="Ledger fixture Down")).to_have_count(0)
    metadata.locator("summary").press("Enter")
    expect(model).to_be_hidden()
    applied=page.get_by_role("group",name="적용 중인 필터")
    expect(applied).to_contain_text("구역: AP-3F")
    expect(applied).to_contain_text("모델: AP-535")
    page.locator("#nav [data-view=overview]").click()
    page.locator("#noc-mode").click()
    noc=page.locator(".operator-noc")
    expect(noc).to_be_visible()
    impact=noc.get_by_role("region",name="서비스 영향 확인 장애")
    expect(impact).to_be_visible()
    if confirmed_case:
        expect(impact).to_contain_text(confirmed_case)
        expect(impact).to_contain_text("AP-3F-01")
        expect(impact).to_contain_text("최근 확인")
        expect(impact).to_contain_text("영향 확인")
        expect(impact).not_to_contain_text("영향 확인 미확인")
        expect(impact).to_contain_text("조치 중")
        expect(impact.get_by_role("button",name="사건 원본 보기")).to_have_count(1)
    if confirmed_case and view is not None:
        # The collector may be paused with an independently confirmed
        # incident still open. Exact current AP rows must be withheld;
        # the previously authorized case must remain pinned.
        with view.lock:view.meta["paused"]=True
        try:
            page.evaluate("() => window.awqmRefreshOverview()")
            expect(impact).to_contain_text(confirmed_case)
            expect(impact).to_contain_text("일부 범위")
            expect(noc.locator(".operator-noc-card")).to_have_count(0)
        finally:
            with view.lock:view.meta["paused"]=False
            page.evaluate("() => window.awqmRefreshOverview()")
        expect(impact).to_contain_text(confirmed_case)
    hang_card=noc.locator(".operator-noc-card").filter(has_text="AP-3F-02")
    expect(hang_card).to_contain_text("통신 정지 의심(Hang)")
    expect(hang_card).to_contain_text("관측 경과 11분")
    card=noc.locator(".operator-noc-card").filter(has_text="Ledger fixture Down")
    expect(card).to_have_count(1)
    expect(card).to_contain_text("AP 끊김")
    expect(card).to_contain_text("미측정")
    expect(noc.locator(".operator-noc-card").filter(has_text="AP-3F-03")).to_have_count(0)
    capture("app-04")
    # Secondary RF/connection source remains reachable without replacing
    # the confirmed-impact header or adding a top-level menu.
    switch=noc.get_by_role("button",name="RF·연결 전체 근거 보기",exact=True)
    expect(switch).to_be_visible()
    switch.click()
    expect(noc).to_have_attribute("data-evidence-mode","true")
    expect(impact).to_be_visible()
    if confirmed_case: expect(impact).to_contain_text(confirmed_case)
    expect(noc.locator(".operator-noc-card").filter(has_text="Ledger fixture Down")).to_have_count(1)
    noc.get_by_role("button",name="확인 필요 AP 목록으로",exact=True).click()
    expect(noc).to_have_attribute("data-evidence-mode","false")
    expect(impact).to_be_visible()
    capture("app-04")
    if confirmed_case:
        impact.get_by_role("button",name="사건 원본 보기").click()
        index=page.locator("#incident-index")
        expect(index).to_contain_text("선택한 정확한 사건")
        expect(index).to_contain_text(confirmed_case)
        expect(index.get_by_role("row").filter(has_text="AP-3F-01")).to_have_count(1)
        capture("app-04-case")
        page.go_back()
        expect(impact).to_contain_text(confirmed_case)
    noc.get_by_role("button",name="확인 필요 AP 보기",exact=True).click()
    expect(cards.get_by_role("button",name="확인 필요",exact=False)).to_have_attribute("aria-pressed","true")
    expect(page.locator('[data-focus-key="operator-ap-area-chip-all"]')).to_have_attribute("aria-pressed","true",timeout=15000)
    expect(page.locator('[data-focus-key="operator-ap-model-all"]')).to_have_attribute("aria-pressed","true",timeout=15000)
    expect(listing.get_by_role("row").filter(has_text="Ledger fixture Down")).to_have_count(1)
    expect(listing.get_by_role("button",name="AP-3F-03",exact=True)).to_have_count(0)
    page.go_back()
    expect(noc.locator(".operator-noc-card").filter(has_text="Ledger fixture Down")).to_have_count(1)
    stages=noc.locator(".operator-noc-counts")
    held=stages.locator("div").filter(has_text="보류·예외")
    expect(held.locator("dd")).to_contain_text("1건")
    held.get_by_role("button",name="보류·예외 보기",exact=True).click()
    expect(page.get_by_role("group",name="현재 사건 처리 단계").get_by_role("button",name="보류·예외",exact=False)).to_have_attribute("aria-pressed","true")
    expect(page.locator("#incident-index tbody tr")).to_have_count(1)
    expect(page.locator("#incident-index tbody tr")).to_contain_text("AP-3F-02")
    page.go_back()
    expect(noc).to_be_visible()
    noc.get_by_role("button",name="조치 필요 보기",exact=True).click()
    expect(page.get_by_role("tab",name="미종결 기록")).to_be_visible()
    expect(page.get_by_role("group",name="현재 사건 처리 단계").get_by_role("button",name="조치 필요",exact=False)).to_have_attribute("aria-pressed","true")
    # The requested initial default is the review set, not all APs. A
    # measured normal AP is a negative control; it remains on explicit All.
    assert "AP-3F-03" not in initial, (
        "A05/A06 baseline: normal AP is shown on initial AP list; "
        f"existing entry labels: {labels!r}")
    assert any("확인 필요" in label for label in labels), labels
    assert not any("서비스 영향 확인" in label for label in labels), labels


def check_noc_case_band_scope(page):
    page.locator("#nav [data-view=overview]").click()
    page.locator("#noc-mode").click()
    page.locator("#noc-detail-mode").click()
    band=page.get_by_label("클러스터 RF 요약 대역",exact=True)
    expect(band).to_be_visible()
    band.select_option("2.4GHz")
    expect(band).to_have_value("2.4GHz")
    with page.expect_response(lambda r:r.request.method=="POST" and "rf_band=2.4GHz" in str(r.request.post_data_json)
            and "noc_current=1" in str(r.request.post_data_json)) as received:
        page.locator("#noc-detail-mode").click()
    assert received.value.status==200
    noc=page.locator(".operator-noc")
    expect(noc.locator(".operator-noc-card").filter(has_text="AP-3F-02")).to_have_count(1)
    expect(noc.locator(".operator-noc-card").filter(has_text="AP-3F-01")).to_have_count(0)
    total=noc.locator('[aria-label="장애 처리 현황 집계"]')
    entry=total.locator("div").filter(has_text="현재 사건")
    import re
    match=re.search(r"(\d+)건",entry.locator("dd").inner_text())
    assert match,entry.inner_text()
    counted=int(match.group(1))
    assert counted>0
    with page.expect_response(lambda r:r.request.method=="POST" and "noc_cohort=1" in str(r.request.post_data_json)) as case_response:
        entry.get_by_role("button",name="현재 사건 보기",exact=True).click()
    from urllib.parse import urlsplit,parse_qs
    query=parse_qs(urlsplit(case_response.value.request.post_data_json["source"]).query)
    assert int(query["end"][0])-int(query["start"][0])==366*86400
    assert query["noc_band"]==["2.4GHz"]
    rows=page.locator("#incident-index tbody tr")
    expect(rows).to_have_count(counted)
    expect(rows.filter(has_text="AP-3F-01")).to_have_count(0)
    assert all("AP-3F-02" in row for row in rows.all_text_contents())
    expect(page.get_by_text("NOC 선택 범위 · 2.4GHz",exact=True)).to_be_visible()
    page.get_by_role("button",name="NOC 범위 해제",exact=True).click()
    expect(rows).to_have_count(4)
    print("NOC_SCOPE_FIXTURE",f"counted={counted}, destination={counted}, explicit clear=4",flush=True)

def run(scope_only=False):
    evidence = os.environ.get("AWQM_AP_INCIDENT_EVIDENCE")
    target = Path(evidence) if evidence else None
    if target:
        target.mkdir(parents=True,exist_ok=True)
    with TemporaryDirectory() as tmp, sync_playwright() as pw:
        root = Path(tmp)
        view = sample_view(root/"records",bands={2:"2.4GHz"} if scope_only else None)
        try:
            now=int(view.clock())
            view.store.stability.configure({"enabled":True,"scopes":[dict(site="fixture",scope="east",
                controllers=["WLC-1"],skew=30,uptime_verified=False)]},
                actor="fixture",version=0,now=now-30,reason="synthetic")
            with view.store.stability.write() as tx:
                uid="fixture:02:00:00:00:ff:01"
                tx.put("watermarks",uid,dict(uid=uid,site="fixture",scope="east",controller="WLC-1",
                    service="service",name="Ledger fixture Down",at=now,deadline=now+600,
                    state="DOWN",severity="warning",risk="R0",last_valid=now,metrics={}))
                matched="fixture:02:00:00:00:00:01"
                tx.put("watermarks",matched,dict(uid=matched,site="fixture",scope="east",controller="WLC-1",
                    service="service",name="AP-3F-01",at=now,deadline=now+600,state="DOWN",
                    severity="warning",risk="R0",last_valid=now,down_since=now-30,metrics={}))
                normal="fixture:02:00:00:00:00:03"
                tx.put("watermarks",normal,dict(uid=normal,site="fixture",scope="east",controller="WLC-1",
                    service="service",name="AP-3F-03",at=now,deadline=now+600,state="UP",
                    severity="normal",risk="R0",last_valid=now,metrics={}))
                tx.put("peers","east",dict(at=now,state="success",scope="east"))
                event="fixture-closed-check"
                tx.put("incidents",event,dict(uid=uid,site="fixture",scope="east",controller="WLC-1",
                    name="Ledger fixture Down",kind="STATE_DOWN",state="closed",at=now-45,
                    started_at=now-150,recovered_at=now-60,inspection="fixture-review"))
                tx.put("inspections","fixture-review",dict(uid=uid,controller="WLC-1",at=now-44,
                    state="working",assignee="fixture-operator",linked=[event]))
                event="fixture-open-check"
                tx.put("incidents",event,dict(uid=matched,site="fixture",scope="east",controller="WLC-1",
                    name="AP-3F-01",kind="STATE_DOWN",state="open",at=now-5,started_at=now-30))
                held="fixture:02:00:00:00:00:02"
                tx.put("incidents","fixture-held-check",dict(uid=held,site="fixture",scope="east",controller="WLC-1",
                    name="AP-3F-02",kind="STATE_DOWN",state="HELD",at=now-6,started_at=now-60))
            from awqm.hang_store import HangStore
            hang=HangStore(view.store,clock=lambda:now)
            confirmed=hang.record_observation(dict(ap_key=matched,owner_wlc_ip="192.0.2.1",cluster_group="fixture",
                session_gen="1",run_id="hfixture",source_cmd="association",radio_id="radio-fixture",
                observed_utc=now-30,observation_quality="OBSERVED",entry_reason="H03_CLIENT_ANOMALY",
                stage="WATCH",evidence={"before":25,"after":3}))
            # Two valid observations of one exact open suspected incident;
            # elapsed is the observed interval, not a service outage claim.
            suspected="fixture:02:00:00:00:00:02"
            for index,at in enumerate((now-660,now)):
                hang.record_observation(dict(ap_key=suspected,owner_wlc_ip="192.0.2.1",
                    cluster_group="fixture",session_gen="1",run_id=f"hang-observed-{index}",
                    source_cmd="show ap active details",radio_id="",observed_utc=at,
                    observation_quality="OBSERVED",entry_reason="H01_AP_MISSING",
                    stage="SUSPECTED" if not index else "SUSTAINED",evidence={}))
            revision=hang.detail(confirmed)["current_revision"]
            case=hang.operator_action(dict(request_id="impact-fixture",action_type="CONFIRM_IMPACT",symptom_type="CONNECTION_FAILURE",
                incident_id=confirmed,base_revision=revision,action_utc=now-10),actor="fixture")
            case=hang.operator_action(dict(request_id="mitigation-fixture",action_type="MITIGATION",
                incident_id=confirmed,base_revision=case["current_revision"],action_utc=now-5),actor="fixture")
            with server(root/"desktop") as (url,token,devices), pw.chromium.launch(
                    executable_path=os.environ.get("AWQM_TEST_CHROMIUM")) as browser:
                devices.profiles.configure_shared("fixture","fixture-only",False,["192.0.2.1"])
                # Synthetic cached model identity, read-only; no fake API response.
                devices.monitor.states["WLC-1"]={"running":False,"_ap_model_identity":{
                    "02:00:00:00:00:01":"AP-535","02:00:00:00:00:02":"AP-535",
                    "02:00:00:00:00:03":"AP-515"}}
                real_overview=devices.operations.overview
                def overview(view_arg, filters):
                    data=real_overview(view_arg,filters)
                    # Fixture supplies RF cluster display controls, without
                    # replacing or fabricating the actual case projection.
                    if scope_only:
                        data["rf_clusters"]={"published_at":now,"groups":[dict(group="fixture-rf",label="SYNTHETIC",confirmed_members=1,observed_members=1,registered_controllers=1)]}
                    return data
                with patch.object(devices.operations.diagnostics,"view",return_value=view), patch.object(devices.operations,"overview",side_effect=overview):
                    page=browser.new_page(viewport={"width":1366,"height":768})
                    page.goto(url+"#settings="+token)
                    try:
                        if scope_only:check_noc_case_band_scope(page)
                        else:exercise(page,target,confirmed,view)
                    finally:
                        assert not devices.monitor.requests
        finally:
            view.store.close()


if __name__=="__main__":
    import sys
    if "--noc-scope-only" in sys.argv:
        run(scope_only=True)
    else:
        run()
        run(scope_only=True)
