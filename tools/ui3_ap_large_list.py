"""Verify the existing AP paging and refresh coalescing on 624 synthetic APs."""
from tools.ui3_routes import open_ap_equipment
from tools.ui3_routes import open_all_ap, open_ap_mode
from base64 import urlsafe_b64encode
import csv
import json
import os
import re
import sys
import tempfile
import time
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

from playwright.sync_api import expect, sync_playwright

from awqm.diagnostic_view import DiagnosticView
from awqm.hang_investigation import HangInvestigationManager
from awqm.observations_view import ap_detail
from awqm.model import Radio
from awqm.radio_observation_status import RADIO_COMMAND
from awqm.storage import Store
from tools.browser_device_validation import server
from tools.browser_validation import fixture_spki, login
from tools.ui3_incident_rf_filters import service_fixture

COUNT = 624


def ap_source(request):
    url = urlsplit(request.url)
    if url.path.endswith("/api/desktop/analysis") and request.method == "POST":
        body = request.post_data_json
        url = urlsplit(body.get("source", "") if isinstance(body, dict) else "")
    params = parse_qs(url.query)
    # Returning from detail can look up recent AP labels when the WLC changes.
    # This independent request carries IDs, no paging or result table.
    return params if url.path == "/api/observations/aps" and "recent" not in params else None


def check(page, *, service=False):
    page.set_default_timeout(6500)
    errors, calls, latencies = [], [], []
    page.on("pageerror", lambda exc: errors.append(str(exc)))
    page.on("request", lambda req: calls.append(p) if (p := ap_source(req)) is not None else None)
    clock_start = datetime.now(timezone.utc)
    page.clock.install(time=clock_start)
    page.locator("#nav [data-view=observations]").click()
    open_ap_mode(page, "ap")
    open_all_ap(page)
    body = page.locator(".obs-hub-body")
    rows = body.locator('table[data-column-schema="obs-ap"] tbody tr')
    pager = body.locator(".pager")

    def measure(operate, expected_rows, counter):
        start = time.monotonic()
        operate()
        expect(pager).to_contain_text(counter)
        expect(rows).to_have_count(expected_rows)
        latencies.append(round((time.monotonic()-start)*1000))
        assert all(p["size"] == ["50"] for p in calls), calls

    expect(rows).to_have_count(25)
    expect(pager).to_contain_text("1 / 25 · 624건")
    # The overview may finish its three-AP preview while AP status opens.
    if calls and calls[0].get("size") == ["3"]:
        summary = calls.pop(0)
        assert summary["review"] == ["review"] and summary["page"] == ["1"], summary
    assert calls and all(p["size"] == ["25"] for p in calls), calls
    calls.clear()
    for size,pages in ((100,7),(200,4)):
        calls.clear()
        page.locator("#obs-ap-page-size").select_option(str(size))
        expect(rows).to_have_count(size)
        expect(pager).to_contain_text(f"1 / {pages} · 624건")
        assert calls and calls[-1]["size"] == [str(size)], calls
    calls.clear()
    page.locator("#obs-ap-page-size").select_option("50")
    expect(rows).to_have_count(50)
    expect(pager).to_contain_text("1 / 13 · 624건")
    assert len(calls) >= 1, calls
    first = rows.first.locator("[data-physical-ap]").inner_text()
    assert first == "SITE-AP-0001", first
    for page_number in range(2,14):
        measure(lambda: pager.get_by_role("button", name="다음").click(), 24 if page_number==13 else 50,
                f"{page_number} / 13 · 624건")
    expect(rows.last.locator("[data-physical-ap]")).to_have_text("SITE-AP-0624")
    expect(pager.get_by_role("button", name="다음")).to_be_disabled()
    measure(lambda: pager.get_by_role("button", name="이전").click(), 50, "12 / 13 · 624건")
    query = page.locator("#obs-hub-query")
    measure(lambda: query.fill("SITE-AP-0624"), 1, "1 / 1 · 1건")
    button = rows.first.locator("[data-physical-ap]")
    button.click()
    expect(page.locator(".ap-detail-heading")).to_contain_text("SITE-AP-0624")
    page.keyboard.press("Escape")
    expect(button).to_be_focused()
    expect(query).to_have_value("SITE-AP-0624")
    measure(lambda: query.fill(""), 50, "12 / 13 · 624건")

    page.locator("#obs-radio-filter-details summary").click()
    sort = page.locator("#obs-hub-radio-sort")
    sort_button = rows.locator("xpath=ancestor::table").first.locator(
        "thead button[data-focus-key=observation-sort-obs-ap-total_clients]")
    heading = sort_button.locator("xpath=..")
    sort_button.focus()
    sort_button.press("Enter")
    expect(heading).to_have_attribute("aria-sort", "descending")
    expect(sort_button).to_be_focused()
    expect(rows.first.locator("[data-physical-ap]")).to_have_text("SITE-AP-0623")
    expect(rows.first).to_contain_text("37대")
    expect(rows.first).not_to_contain_text("Radio 합산")
    expect(rows.nth(1)).to_contain_text("35대")
    expect(rows.nth(1)).not_to_contain_text("Radio 합산")
    assert calls[-1]["page"]==["1"] and calls[-1]["sort"]==["total_clients"]
    for selected in (rows.first, rows.nth(1)):
        selected.locator("[data-ap-statistics-checkbox]").check()
    with page.expect_download(timeout=6000) as exported:
        page.get_by_role("button",name="선택 AP CSV 다운로드",exact=True).click()
    with exported.value.path().open(encoding="utf-8-sig", newline="") as stream:
        downloaded = {item["AP명"]:item for item in csv.DictReader(stream)}
    assert set(downloaded)=={"SITE-AP-0623","SITE-AP-0624"}, downloaded
    for name,total,maximum in (("SITE-AP-0623","37","34"),("SITE-AP-0624","35","35")):
        item = downloaded[name]
        assert (item["AP 전체 연결 단말"],item["Radio 최대 연결 단말 (참고)"],item["AP 합계 근거"])==(
            total,maximum,"Radio 합산"), item
        assert item["AP 합계 관측 시각 (KST)"].endswith("+09:00")
    for selected in (rows.first, rows.nth(1)):
        selected.locator("[data-ap-statistics-checkbox]").uncheck()
    sort_button.press("Space")
    expect(heading).to_have_attribute("aria-sort", "ascending")
    expect(rows.first.locator("[data-physical-ap]")).to_have_text("SITE-AP-0020")
    assert calls[-1]["sort"]==["total_clients_asc"]
    sort_button.press("Enter")
    expect(sort).to_have_value("severity")
    expect(rows.first.locator("[data-physical-ap]")).to_have_text("SITE-AP-0001")
    expect(heading).not_to_have_attribute("aria-sort", "ascending")

    # An AP sort still asks for the canonical server order. A failed refresh
    # must never repaint old rows as fresh while either sort order is pending.
    route_pattern = re.compile(r"/api/(?:observations/aps\?|desktop/analysis$)")
    failed_sorts = []
    def fail_ap_sort(route):
        query = ap_source(route.request)
        if query is None:
            route.continue_()
            return
        failed_sorts.append(query.get("sort"))
        route.fulfill(status=503, json={"error": "synthetic unavailable"})
    page.route(route_pattern, fail_ap_sort)
    try:
        for order in ("utilization", "utilization_asc"):
            sort.select_option(order)
            expect(body.get_by_text("현재 관측 조회 실패", exact=True)).to_be_visible()
            expect(body).to_have_attribute("aria-busy", "false")
            expect(page.locator("[data-observation-sort-status]")).to_be_hidden()
            expect(rows).to_have_count(0)
        assert failed_sorts == [["utilization"], ["utilization_asc"]], failed_sorts
    finally:
        page.unroute(route_pattern, fail_ap_sort)

    measure(lambda: sort.select_option("recent_change"), 50, "1 / 13 · 624건")
    expect(rows.first.locator("[data-physical-ap]")).to_have_text("SITE-AP-0624")
    assert calls[-1]["sort"] == ["recent_change"]
    with page.expect_response(re.compile(r"/api/radios\?|/api/desktop/analysis$")):
        open_ap_mode(page, "radios")
    sort = page.locator("#obs-hub-radio-sort")
    if not sort.is_visible():
        page.locator("#obs-radio-filter-details summary").click()
    expect(sort).to_have_value("severity")
    expect(sort.locator("option[value=recent_change], option[value=total_clients]")).to_have_count(0)
    radio_table = body.locator('table[data-column-schema="obs-radios"]')
    radio_head = radio_table.locator("thead button[data-focus-key=observation-sort-obs-radios-clients]")
    radio_head.click()
    expect(radio_head.locator("xpath=..")).to_have_attribute("aria-sort","descending")
    expect(radio_table.locator("tbody tr").first).to_contain_text("SITE-AP-0624")
    radio_head.click()
    expect(radio_head.locator("xpath=..")).to_have_attribute("aria-sort","ascending")
    expect(radio_table.locator("tbody tr").first).to_contain_text("SITE-AP-0020")
    radio_head.click()
    expect(sort).to_have_value("severity")
    expect(radio_table.locator("tbody tr").first).to_contain_text("SITE-AP-0001")
    open_ap_mode(page, "ap")
    if not sort.is_visible():
        page.locator("#obs-radio-filter-details summary").click()
    expect(sort).to_have_value("severity")
    measure(lambda: sort.select_option("severity"), 50, "1 / 13 · 624건")
    scope = page.locator("#global-wlc")
    measure(lambda: scope.select_option("WLC-2"), 50, "1 / 7 · 312건")
    before = len(calls)
    q = page.locator("#obs-hub-query")
    # Freeze wall-clock progress during the burst so no intermediate query can fire.
    ahead = datetime.now(timezone.utc)+timedelta(seconds=2)
    page.clock.pause_at(ahead)
    q.evaluate("""input=>{
      for(const value of ["s","site","siteap","siteap06","siteap0624"]){
        input.value=value;
        input.dispatchEvent(new Event("input",{bubbles:true}));
      }
    }""")
    page.clock.run_for(100)
    assert len(calls)==before, calls[before:]
    with page.expect_response(lambda response: ap_source(response.request) is not None) as filtered:
        page.clock.run_for(100)
    expect(rows).to_have_count(1)
    expect(rows.first.locator("[data-physical-ap]")).to_have_text("SITE-AP-0624")
    expect(pager).to_contain_text("1 / 1 · 1건")
    assert len(calls)==before+1, calls[before:]
    assert calls[-1]["q"]==["siteap0624"] and calls[-1]["controller"]==["WLC-2"]
    assert calls[-1]["page"]==["1"] and calls[-1]["size"]==["50"]
    if service:
        # Use the real notification debounce entrypoint, not an artificial sleep.
        ap_id = rows.first.locator("[data-physical-ap]").get_attribute("data-physical-ap")
        observed_order = urlsafe_b64encode(bytes.fromhex(ap_id)).decode("ascii").rstrip("=")
        before_refresh = len(calls)
        page.evaluate("()=>{for(let i=0;i<20;i++)schedulePublicationRefresh();}")
        page.clock.run_for(100)
        assert len(calls)==before_refresh, calls[before_refresh:]
        with page.expect_response(lambda response: "/api/observations/aps?" in response.url) as refreshed:
            page.clock.run_for(100)
        assert refreshed.value.ok
        expect(rows).to_have_count(1)
        page.clock.run_for(250)
        expected = dict(calls[before_refresh-1], observed_order=[observed_order])
        rf_basis = filtered.value.json().get("rf_reference", {}).get("basis")
        if rf_basis:
            expected["rf_basis"] = [rf_basis]
        assert calls[before_refresh:] == [expected], calls[before_refresh:]
    assert not errors, errors
    return {"APs":COUNT,"slots":2,"max_page_rows":50,"last_page_rows":24,
            "page_and_scope_samples_ms":latencies,"debounced_search_requests":1,
            "publication_burst_requests":1 if service else None}


def check_passive_anchor(page, *, size=25, grow_selected=False, edit_columns=False):
    """Real routed page with a deterministically delivered synthetic next publication."""
    page.set_default_timeout(7500)
    page.locator("#nav [data-view=observations]").click()
    open_ap_mode(page, "ap")
    open_all_ap(page)
    table = page.locator('table[data-column-schema="obs-ap"]')
    rows = table.locator("tbody tr")
    page.locator("#obs-ap-page-size").select_option(str(size))
    expect(rows).to_have_count(size)
    if edit_columns:
        page.locator(".ap-metadata-filters > summary").press("Enter")
        editor = page.locator('.column-settings[data-schema="obs-ap"]')
        dialog = page.locator("dialog.column-editor")
        editor.click()
        for label in ("대역 / 채널","채널 사용률 (%)","간섭률 (%)"):
            field=dialog.get_by_role("checkbox",name=label,exact=True)
            expect(field).not_to_be_checked()
            field.check()
        dialog.get_by_role("button",name="적용",exact=True).click()
        expect(table.get_by_role("columnheader",name="간섭률 (%)")).to_be_visible()
        editor.click()
        dialog.get_by_role("checkbox",name="간섭률 (%)",exact=True).press("Space")
        dialog.get_by_role("button",name="적용",exact=True).click()
        expect(table.get_by_role("columnheader",name="간섭률 (%)")).to_have_count(0)
        editor.click()
        dialog.get_by_role("checkbox",name="간섭률 (%)",exact=True).press("Space")
        dialog.get_by_role("button",name="간섭률 (%) 위로",exact=True).press("Enter")
        dialog.get_by_role("button",name="적용",exact=True).click()
        expect(table.get_by_role("columnheader", name="간섭률 (%)")).to_be_visible()
        columns = table.locator("thead th:visible").all_text_contents()
        assert columns.index("간섭률 (%)") < columns.index("채널 사용률 (%)"), columns
    columns = table.locator("thead th:visible").all_text_contents()
    page.evaluate('document.documentElement.dataset.fontScale="lg"')
    target = rows.nth(15)
    first = target if grow_selected else rows.nth(3)
    selected = target.locator("[data-ap-statistics-checkbox]")
    selected.check()
    selected.focus()
    grow_id = first.locator("[data-physical-ap]").get_attribute("data-physical-ap")
    anchor_id = target.locator("[data-physical-ap]").get_attribute("data-physical-ap")
    wrap = table.locator("xpath=..")
    wrap.evaluate("""(wrap,id) => {
      // Disable incidental browser anchoring: product behavior must be explicit.
      wrap.style.overflowAnchor="none";
      const row=[...wrap.querySelectorAll("tbody tr")].find(r=>r.querySelector("[data-physical-ap]")?.dataset.physicalAp===id);
      wrap.scrollTop+=row.getBoundingClientRect().top-wrap.getBoundingClientRect().top-135;
    }""", anchor_id)
    def status():
        return wrap.evaluate("""(wrap,id) => {
          const node=[...wrap.querySelectorAll("tbody tr")].find(r=>r.querySelector("[data-physical-ap]")?.dataset.physicalAp===id);
          const check=node?.querySelector("[data-ap-statistics-checkbox]");
          const box=wrap.getBoundingClientRect(), row=node?.getBoundingClientRect();
          return {relative:row?row.top-box.top:null, bottom:row?row.bottom-box.top:null,
                  height:box.height, checked:check?.checked??false, focused:document.activeElement===check,
                  fallback:document.activeElement?.id, scroll:wrap.scrollTop};
        }""", anchor_id)
    before = status()
    assert before["checked"] and before["focused"] and before["scroll"] > 0, before
    mode = "grow"
    def intercept(route):
        response = route.fetch()
        body = response.json()
        if not body.get("rows"):
            route.fulfill(response=response)
            return
        if mode == "drop":
            body["rows"] = [r for r in body["rows"] if r["id"] != anchor_id]
        else:
            item = next(r for r in body["rows"] if r["id"] == grow_id)
            entries = item["operator_reading"]["band_readings"]
            seed = entries[0]
            for suffix,band,channel,utilization,interference in (("a","2.4GHz",6,81,7),("b","6GHz",5,16,32)):
                entries.append(dict(seed,id=suffix*32,band=band,channel=channel,label=f"{band} · ch{channel}",
                                    utilization=utilization,interference=interference))
        route.fulfill(response=response,json=body)
    pattern = re.compile(r"/api/observations/aps\?")
    page.route(pattern,intercept)
    page.evaluate("() => schedulePublicationRefresh()")
    expect(first.locator("td .ap-radio-stack").first.locator("[data-ap-radio-line]")).to_have_count(3)
    page.evaluate("() => new Promise(done=>requestAnimationFrame(()=>requestAnimationFrame(done)))")
    after = status()
    assert table.locator("thead th:visible").all_text_contents() == columns
    for radio_id, texts in (("a"*32, ["2.4GHz · ch6", "81%", "7%"]), ("b"*32, ["6GHz · ch5", "16%", "32%"])):
        assert first.evaluate("""(row,id) => {
          const lines=[...row.querySelectorAll("[data-ap-radio-line]")].filter(line=>line.dataset.apRadioLine===id);
          return lines.length===3 && new Set(lines.map(line=>line.getBoundingClientRect().top)).size===1;
        }""",radio_id)
        contents = first.locator(f'[data-ap-radio-line="{radio_id}"] .ap-radio-line-content').all_text_contents()
        assert sorted(contents) == sorted(texts), (size, radio_id, contents)
    assert after["checked"] and after["focused"], after
    assert abs(after["relative"]-before["relative"])<=3 and after["bottom"] <= after["height"], (before,after)
    mode = "drop"
    page.evaluate("() => schedulePublicationRefresh()")
    expect(table.locator(f'[data-physical-ap="{anchor_id}"]')).to_have_count(0)
    dropped = status()
    assert dropped["fallback"] == "obs-hub-query" and not dropped["checked"], dropped
    expect(table.locator("input[type=checkbox]:checked")).to_have_count(0)
    page.unroute(pattern, intercept)
    return {"page_size":size, "expanded":"selected" if grow_selected else "above",
            "radio_lines":3, "anchor_delta_px":round(after["relative"]-before["relative"],1),
            "dropped_focus":dropped["fallback"]}

def check_ap_detail_summary(page):
    page.set_default_timeout(6000)
    page.locator("#nav [data-view=observations]").click()
    open_ap_mode(page,"ap")
    open_all_ap(page)
    rows=page.locator('table[data-column-schema="obs-ap"] tbody tr')
    expect(rows).to_have_count(25)
    target=rows.nth(2).locator("[data-physical-ap]")
    opened_id=target.get_attribute("data-physical-ap")
    target.click()
    drawer=page.locator("#detailBody")
    summary=drawer.get_by_role("region",name="AP 요약",exact=True)
    expect(summary).to_be_visible()
    expect(drawer.get_by_role("tablist",name="AP 상세")).to_have_count(0)
    expect(summary.get_by_text("AP 전체 연결 단말:",exact=False)).to_be_visible()
    clients=summary.get_by_role("button",name="연결 단말·사용량",exact=True)
    clients.focus()
    clients.press("Enter")
    expect(drawer.get_by_role("heading",name="연결 단말·사용량",exact=True)).to_be_focused()
    expect(summary).to_be_hidden()
    drawer.get_by_role("button",name="AP 요약으로 돌아가기",exact=True).click()
    expect(clients).to_be_focused()
    history=summary.get_by_role("button",name="장애 이력·조치",exact=True)
    history.click()
    expect(drawer.get_by_role("heading",name="장애 이력·조치",exact=True)).to_be_focused()
    drawer.locator("#v15-manual-ap-reboot-panel > summary").click()
    expect(drawer.get_by_role("button",name="단일 AP 수동 재부팅 요청 (최종 확인 필요)")).to_be_disabled()
    page.keyboard.press("Escape")
    expect(page.locator(f'[data-physical-ap="{opened_id}"]')).to_be_focused()
    return {"AP_detail_tabs":0,"activation":"summary and two optional subpages",
            "reboot_enabled":False,"focus_restored":True}


def check_ap_detail_scope(page):
    page.set_default_timeout(6500)
    page.locator("#nav [data-view=observations]").click()
    open_ap_mode(page,"ap")
    open_all_ap(page)
    expect(page.locator('table[data-column-schema="obs-ap"] tbody tr')).to_have_count(25)
    a,b="a"*32,"b"*32
    first=[]
    recorded=[]
    canary="합성 메모 내보내기 금지 팔일"
    page.on("request", lambda req: recorded.append((req.url,req.post_data or "")))
    now=int(time.time())
    def route_detail(route):
        token=parse_qs(urlsplit(route.request.url).query)["id"][0]
        payload={"id":token,"identity_verified":True,"available":True,"paused":False,"ap_name":"같은 이름 시험 AP",
                 "controller":"WLC-A" if token==a else "WLC-B","inventory":{},"radios":[],
                 "anchor_radio_id":"1"*32 if token==a else "2"*32,
                 "operator_note_id":"c"*32 if token==a else "d"*32,"maintenance_id":"e"*32 if token==a else "f"*32,
                 "clients":{"attested_detail":{"enabled":True,"refresh_after":100,"rows":[
                     {"id":f"{n:032x}","band":"5GHz","observed_at":now} for n in range(100)] if token==b else []}},
                 "operator_reading":{"total_clients":101 if token==b else 11,"client_total":{"state":"confirmed"}}}
        if token==a and not first:
            first.append((route,payload))
            return
        route.fulfill(status=200,json=payload)
    page.route(re.compile(r"/api/observations/ap\?"),route_detail)
    with page.expect_request(lambda request: "/api/observations/ap?" in request.url and a in request.url):
        page.evaluate("key=>void openApDetail(key)",a)
    page.evaluate("key=>void openApDetail(key)",b)
    drawer=page.locator("#detailBody")
    expect(drawer.locator(".ap-detail-heading")).to_contain_text("WLC-B")
    assert len(first)==1, first
    try:  # Some Chromium versions cancel interception when the old fetch is aborted.
        first[0][0].fulfill(status=200,json=first[0][1])
    except Exception as exc:
        if "closed" not in str(exc).lower() and "invalid" not in str(exc).lower() and "not found" not in str(exc).lower():
            raise
    expect(drawer.locator(".ap-detail-heading")).not_to_contain_text("WLC-A")
    expect(drawer.get_by_role("region",name="AP 요약",exact=True)).to_contain_text("AP 전체 연결 단말: 101대")
    drawer.get_by_role("button",name="연결 단말·사용량",exact=True).click()
    client_panel=drawer.get_by_role("region",name="연결 단말·사용량",exact=True)
    expect(client_panel).to_contain_text("표시 100건 · AP 전체 단말 수 아님")
    drawer.get_by_role("button",name="AP 요약으로 돌아가기",exact=True).click()
    open_ap_equipment(page)
    note=drawer.get_by_role("textbox",name="현장 메모")
    note.fill(canary)
    note.press("Enter")
    expect(drawer.locator(".operator-ap-note-editor [role=status]")).to_have_text("이 브라우저에 저장했어요.")
    page.locator("#close").click()
    page.evaluate("key=>void openApDetail(key)",b)
    open_ap_equipment(page)
    expect(drawer.get_by_role("textbox",name="현장 메모")).to_have_value(canary)
    draft_text=canary+" 미저장"
    drawer.get_by_role("textbox",name="현장 메모").fill(draft_text)
    page.locator("#close").click()
    page.evaluate("key=>void openApDetail(key)",a)
    open_ap_equipment(page)
    expect(drawer.get_by_role("textbox",name="현장 메모")).to_have_value("")
    page.evaluate("key=>void openApDetail(key)",b)
    open_ap_equipment(page)
    expect(drawer.get_by_role("textbox",name="현장 메모")).to_have_value(draft_text)
    assert not page.evaluate("text=>Object.values(localStorage).some(v=>v.includes(text))",draft_text)
    drawer.locator(".operator-ap-note-editor").get_by_role("button",name="미저장 입력 취소").click()
    expect(drawer.get_by_role("textbox",name="현장 메모")).to_have_value(canary)
    formal=[]
    def incident_page(route):
        params=parse_qs(urlsplit(route.request.url).query)
        assert params["physical_ap_id"]==[b] and params["anchor"]==["2"*32] and params["owner_wlc_id"]==["WLC-B"]
        n=int(params["offset"][0])
        formal.append(n)
        if len(formal)==1:
            route.fulfill(status=409,json={"error":"hang_ap_scope_unverified"})
        else:
            route.fulfill(json={"source":"physical_ap_incidents","offset":n,"has_next":n==0,
                "rows":[{"incident_id":"FORMAL-"+str(n+1),"channel":"voc","symptom_type":"join_fail",
                         "state":"OPEN_MANUAL","recorded_at":now}]})
    page.route(re.compile(r"/api/v15/hang/incidents\?"),incident_page)
    page.route(re.compile(r"/api/hang/ap\?"),lambda r:r.fulfill(json={"rows":[],"observation_quality":"OBSERVED","offset":0,"has_next":False}))
    history=drawer.get_by_role("button",name="장애 이력·조치",exact=True)
    history.focus()
    expect(history).to_be_focused()
    assert not formal
    history.press("Enter")
    expect(drawer.get_by_text("통신 정지 의심 근거와 신고·조사 이력",exact=True)).to_be_visible()
    assert not formal
    drawer.get_by_text("통신 정지 의심 근거와 신고·조사 이력",exact=True).click()
    expect(drawer.get_by_text("일부 이력 조회 실패",exact=False)).to_be_visible()
    expect(drawer.get_by_text("저장된 AP 통신 정지 의심 기록이 없습니다.",exact=True)).to_be_visible()
    drawer.get_by_role("button",name="신고·조사 이력 다시 조회").click()
    expect(drawer.get_by_text("FORMAL-1",exact=True)).to_be_visible()
    drawer.get_by_role("button",name="신고·조사 다음").click()
    expect(drawer.get_by_text("FORMAL-9",exact=True)).to_be_visible()
    assert formal==[0,0,8],formal
    assert all(canary not in (url+body) for url,body in recorded)
    assert all(not any(bit in url for bit in ("/api/v15/control/", "/api/v15/hang/manual-report", "/api/ap-detail-evidence/designate"))
               for url,_ in recorded)
    return {"late_AP_A_rejected":True,"same_AP_name":True,"AP_B_total":101,"visible_client_rows":100,"notes_local":True}

def check_real_history(page,view,manager,*,desktop=False):
    page.set_default_timeout(6500)
    page.locator("#nav [data-view=observations]").click()
    open_ap_mode(page,"ap")
    open_all_ap(page)
    target=page.locator('table[data-column-schema="obs-ap"] tbody tr').first.locator("[data-physical-ap]")
    token=target.get_attribute("data-physical-ap")
    observed=ap_detail(view,token,source="desktop" if desktop else "service",role="operator")
    incident=manager.register_manual_report(physical_ap_id=token,ap_name=observed["ap_name"],
        owner_wlc_id=observed["controller"],note="fixture rendered private note")
    reads=[]
    def inspect(req):
        source=req.url
        if desktop and req.url.endswith("/api/desktop/analysis") and req.method=="POST":
            source=req.post_data_json.get("source","")
        if any(word in source for word in ("/api/v15/hang/incidents","/api/hang/ap","/api/ap-detail-evidence")):
            reads.append(source)
    page.on("request",inspect)
    target.click()
    drawer=page.locator("#detailBody")
    expect(drawer.get_by_role("region",name="AP 요약",exact=True)).to_be_visible()
    assert not reads, reads
    if desktop:
        open_ap_equipment(page)
        loc=drawer.get_by_label("설치 위치",exact=True)
        expect(loc).to_be_enabled()
        loc.fill("합성 미저장 설치 위치")
        page.locator("#close").click()
        target.click()
        open_ap_equipment(page)
        expect(drawer.get_by_label("설치 위치",exact=True)).to_have_value("합성 미저장 설치 위치")
        loc.locator("xpath=ancestor::form").get_by_role("button",name="미저장 입력 취소").click()
        expect(loc).to_have_value("")
        expect(drawer.locator("#ap-traffic-evidence")).not_to_be_attached()
    if desktop:
        drawer.get_by_role("button",name="연결 단말·사용량",exact=True).click()
        expect(drawer.locator("#ap-traffic-evidence")).to_be_visible()
        drawer.get_by_role("button",name="AP 요약으로 돌아가기",exact=True).click()
        reads.clear()  # Optional client reads are independently verified.
    history=drawer.get_by_role("button",name="장애 이력·조치",exact=True)
    history.focus()
    expect(history).to_be_focused()
    assert not reads
    history.press("Enter")
    summary=drawer.get_by_text("통신 정지 의심 근거와 신고·조사 이력",exact=True)
    expect(summary).to_be_visible()
    assert not any("/api/v15/hang/incidents" in path for path in reads)
    with page.expect_response(lambda response: any(path in response.url for path in ["api/v15/hang/incidents","api/desktop/analysis"])
                              and "/api/v15/hang/incidents" in (response.request.post_data or response.request.url)):
        summary.click()
    expect(drawer.get_by_text(incident["incident_id"],exact=True)).to_be_visible()
    expect(drawer.get_by_text("fixture rendered private note",exact=True)).not_to_be_attached()
    assert all("/designate" not in source for source in reads)
    return {"actual_scoped_history":True,"private_metadata_omitted":True,"desktop":desktop}


def main(*, detail_only=False):
    executable = os.environ.get("AWQM_TEST_CHROMIUM")
    with tempfile.TemporaryDirectory() as tmp, sync_playwright() as pw:
        root = Path(tmp)
        now = int(time.time())
        store = Store(root/"records",mode="diagnostic")
        records = []
        for n in range(1,COUNT+1):
            ap=f"fixture:02:00:00:00:{n//256:02x}:{n%256:02x}"
            records.append(Radio(ap+":0",ap,f"SITE-AP-{n:04d}",
                                 "WLC-1" if n<=COUNT//2 else "WLC-2","5GHz",36,now,
                                 35,5,-96,35 if n==COUNT else n%20,source="aos8-cli-unvalidated"))
        # The AP with the largest total (3 + 34) differs from the
        # AP with the largest single-Radio count (35).
        two_radios=records[-2]
        records.append(replace(two_radios, radio_id=two_radios.radio_id.removesuffix(":0")+":1",
                               band="2.4GHz", channel=6, clients=34))
        view=DiagnosticView(store,lambda:stamp)
        for stamp, previous in ((now-60, None), (now, now-60)):
            sample = [replace(row, observed_at=stamp, clients=row.clients + int(
                previous is None and n == COUNT)) for n, row in enumerate(records, 1)]
            store.save_batch(sample)
            payload = {slot: {"strict_fresh": True, "identified_count": COUNT//2 + int(slot == "WLC-2"),
                              "unidentified_count": 0, "raw_service_count": COUNT//2 + int(slot == "WLC-2"),
                              "db_status": "committed", "last_db_commit_at": stamp,
                              "pipeline": {"connected": True, "generation": 1,
                                           "radio_worker_instance": "fixture",
                                           "commands": {RADIO_COMMAND: {"status":"success",
                                               "last_success_at": stamp, "last_success_generation": 1,
                                               "previous_success_at": previous, "sample_interval": 60,
                                               "scheduled_interval": 60}}}}
                       for slot in ("WLC-1", "WLC-2")}
            view.publish({"radio_observation":{"controllers":payload}},
                         [(r.radio_id,stamp) for r in sample])
        with server(root/"desktop") as (url, token, devices), patch.object(devices.operations.diagnostics,"view",return_value=view):
            with pw.chromium.launch(executable_path=executable) as browser:
                page=browser.new_page(viewport={"width":390,"height":840})
                page.goto(url+"#settings="+token)
                if detail_only:
                    print(json.dumps(dict(check_ap_detail_summary(page),surface="Desktop 390px")),flush=True)
                else:
                    print(json.dumps(dict(check(page),surface="Desktop 390px",chromium=browser.version)),flush=True)
                desk=browser.new_page(viewport={"width":1200,"height":850})
                desk.goto(url+"#settings="+token)
                print(json.dumps(check_real_history(desk,view,devices.operations.v15.hang_investigations,desktop=True)),flush=True)
                assert not devices.monitor.requests
        targets=[SimpleNamespace(id=f"WLC-{i}",ip=f"192.0.2.{i}") for i in (1,2)]
        with service_fixture(root/"service",view,service_targets=targets) as (url,cert),                 pw.chromium.launch(executable_path=executable,args=["--ignore-certificate-errors-spki-list="+fixture_spki(cert)]) as browser:
            page=browser.new_page(viewport={"width":1200,"height":850})
            page.route(re.compile(r"/api/events/updates$"),lambda route:route.abort())
            login(page,url,"operator")
            if not detail_only:
                print(json.dumps(dict(check(page, service=True),surface="Authenticated Service",chromium=browser.version)),flush=True)
                anchor_page=browser.new_page(viewport={"width":1200,"height":850},ignore_https_errors=True)
                anchor_page.route(re.compile(r"/api/events/updates$"),lambda route:route.abort())
                login(anchor_page,url,"operator")
                for size in (25, 50, 100, 200):
                    if size != 25:
                        anchor_page.reload()
                    print(json.dumps(check_passive_anchor(anchor_page, size=size, grow_selected=size != 25,
                                                          edit_columns=size == 25)),flush=True)
            detail_page=browser.new_page(viewport={"width":1200,"height":850},ignore_https_errors=True)
            detail_page.route(re.compile(r"/api/events/updates$"),lambda route:route.abort())
            login(detail_page,url,"operator")
            print(json.dumps(check_ap_detail_summary(detail_page)),flush=True)
            print(json.dumps(check_ap_detail_scope(detail_page)),flush=True)
            print(json.dumps(check_real_history(page,view,HangInvestigationManager(root, data_root=view.store.root))),flush=True)


if __name__=="__main__":
    main(detail_only="--detail-only" in sys.argv[1:])
