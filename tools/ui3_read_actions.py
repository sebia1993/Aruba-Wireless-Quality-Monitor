"""T16: read the same local synthetic publication through the actual browser UI.

Count all synthetic SSH channel writes, including paging and startup, before and
after scope changes, history downloads, diagnostics, the CLI viewer and NOC.
No report contents or capture data leave the per-test temporary profile.
"""
from tools.ui3_routes import open_ap_mode, expand_ap_filters
from tools.ui3_routes import open_display_options, open_secondary
import json
import os
from pathlib import Path
import tempfile
import time
import re
import sys
import threading
from types import SimpleNamespace
from urllib.parse import urlsplit

from playwright.sync_api import expect, sync_playwright

from tools.ui3_overview_history_lazy import path_of

from tools.ui2_local_scale import local_server, paint, wait_for_desktop_collection, wire_counts


def startup_thread_frames():
    """Bounded fixture-only stacks, no paths, thread IDs, values or source text."""
    result=[]
    root=Path(os.path.abspath(__file__)).parent.parent
    for frame in sys._current_frames().values():
        chain=[]
        relevant=False
        while frame is not None:
            code=frame.f_code
            try:
                relative=Path(os.path.abspath(code.co_filename)).relative_to(root)
            except (OSError,ValueError):
                relative=None
            if relative is not None and relative.parts[0] in ("awqm","tools"):
                label=relative.as_posix()
                relevant=True
            else:
                label="external:"+Path(code.co_filename).name if code.co_filename.endswith(".py") else "external"
            chain.append((label,code.co_name,frame.f_lineno))
            frame=frame.f_back
        if relevant and len(result)<32:
            result.append(chain[:20])
    return result


def contrast(cell):
    colors = cell.evaluate("""el => {
        let bg = el;
        while (bg && getComputedStyle(bg).backgroundColor === 'rgba(0, 0, 0, 0)') bg = bg.parentElement;
        return [getComputedStyle(el).color, getComputedStyle(bg).backgroundColor]
            .map(x => x.match(/[0-9]+/g).map(Number));
    }""")
    def luminance(rgb):
        assert len(rgb) == 3
        def linear(x):
            return x / 12.92 if x <= .04045 else ((x + .055) / 1.055) ** 2.4
        return sum(w * linear(c / 255) for w, c in zip((.2126, .7152, .0722), rgb))
    low, high = sorted(map(luminance, colors))
    return (high + .05) / (low + .05)



def startup_thread_evidence(devices):
    """Failure-only diagnostics; no frames' locals, paths, credentials or wire data."""
    threads={thread.ident:thread for thread in threading.enumerate()}
    frames=sys._current_frames()
    diagnostics=devices.operations.diagnostics
    candidates={
        "device":devices.lock,
        "profiles":getattr(devices.profiles,"_lock",None),
        "monitor":getattr(devices.monitor,"_lock",None),
        "diagnostics":getattr(diagnostics,"_lock",None),
        "operations":getattr(devices.operations,"_lock",None),
        "view":getattr(getattr(diagnostics,"_view",None),"lock",None),
        "captures":getattr(devices.captures,"_lock",None),
        "writer":getattr(getattr(getattr(diagnostics,"_runtime",None),"engine",None),"store",None),
    }
    candidates["writer"]=getattr(candidates["writer"],"lock",None)
    evidence={}
    labels={key:f"thread-{index}" for index,key in enumerate(threads)}
    for name,lock in candidates.items():
        if lock is None:continue
        # RLock repr exposes the owning *thread ID*. Do not log it: map only
        # to a local per-snapshot label. Ordinary Lock offers no owner receipt.
        owner=re.search(r"owner=(\d+)",repr(lock))
        locked=getattr(lock,"locked",None)
        evidence[name]={"locked":bool(locked()) if callable(locked) else bool(owner and int(owner[1])),
                        "owner":labels.get(int(owner[1])) if owner else None}
    stacks=[]
    for ident,thread in list(threads.items())[:32]:
        frame=frames.get(ident)
        if frame is None:continue
        # Only file basenames, code line and function, never source text.
        stack=[]
        while frame is not None and len(stack)<24:
            code=frame.f_code
            stack.append((Path(code.co_filename).name,frame.f_lineno,code.co_name))
            frame=frame.f_back
        stacks.append({"thread":labels[ident],"kind":thread.name.split(" ")[0][:40],
                       "stack":list(reversed(stack))})
    return {"locks":evidence,"threads":stacks}


def verify():
    with tempfile.TemporaryDirectory() as temp, local_server(Path(temp) / "profile") as (devices, wires, url, token):
        fixture = os.environ.get("AWQM_BENCH_FIXTURE_DISK") == "1"
        if fixture:
            devices.operations.diagnostics._usage = lambda _: SimpleNamespace(total=500*2**30, free=100*2**30)
        devices.dispatch({"action": "quiet_collection", "enabled": False})
        started = time.monotonic()
        devices.dispatch({"action": "start_all"})
        wait_for_desktop_collection(devices,started,first_limit=45)
        before = wire_counts(wires)
        assert before["sessions"] == 4 and before["commands"] > 0
        errors, downloads = [], {}
        # Desktop tunnels all read requests through one POST URL. Record
        # only bounded route labels, never JSON bodies, tokens, or fields.
        startup_epoch = time.monotonic()
        server_events = []
        def elapsed():
            return round((time.monotonic()-startup_epoch)*1000)
        def route_label(value):
            raw = urlsplit(value).path if isinstance(value,str) else ""
            return raw if raw in ("/api/operations/overview","/api/publication",
                "/api/observations/diagnostics","/api/dashboard-release-notice",
                "/api/ap-availability","/api/display-preferences") else "other"
        def device_label(value):
            action=value.get("action") if isinstance(value,dict) else None
            return action if action in ("read","display_preferences","dashboard_release_notice") else "other"
        def bounded_event(event):
            if len(server_events)<64:server_events.append((elapsed(),*event))
        original_analysis = devices.operations.dispatch
        original_devices = devices.dispatch
        def traced_analysis(request, **kwargs):
            label=route_label(request.get("source")) if isinstance(request,dict) else "other"
            bounded_event(("analysis",label,"enter"))
            try:return original_analysis(request,**kwargs)
            finally:bounded_event(("analysis",label,"exit"))
        def traced_devices(request):
            label=device_label(request)
            bounded_event(("devices",label,"enter"))
            try:return original_devices(request)
            finally:bounded_event(("devices",label,"exit"))
        devices.operations.dispatch=traced_analysis
        devices.dispatch=traced_devices
        with sync_playwright() as pw:
            browser = pw.chromium.launch(executable_path=os.environ.get("AWQM_TEST_CHROMIUM"))
            try:
                page = browser.new_page(viewport={"width": 1366, "height": 768}, accept_downloads=True)
                page.set_default_timeout(12000)
                page.on("pageerror", lambda error: errors.append(type(error).__name__))
                expected_expiry = []
                def console(msg):
                    if msg.type != "error":
                        return
                    if expected_expiry and "403" in msg.text and msg.location["url"].endswith("/api/desktop/devices"):
                        expected_expiry.append("403")
                    else:
                        errors.append("unexpected console error")
                page.on("console", console)
                startup_started = time.monotonic()
                startup = {"device_http": [], "overview_http": [], "document_http": None,
                           "js_errors": 0, "asset_failures": 0, "device_failures": 0,
                           "script_http": [], "script_failed": [], "api_requests": [],
                           "analysis_http": [], "desktop_tunnel": []}
                def observe_tunnel(request,stage,status=None):
                    path=urlsplit(request.url).path
                    if path not in ("/api/desktop/analysis","/api/desktop/devices") or len(startup["desktop_tunnel"])>=80:
                        return
                    try:
                        body=request.post_data_json
                        label=(route_label(body.get("source")) if path.endswith("/analysis")
                               else device_label(body))
                    except (ValueError,TypeError,AttributeError):
                        label="other"
                    startup["desktop_tunnel"].append((elapsed(),path,label,stage,status))
                def observe_finished(request):
                    observe_tunnel(request,"finished")
                def observe_response(response):
                    observe_tunnel(response.request,"response",response.status)
                    path = urlsplit(response.url).path
                    key = {"/api/desktop/devices":"device_http", "/api/operations/overview":"overview_http",
                           "/api/desktop/analysis":"analysis_http"}.get(path)
                    if path.endswith(".js") and len(startup["script_http"])<30:
                        startup["script_http"].append((path,response.status))
                    if key and len(startup[key]) < 16:
                        startup[key].append(response.status)
                    if path.startswith("/static/") and response.status >= 400:
                        startup["asset_failures"] += 1
                def observe_failed(request):
                    observe_tunnel(request,"failed")
                    path = urlsplit(request.url).path
                    if path == "/api/desktop/devices":
                        startup["device_failures"] += 1
                    elif path.startswith("/static/") or path.endswith(".js"):
                        startup["asset_failures"] += 1
                        if len(startup["script_failed"])<30:
                            startup["script_failed"].append(path)
                def observe_request(request):
                    observe_tunnel(request,"request")
                    path=urlsplit(request.url).path
                    if path.startswith("/api/") and len(startup["api_requests"])<30:
                        startup["api_requests"].append((request.method,path))
                def observe_error(_):
                    startup["js_errors"] += 1
                page.on("request", observe_request)
                page.on("requestfinished", observe_finished)
                page.on("response", observe_response)
                page.on("requestfailed", observe_failed)
                page.on("pageerror", observe_error)
                startup_done=threading.Event()
                def watchdog():
                    if not startup_done.is_set():
                        print("Startup blocked-thread evidence:",json.dumps(startup_thread_evidence(devices)),flush=True)
                timer=threading.Timer(8,watchdog);timer.daemon=True;timer.start()
                cards = page.locator(".controller-card")
                try:
                    page.bring_to_front()
                    document = page.goto(url + "/#settings=" + token)
                    startup["document_http"] = document.status if document is not None else None
                    page.bring_to_front()
                    startup["visibility"] = page.evaluate("document.visibilityState")
                    page.wait_for_function("document.visibilityState === 'visible' && typeof window.awqmRefreshDevices === 'function'")
                    expect(cards).to_have_count(4)
                    print("Startup fixture timing:", json.dumps({"cards":4,"desktop_tunnel":startup["desktop_tunnel"],"server_events":list(server_events)}),flush=True)
                except AssertionError:
                    # Snapshot before any browser calls or fixture shutdown; do not
                    # acquire application locks in diagnostic collection.
                    blocked_stacks=startup_thread_frames()
                    init = page.evaluate("""() => ({
                        ready: document.readyState,
                        refresh_devices: typeof window.awqmRefreshDevices === "function",
                        refresh_overview: typeof window.awqmRefreshOverview === "function",
                        settings_fragment_present: location.hash.startsWith("#settings="),
                    })""")
                    print("Startup fixture evidence:", json.dumps({
                        **startup, "server_events": list(server_events), "server_thread_frames":blocked_stacks, "cards": cards.count(), "content": page.locator("#content").count(),
                        "navigation": page.locator("#nav").count(), "sessions": before["sessions"],
                        "browser": page.evaluate("""()=>({ready:document.readyState,
                          unified:!!window.AwqmUnified, refresh:typeof window.awqmRefreshDevices,
                          diagnosticDom:!!window.AwqmDiagnosticDom,
                          overview:!!document.querySelector('[data-view="overview"]'),
                          scripts:[...document.scripts].map(s=>({path:new URL(s.src,location.href).pathname,
                              type:s.type||"classic",defer:s.defer})),
                          resources:performance.getEntriesByType("resource").filter(r=>r.initiatorType==="script")
                            .slice(0,30).map(r=>({path:new URL(r.name).pathname,
                                duration:Math.round(r.duration),transfer:r.transferSize}))})"""),
                    }), flush=True)
                    raise
                finally:
                    startup_done.set()
                    timer.cancel()
                    timer.join()
                    page.remove_listener("request", observe_request)
                    page.remove_listener("requestfinished", observe_finished)
                    devices.operations.dispatch=original_analysis
                    devices.dispatch=original_devices
                    page.remove_listener("response", observe_response)
                    page.remove_listener("requestfailed", observe_failed)
                    page.remove_listener("pageerror", observe_error)
                page.locator("#global-wlc").select_option("WLC-1")
                expect(page.locator('.controller-card[data-filter-match="false"]')).to_have_count(3)
                expect(cards).to_have_count(4)
                page.locator('[data-controller="WLC-1"].controller-card').click()
                expect(page.locator("#detailBody")).to_contain_text("논리 멤버십")
                page.get_by_role("button", name="AP 보기", exact=True).click()
                open_ap_mode(page, "radios")
                expect(page.locator("#obs-hub-wlc")).to_have_value("WLC-1")
                expand_ap_filters(page)
                page.locator('[data-operator-band="5GHz"]').click()
                query = page.locator("#obs-hub-query")
                query.fill("DEMO-AP-0001")
                query.press("Enter")
                radio = page.locator('.obs-hub-body [data-focus-key^="radio-"]')
                expect(radio).to_have_count(1)
                expect(radio).to_have_text("DEMO-AP-0001")
                radio.click()
                page.locator("#detailBody").get_by_role("button", name="이력 조회", exact=True).click()
                for ext in ("csv", "html"):
                    with page.expect_download() as result:
                        page.locator("#detailBody").get_by_text(ext.upper() + " 다운로드", exact=True).click()
                    file = result.value
                    assert file.suggested_filename == "awqm-diagnostic-history." + ext
                    assert file.failure() is None and file.path().stat().st_size > 0
                    downloads[ext] = file.path().stat().st_size
                page.keyboard.press("Escape")
                expect(page.locator("#detail")).to_be_hidden()
                open_secondary(page, "diagnostics")
                page.locator("#diag-wlc-filter").select_option("WLC-1")
                opener = page.locator('#diag-source-results [data-slot="WLC-1"][data-command="show ap radio-summary"] .diag-raw-open')
                opener.click()
                expect(page.locator("#capture-view")).to_be_visible()
                for i, selector in enumerate(("pre.cli-raw-output", ".normalized-body", "table tbody tr")):
                    page.locator("#capture-stages button").nth(i).click()
                    expect(page.locator("#capture-data > details:visible")).to_have_count(1)
                    stage = page.locator("#capture-data " + selector).filter(has_text="DEMO-AP-0001").first
                    expect(stage).to_be_visible()
                expect(page.locator("#capture-meta")).to_contain_text("show ap radio-summary")
                contrasts = {}
                for mode in ("dark", "light", "system"):
                    assert (page.locator("html").get_attribute("data-theme") or "system") == mode
                    for os_theme in ("dark", "light"):
                        page.emulate_media(color_scheme=os_theme)
                        for parity in ("even", "odd"):
                            cell = page.locator(f".capture-parsed tbody tr:nth-child({parity}) td").first
                            expect(cell).to_be_visible()
                            key = f"{mode}/{os_theme}/{parity}"
                            contrasts[key] = round(contrast(cell), 3)
                            assert contrasts[key] >= 4.5, (key, contrasts[key])
                    if mode=="dark":
                        page.locator("#theme-toggle").evaluate("button => button.click()")
                    elif mode=="light":
                        # The modal owns focus. Change the actual display preference, then reopen
                        # the same publication and parsed stage before measuring system contrast.
                        page.keyboard.press("Escape")
                        expect(page.locator("#capture-view")).to_be_hidden()
                        open_display_options(page).locator("#v15-display-theme").locator('[data-setting-value="system"]').click()
                        open_secondary(page, "diagnostics")
                        page.locator("#diag-wlc-filter").select_option("WLC-1")
                        opener.click()
                        page.locator("#capture-stages button").nth(2).click()
                        expect(page.locator("#capture-data table tbody tr").first).to_be_visible()
                page.keyboard.press("Escape")
                expect(page.locator("#capture-view")).to_be_hidden()
                page.locator("#nav [data-view=overview]").click()
                expect(cards).to_have_count(4)
                page.locator("#noc-mode").click()
                expect(page.locator("body")).to_have_attribute("data-screen", "noc")
                expect(page.locator("#content .operator-noc-signal")).to_be_visible()
                expect(cards).to_have_count(0)
                page.locator("#noc-detail-mode").click()
                expect(page.locator("#noc-detail-mode")).to_have_attribute("aria-pressed", "true")
                expect(cards).to_have_count(4)
                page.locator("#noc-mode").click()
                expect(page.locator("body")).to_have_attribute("data-screen", "overview")
                paint(page)
                assert not errors, errors
                expected_expiry.append("inject")
                page.route("**/api/desktop/devices", lambda r: r.fulfill(status=403,
                           content_type="application/json", body='{"error":"session expired"}'))
                page.evaluate("window.awqmRefreshDevices()")
                expect(page.locator("#content")).to_contain_text("인증 만료")
                expect(page.locator("#scope-bar")).to_be_hidden()
                expect(page.locator("#global-wlc option")).to_have_count(1)
                expect(page.locator("#scope-summary")).to_be_empty()
                assert not errors, errors
            finally:
                browser.close()
        after = wire_counts(wires)
        assert before == after, (before, after)
        return {"synthetic": True, "disk_simulated": fixture, "wire_before": before, "wire_after": after,
                "additional_ssh": 0, "report_bytes": downloads, "capture_stages": 3, "contrast": contrasts, "browser_errors": errors,
                "elapsed_seconds": round(time.monotonic() - started, 3)}


if __name__ == "__main__":
    print(json.dumps(verify(), indent=2))
