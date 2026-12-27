"""X03: compare the scheduled Desktop wire with and without a four-screen browser tour."""
from tools.ui3_routes import open_secondary
import base64
from collections import Counter
from contextlib import contextmanager
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import tempfile
import threading
import time

from playwright.sync_api import expect, sync_playwright

from awqm.desktop_web import desktop_server
from awqm.device_profiles import Profiles
from awqm.device_web import DeviceWeb
from awqm.ssh_shell import ShellSession
from tools.aos810_replay_validation import Clock, Transport
from tools.fixtures.fixture_session import fixtures
from tools.ui2_local_scale import FixtureWire
from tools.ui3_routes import open_all_ap, open_ap_mode

INTERVAL = 8
ROUNDS = 4
OWNERS = ("WLC-1", "WLC-2")
CPU = "show cpuload"


@contextmanager
def scheduled(root):
    profiles = Profiles(root)
    profiles.configure_shared("fixture","synthetic",False,["198.51.100.1","198.51.100.2"])
    devices = DeviceWeb(profiles=profiles, core_only=True)
    transcript = {name:[] for name in OWNERS}
    lock = threading.Lock()
    sessions = Counter()
    def connect(profile, password, *, stopped):
        with lock:
            sessions[profile.id] += 1
        idx = int(profile.id[-1])
        outputs = fixtures(idx)[1]
        class TimedWire(FixtureWire):
            def sendall(self, cmd):
                with lock:
                    transcript[profile.id].append((time.monotonic(),cmd.strip()))
                super().sendall(cmd)
        wire = TimedWire(idx,outputs)
        clock = Clock()
        shell=ShellSession(Transport(wire),clock.now,clock.sleep)
        shell.open()
        digest=hashlib.sha256(("synthetic-"+profile.id).encode()).digest()
        shell.host_key_fingerprint="SHA256:"+base64.b64encode(digest).decode().rstrip("=")
        with profiles._database() as db:
            db.execute("INSERT OR IGNORE INTO ssh_host_keys(host,port,fingerprint) VALUES (?,22,?)",
                       (profile.host,shell.host_key_fingerprint))
        return shell
    devices.monitor._factory=connect
    devices.dispatch({"action":"quiet_collection","enabled":False})
    # Shorten fixture period only, leaving the production scheduling and command selection intact.
    devices.monitor._interval=INTERVAL
    def snapshot():
        with lock:
            return {owner:tuple(items) for owner,items in transcript.items()},dict(sessions)
    token=secrets.token_hex(32)
    try:
        with desktop_server(0,settings_token=token,devices=devices) as server:
            worker=threading.Thread(target=server.serve_forever,daemon=True)
            worker.start()
            try:
                yield devices,snapshot,f"http://127.0.0.1:{server.server_port}/",token
            finally:
                server.shutdown()
                worker.join()
    finally:
        devices.close()


def checkpoint(snapshot):
    traces,_=snapshot()
    return min(sum(cmd==CPU for _,cmd in trace) for trace in traces.values())


def tour(page, base, token, scheduled_round):
    page.add_init_script("""(() => {
      const set=window.setInterval.bind(window), clear=window.clearInterval.bind(window);
      const active=new Map();
      window.setInterval=(...args)=>{const id=set(...args);active.set(id,args[1]);return id;};
      window.clearInterval=id=>{active.delete(id);return clear(id);};
      window.fixtureActiveIntervals=()=>active.size;
      window.fixtureIntervalPeriods=()=>[...active.values()].sort((a,b)=>a-b);
    })()""")
    pending=set()
    errors=[]
    duplicate=[]
    def key(request):
        if not request.url.endswith("/api/desktop/analysis"):
            return None
        path=request.post_data_json.get("source","")
        return path if path.split("?")[0] in ("/api/observations/aps","/api/operations/overview",
                                               "/api/observations/ap") else None
    def started(req):
        name=key(req)
        if name:
            if any(name==k for r,k in pending):
                duplicate.append(name.split("?")[0])
            pending.add((req,name))
    page.on("request",started)
    def done(req):
        name=key(req)
        if name:
            pending.discard((req,name))
    page.on("requestfinished",done)
    page.on("requestfailed",done)
    page.on("pageerror",lambda e:errors.append(type(e).__name__))
    # Hold one real authenticated device snapshot so initialization cannot
    # accidentally be considered complete simply because the route mounted.
    held=[]
    def initial_read(route):
        req=route.request
        if req.method=="POST" and req.post_data_json.get("action")=="read" and not held:
            held.append(route)
        else:
            route.continue_()
    page.route("**/api/desktop/devices",initial_read)
    try:
        with page.expect_request(lambda req:req.url.endswith("/api/desktop/devices")
                                 and req.method=="POST" and req.post_data_json.get("action")=="read"):
            page.goto(base+"#settings="+token)
        expect(page.locator("body")).to_have_attribute("data-screen","overview")
        assert held
        expect(page.locator("#startup-recovery-panel")).to_have_count(0)
        assert page.evaluate("window.fixtureIntervalPeriods()").count(700)==0
    finally:
        for route in held:route.continue_()
        page.unroute("**/api/desktop/devices",initial_read)
    # The one startup poll is mounted after the authenticated snapshot.
    # Wait for its actual first settled status before taking the timer base.
    expect(page.locator("#startup-recovery-panel")).to_have_attribute("data-phase","ready")
    initial=page.evaluate("window.fixtureActiveIntervals()")
    periods=page.evaluate("window.fixtureIntervalPeriods()")
    assert periods.count(700)==1
    for _ in range(3):
        before_round = scheduled_round()
        page.locator("#nav [data-view=observations]").click()
        open_ap_mode(page,"ap")
        open_all_ap(page)
        ap=page.locator("[data-physical-ap]").first
        expect(ap).to_be_visible()
        ap.click()
        expect(page.get_by_role("region",name="AP 요약",exact=True)).to_be_visible()
        page.keyboard.press("Escape")
        page.locator("#nav [data-view=observations]").click()
        page.locator("#nav [data-view=overview]").click()
        open_secondary(page, "incidents")
        expect(page.locator("#incidents-hub")).to_be_visible()
        page.locator("#nav [data-view=overview]").click()
        page.locator("#noc-mode").click()
        expect(page.locator("body")).to_have_attribute("data-screen","noc")
        limit=time.monotonic()+INTERVAL+5
        while scheduled_round()<=before_round and time.monotonic()<limit:
            page.wait_for_timeout(75)
        assert scheduled_round()>before_round, "routine collection stopped during the screen tour"
        page.locator("#noc-mode").click()
        expect(page.locator("body")).to_have_attribute("data-screen","overview")
        assert page.evaluate("window.fixtureActiveIntervals()")==initial
        assert page.evaluate("window.fixtureIntervalPeriods()")==periods
    return pending,duplicate,errors


def run(root,browser=None):
    with scheduled(root) as (devices,snapshot,url,token):
        devices.dispatch({"action":"start_all"})
        deadline=time.monotonic()+ROUNDS*INTERVAL+26
        if browser is not None:
            # Open only once the initial real commit makes both owners available.
            while devices.operations.diagnostics.view().page()["total"]<4 and time.monotonic()<deadline:
                time.sleep(.04)
            assert devices.operations.diagnostics.view().page()["total"]==4
            before=checkpoint(snapshot)
            with browser.new_context() as ctx:
                page=ctx.new_page()
                page.set_default_timeout(6000)
                pending,duplicate,errors=tour(page,url,token,lambda:checkpoint(snapshot))
                while checkpoint(snapshot)<ROUNDS+1 and time.monotonic()<deadline:
                    page.wait_for_timeout(100)
                assert not pending and not duplicate and not errors,(len(pending),duplicate,errors)
                assert checkpoint(snapshot)>before, "routine schedule did not continue"
        else:
            while checkpoint(snapshot)<ROUNDS+1 and time.monotonic()<deadline:
                time.sleep(.05)
        assert checkpoint(snapshot)>=ROUNDS+1,checkpoint(snapshot)
        traces,sessions=snapshot()
        assert sessions==dict.fromkeys(OWNERS,1),sessions
        result={}
        for owner, trace in traces.items():
            starts=[i for i,(_,cmd) in enumerate(trace) if cmd==CPU]
            result[owner]=[tuple(cmd for _,cmd in trace[i:j]) for i,j in zip(starts[:ROUNDS],starts[1:ROUNDS+1])]
            assert all(round_.count(CPU)==1 and round_.count("show ap radio-summary")==1 for round_ in result[owner]),result
            assert all(INTERVAL-1<=trace[j][0]-trace[i][0]<=INTERVAL+4
                       for i,j in zip(starts[:ROUNDS],starts[1:ROUNDS+1])),[(trace[i][0],trace[j][0]) for i,j in zip(starts,starts[1:])]
        return result


def main():
    with tempfile.TemporaryDirectory() as root,sync_playwright() as pw:
        with pw.chromium.launch(executable_path=os.environ.get("AWQM_TEST_CHROMIUM")) as browser:
            baseline=run(Path(root)/"baseline")
            actual=run(Path(root)/"four-screens",browser)
    assert baseline==actual,{"scheduled_baseline":baseline,"four_screens":actual}
    assert all(not re.search(r"debug client|apboot",cmd) for rounds in actual.values() for commands in rounds for cmd in commands)
    print(json.dumps({"owner_rounds":actual,"rounds_per_owner":ROUNDS,"synthetic_poll_seconds":INTERVAL,
        "extra_wire_commands":0,"duplicate_inflight_ap_or_overview":0,
        "interval_growth_after_roundtrips":0,"roundtrips":3,"roundtrips_with_observed_scheduled_activity":3,"separate_scale_qualification":True}))


if __name__=="__main__":
    main()
