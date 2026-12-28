"""C05 receipt rejection at the real parser, capture, Desktop writer and web read boundary."""
import argparse
import base64
from collections import deque
from contextlib import ExitStack, contextmanager
from hashlib import sha256
import json
import os
import re
import ssl
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
import time
from types import SimpleNamespace
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.parse import urlencode, urlsplit
from urllib.request import HTTPSHandler, HTTPCookieProcessor, ProxyHandler, Request, build_opener

from playwright.sync_api import expect, sync_playwright

from awqm.cli_response import CliReply, ReceiveEvidence
from awqm.desktop_client_cohort import ACTIVE, ASSOCIATION, INVENTORY, RADIO
from awqm.device_profiles import DeviceProfile
from awqm.diagnostic import COMMANDS, collect_readings
from awqm.local_capture import CaptureStore
from awqm.local_diagnostics import LocalDiagnostics
from awqm.observations_view import summarize_aps
from tools.browser_device_validation import server
from tools.browser_validation import PASSWORD, login
from tools.fixtures.fixture_session import fixtures, table
from tools.ui3_incident_rf_filters import service_fixture

CPU = COMMANDS[0][0]
SLOT = "WLC-1"
HOST = "198.51.100.1"
NAME = "DEMO-AP-001"


class SyntheticSession:
    """The only shell here is an in-memory CLI response source."""
    def __init__(self, direct, index=1):
        raw_key = f"synthetic C05 profile {index}".encode()
        self.host_key_fingerprint = "SHA256:" + base64.b64encode(sha256(raw_key).digest()).decode().rstrip("=")
        self.transport = SimpleNamespace(client=SimpleNamespace(get_transport=lambda: SimpleNamespace(
            is_authenticated=lambda: True, get_remote_server_key=lambda: SimpleNamespace(asbytes=lambda: raw_key))))
        self.calls = []
        self.outputs = fixtures(index)[1]
        if direct:
            self.outputs[RADIO] = table("APs Radios information", [
                "Name","Group","AP Type","IP Address","Band","Mode","EIRP/MaxEIRP","NF/U/I","TD","TM","TC","Clients",
            ], [
                [NAME,"DEMO","535","192.0.2.11","5","AP:44+","18/24","-94/94/5","1/2/3/4/5/6","0/0/0/0/0/0","0/0/0/0/0/0",4],
                [NAME,"DEMO","535","192.0.2.11","2.4","AP:6","12/20","-96/24/2","1/2/3/4/5/6","0/0/0/0/0/0","0/0/0/0/0/0",4],
            ], "Total Radios:2")

    def run_response(self, command, *, capture=None, **_):
        self.calls.append(command)
        raw = self.outputs.get(command, "Unsupported command")
        if capture is not None:
            capture.receive(command, raw=raw.encode(), normalized=raw, status="complete",
                            page_transitions=0, prompt_seen=True)
        return CliReply(raw, ReceiveEvidence(command, source="ssh", prompt_status="matched", echo_status="matched"))


@contextmanager
def published(root, mode, direct, *, prior_physical=False, prior_offset=0):
    profile = DeviceProfile(SLOT, HOST, "synthetic")
    diag = LocalDiagnostics(root/"data", profiles=lambda: (profile,), core_only=True)
    capture_clock = [time.time]
    captures = CaptureStore(wall=lambda: capture_clock[0]())
    session = SyntheticSession(direct)
    peer = SyntheticSession(False, index=2)
    diag.open_writer(profile)
    try:
        epoch = captures.identity_epoch(SLOT)

        def collect(commands, slot=SLOT, *, wall=time.time, producer=session, clock_jump=None):
            run = captures.begin_recent(slot,captures.identity_epoch(slot),"a"*32)
            opts = (COMMANDS[0], *(item for item in COMMANDS[1:] if item[0] in commands))
            cmd=[None]
            def parser_clock():
                return wall()-228 if clock_jump==cmd[0] else wall()
            result = collect_readings(producer, wall=parser_clock, commands=opts, capture=run,
                                      on_command_start=lambda name:cmd.__setitem__(0,name))
            capture_clock[0] = wall
            try:
                return result, run, captures.publish_recent(run)
            finally:
                capture_clock[0] = time.time

        def deliver(result, run, installed, *, elapsed=0):
            readings, stamps, attempted = result
            assert all(item["status"]=="parsed" for item in attempted), [(a["command"],a["status"]) for a in attempted]
            before = len(session.calls)
            diag.accept(SLOT,session,readings,stamps,attempted,attempted,captures,epoch,
                        started=time.monotonic()-elapsed,stopped=Event(),supplemental=True,
                        routine_receipt=(HOST,run,installed))
            return tuple(session.calls[before:])

        fixed_wall = int(time.time())
        deliver(*collect({INVENTORY}, wall=lambda: fixed_wall - prior_offset))
        assert SLOT in diag._desktop_inventory
        if prior_physical:
            assert mode=="active_older_wall_skew"
            deliver(*collect({ACTIVE,RADIO,ASSOCIATION}, wall=lambda: fixed_wall - prior_offset))
            [prior_ap]=summarize_aps(diag.view(),source="desktop")["rows"]
            assert prior_ap["operator_reading"]["total_clients"]==8
        # This is a real receipt from an earlier parser/capture operation,
        # never a constructed DesktopAttempt or an application-state bypass.
        foreign = None
        if mode in ("owner","round","stale"):
            wall = (lambda: time.time()-228) if mode=="stale" else time.time
            prior,_,foreign = collect({ASSOCIATION}, "WLC-2" if mode=="owner" else SLOT,
                                      wall=wall,producer=peer if mode=="owner" else session)
        current_commands = {ACTIVE,RADIO} if mode=="missing" else {ACTIVE,RADIO,ASSOCIATION}
        jumped={"same_run_wall_skew":ASSOCIATION,"active_older_wall_skew":ACTIVE}.get(mode)
        result,run,installed=collect(current_commands,clock_jump=jumped,
            **({"wall": lambda: fixed_wall} if prior_physical else {}))
        if jumped:
            assert 227<=abs(result[1][ACTIVE]-result[1][ASSOCIATION])<=230
            assert installed[ACTIVE].run_id==installed[ASSOCIATION].run_id
        if foreign is not None:
            if mode=="stale":
                assert 227 <= result[1][RADIO]-prior[1][ASSOCIATION] <= 230
                assert 227 <= installed[RADIO].captured_at-foreign[ASSOCIATION].captured_at <= 230
            installed = {**installed,ASSOCIATION:foreign[ASSOCIATION]}
        # Independent real guard input: a full, matching capture is still
        # not admitted after 228s monotonic elapsed, beyond the 60s budget.
        elapsed = 228 if mode=="expired_budget" else 0
        required = (ACTIVE,ASSOCIATION,RADIO)
        assert captures.matches_routine_receipt(run,installed,required) == (mode in ("expired_budget","current","same_run_wall_skew","active_older_wall_skew"))
        extras = deliver(result,run,installed,elapsed=elapsed)
        assert (SLOT in diag._desktop_current_clients) == (mode not in ("expired_budget","active_older_wall_skew"))
        if mode=="expired_budget":
            assert extras == ()
        assert not any("debug" in call or call in {RADIO, ACTIVE, ASSOCIATION, INVENTORY} for call in extras), extras
        view=diag.view()
        rows=summarize_aps(view,source="desktop")["rows"]
        if mode=="active_older_wall_skew" and not rows:
            assert not prior_physical
            yield view,None,session.calls,peer.calls
        else:
            [ap]=rows
            if prior_physical:
                assert ap["id"]==prior_ap["id"]
            yield view,ap["id"],session.calls,peer.calls
    finally:
        captures.close()
        diag.close_writer()


def check_reads(get, ap, expected, confirmed, mode, *, retained_unidentified=False):
    for uri in (
        "/api/observations/aps",
        "/api/observations/ap?"+urlencode({"id":ap,"controller":SLOT}),
        "/api/observations/ap?"+urlencode({"id":ap,"controller":SLOT,"summary":"1"}),
    ):
        response=get(uri)
        assert response["status"]==200, response
        data=response["data"]
        row = data["rows"][0] if "rows" in data else data
        assert row["id"]==ap and row["controller"]==SLOT, row
        reading = row["operator_reading"]
        assert reading["total_clients"]==expected, reading
        assert reading["client_total"]["reason"] == ("no_current_count" if retained_unidentified else
                                                      "association_cross_check" if confirmed else
                                                      "same_round_observed_radios" if expected is not None
                                                      else {"owner":"association_different_owner",
                                                            "expired_budget":"radio_count_unaligned",
                                                            "active_older_wall_skew":"radio_count_unaligned",
                                                            "same_run_wall_skew":"association_time_mismatch"}.get(
                                                                mode,"association_unverified")), reading
        if retained_unidentified:
            assert reading["client_total"]["state"] == "delayed", reading
            assert not reading.get("clients_by_band") and reading.get("partial_clients") is None
            assert reading["client_total"]["valid_radios"] == 0
            if "rows" in data:
                raw = data["unidentified"]["raw_radio_reference"]
                assert raw["count"] == 2 and all(x["identification_reason"] == "active_ap_stale"
                                                  and x["reference_only"] for x in raw["rows"]), raw
        if expected is not None:assert "association_different_owner" not in repr(reading)
        assert "02:00:00:01:00:01" not in repr(data)


def check_ui(page, expected, mode, *, retained_unidentified=False):
    page.locator("#nav [data-view=observations]").click()
    # v1.0.64+ intentionally defaults to APs requiring attention.  A
    # healthy direct-count fixture is visible in the explicit full list.
    controls=page.get_by_role("group",name="AP 상태별 조회")
    all_ap=controls.get_by_role("button",name="전체 AP",exact=True)
    all_ap.click()
    expect(all_ap).to_have_attribute("aria-pressed","true")
    page.get_by_role("button",name=NAME,exact=True).click()
    total = page.locator(".ap-summary-total")
    if retained_unidentified:
        expect(total).not_to_contain_text("8대")
        expect(total).to_contain_text(re.compile("현재 미확인|갱신 지연"))
        return
    expect(total).to_contain_text("8대" if expected is not None else
                                  "같은 WLC·수집 연결의 자료인지 확인할 수 없음" if mode=="owner" else
                                  "기록 시각 불일치" if mode=="same_run_wall_skew" else
                                  "미측정" if mode in ("expired_budget","active_older_wall_skew") else "단말을 수집한 WLC와 수집 회차 미확인")
    if expected is not None:expect(total).not_to_contain_text("같은 WLC·수집 연결의 자료인지 확인할 수 없음")


def json_response(opener, req):
    with opener.open(req, timeout=5) as response:
        return {"status":response.status,"data":json.load(response)}


def desktop_reader(base, token):
    origin=base.rstrip("/")
    opener=build_opener(ProxyHandler({}))
    return lambda path: json_response(opener,Request(origin+"/api/desktop/analysis",
        data=json.dumps({"source":path}).encode(),headers={
            "Origin":origin,"Content-Type":"application/json","X-AWQM-Settings":token,
        }))


def service_reader(origin, cert):
    tls=ssl.create_default_context(cafile=str(cert))
    opener=build_opener(ProxyHandler({}), HTTPSHandler(context=tls), HTTPCookieProcessor())
    try:
        opener.open(origin+"/api/observations/aps",timeout=5).close()
    except HTTPError as denied:
        assert denied.code in (401,403)
        denied.close()
    else:
        raise AssertionError("protected HTTPS route accepted a missing session")
    form=urlencode({"username":"fixture-operator","password":PASSWORD}).encode()
    with opener.open(Request(origin+"/auth/login",data=form,headers={"Origin":origin}),timeout=5) as response:
        shell=response.read().decode()
    match=re.search(r'data-session-view="([a-f0-9]+)"',shell)
    assert match, "successful operator login must supply the scoped view"
    return lambda path: json_response(opener,Request(origin+path,headers={"X-AWQM-View":match[1]}))


def check_unidentified(get):
    report=get("/api/observations/aps")
    assert report["status"]==200 and report["data"]["rows"]==[]
    raw=report["data"]["unidentified"]["raw_radio_reference"]
    assert raw["count"]==2 and len(raw["rows"])==2
    for row in raw["rows"]:
        assert row["identification_reason"]=="active_ap_stale"
        assert row["reference_only"] and not row["physical_identified"]
        # A direct Radio count can remain reference-only; it must not
        # create a physical AP total or an actionable selection.
        assert "operator_reading" not in row


@contextmanager
def c05_unidentified_timing(page, case, devices=None):
    """Failure-only bounds, with no credentials, request bodies or host values."""
    began=time.monotonic()
    events=deque(maxlen=80)
    active={}
    analysis_routes={"/api/observations/aps", "/api/operations/overview", "/api/snapshot",
                     "/api/observations/scope", "/api/ui-session"}
    actions={"read", "display_preferences", "dashboard_release_notice", "read_raw_history_days"}
    def classify(path, data):
        if path=="/api/desktop/analysis" and isinstance(data,dict):
            endpoint=urlsplit(str(data.get("source", ""))).path
            return endpoint if endpoint in analysis_routes else "analysis_other"
        if path=="/api/desktop/devices" and isinstance(data,dict):
            action=data.get("action")
            return action if action in actions else "devices_other"
        if path in analysis_routes or path in ("/auth/login", "/diagnostic.js"):
            return path
        return None
    def mark(label, phase, status=None):
        events.append((label,phase,round((time.monotonic()-began)*1000),status))
    def request_started(request):
        path=urlsplit(request.url).path
        try:data=request.post_data_json if path in ("/api/desktop/analysis","/api/desktop/devices") else None
        except Exception:data=None
        label=classify(path,data)
        if label:
            active[request]=label
            mark(label,"browser_request")
    def response_received(response):
        label=active.get(response.request)
        if label:mark(label,"browser_headers",response.status)
    def finish(request,phase):
        label=active.pop(request,None)
        if label:mark(label,phase)
    callbacks=(("request",request_started),("response",response_received),
               ("requestfinished",lambda request:finish(request,"browser_finished")),
               ("requestfailed",lambda request:finish(request,"browser_failed")))
    def wrap(owner, path):
        method=owner.dispatch
        def timed(data,*args,**kwargs):
            label=classify(path,data)
            if label:mark(label,"server_enter")
            try:
                result=method(data,*args,**kwargs)
            except Exception:
                if label:mark(label,"server_failed")
                raise
            if label:mark(label,"server_return",result[0] if path=="/api/desktop/analysis" and isinstance(result,tuple) and type(result[0]) is int else None)
            return result
        return patch.object(owner,"dispatch",timed)
    def stacks():
        root=Path(__file__).resolve().parent.parent
        result=[]
        for frame in sys._current_frames().values():
            chain=[];relevant=False
            while frame is not None and len(chain)<20:
                code=frame.f_code
                try:relative=Path(os.path.abspath(code.co_filename)).relative_to(root)
                except (ValueError,OSError):relative=None
                if relative is not None and relative.parts[0] in ("awqm","tools"):
                    name=relative.as_posix();relevant=True
                else:name="external"
                chain.append((name,code.co_name,frame.f_lineno))
                frame=frame.f_back
            if relevant and len(result)<32:result.append(chain)
        return result
    for event,callback in callbacks:page.on(event,callback)
    try:
        with ExitStack() as trace:
            if devices is not None:
                trace.enter_context(wrap(devices,"/api/desktop/devices"))
                trace.enter_context(wrap(devices.operations,"/api/desktop/analysis"))
            try:yield
            except Exception:
                snapshot=stacks()
                print("C05_UNIDENTIFIED_TIMING",json.dumps({"case":case,"events":list(events),"server_stacks":snapshot}),flush=True)
                raise
    finally:
        for event,callback in callbacks:page.remove_listener(event,callback)


def check_unidentified_ui(page):
    page.locator("#nav [data-view=observations]").click()
    expect(page.get_by_text("현재 조건에 해당하는 AP가 없습니다.", exact=True)).to_be_visible()
    expect(page.get_by_text("AP를 식별할 수 없는 자료는 별도 집계", exact=False)).to_be_visible()
    expect(page.get_by_role("button", name=NAME, exact=True)).to_have_count(0)


def login_cold_service(page, url):
    """An enabled menu must not swallow input while deferred JS is loading."""
    pending=[]
    pattern="**/diagnostic.js"
    page.route(pattern,lambda route:pending.append(route))
    try:
        login(page,url,"operator")
        assert len(pending)==1, "expected one deferred application script"
        expect(page.locator("#nav")).to_have_attribute("aria-busy","true")
        for button in page.locator("#nav button").all():
            expect(button).to_be_disabled()
    finally:
        for route in pending:
            route.continue_()
        page.unroute(pattern)
    expect(page.locator("#nav")).not_to_have_attribute("aria-busy","true")
    expect(page.locator("body")).to_have_attribute("data-screen","overview")
    expect(page.locator("#nav [data-view=observations]")).to_be_enabled()


def matrix(root, browser=None, *, selected=None):
    modes=[(mode,False,0) for mode in ("missing","owner","round","stale","expired_budget",
                                    "same_run_wall_skew","active_older_wall_skew","current")]
    modes.extend(("active_older_wall_skew",True,offset) for offset in (0,2))
    for mode,prior_physical,prior_offset in modes:
        if selected and mode!=selected:continue
        comparison=None
        for direct in (False, True):
            case=root/f"{mode}-{direct}-{prior_physical}-{prior_offset}"
            with published(case/"writer",mode,direct,prior_physical=prior_physical,prior_offset=prior_offset) as (view, ap, calls, peer_calls):
                snapshot=tuple(calls),tuple(peer_calls)
                if comparison is None:
                    comparison=snapshot
                else:
                    assert snapshot==comparison, "count provenance changed the synthetic command transcript"
                if ap is None:
                    assert mode=="active_older_wall_skew"
                    with server(case/"desktop") as (url,key,devices), patch.object(
                            devices.operations.diagnostics,"view",return_value=view):
                        check_unidentified(desktop_reader(url,key))
                        if browser:
                            page=browser.new_page()
                            with c05_unidentified_timing(page, f"desktop-{mode}-direct={direct}", devices):
                                page.goto(url+"#settings="+key)
                                check_unidentified_ui(page)
                            page.close()
                        assert not devices.monitor.requests
                    with service_fixture(case/"service",view,service_targets=[SimpleNamespace(id=SLOT,ip=HOST)]) as (url,cert):
                        check_unidentified(service_reader(url,cert))
                        if browser:
                            page=browser.new_page(ignore_https_errors=True)
                            with c05_unidentified_timing(page, f"service-{mode}-direct={direct}"):
                                if direct:
                                    login_cold_service(page,url)
                                else:
                                    login(page,url,"operator")
                                check_unidentified_ui(page)
                            page.close()
                    print(f"C05 {mode}, direct={direct}: stale Active reason in separate raw references; no physical AP or inferred count")
                    continue
                expected=8 if not prior_physical and (direct or mode=="current") else None
                with server(case/"desktop") as (url,key,devices), patch.object(
                        devices.operations.diagnostics,"view",return_value=view):
                    check_reads(desktop_reader(url,key),ap,expected,mode=="current",mode,retained_unidentified=prior_physical)
                    if browser:
                        page=browser.new_page()
                        page.goto(url+"#settings="+key)
                        check_ui(page,expected,mode,retained_unidentified=prior_physical)
                        page.close()
                    assert not devices.monitor.requests
                with service_fixture(case/"service",view,service_targets=[SimpleNamespace(id=SLOT,ip=HOST)]) as (url,cert):
                    check_reads(service_reader(url,cert),ap,expected,mode=="current",mode,retained_unidentified=prior_physical)
                    if browser:
                        page=browser.new_page(ignore_https_errors=True)
                        login(page,url,"operator")
                        check_ui(page,expected,mode,retained_unidentified=prior_physical)
                        page.close()
                assert (tuple(calls),tuple(peer_calls))==snapshot, "read paths issued CLI"
            print(f"C05 {mode}, {'direct' if direct else 'fallback'}: Desktop and HTTPS expected={expected}, prior_physical={prior_physical}, prior_offset={prior_offset}")


def main():
    args=argparse.ArgumentParser()
    args.add_argument("--browser",action="store_true",help="also exercise rendered labels in Chromium")
    with TemporaryDirectory() as temp:
        if args.parse_args().browser:
            with sync_playwright() as pw, pw.chromium.launch(
                    executable_path=os.environ.get("AWQM_TEST_CHROMIUM")) as browser:
                matrix(Path(temp),browser)
        else:
            matrix(Path(temp))


if __name__=="__main__":
    main()
