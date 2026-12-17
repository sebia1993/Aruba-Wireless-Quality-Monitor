"""Exercise safe Desktop shutdown while an independent HTTPS Service stays live."""
from contextlib import ExitStack
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from time import perf_counter
from urllib.parse import urlsplit
from unittest.mock import patch
import argparse
import json
import os
import re

from playwright.sync_api import expect, sync_playwright
from awqm.desktop_app import Dashboard, _ShutdownCoordinator
from awqm.desktop_browser import DesktopBrowser
from awqm.device_profiles import Profiles
from awqm.device_web import DeviceWeb
from tools.browser_device_validation import Monitor
from tools.browser_validation import login
from tools.ui3_incident_rf_filters import service_fixture
from tools.ui3_wlc_scope_tabs import synthetic_view

def run(channel):
    with TemporaryDirectory() as tmp, sync_playwright() as pw, ExitStack() as stack:
        profiles=Profiles(Path(tmp))
        profile_store=Path(tmp)
        profiles.set_display_preferences({"theme":"dark"})
        monitor=Monitor(profiles)
        device=DeviceWeb(profiles,monitor,core_only=True)
        shutdown_entered=Event()
        release_drain=Event()
        close_actual=device.close
        def controlled_drain():
            shutdown_entered.set()
            assert release_drain.wait(9), "fixture never released close"
            return close_actual()
        stack.enter_context(patch.object(device,"close",side_effect=controlled_drain))
        stack.enter_context(patch("awqm.device_web.DeviceWeb",return_value=device))
        dash=stack.enter_context(Dashboard())
        dash._profiles=profiles
        base=dash.select(None)
        if channel == "firefox":
            browser=stack.enter_context(pw.firefox.launch())
        elif channel == "chromium":
            browser=stack.enter_context(pw.chromium.launch(executable_path=os.environ.get("AWQM_TEST_CHROMIUM")))
        else:
            browser=stack.enter_context(pw.chromium.launch(channel=channel))
        context=browser.new_context(ignore_https_errors=True)
        stack.callback(context.close)
        context.add_init_script("""(() => {
          window.fixtureCloseCalls=0;window.fixturePageHides=0;
          const close=window.close.bind(window);
          window.close=()=>{window.fixtureCloseCalls++;return close();};
          addEventListener('pagehide',()=>{window.fixturePageHides++;});
        })()""")
        service_root=profile_store/"remote-service"
        view=synthetic_view(profile_store/"remote-observations")
        service_url,_=stack.enter_context(service_fixture(service_root,view))
        protected=context.new_page()
        login(protected,service_url,"operator")
        expected_origin=urlsplit(base).netloc
        service_origin=urlsplit(service_url).netloc
        context.route(lambda url:urlsplit(url).scheme in ("http","https") and urlsplit(url).netloc not in (expected_origin,service_origin),lambda r:r.abort())
        original=context.new_page()
        unrelated=context.new_page()
        unrelated.goto("data:text/html,<title>unrelated</title><input aria-label='local note'>")
        unrelated.get_by_label("local note").fill("independent fixture text")
        launcher=DesktopBrowser()
        launched=[]
        def open_once(marked):
            launched.append(marked)
            original.goto(marked)
            return True
        with patch("webbrowser.open",side_effect=open_once):
            assert launcher.open(dash.browser_url(base))
        assert len(launched)==1
        marker=f"[AWQM-{launcher.marker}]"
        expect(original).to_have_title(re.compile(re.escape(marker)))
        duplicate=context.new_page()
        duplicate.goto(launched[0])
        expect(duplicate).to_have_title(re.compile(re.escape(marker)))
        with original.expect_popup() as pending_popup:
            original.evaluate("url=>window.open(url,'_blank','popup')",dash.browser_url(base)+"&view=settings")
        settings=pending_popup.value
        settings.wait_for_load_state()
        expect(settings.get_by_role("switch",name="다크 모드")).to_be_visible()
        assert marker not in settings.title()
        expect(original.get_by_role("switch",name="다크 모드")).to_have_attribute("aria-checked","true")
        pending=[]
        def delay_ack(route):
            req=route.request.post_data_json
            if req.get("action")=="set_display_preferences":
                result=route.fetch()
                assert result.status==200
                pending.append((route,result))
            else:
                route.continue_()
        original.route("**/api/desktop/devices",delay_ack)
        original.get_by_role("switch",name="다크 모드").click()
        deadline=perf_counter()+4
        while not pending and perf_counter()<deadline:
            original.wait_for_timeout(20)
        assert len(pending)==1 and profiles.display_preferences()["theme"]=="light"
        all_tabs=(original,duplicate,settings,unrelated,protected)
        snapshot_js="() => [window.fixtureCloseCalls ?? null, window.fixturePageHides ?? null]"
        ownership_baseline={p:(p.url,p.evaluate(snapshot_js)) for p in all_tabs}
        counts={p:0 for p in (original,duplicate,settings)}
        def record(page,request):
            if urlsplit(request.url).path in {"/api/desktop/analysis","/api/desktop/devices"}:
                counts[page]+=1
        for page in counts:
            page.on("request",lambda request,page=page:record(page,request))
        # Same platform-neutral shutdown handoff as begin_shutdown, no native Win32 window.
        launcher.closed.set()
        dash.request_shutdown()
        coordinator=_ShutdownCoordinator(dash)
        worker=coordinator.start_async()
        assert shutdown_entered.wait(2) and coordinator.start_async() is worker
        try:
            assert dash.lifecycle()=="shutdown_requested"
            for page in counts:
                with page.expect_response(lambda r:r.url.endswith("/api/desktop/devices") and r.status==503):
                    page.evaluate("void window.awqmRefreshDevices()")
                expect(page.locator("#desktop-shutdown-status")).to_be_visible()
            expect(original.locator("#desktop-shutdown-status")).to_contain_text("저장되지 않은 내용이 있을 수 있습니다")
            with original.expect_response(lambda r:r.url.endswith("/api/desktop/devices") and r.status==200):
                pending[0][0].fulfill(response=pending[0][1])
            seen=dict(counts)
            for page in counts:
                page.evaluate("""() => {
                  void window.awqmRefreshDevices();
                  document.dispatchEvent(new Event('visibilitychange'));
                }""")
            assert counts==seen
        finally:
            release_drain.set()
            worker.join(5)
        assert coordinator.completed and not worker.is_alive() and dash.lifecycle()=="shutdown_complete"
        persisted=Profiles(profile_store).display_preferences()["theme"]
        assert persisted=="light"
        for page in all_tabs:
            assert not page.is_closed()
            after = (page.url,page.evaluate(snapshot_js))
            assert after == ownership_baseline[page], (after[1],ownership_baseline[page][1])
            assert after[1][0] in (0,None)
        expect(unrelated.get_by_label("local note")).to_have_value("independent fixture text")
        assert len(context.pages)==5 and not monitor.requests
        expect(protected.locator("#desktop-shutdown-status")).not_to_be_visible()
        health=protected.evaluate("""async ()=> {
          const r=await fetch('/api/observations/aps?size=25',
               {headers:{'X-AWQM-View':document.body.dataset.sessionView}});
          return [r.status, (await r.json()).rows?.length];
        }""")
        assert health[0]==200 and health[1]>0,health
        print("Separate authenticated HTTPS Service remained live after original Desktop drain, no shutdown notice or tab close.")
        print(json.dumps({"channel":channel,"browser_version":browser.version,"same_marker_tabs_stayed":2,
           "different_postlaunch_settings_popup_stayed":True,"unrelated_tab_unchanged":True,
           "actual_authenticated_shutdown_503_tabs":3,"real_settings_write_survived_drain":True,
           "held_processed_save_warned_until_result":True,"native_window_verified":False,
           "restarted_requests":0,"script_close_attempts":0,"resource_drain_completed":True,"monitor_requests":0}))

if __name__ == "__main__":
    parser=argparse.ArgumentParser()
    parser.add_argument("--channel",choices=("chromium","chrome","msedge","firefox"),required=True)
    run(parser.parse_args().channel)
