"""N01 and N03: real Desktop board counts and synthetic pagination boundaries."""
import os
from pathlib import Path
from datetime import datetime
from tempfile import TemporaryDirectory
from time import time
from unittest.mock import patch

from playwright.sync_api import expect, sync_playwright

from awqm.diagnostic_view import DiagnosticView
from awqm.model import Radio
from awqm.storage import Store
from tools.desktop_http_fixture import server


def show_source_evidence(page):
    """Exercise the original source list via the actual secondary NOC control."""
    panel=page.locator(".operator-noc")
    panel.get_by_role("button",name="RF·연결 전체 근거 보기",exact=True).click()
    expect(panel).to_have_attribute("data-evidence-mode","true")


def committed_connection(view, at, *, full=False):
    """One real ledger down, an identically named unknown with different identity, no route stubs."""
    led = view.store.stability
    controllers=[f"WLC-{i}" for i in range(1,5)] if full else ["WLC-1"]
    led.configure({"enabled":True,"scopes":[{"site":"test","scope":"east","controllers":controllers,
                                          "skew":30,"uptime_verified":False}]},
                  version=0,actor="fixture",reason="synthetic",now=at-120)
    with led.write() as tx:
        tx.put("peers","east",dict(at=at,state="success",scope="east"))
        states=(("00","DOWN"),("ee","UNKNOWN"))
        if full:
            states=(("00","DOWN"),("03","UNKNOWN")) + tuple(
                (f"{i:02x}","UP") for i in range(1,128) if i!=3)
        for suffix, state in states:
            uid="test:02:00:00:00:00:"+suffix
            controller=f"WLC-{int(suffix,16)//32+1}" if full else "WLC-1"
            tx.put("watermarks",uid,dict(uid=uid,site="test",scope="east",controller=controller,
                name=f"TEST-AP-{int(suffix,16):02}" if full else "TEST-AP-00",at=at,state=state,severity="warning" if state=="DOWN" else "normal",
                risk="R0",metrics={},started_at=at-90,last_valid=at,deadline=at+660,
                first_down=at-6 if state=="DOWN" else None))
            if state=="DOWN":
                tx.add("events","fixture-down",dict(at=at-6,uid=uid,kind="STATE_DOWN",
                         controller=controller,previous_at=at-66))


def committed_hang(view, at, *, suffixes=("00","01")):
    from awqm.hang_store import HangStore

    ledger = HangStore(view.store,clock=lambda:at)
    for suffix in suffixes:
        ledger.record_observation(dict(ap_key="test:02:00:00:00:00:"+suffix,
            owner_wlc_ip="192.0.2.1",cluster_group="test",session_gen="1",
            run_id="synthetic-hang-"+suffix,source_cmd="show ap active details",radio_id="",
            observed_utc=at,observation_quality="OBSERVED",entry_reason="H01_AP_MISSING",
            stage="SUSPECTED",evidence={}))

    from awqm.hang_web import noc_hang_projection
    probe=HangStore(view.store,readonly=True).noc_current_rows(now=at,owner_windows=[("192.0.2.1",at-660,at+1)])
    assert len(probe)==len(suffixes), probe
    projected=noc_hang_projection(view,probe,owner_addresses={"WLC-1":"192.0.2.1"},admin=True)
    assert len(projected)==len(suffixes), (projected,view.meta.get("published_at"),at,
                              [(view.ap_index.get(r["id"]),r["freshness"],r["observed_at"]) for r in view.rows[:4]])


def verify_committed_connection(browser,url,key,when):
    from urllib.parse import parse_qs,urlsplit

    page=browser.new_page(viewport={"width":1366,"height":768})
    page.clock.install(time=datetime.fromtimestamp(when))
    try:
        page.goto(url+"#settings="+key)
        page.locator("#noc-mode").click()
        expect(page.locator(".operator-noc")).to_be_visible()
        # Initial overview may be cached/deferred. Request a real refresh in
        # the ready board, optionally after the browser finishes its first load.
        page.wait_for_function("() => typeof window.awqmRefreshOverview === 'function'")
        with page.expect_response(lambda r: r.url.endswith("/api/desktop/analysis")
             and urlsplit(r.request.post_data_json["source"]).path=="/api/operations/overview"
             and parse_qs(urlsplit(r.request.post_data_json["source"]).query).get("noc_current")==["1"]) as loaded:
            page.evaluate("() => window.awqmRefreshOverview()")
        overview = loaded.value.json()
        assert "test:02:00:00:00:00:" not in repr(overview), "internal AP identity escaped"
        connections = overview["ap_availability"]["connection"]
        rf = overview["operator_noc"]["items"]
        down, unknown = connections["rows"]
        assert down["state"] == "disconnected" and unknown["state"] == "unavailable"
        assert len(rf) == 1 and rf[0]["noc_match"] == down["noc_match"] and "noc_match" not in unknown
        hang_rows=overview["hang_noc"]["rows"]
        assert len(hang_rows)==2 and down["noc_match"] in {row["noc_match"] for row in hang_rows}, overview["hang_noc"]
        assert "192.0.2." not in repr(hang_rows)
        show_source_evidence(page)
        cards=page.locator(".operator-noc .operator-noc-card")
        expect(cards).to_have_count(3)
        expect(cards.first).to_contain_text("AP 끊김")
        expect(cards.first).to_contain_text("위험 참고")
        expect(cards.first).to_contain_text("통신 정지 의심(Hang)")
        expect(cards.nth(1)).to_contain_text("TEST-AP-01")
        expect(cards.nth(1)).to_contain_text("AP의 서비스 영향 확인")
        expect(cards.nth(2)).to_contain_text("연결 확인 불가")
        with page.expect_response(lambda r: r.url.endswith("/api/desktop/analysis")
            and urlsplit(r.request.post_data_json["source"]).path=="/api/ap-availability") as received:
            cards.first.get_by_text("최근 24시간 연결 이력",exact=True).press("Enter")
        response=received.value
        request=response.request.post_data_json
        assert response.status==200 and set(request)=={"source"}
        assert parse_qs(urlsplit(request["source"]).query)=={
            "view":["detail"],"ref":[down["ref"]],"expected_controller":["WLC-1"],"window":["24h"]}
        assert [e["kind"] for e in response.json()["timeline"]] == ["STATE_DOWN"]
        expect(cards.first.get_by_role("cell",name="끊김 확인")).to_be_visible()
    finally:
        page.close()


def verify_committed_service(pw, root, view, when):
    """The same saved case over the normal authenticated HTTPS UI for each role."""
    from types import SimpleNamespace
    from urllib.parse import parse_qs,urlsplit
    from tools.browser_validation import login
    from tools.ui3_hang_validation import service_server

    root.mkdir()
    targets=(SimpleNamespace(id="WLC-1", ip="192.0.2.1"),)
    with service_server(root,view,service_targets=targets) as (url,key), pw.chromium.launch(
            executable_path=os.environ.get("AWQM_TEST_CHROMIUM"),
            args=["--ignore-certificate-errors-spki-list="+key]) as browser:
        for role in ("operator","admin"):
            page=browser.new_page(viewport={"width":1366,"height":768})
            page.clock.install(time=datetime.fromtimestamp(when))
            try:
                login(page,url,role)
                with page.expect_response(lambda r: urlsplit(r.url).path=="/api/operations/overview"
                    and parse_qs(urlsplit(r.url).query).get("noc_current")==["1"]) as noc:
                    page.locator("#noc-mode").click()
                hang_rows=noc.value.json()["hang_noc"]["rows"]
                assert len(hang_rows)==2 and "192.0.2." not in repr(hang_rows)
                if role=="operator":
                    assert all(row["name"].startswith("AP-") and "TEST-" not in row["name"] for row in hang_rows)
                show_source_evidence(page)
                cards=page.locator(".operator-noc .operator-noc-card")
                expect(cards).to_have_count(3)
                expect(cards.first).to_contain_text("AP 끊김")
                expect(cards.first).to_contain_text("위험 참고")
                expect(cards.first).to_contain_text("통신 정지 의심(Hang)")
                expect(cards.nth(1)).to_contain_text("AP의 서비스 영향 확인")
                expect(cards.nth(2)).to_contain_text("연결 확인 불가")
                with page.expect_response(lambda r: urlsplit(r.url).path=="/api/ap-availability") as received:
                    cards.first.get_by_text("최근 24시간 연결 이력",exact=True).press("Enter")
                response=received.value
                assert response.status==200 and response.request.method=="GET"
                fields=parse_qs(urlsplit(response.url).query)
                assert set(fields)=={"view","ref","expected_controller","window"}
                assert fields["expected_controller"]==["WLC-1"] and fields["window"]==["24h"]
                history=response.json()
                assert [e["kind"] for e in history["timeline"]]==["STATE_DOWN"]
                assert "test:02:00:00:00:00:" not in repr(history)
                expect(cards.first.get_by_role("cell",name="끊김 확인")).to_be_visible()
                from awqm.hang_store import HangStore
                case=HangStore(view.store,readonly=True).list_incidents(ap_key="test:02:00:00:00:00:01")[0]["incident_id"]
                assert any(row.get("incident_id")==case for row in hang_rows)
                with page.expect_response(lambda r: urlsplit(r.url).path=="/api/hang/detail") as delivered:
                    cards.nth(1).get_by_role("button",name="Hang 근거 보기").press("Enter")
                detail=delivered.value
                assert detail.status==200 and detail.request.method=="GET"
                assert parse_qs(urlsplit(detail.url).query)=={"id":[case]}
                assert detail.json()["incident_id"]==case
                expect(page.locator("#detailBody").get_by_role("region",name="AP 상태 요약")).to_be_visible()
                page.locator("#close").click()
                exact=view.token("obs-ap\0test:02:00:00:00:00:00")
                with page.expect_response(lambda r: urlsplit(r.url).path=="/api/observations/ap") as delivered:
                    cards.first.get_by_role("button",name="AP 요약 보기").click()
                detail=delivered.value
                assert detail.status==200 and detail.request.method=="GET"
                fields=parse_qs(urlsplit(detail.url).query)
                assert fields["id"]==[exact] and fields["controller"]==["WLC-1"] and fields["summary"]==["1"]
                assert detail.json()["id"]==exact
                expect(page.locator("#detailBody").get_by_role("region",name="AP 요약")).to_be_visible()
                expect(page.locator("#detailBody").get_by_role("button")).to_have_count(0)
            finally:
                page.close()



def verify_exact_demo_counts(browser, url, key, at, view):
    page=browser.new_page(viewport={"width":1366,"height":768})
    page.clock.install(time=datetime.fromtimestamp(at+1))
    try:
        page.goto(url+"#settings="+key)
        page.locator("#noc-mode").click()
        panel=page.locator(".operator-noc")
        expect(panel).to_be_visible()
        page.evaluate("() => window.awqmRefreshOverview()")
        show_source_evidence(page)
        counts=panel.locator('[aria-label="관제 현황 집계"] dd')
        expect(counts).to_have_text(["4 / 4대","126 / 128대","1대","1대","1대","1대"])
        cards=panel.locator(".operator-noc-card")
        expect(cards).to_have_count(4)
        boxes=cards.evaluate_all("rows=>rows.map(row=>{const b=row.getBoundingClientRect();return [b.left,b.top,b.bottom]})")
        assert all(abs(row[0]-boxes[0][0])<1 for row in boxes),boxes
        assert all(a[2]<=b[1]+1 for a,b in zip(boxes,boxes[1:])),boxes
        for name,status,action in (
            ("TEST-AP-00","AP 끊김","AP 전원과 포트 확인"),
            ("TEST-AP-01","통신 정지 의심(Hang)","AP의 서비스 영향 확인"),
            ("TEST-AP-02","위험 참고","RF 다음 조치: 서비스 영향 확인"),
            ("TEST-AP-03","연결 확인 불가","수집 상태 확인 (끊김 아님)"),
        ):
            card=cards.filter(has=page.locator("strong",has_text=name))
            expect(card).to_have_count(1)
            expect(card).to_contain_text(status)
            expect(card).to_contain_text(action)
        first=cards.first
        expect(first).to_contain_text("TEST-AP-00")
        first.get_by_text("최근 24시간 연결 이력",exact=True).press("Enter")
        expect(first.get_by_role("cell",name="끊김 확인")).to_be_visible()
        from awqm.hang_store import HangStore
        from urllib.parse import parse_qs,urlsplit
        hang=cards.filter(has=page.locator("strong",has_text="TEST-AP-01"))
        rf=cards.filter(has=page.locator("strong",has_text="TEST-AP-02"))
        case=HangStore(view.store,readonly=True).list_incidents(ap_key="test:02:00:00:00:00:01")[0]["incident_id"]
        def requested(path):
            return lambda r: r.url.endswith("/api/desktop/analysis") and urlsplit(r.request.post_data_json["source"]).path==path
        with page.expect_response(requested("/api/hang/detail")) as received:
            hang.get_by_role("button",name="Hang 근거 보기").press("Enter")
        assert received.value.status==200
        assert parse_qs(urlsplit(received.value.request.post_data_json["source"]).query)=={"id":[case]}
        expect(page.locator("#detailBody").get_by_role("region",name="AP 상태 요약")).to_be_visible()
        page.locator("#close").click()
        with page.expect_response(requested("/api/observations/ap")) as received:
            rf.get_by_role("button",name="AP 요약 보기").click()
        assert received.value.status==200
        qs=parse_qs(urlsplit(received.value.request.post_data_json["source"]).query)
        assert qs["id"]==[view.token("obs-ap\0test:02:00:00:00:00:02")] and qs["controller"]==["WLC-1"] and qs["summary"]==["1"]
        expect(page.locator("#detailBody").get_by_text("TEST-AP-02 · AP 요약",exact=True)).to_be_visible()
        expect(page.locator("#detailBody").get_by_role("button")).to_have_count(0)
    finally:
        page.close()
    kiosk=browser.new_page(viewport={"width":1366,"height":768})
    kiosk.clock.install(time=datetime.fromtimestamp(at+1))
    try:
        kiosk.goto(url.rstrip("/")+"/?kiosk=1#settings="+key)
        expect(kiosk.locator("body")).to_have_attribute("data-kiosk","true")
        expect(kiosk.locator(".operator-noc-card").filter(has_text="TEST-AP-02")).to_be_visible()
        expect(kiosk.get_by_role("button",name="Hang 근거 보기")).to_have_count(0)
        expect(kiosk.get_by_role("button",name="AP 요약 보기")).to_have_count(0)
    finally:
        kiosk.close()


def publish_exact_demo_case(view, at):
    rows=[]
    controllers={}
    for i in range(128):
        controller=f"WLC-{i//32+1}"
        ap=f"test:02:00:00:00:00:{i:02x}"
        rows.append(Radio(ap+":0",ap,f"TEST-AP-{i:02}",controller,"5GHz",44,
                          at,91 if i==2 else 20,5,-96,16,source="aos8-cli-unvalidated"))
        controllers[controller]={"pipeline":{"mode":"standard","generation":1,"connected":True,"commands":{
            "show ap radio-summary":{"status":"success","last_success_at":at,
                "last_success_generation":1,"sample_interval":60,"scheduled_interval":60}}},
            "strict_fresh":True,"identified_count":32,"last_db_commit_at":at}
    view.store.save_batch(rows)
    view.publish({"coherent_controllers":4,"expected_controllers":4,
                  "radio_observation":{"controllers":controllers}},[(r.radio_id,at) for r in rows])
    committed_connection(view,at,full=True)
    committed_hang(view,at,suffixes=("01",))


def main():
    with TemporaryDirectory() as tmp, sync_playwright() as pw:
        root=Path(tmp)
        epoch=int(time())-30
        step=0
        with Store(root/"data",mode="diagnostic") as store, server(root/"desktop") as (url,key,devices), \
             pw.chromium.launch(executable_path=os.environ.get("AWQM_TEST_CHROMIUM")) as browser:
            devices.profiles.configure_shared("fixture","fixture-only",False,["192.0.2.1"])
            view=DiagnosticView(store,lambda:epoch+step)
            def publish(count, page=None):
                nonlocal step
                step=max(step+1,int(page.evaluate("Date.now()/1000"))-epoch-15) if page else step+1
                at=epoch+step
                # 14 APs, duplicate strong Radio for the first when a candidate.
                rows=[]
                for i in range(14):
                    ap=f"test:02:00:00:00:00:{i:02x}"
                    for j,band,channel in ((0,"5GHz",44),(1,"2.4GHz",1)):
                        rows.append(Radio(f"{ap}:{j}",ap,f"TEST-AP-{i:02}", "WLC-1",band,
                                          channel,at,90 if i<count and (i==0 or j==0) else 20,
                                          2,-96,3,source="aos8-cli-unvalidated"))
                store.save_batch(rows)
                pipeline={"mode":"standard","generation":1,"connected":True,"commands":{
                    "show ap radio-summary":{"status":"success","last_success_at":at,
                                             "last_success_generation":1,"sample_interval":60,"scheduled_interval":60}}}
                view.publish({"coherent_controllers":1,"expected_controllers":1,"radio_observation":{
                    "controllers":{"WLC-1":{"pipeline":pipeline,"strict_fresh":True,
                                               "identified_count":len(rows),"last_db_commit_at":at}}}},
                             [(r.radio_id,at) for r in rows])
                if page:
                    page.evaluate("() => window.awqmRefreshOverview()")
            with patch.object(devices.operations.diagnostics,"view",return_value=view):
                publish(0)
                page=browser.new_page(viewport={"width":1366,"height":768})
                page.clock.install()
                page.goto(url+"#settings="+key)
                page.locator("#noc-mode").click()
                panel=page.locator(".operator-noc")
                cards=panel.locator(".operator-noc-card")
                controls=panel.locator(".operator-noc-controls")
                auto=panel.locator('[data-focus-key="noc-auto-turn"]')
                interval=panel.get_by_label("자동 넘김 간격",exact=True)
                expect(panel).to_be_visible()
                show_source_evidence(page)
                overview=panel.locator('[aria-label="관제 현황 집계"]')
                expect(overview.locator("dt")).to_have_text(["수집 WLC","연결 / 감시 AP","AP 끊김","통신 정지 의심(Hang)","RF 후보","연결 확인 불가"])
                expect(overview.locator("div").filter(has=page.locator("dt",has_text="연결 / 감시 AP")).locator("dd")).to_have_text("미확인")
                expect(cards).to_have_count(0)
                expect(controls).to_be_hidden()
                for count in (1,12):
                    publish(count,page)
                    expect(cards).to_have_count(count)
                    expect(overview.locator("div").filter(has=page.locator("dt",has_text="RF 후보")).locator("dd")).to_have_text(f"{count}대")
                    expect(controls).to_be_hidden()
                publish(13,page)
                expect(controls).to_be_visible()
                expect(cards).to_have_count(12)
                evidence = cards.filter(has_text="TEST-AP-00").locator("details")
                expect(evidence.locator("summary")).to_have_text("Radio 관측 근거 2건")
                auto.click()
                evidence.locator("summary").press("Enter")
                expect(evidence).to_have_attribute("open", "")
                expect(evidence.locator("li")).to_have_count(2)
                page.clock.fast_forward(15050)
                expect(panel).to_have_attribute("data-page", "0")
                evidence.locator("summary").press("Enter")
                page.keyboard.press("ArrowRight")
                expect(cards).to_have_count(1)
                publish(14,page)
                expect(cards).to_have_count(2)
                page.keyboard.press("ArrowLeft")
                expect(cards).to_have_count(12)
                first_names=cards.locator("strong").all_text_contents()
                for seconds in (15,30):
                    interval.select_option(str(seconds*1000))
                    auto.click()
                    expect(auto).to_have_attribute("aria-pressed","true")
                    page.clock.fast_forward(seconds*1000+50)
                    expect(cards).to_have_count(2)
                    assert len(set(first_names+cards.locator("strong").all_text_contents()))==14
                    page.keyboard.press("ArrowLeft")
                    expect(cards).to_have_count(12)
                    expect(auto).to_have_attribute("aria-pressed","false")
                auto.click()
                page.clock.fast_forward(30050)
                expect(cards).to_have_count(2)
                publish(12,page)
                expect(panel).to_have_attribute("data-page","0")
                expect(cards).to_have_count(12)
                expect(controls).to_be_hidden()
                publish(13,page)
                expect(auto).to_have_attribute("aria-pressed","false")

                # For this browser-only projection check, insert the already
                # verified synthetic API shapes from the separate ledger tests.
                pinned, unmatched = "a"*32, "b"*32
                history_route = []
                def add_connection(route):
                    response = route.fetch()
                    body = response.json()
                    rf = body.get("operator_noc", {}).get("items", ())
                    if rf:
                        rf[0]["noc_match"] = pinned
                        body["ap_availability"] = {"enabled":True,"connection":{"coverage":"partial",
                            "counts":{"connected":126,"disconnected":1,"checking":0,"unavailable":1},
                            "attention_total":2,"rows":[
                                {"ref":"1"*32,"controller":"WLC-1","name":rf[0]["ap_name"],"state":"disconnected","noc_match":pinned},
                                {"ref":"2"*32,"controller":"WLC-2","name":rf[0]["ap_name"],"state":"unavailable","noc_match":unmatched}]}}
                    route.fulfill(response=response,json=body)

                def synthetic_reads(route):
                    from urllib.parse import parse_qs, urlsplit
                    envelope=route.request.post_data_json
                    requested=urlsplit(envelope["source"])
                    if requested.path=="/api/operations/overview":
                        return add_connection(route)
                    if requested.path=="/api/ap-availability":
                        history_route.append((set(envelope),parse_qs(requested.query)))
                        route.fulfill(json={"timeline":[{"at":epoch,"kind":"STATE_DOWN"}]})
                    else:
                        route.continue_()

                publish(1,page)
                merged_page=browser.new_page(viewport={"width":1366,"height":768})
                merged_page.clock.install(time=datetime.fromtimestamp(page.evaluate("Date.now()/1000")))
                merged_page.route("**/api/desktop/analysis",synthetic_reads)
                merged_page.goto(url+"#settings="+key)
                merged_page.locator("#noc-mode").click()
                show_source_evidence(merged_page)
                cards=merged_page.locator(".operator-noc .operator-noc-card")
                expect(cards).to_have_count(2)
                expect(cards.first).to_contain_text("AP 끊김")
                expect(cards.first).to_contain_text("위험 참고")
                expect(cards.nth(1)).to_contain_text("연결 확인 불가")
                expect(merged_page.locator("#availability-board")).to_have_count(0)
                heading=cards.first.get_by_text("최근 24시간 연결 이력", exact=True)
                heading.press("Enter")
                expect(cards.first.get_by_role("cell",name="끊김 확인")).to_be_visible()
                merged_page.evaluate("() => window.awqmRefreshOverview()")
                expect(cards.first.get_by_role("cell",name="끊김 확인")).to_be_visible()
                expect(heading).to_be_focused()
                assert history_route == [({"source"},{"view":["detail"],"ref":["1"*32],
                                                  "expected_controller":["WLC-1"],"window":["24h"]})], history_route
                at=epoch+step
                committed_connection(view,at)
                committed_hang(view,at)
                verify_committed_connection(browser,url,key,at+1)
                verify_committed_service(pw,root/"https",view,at+1)
            with Store(root/"demo-128",mode="diagnostic") as demo:
                demo_at=int(time())-10
                demo_view=DiagnosticView(demo,lambda:demo_at)
                publish_exact_demo_case(demo_view,demo_at)
                with patch.object(devices.operations.diagnostics,"view",return_value=demo_view):
                    verify_exact_demo_counts(browser,url,key,demo_at,demo_view)
            assert not devices.monitor.requests
    print("NOC 0/1/12/13/14, deduplication, manual and auto page turns, and live shrink and actual 4-WLC/128-AP case (126 connected; 1 each Down/Hang/RF/unavailable), plus Desktop and HTTPS operator/admin overlap/history verified (zero collector requests)")


if __name__=="__main__":
    main()
