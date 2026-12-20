"""T16/T19: real loopback desktop HTTP, scheduled synthetic SSH and SQLite.

Use the same script for baseline/candidate, with the target checkout on PYTHONPATH.
The optional disk fixture applies only to this disposable diagnostic root.
No SSH content, token, request body, endpoint parameters or real profile is logged.
"""
from tools.ui3_routes import open_ap_mode
import argparse
from collections import Counter, deque
from contextlib import closing
import json
import math
import os
import re
from pathlib import Path
import sqlite3
import statistics
import sys
import subprocess
import tempfile
import time
from types import SimpleNamespace
from urllib.parse import urlsplit

from playwright.sync_api import expect, sync_playwright

from tools.ui2_local_scale import QUERIES, local_server, paint, wait_for_desktop_collection, wire_counts
from tools.ui3_history_trace import HistoryTrace, observe_synthetic_history
from tools.ui3_request_probe import RequestProbe


TIMERS = """(() => {
    const timers = new Map();
    const once = window.setTimeout, repeat = window.setInterval;
    const clearOnce = window.clearTimeout, clearRepeat = window.clearInterval;
    window.setTimeout = function(callback, delay, ...args) {
        if (typeof callback !== 'function') return once(callback, delay, ...args);
        const id = once(function(...values) {
            timers.delete(id); return callback.apply(this, values);
        }, delay, ...args);
        timers.set(id, 'timeout');
        return id;
    };
    window.setInterval = function(...args) {
        const id = repeat(...args); timers.set(id, 'interval'); return id;
    };
    window.clearTimeout = id => {timers.delete(id); clearOnce(id)};
    window.clearInterval = id => {timers.delete(id); clearRepeat(id)};
    window.awqmProbeTimers = () => ({
        timeouts:[...timers.values()].filter(x=>x==='timeout').length,
        intervals:[...timers.values()].filter(x=>x==='interval').length
    });
    performance.setResourceTimingBufferSize(4000);
})();"""


def stats(values):
    if not values:
        raise RuntimeError("Expected a non-empty timing sample")
    return {"n": len(values), "median": round(statistics.median(values), 6),
            "p95": round(sorted(values)[math.ceil(.95 * len(values))-1], 6)}


def integrity(root):
    def read(path, query):
        with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
            assert db.execute("PRAGMA quick_check").fetchall() == [("ok",)]
            return db.execute(query).fetchall()

    latest = read(root / "core.db", "SELECT radio_id,observed_at,payload FROM latest")
    pending = read(root / "core.db", "SELECT COUNT(*) FROM pending")[0][0]
    raw = [item for path in root.glob("radio_*.db")
           for item in read(path, "SELECT radio_id,observed_at,payload FROM radio_raw")]
    raw_keys = {(rid, at) for rid, at, _ in raw}
    generations = Counter(rid for rid, at in raw_keys)
    missing = len(set(latest) - set(raw))
    duplicates = len(raw) - len(raw_keys)
    assert len(latest) == len(generations) == 4000
    assert len({json.loads(payload)["ap_id"] for _, _, payload in latest}) == 2000
    assert not pending and not missing and not duplicates
    assert len(set(generations.values())) == 1
    return {"physical_aps": 2000, "radios": len(latest), "raw": len(raw), "samples_each": min(generations.values()),
            "missing_latest": missing, "duplicates": duplicates, "pending": pending, "quick_check": "ok"}


def execute(page, evidence, wires, cycles, soak_seconds, url, token, trace):
    probe=RequestProbe(time.monotonic)
    events, errors=probe.events,[]

    live_history = {}
    recent_history = deque(maxlen=16)
    request_paths = {}
    http_errors = Counter()

    def started(request):
        path = urlsplit(request.url).path
        if not path.startswith("/api/"):
            return
        if path == "/api/desktop/analysis":
            source = request.post_data_json["source"]
            path = urlsplit(source).path
            label = trace.label(source)
            if label:
                live_history[request] = {"request": label, "endpoint": path, "started": time.monotonic(), "status": None}
        request_paths[request] = path
        probe.start(request,path)

    def headers(response):
        endpoint = request_paths.get(response.request)
        if endpoint and response.status >= 400:
            # Only pathname categories from this fully synthetic trial, no URL
            # parameters, origin, exception text or credentials.
            http_errors[(endpoint, response.status)] += 1
        if response.request in live_history:
            live_history[response.request]["status"] = response.status

    def ended(request, failed=False):
        state = live_history.pop(request, None)
        if state is not None:
            recent_history.append({"request": state["request"], "endpoint": state["endpoint"],
                                   "started_seconds": trace.relative(state["started"]), "status": state["status"],
                                   "seconds": round(time.monotonic() - state["started"], 3),
                                   "failed": failed})
        request_paths.pop(request, None)
        probe.end(request)

    def browser_history():
        active = [{"request": state["request"], "endpoint": state["endpoint"],
                   "started_seconds": trace.relative(state["started"]), "status": state["status"],
                   "seconds": round(time.monotonic() - state["started"], 3),
                   "timing_ms": {key: request.timing.get(key) for key in
                                 ("connectStart", "connectEnd", "requestStart", "responseStart", "responseEnd")}}
                  for request, state in live_history.items()]
        return {"active": active, "recent": list(recent_history),
                "non_success_responses": [{"endpoint": endpoint, "status": status, "count": count}
                                          for (endpoint, status), count in sorted(http_errors.items())]}

    page.on("request", started)
    page.on("response", headers)
    page.on("requestfinished", ended)
    page.on("requestfailed", lambda request: ended(request, failed=True))
    page.on("pageerror", lambda error: errors.append(type(error).__name__))
    def console_error(msg):
        if msg.type == "error":
            # Normalized HTTP statuses distinguish browser resource errors
            # from script errors. Keep the same zero-error release gate.
            match = re.search(r"status of ([45][0-9]{2})\b", msg.text)
            network = re.search(r"\bnet::(ERR_[A-Z_]{1,64})\b", msg.text)
            if match:
                errors.append("console_http_" + match[1])
            elif network:
                errors.append("console_" + network[1])
            else:
                # Keep a fixed category only. Do not retain message text,
                # console arguments, origins or profile-dependent paths.
                kind = next((label for clue, label in (
                    ("Content Security Policy", "csp"), ("attribute", "attribute"),
                    ("ResizeObserver", "resize_observer"), ("permissions policy", "permissions"),
                    ("Failed to load resource", "resource"), ("EventSource", "stream"),
                ) if clue in msg.text), "other")
                errors.append("console_error_" + kind)
    page.on("console", console_error)
    page.add_init_script(TIMERS)
    page.set_default_timeout(12000)
    cdp = page.context.new_cdp_session(page)

    def check_lifetime(phase):
        # A request that survives a whole socket timeout still fails, including
        # any request that starts after a phase's end-of-measurement cutoff.
        if max(probe.oldest(),probe.longest)>10:
            print("Synthetic history browser timings: " + json.dumps(browser_history()),
                  file=sys.stderr, flush=True)
            raise RuntimeError(f"{phase} exceeded HTTP lifetime: {probe.describe(probe.live)}, "
                               f"longest_completed={probe.longest:.3f}s")

    def sample(phase, tick):
        paint(page)
        check_lifetime(phase)
        cdp.send("HeapProfiler.collectGarbage")
        counts = cdp.send("Memory.getDOMCounters")
        return {"phase": phase, "tick": tick, "live_dom": page.locator("*").count(),
                "heap_bytes": int(cdp.send("Runtime.getHeapUsage")["usedSize"]), **counts,
                **page.evaluate("awqmProbeTimers()"), "outstanding": len(probe.live),
                "requests": events.total()}

    def search():
        page.locator("#nav [data-view=observations]").click()
        open_ap_mode(page, "radios")
        rows = page.locator('.obs-hub-body [data-focus-key^="radio-"]')
        expect(rows).to_have_count(50, timeout=15000)
        latency, api = [], []
        query = page.locator("#obs-hub-query")
        for i in QUERIES*2:
            name = f"DEMO-AP-{i:04d}"
            query.fill(name)
            t = time.perf_counter()
            with page.expect_response(lambda response: response.url.endswith("/api/desktop/analysis")
                                      and response.request.post_data_json["source"].startswith("/api/radios?")
                                      and name in response.request.post_data_json["source"]) as receipt:
                query.press("Enter")
            expect(rows.first).to_have_text(name)
            expect(rows).to_have_count(2)
            paint(page)
            latency.append(time.perf_counter()-t)
            assert receipt.value.status == 200
            timing = receipt.value.request.timing
            assert timing["responseEnd"] > 0
            api.append(timing["responseEnd"] / 1000)
        evidence.update(paint_seconds=stats(latency), radio_api_seconds=stats(api),
                        searches=len(latency), page_limit=50, matching_rows=2)
        query.fill("")
        query.press("Enter")
        expect(rows).to_have_count(50)

    def refresh(phase, count):
        timings, checks = [], []
        started_at = time.monotonic()
        initial_requests = events.total()
        endpoint = "/api/operations/overview" if phase == "noc" else "/api/radios"
        busy = page.locator("#content" if phase == "noc" else ".obs-hub-body")
        for tick in range(count + 1):
            t = time.perf_counter()
            clicked=False
            before=events[endpoint]
            try:
                with page.expect_response(lambda response: response.url.endswith("/api/desktop/analysis")
                                          and urlsplit(response.request.post_data_json["source"]).path==endpoint) as receipt:
                    if phase == "noc":
                        page.evaluate("window.awqmRefreshOverview()")
                    else:
                        page.get_by_role("button", name="새로고침", exact=True).click()
                    clicked=True
            except Exception:
                print("Synthetic refresh timeout context: " + json.dumps({
                    "phase":phase, "tick":tick, "endpoint":endpoint, "click_completed":clicked,
                    "dispatches_since_click":events[endpoint]-before, "browser":browser_history(),
                    "in_flight":probe.describe(probe.live),
                }), file=sys.stderr, flush=True)
                raise
            assert receipt.value.status == 200
            expect(busy).to_have_attribute("aria-busy", "false")
            if phase == "noc":
                expect(page.locator("#content .ui-kpi strong").nth(2)).to_have_text("4,000")
            else:
                expect(page.locator('.obs-hub-body [data-focus-key^="radio-"]')).to_have_count(50)
            paint(page)
            timings.append(time.perf_counter() - t)
            check_lifetime(phase)
            if tick != count and tick % max(1, count // 4) == 0:
                checks.append(sample(phase, tick))
            if soak_seconds:
                delay = started_at + soak_seconds * (tick + 1) / (count + 1) - time.monotonic()
                if delay > 0:
                    page.wait_for_timeout(delay * 1000)
        # Polling intentionally remains enabled. Prove that every request
        # already in flight at the cutoff settles within the same five-second
        # budget without requiring a moment when future polling is idle.
        boundary=probe.outstanding_at_boundary()
        deadline=time.monotonic()+5
        while probe.waiting(boundary) and time.monotonic()<deadline:
            page.wait_for_timeout(25)
            check_lifetime(phase)
        pending=probe.waiting(boundary)
        if pending:
            print("Synthetic history browser timings: " + json.dumps(browser_history()),
                  file=sys.stderr, flush=True)
            raise RuntimeError(f"{phase} did not drain: {len(pending)} cutoff requests {probe.describe(pending)}")
        checks.append(sample(phase, count))
        duration = time.monotonic() - started_at
        # One view query, one optional device query per refresh, plus
        # background device/status/history polls and a small startup margin.
        requests = events.total() - initial_requests
        limit = (count + 1) * 2 + math.ceil(duration * 1.5) + 8
        if requests > limit or probe.peak > 8:
            raise RuntimeError(f"{phase} request budget exceeded: {requests}/{limit}, peak {probe.peak}/8")
        evidence[phase] = {"refresh_paint_seconds": stats(timings), "samples": checks,
                           "requests":requests,"request_limit":limit,"queue_drained":True,
                           "drain_scope":"requests_in_flight_at_cutoff",
                           "cutoff_requests":len(boundary),"new_poll_requests":len(probe.live),
                           "duration_seconds": round(duration, 3)}
        # Compare warmed snapshots at identical UI states, after real garbage collection.
        warm, final = checks[1], checks[-1]
        growth = {key: final[key] - warm[key] for key in
                  ("live_dom", "nodes", "jsEventListeners", "intervals", "timeouts", "heap_bytes")}
        evidence[phase]["growth"] = growth
        if (growth["live_dom"] > 100 or growth["nodes"] > 250 or growth["jsEventListeners"] > 20
                or growth["intervals"] > 0 or growth["timeouts"] > 3 or growth["heap_bytes"] > 5 * 2**20):
            if phase == "noc":
                # Do not regrade the original sample or retain CDP nodes while
                # collecting repeated counts. Inspect detached roots last.
                t0 = time.perf_counter()
                measurements = []
                trace = {"warm_nodes": warm["nodes"], "failed_nodes": final["nodes"],
                         "follow_up": measurements}
                try:
                    for elapsed_ms in (250, 1000, 3000, 8000):
                        delay_ms = elapsed_ms - (time.perf_counter() - t0) * 1000
                        if delay_ms > 0:
                            page.wait_for_timeout(delay_ms)
                        m = sample(phase, count)
                        m["elapsed_ms"] = round((time.perf_counter() - t0) * 1000)
                        measurements.append(m)
                    detached = cdp.send("DOM.getDetachedDomNodes")["detachedNodes"]
                    trace["detached_roots"] = len(detached)
                    trace["retained_ids_per_root"] = sorted(
                        (len(node.get("retainedNodeIds", [])) for node in detached),
                        reverse=True)[:30]
                except Exception as exc:
                    trace["probe_error"] = type(exc).__name__
                print("NOC NODE FOLLOW-UP: " + json.dumps(trace), file=sys.stderr, flush=True)
            raise RuntimeError(f"Inspect sustained growth in {phase}: {checks}")

    page.goto(url + "/#settings=" + token)
    expect(page.locator("#content .ui-kpi strong").nth(2)).to_have_text("4,000", timeout=15000)
    expect(page.locator("#content .ui-kpi strong").nth(1)).to_have_text("2,000")
    search()
    evidence["wire_before_soak"] = wire_counts(wires)
    assert evidence["wire_before_soak"] == evidence["wire_before_ui"]
    refresh("observations", max(8, cycles // 4))
    evidence["wire_after_observations"] = wire_counts(wires)
    page.locator("#nav [data-view=overview]").click()
    expect(page.locator("#content .ui-kpi strong").nth(2)).to_have_text("4,000")
    toggle = page.locator("#noc-mode")
    (toggle if toggle.count() else page.locator("#nav [data-view=noc]")).click()
    expect(page.locator("body")).to_have_attribute("data-screen", "noc")
    expect(page.locator(".operator-noc")).to_be_visible()
    expect(page.locator("#refresh")).to_have_count(0)
    expect(page.locator(".operator-noc-card").first).to_be_visible()
    expect(page.locator(".operator-noc-card")).to_have_count(12)
    page.locator("#noc-detail-mode").click()
    expect(page.locator("#content")).to_have_attribute("aria-busy", "false")
    expect(page.locator("#content .ui-kpi strong").nth(2)).to_have_text("4,000")
    pause = page.locator('[data-focus-key="pause"]')
    pause.click()
    expect(pause).to_have_text("화면 갱신 재개")
    pause.click()
    expect(pause).to_have_text("화면 갱신 일시 중지")
    expect(page.locator("#content")).to_have_attribute("aria-busy", "false")
    refresh("noc", cycles)
    (toggle if toggle.count() else page.locator("#nav [data-view=overview]")).click()
    expect(page.locator("body")).to_have_attribute("data-screen", "overview")
    expect(page.locator("#content .ui-kpi strong").nth(2)).to_have_text("4,000")
    paint(page)
    check_lifetime("overview")
    evidence.update(requests=dict(events),peak_in_flight=probe.peak,
                    longest_completed_request_seconds=round(probe.longest,3),browser_errors=errors,
                    history_browser_timings=browser_history())
    if errors:
        print("Synthetic history browser timings: " + json.dumps(browser_history()),
              file=sys.stderr, flush=True)
        raise RuntimeError(f"Unexpected browser errors: {dict(Counter(errors))}")


def run(cycles, soak_seconds):
    code = subprocess.check_output(["git", "rev-parse", "HEAD"], text=True).strip()
    dirty = bool(subprocess.check_output(["git", "status", "--porcelain"]))
    mock_disk = os.environ.get("AWQM_BENCH_FIXTURE_DISK") == "1"
    evidence = {"source_sha": code, "dirty": dirty, "disk_simulated": mock_disk, "synthetic": True,
                "installed_app": False, "windows_dpi": False, "poll_seconds": 60}
    trace = HistoryTrace(include_overview=True)
    with (observe_synthetic_history(trace), tempfile.TemporaryDirectory() as temp,
          local_server(Path(temp) / "profile") as (devices, wires, url, token)):
        diagnostics = devices.operations.diagnostics
        if mock_disk:
            diagnostics._usage = lambda _: SimpleNamespace(total=500 * 2**30, free=100 * 2**30)
        devices.dispatch({"action": "quiet_collection", "enabled": False})
        started = time.monotonic()
        devices.dispatch({"action": "start_all"})
        done = wait_for_desktop_collection(devices,started,first_limit=55)
        assert diagnostics.view().page()["total"] == 4000
        evidence.update(slots_seconds=stats(list(done.values())), before=integrity(diagnostics.root),
                        wire_before_ui=wire_counts(wires))
        with sync_playwright() as pw:
            path = os.environ.get("AWQM_VALIDATION_CHROMIUM")
            browser = pw.chromium.launch(**({"executable_path":path} if path else {}))
            evidence["chromium"] = browser.version
            try:
                page = browser.new_page(viewport={"width": 1366, "height": 768})
                execute(page, evidence, wires, cycles, soak_seconds, url, token, trace)
            except Exception:
                print("Synthetic history server timings: " + json.dumps(trace.snapshot()),
                      file=sys.stderr, flush=True)
                raise
            finally:
                browser.close()
        evidence["history_server_timings"] = trace.snapshot()
        evidence.update(after=integrity(diagnostics.root), wire_after_ui=wire_counts(wires),
                        elapsed_seconds=round(time.monotonic() - started, 3))
        assert evidence["wire_after_ui"]["sessions"] == evidence["wire_before_ui"]["sessions"] == 4
        if not soak_seconds:
            assert evidence["wire_after_ui"] == evidence["wire_before_ui"]
            assert evidence["before"] == evidence["after"]
            evidence["extra_ssh"] = 0
        else:
            evidence["extra_ssh"] = None  # The scheduler remains active across actual 60s boundaries.
            assert evidence["after"]["samples_each"] >= 1 + (2 * soak_seconds) // 60
            for phase in ("observations", "noc"):
                assert evidence[phase]["duration_seconds"] >= soak_seconds
                assert evidence[phase]["samples"][-1]["outstanding"] <= 3
            if soak_seconds >= 120:
                assert (evidence["wire_before_ui"]["commands"] <
                        evidence["wire_after_observations"]["commands"] < evidence["wire_after_ui"]["commands"])
        return evidence


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--cycles", type=int, default=80)
    parser.add_argument("--soak-seconds", type=int, default=0, help="Minimum seconds per screen, twice this overall")
    args = parser.parse_args()
    if not 8 <= args.cycles <= 1200 or not 0 <= args.soak_seconds <= 3600:
        parser.error("Use 8–1200 refresh cycles and a 0–3600 second soak.")
    print(json.dumps(run(args.cycles, args.soak_seconds), indent=2))
