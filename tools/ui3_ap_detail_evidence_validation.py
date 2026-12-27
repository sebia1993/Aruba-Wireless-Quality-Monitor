"""Exercise explicit opt-out, an injected test provider and the default desktop SSH slot."""
from tools.ui3_routes import open_all_ap
from tools.ui3_routes import open_ap_mode
from tools.ui3_routes import open_secondary, expand_incident_tools
from contextlib import ExitStack
import json
import secrets
from threading import Thread
import os
from pathlib import Path
import tempfile
import time
from types import SimpleNamespace

from playwright.sync_api import expect,sync_playwright

from awqm.desktop_web import desktop_server
from awqm.ap_detail_adapter import Bindings,ClientBinding
from awqm.ap_detail_cycle import DetailCycle,PollPolicy
from awqm.ap_detail_evidence import AP,Channel,RFFrame
from awqm.ap_detail_host import LocalAPDetailHost,Target
from awqm.ap_detail_receipts import ReadScope,Received,from_receipts
from tools.ui2_local_scale import local_server,wait_for_desktop_collection

# Load only authored replay fixtures. They never ship in the installed app.
import sys
sys.path.append(str(Path(__file__).resolve().parents[1]/"tests"))
from test_monitor_ap_list import AP as REPLAY_AP, ROW as MONITOR_ROW, fixture
from test_table_v2_client_neighbors import CLIENT_88,CLIENT_LEGEND,fixed_table


def verify(base, token, devices, browser):
    page=browser.new_page()
    errors=[]
    page.on("pageerror",lambda e: errors.append(type(e).__name__))
    page.goto(base+"/#settings="+token)
    page.locator("#nav [data-view=observations]").click()
    open_ap_mode(page, "ap")
    open_all_ap(page)
    button=page.locator('[data-focus-key^="obs-ap-"]').first
    button.wait_for(timeout=15000)
    ap_token=button.get_attribute("data-focus-key").removeprefix("obs-ap-")
    detail=page.evaluate('async id => (await AwqmUnified.localResponse("/api/observations/ap?id="+id)).json()',ap_token)
    radio=detail["radios"][0]["id"]
    ap=AP("fixture-group","fixture-physical")
    scope=ReadScope(ap,REPLAY_AP,"fixture-wlc","fixture-generation","fixture-binding")
    calls=[]
    # Preserve the 60-second fixture cadence and measured byte deltas.
    # Use recent KST history instead of an episode ending in January 1970.
    origin = int(time.time()) - 300
    at=[origin+100]
    channel=Channel("5GHz",36,80)
    key=b"0"*32
    pairs={(CLIENT_88["MAC"],CLIENT_88["BSSID"]):ClientBinding(radio,"fixture-session","personal","fixture-user")}
    secret_names=("fixture-user","Synthetic  Guest","DEMO-SSID")

    def provider(target,controller):
        assert target==ap and controller==scope.controller
        calls.append(at[0]-origin)
        row={**CLIENT_88,"Tx_Bytes":str((at[0]-origin-100)*800000),"Rx_Bytes":str((at[0]-origin-100)*20000)}
        client=Received(scope,at[0],len(calls)*2-1,"client_table",
                        fixed_table("Client Table",list(row),[row])+CLIENT_LEGEND)
        scan=Received(scope,at[0],len(calls)*2,"monitor_ap_list",fixture((MONITOR_ROW,)))
        binding=Bindings(ap,scope.controller,"fixture-counter",at[0],at[0],pairs,"tx_down",5)
        rf=RFFrame(ap,radio,at[0],channel,84,True,regime="busy")
        return from_receipts(scope,client,binding,key,expected_clients=set(pairs),rf=rf,monitor=scan,
            scan_channel=channel,scan_at=at[0],seen_times={"02:00:00:00:00:01":at[0]},
            managed=set(),inventory_coverage=(4,4))

    # The explicit local opt-out disables the AP detail action.
    button.click()
    page.get_by_role("button", name="연결 단말·사용량",exact=True).click()
    panel=page.locator("#ap-traffic-evidence")
    expect(panel).to_contain_text("상세 수집 비활성 · 로컬 수집 상태와 설정을 확인하세요.")
    expect(panel.get_by_role("button",name="이 AP 상세 수집 지정")).not_to_be_visible()
    cycle=DetailCycle(PollPolicy(1,4,60,75,300,5,5,75),provider,lambda:at[0],
                      permitted=lambda a,w:a==ap and w==scope.controller)
    devices.ap_detail=LocalAPDetailHost(lambda t:Target(ap,scope.controller,frozenset({radio}))
                                        if t==ap_token else None,cycle)
    page.get_by_role("button", name="AP 요약으로 돌아가기",exact=True).click()
    page.get_by_role("button",name="상세 다시 조회",exact=True).click()
    page.get_by_role("button", name="연결 단말·사용량",exact=True).click()
    expect(panel).to_contain_text("상세 수집 전")
    assert calls==[]
    panel.get_by_role("button",name="이 AP 상세 수집 지정").click()
    expect(panel).to_contain_text("지정됨 · 수집 대기")
    assert calls==[]
    devices.poll_ap_detail()
    panel.get_by_role("button",name="측정값 새로 조회").click()
    expect(panel).to_contain_text("측정 대기 · 첫 표본")
    expect(panel).to_contain_text("해당 시점에 관측된 중첩 후보 1개")
    at[0]=origin+160
    devices.poll_ap_detail()
    page.get_by_role("combobox",name="측정 구간").select_option("60")
    page.get_by_role("combobox",name="상세 Radio").select_option(radio)
    expect(panel).to_contain_text("49.2 MB")
    expect(panel).to_contain_text("설정된 송수신 방향")
    panel.locator("summary").filter(has_text="1위").click()
    expect(panel).to_contain_text("트래픽 관측")
    expect(panel).to_contain_text("6.4 Mbps")
    page.get_by_role("combobox",name="측정 구간").select_option("300")
    expect(panel).to_contain_text("불완전 구간 포함")
    assert not any(name in panel.inner_text() for name in secret_names)
    assert calls==[100,160] and not errors

    # Delay one background poll with HTTP 503, without relaunching collection.
    # The real panel should retain its last render and recover on its own.
    attempts=[]
    pattern="**/api/desktop/analysis"
    def transient_unavailable(route):
        body=route.request.post_data_json
        if not str(body.get("source","")).startswith("/api/ap-detail-evidence?"):
            route.continue_()
            return
        assert "fields" not in body
        attempts.append("read")
        if len(attempts)==1:
            route.fulfill(status=503,json={"error":"too_many_connections"})
        else:
            route.continue_()
    page.route(pattern,transient_unavailable)
    expect(panel).to_contain_text("상세 조회 일시 지연",timeout=16000)
    expect(panel).to_contain_text("49.2 MB")
    expect(panel.get_by_role("button",name="상세 수집 해제")).to_be_disabled()
    expect(panel).not_to_contain_text("상세 조회 일시 지연",timeout=16000)
    expect(panel).to_contain_text("49.2 MB")
    expect(panel.get_by_role("button",name="상세 수집 해제")).to_be_enabled()
    page.unroute(pattern,transient_unavailable)
    assert attempts==["read","read"] and calls==[100,160] and not errors

    panel.get_by_role("button",name="상세 수집 해제").click()
    expect(panel).to_contain_text("상세 수집 전")
    assert calls==[100,160]

    # The AP-wide star reaches the same approved provider through a durable episode.
    devices.operations.focus._clock=lambda:at[0]
    page.locator("#close").click()
    open_ap_mode(page, "radios")
    # The utilization-sorted first page need not include the AP selected above.
    query=page.locator("#obs-hub-query")
    query.fill(detail["ap_name"])
    query.press("Enter")
    star=page.locator(f'[data-focus-key="focus-{radio}"]')
    expect(star).to_have_attribute("aria-pressed","false")
    star.click()
    expect(star).to_have_attribute("aria-pressed","true")
    assert calls==[100,160]
    open_secondary(page, "incidents")
    expand_incident_tools(page)
    page.locator('[data-inc-panel=focus]').click()
    expect(page.locator('[data-inc-panel=focus]')).to_have_attribute("aria-pressed","true")
    page.locator("#incidents-hub").get_by_role("button",name="상세 열기",exact=True).click()
    expect(panel).to_contain_text("지정됨 · 수집 대기")
    at[0]=origin+220
    devices.poll_ap_detail()
    panel.get_by_role("button",name="측정값 새로 조회").click()
    expect(panel).to_contain_text("첫 표본")
    at[0]=origin+280
    devices.poll_ap_detail()
    panel.get_by_role("button",name="측정값 새로 조회").click()
    expect(panel).to_contain_text("AP 송신 6.4 Mbps")
    expect(panel).to_contain_text("AP 수신 0.16 Mbps")
    expect(page.get_by_label("증상·조치 메모")).to_be_hidden()
    page.locator("#incidents-hub .field-record > summary").click()
    page.get_by_label("증상·조치 메모").fill("fixture symptom")
    page.get_by_role("button",name="메모 추가",exact=True).click()
    expect(page.locator("#incidents-hub")).to_contain_text("fixture symptom")
    page.get_by_role("button",name="집중 관측 종료",exact=True).click()
    expect(page.locator("#incidents-hub")).to_contain_text("종료 이력에 남겼습니다.")
    # Run the same ordinary background refresh that can arrive immediately
    # after an approved close. Its successful list reload is not a new action.
    [ended] = devices.operations.focus.list(ended=True, query="fixture symptom")["rows"]
    before_refresh = devices.operations.focus.detail(ended["id"])
    assert before_refresh["ended"] == at[0] and before_refresh["final_at"] == at[0]
    assert any(note["text"] == "fixture symptom" for note in before_refresh["notes"])
    assert not devices.operations.focus.list()["rows"]
    # Exercise the same list callback used by automatic refresh through
    # the real refresh control, proving a successful zero-active response.
    hub=page.locator("#incidents-hub")
    def active_list(response):
        return (response.request.method=="POST" and response.url.endswith("/api/desktop/analysis")
                and str((response.request.post_data_json or {}).get("source","")).startswith("/api/ap-focus?state=active"))
    with page.expect_response(active_list) as receipt:
        hub.get_by_role("button",name="새로고침",exact=True).click()
    assert receipt.value.status==200 and receipt.value.json()["rows"]==[]
    expect(hub).to_contain_text("집중 관측 중인 AP가 없습니다.")
    assert devices.operations.focus.detail(ended["id"]) == before_refresh
    expect(hub).to_contain_text("종료 이력에 남겼습니다.")
    page.locator('[data-inc-tab=history]').click()
    expand_incident_tools(page)
    page.locator('[data-inc-panel=ended]').click()
    page.get_by_label("AP명 · 설치 위치 · 메모").fill("fixture symptom")
    page.locator("#incidents-hub").get_by_role("button",name="검색",exact=True).click()
    page.get_by_role("button",name="상세 열기",exact=True).click()
    expect(page.locator("#incidents-hub")).to_contain_text("fixture symptom")
    expect(page.locator("#incidents-hub")).to_contain_text("마지막 유효 구간")
    assert calls==[100,160,220,280] and not errors
    page.close()
    return {"focus_episode":True,"synthetic":True,"field_validated":False,"samples":calls,
            "installed_app":False,"browser":browser.version,"explicit_opt_out":True,
            "radio_filter":True,"byte_ranking":True,"overlap_candidate":True,
            "cancel":True,"transient_503_auto_recovery":True,"page_errors":errors}


def verify_focus_notice(browser):
    """Real local focus actions/list reads: no collection, synthetic episodes."""
    from tools.desktop_http_fixture import server
    with tempfile.TemporaryDirectory() as tmp,server(Path(tmp)/"desktop") as (url,key,devices):
        focus=devices.operations.focus
        item=focus.track("a"*64,"Synthetic AP","fixture","5GHz")
        focus.note(item["id"],"fixture symptom")
        page=browser.new_page()
        try:
            page.goto(url+"#settings="+key)
            page.locator("#nav [data-view=observations]").click()
            open_secondary(page,"incidents")
            expand_incident_tools(page)
            page.locator('[data-inc-panel=focus]').click()
            hub=page.locator("#incidents-hub")
            success="종료 이력에 남겼습니다."
            load_error="집중 관측 기록 조회 실패"
            def source(request):
                if request.method!="POST" or not request.url.endswith("/api/desktop/analysis"):
                    return ""
                return str((request.post_data_json or {}).get("source",""))
            def active_source(request):
                return source(request).startswith("/api/ap-focus?state=active")
            pattern="**/api/desktop/analysis"
            hub.get_by_role("button",name="상세 열기",exact=True).click()
            held=[]
            def hold_list(route):
                if active_source(route.request):held.append(route)
                else:route.continue_()
            page.route(pattern,hold_list)
            try:
                with page.expect_request(active_source):
                    hub.get_by_role("button",name="집중 관측 종료",exact=True).click()
                # Confirmed end success is visible while the genuine list
                # response is still held, not contingent on list availability.
                expect(hub).to_contain_text(success)
                assert held
                before=focus.detail(item["id"])
                assert before["ended"] is not None and before["notes"][0]["text"]=="fixture symptom"
                with page.expect_response(lambda reply:active_source(reply.request)) as result:
                    held.pop().continue_()
                assert result.value.status==200 and result.value.json()["rows"]==[]
                expect(hub).to_contain_text("집중 관측 중인 AP가 없습니다.")
                expect(hub).to_contain_text(success)
            finally:
                for route in held:route.continue_()
                held.clear()
                page.unroute(pattern,hold_list)
            def fail_list(route):
                if source(route.request).startswith("/api/ap-focus?state=active"):
                    route.fulfill(status=503,json={"error":"fixture_unavailable"})
                else:route.continue_()
            page.route(pattern,fail_list)
            hub.get_by_role("button",name="새로고침",exact=True).click()
            expect(hub).to_contain_text(load_error)
            expect(hub).to_contain_text(success)
            page.unroute(pattern,fail_list)
            hub.get_by_role("button",name="새로고침",exact=True).click()
            expect(hub).not_to_contain_text(load_error)
            expect(hub).to_contain_text(success)
            assert focus.detail(item["id"])==before
            second=focus.track("b"*64,"Second synthetic AP","fixture","5GHz")
            hub.get_by_role("button",name="새로고침",exact=True).click()
            hub.get_by_role("button",name="상세 열기",exact=True).click()
            expect(hub).not_to_contain_text(success)
            def fail_end(route):
                if source(route.request)=="/api/ap-focus/end":
                    route.fulfill(status=409,json={"error":"focus_generation_changed"})
                else:route.continue_()
            page.route(pattern,fail_end)
            unchanged=focus.detail(second["id"])
            hub.get_by_role("button",name="집중 관측 종료",exact=True).click()
            expect(hub).to_contain_text("종료 여부를 확인할 수 없습니다.")
            expect(hub).not_to_contain_text(success)
            assert focus.detail(second["id"])==unchanged and unchanged["ended"] is None
            page.unroute(pattern,fail_end)

            third=focus.track("c"*64,"Third synthetic AP","fixture","5GHz")
            hub.get_by_role("button",name="새로고침",exact=True).click()
            held=[]
            def hold_end(route):
                if source(route.request)=="/api/ap-focus/end":held.append(route)
                else:route.continue_()
            page.route(pattern,hold_end)
            try:
                with page.expect_request(lambda req:source(req)=="/api/ap-focus/end"):
                    hub.get_by_role("button",name="집중 관측 종료",exact=True).click()
                assert held
                hub.get_by_role("row").filter(has_text="Third synthetic AP").get_by_role("button",name="상세 열기").click()
                heading=hub.get_by_role("heading",name="Third synthetic AP · 집중 관측")
                expect(heading).to_be_visible()
                with page.expect_response(lambda reply:source(reply.request)=="/api/ap-focus/end") as result:
                    held.pop().continue_()
                assert result.value.status==200
                expect(hub.get_by_role("row").filter(has_text="Second synthetic AP")).to_have_count(0)
                expect(heading).to_be_visible()
                expect(hub).not_to_contain_text(success)
                assert focus.detail(second["id"])["ended"] is not None
                assert focus.detail(third["id"])["ended"] is None
            finally:
                for route in held:route.continue_()
                held.clear()
                page.unroute(pattern,hold_end)

            fourth=focus.track("d"*64,"Fourth synthetic AP","fixture","5GHz")
            hub.get_by_role("button",name="새로고침",exact=True).click()
            def hold_note(route):
                if source(route.request)=="/api/ap-focus/note":held.append(route)
                else:route.continue_()
            page.route(pattern,hold_note)
            try:
                hub.locator(".field-record > summary").click()
                hub.get_by_label("증상·조치 메모").fill("late note on third")
                with page.expect_request(lambda req:source(req)=="/api/ap-focus/note"):
                    hub.get_by_role("button",name="메모 추가",exact=True).click()
                assert held
                hub.get_by_role("row").filter(has_text="Fourth synthetic AP").get_by_role("button",name="상세 열기").click()
                heading=hub.get_by_role("heading",name="Fourth synthetic AP · 집중 관측")
                expect(heading).to_be_visible()
                with page.expect_response(lambda reply:active_source(reply.request)) as list_result:
                    with page.expect_response(lambda reply:source(reply.request)=="/api/ap-focus/note") as result:
                        held.pop().continue_()
                assert result.value.status==200 and list_result.value.status==200
                # The stale completion refreshes the real list but must not
                # reopen Third or change Fourth's current editor.
                expect(heading).to_be_visible()
                expect(hub).not_to_contain_text("late note on third")
                assert any(note["text"]=="late note on third" for note in focus.detail(third["id"])["notes"])
                assert focus.detail(fourth["id"])["notes"]==[]
            finally:
                for route in held:route.continue_()
                held.clear()
                page.unroute(pattern,hold_note)

            # Also leave the whole view before a real note response returns.
            page.route(pattern,hold_note)
            try:
                hub.locator(".field-record > summary").click()
                hub.get_by_label("증상·조치 메모").fill("note before leaving view")
                with page.expect_request(lambda req:source(req)=="/api/ap-focus/note"):
                    hub.get_by_role("button",name="메모 추가",exact=True).click()
                assert held
                page.locator("#nav [data-view=overview]").click()
                expect(page.locator("body")).to_have_attribute("data-screen","overview")
                with page.expect_response(lambda reply:source(reply.request)=="/api/ap-focus/note") as result:
                    held.pop().continue_()
                assert result.value.status==200
                expect(page.locator("body")).to_have_attribute("data-screen","overview")
                expect(hub).to_have_count(0)
                assert any(note["text"]=="note before leaving view" for note in focus.detail(fourth["id"])["notes"])
            finally:
                for route in held:route.continue_()
                page.unroute(pattern,hold_note)
            assert not devices.monitor.requests
            print("Focus action receipt: successful reload retained, list failure visible, new action clears, failed close no stale success, delayed close/note preserve newer detail and detached view, SSH=0")
        finally:page.close()


def verify_desktop_slot(browser):
    """Exercise the installed code path with scripted SSH bytes, without injecting a detail host."""
    from test_desktop_ap_focus import DesktopFixture
    with ExitStack() as stack:
        lab=DesktopFixture()
        lab.configure(stack, approvals=False)
        lab.shell.byte_counters=True
        approvals = [lab.config / name for name in ("radio-validation.json", "client-validation.json", "ap-focus.json")]
        assert not any(path.exists() for path in approvals)
        lab.start()
        token=secrets.token_hex(32)
        server=stack.enter_context(desktop_server(0,settings_token=token,devices=lab.web))
        thread=Thread(target=server.serve_forever,daemon=True)
        thread.start()
        stack.callback(thread.join)
        stack.callback(server.shutdown)
        page=browser.new_page()
        stack.callback(page.close)
        errors=[]
        page.on("pageerror",lambda error:errors.append(type(error).__name__))
        page.goto(f"http://127.0.0.1:{server.server_port}/#settings="+token)
        page.locator("#nav [data-view=observations]").click()
        open_ap_mode(page, "ap")
        open_all_ap(page)
        page.locator(f'[data-focus-key="obs-ap-{lab.token}"]').click()
        page.get_by_role("button", name="연결 단말·사용량",exact=True).click()
        panel=page.locator("#ap-traffic-evidence")
        expect(panel).to_contain_text("상세 수집 전")
        expect(panel.get_by_role("button",name="이 AP 상세 수집 지정")).to_be_enabled()
        # Exercise designation from the physical AP, independent of interest pins.
        page.get_by_role("button", name="AP 요약으로 돌아가기",exact=True).click()
        star=page.locator(f'[data-focus-key="focus-detail-{lab.anchor}"]')
        expect(star).to_have_text("집중 관측 시작")
        assert lab.details()==[]
        star.locator("xpath=ancestor::details[1]/summary").click()
        star.click()
        expect(star).to_have_attribute("aria-pressed","true")
        expect(page.locator("#notice")).to_contain_text("집중 관측 지정됨 · 첫 표본 대기")
        expect(star).to_have_text("집중 관측 종료")
        page.locator("#close").click()
        open_secondary(page, "incidents")
        expand_incident_tools(page)
        page.locator('[data-inc-panel=focus]').click()
        page.locator("#incidents-hub").get_by_role("button",name="상세 열기",exact=True).click()
        expect(panel).to_contain_text("지정됨 · 수집 대기")
        expect(panel.get_by_label("측정 구간")).to_have_value("300")
        assert lab.details()==[]
        panel.get_by_label("상세 Radio").select_option("")
        rates=panel.locator("#ap-client-rates")
        rows=rates.locator("tbody tr")
        lab.round()
        panel.get_by_role("button",name="측정값 새로 조회").click()
        expect(panel).to_contain_text("첫 표본")
        expect(rows).to_have_count(8)
        expect(rows.first.locator("td").nth(1)).to_have_text("—")
        expect(rows.first.locator("td").nth(2)).to_have_text("—")
        lab.round()
        panel.get_by_role("button",name="측정값 새로 조회").click()
        expect(panel).to_contain_text("상세 수집 중")
        expect(panel).to_contain_text("AOS 8 기본 방향 · 현장 미검증")
        expect(rates.locator("th").nth(1)).to_have_text("단말 송신")
        expect(rates.locator("th").nth(2)).to_have_text("단말 수신")
        expect(rows).to_have_count(8)
        busy=rows.filter(has=page.get_by_text("6.4 Mbps",exact=True))
        expect(busy.locator("td").nth(1)).to_have_text("0.16 Mbps")
        expect(busy.locator("td").nth(2)).to_have_text("6.4 Mbps")
        idle=rows.filter(has_text="구간 활동 미관측").first
        packet=rows.filter(has_text="패킷 활동 관측 · 바이트 미측정")
        expect(packet).to_have_count(2)
        for column in (1,2):
            expect(idle.locator("td").nth(column)).to_have_text("0 Mbps")
            expect(packet.first.locator("td").nth(column)).to_have_text("—")
        assert "02:00:" not in panel.inner_text() and "DEMO-STAFF" not in panel.inner_text()
        page.get_by_role("button",name="집중 관측 종료",exact=True).click()
        expect(panel).not_to_be_visible()
        lab.round()
        assert lab.details()==[lab.shell.ap]*2 and not errors
        assert not any(path.exists() for path in approvals)
        return {"injected_provider":False,"approval_files":False,"synthetic_ssh":True,"detail_reads":2,
                "client_send_mbps":0.16,"client_receive_mbps":6.4,"idle_zero":True,"packet_only_unmeasured":True,"after_stop":0,"page_errors":errors}


def main():
    with tempfile.TemporaryDirectory() as tmp, local_server(Path(tmp)/"profile") as (devices,_,base,token):
        devices.operations.diagnostics._usage=lambda _:SimpleNamespace(total=500*2**30,free=100*2**30)
        config=devices.profiles.root/"config"
        config.mkdir(exist_ok=True)
        (config/"ap-focus.json").write_text('{"version":1,"enabled":false}',encoding="utf-8")
        # The staged association/BSS deadlines assume a steady 60s fixture clock.
        devices.dispatch({"action": "quiet_collection", "enabled": False})
        assert devices.collection_cadence()["effective_seconds"] == devices.interval == 60
        devices.dispatch({"action":"start_all"})
        began=time.monotonic()
        wait_for_desktop_collection(devices,began,first_limit=55)
        with sync_playwright() as pw:
            path=os.environ.get("AWQM_VALIDATION_CHROMIUM")
            browser=pw.chromium.launch(**({"executable_path":path} if path else {}))
            try:
                result=verify(base,token,devices,browser)
                verify_focus_notice(browser)
                result["desktop_slot"]=verify_desktop_slot(browser)
                print(json.dumps(result,indent=2))
            finally:
                browser.close()


if __name__=="__main__":
    main()
