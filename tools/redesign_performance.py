"""Measure the four §8.3 completion gates using disposable local data and real Chromium.

python -m tools.redesign_performance --samples 30 --output results.json
A short run exercises the script only. Login, data seeding and browser startup
are outside timing. Each measured overview is a new authenticated navigation.
Never send requests to an installation or persist URLs, request bodies or tokens.
"""
from argparse import ArgumentParser
from collections import Counter
from contextlib import contextmanager
from datetime import datetime, timezone
import json
import math
from pathlib import Path
import platform
import statistics
import subprocess
import tempfile
from time import monotonic, time
from types import SimpleNamespace
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

from playwright.sync_api import Error, expect, sync_playwright

from awqm.diagnostic_view import DiagnosticView
from awqm.hourly_rf_store import kst_day_start
from awqm.model import Radio
from awqm.radio_observation_status import RADIO_COMMAND
from awqm.storage import Store
from awqm.v15_api import V15Services
from tools.browser_device_validation import server
from tools.browser_validation import fixture_spki, login
from awqm.user_interests import UserInterests
from tools.ui3_incident_rf_filters import service_fixture
from tools.ui3_request_probe import RequestProbe


LIMITS_MS = {"overview": 2000, "wlc_summary": 500, "ap_search": 1000, "area_heatmap": 3000}
SLOTS = tuple(f"WLC-{n}" for n in range(1, 5))
HOSTS = tuple(f"192.0.2.{n}" for n in range(1, 5))
VIEWPORT = {"width": 1366, "height": 768}
START = """() => {
    addEventListener('input', e => {
        if(e.target.id==='obs-hub-query') window.awqmPerfStart=performance.now();
    },true);
    addEventListener('click', e => {
        if(e.target.closest('.controller-card,#v15-area-heatmap-panel .v15-controls button'))
            window.awqmPerfStart=performance.now();
    },true);
}"""
READY = """({key, expected})=>{
    const all=sel=>Array.from(document.querySelectorAll(sel));
    const visible=n=>n&&n.getClientRects().length>0&&!n.disabled&&getComputedStyle(n).visibility!=='hidden';
    const text=n=>n.textContent.trim();
    if(key==='overview'){
        const cards=all('.controller-card'), kpis=all('.ui-kpi[data-focus-key^=kpi-]');
        return cards.length===4&&cards.every(visible)&&
          expected.every(id=>cards.some(n=>n.dataset.controller===id&&text(n)))&&
          kpis.length>=5&&kpis.every(n=>visible(n)&&text(n.querySelector('strong'))&&
            !/조회 중|불러오는 중/.test(text(n)));
    }
    if(key==='wlc_summary'){
        const body=document.getElementById('detailBody');
        return visible(body)&&text(body).includes(expected)&&text(body).includes('WLC 요약')&&
          ['ap','client','diagnostics'].every(id=>visible(body.querySelector('[data-wlc-shortcut='+id+']')));
    }
    if(key==='ap_search'){
        const rows=all('table[data-column-schema="obs-ap"] tbody [data-physical-ap]');
        return rows.length===25&&rows.every(n=>visible(n)&&text(n).startsWith(expected+'-'))&&
          all('.obs-hub-body .pager').some(n=>visible(n)&&/1 \\/ 4.*100건/.test(text(n)))&&
          all('.obs-radio-count').some(n=>visible(n)&&text(n).includes('100대'));
    }
    if(key==='area_heatmap'){
        const rows=all('#v15-area-heatmap-panel .v15-heatmap-table tbody tr');
        if(rows.length!==1||text(rows[0].querySelector('th button'))!==expected)return false;
        const cells=Array.from(rows[0].querySelectorAll('.v15-hm-cell'));
        return cells.length===24&&cells.every((n,i)=>visible(n)&&n.tabIndex===0&&
          n.dataset.state&&text(n)&&n.title.includes(String(i).padStart(2,'0')+'시')&&
          n.title.includes('대상 100 / 유효 100 '));
    }
    return false;
}"""


def metadata():
    root = Path.cwd()
    return {"sha": subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=root, text=True).strip(),
            "dirty": bool(subprocess.check_output(["git", "status", "--porcelain"], cwd=root)),
            "platform": platform.system(), "python": platform.python_version(), "viewport": VIEWPORT,
            "synthetic": True, "physical_aps": 2000, "radios": 4000, "field_verified": False}


def describe(values, failures, limit):
    if not values:
        return {"n": 0, "failed": failures, "p50_ms": None, "p95_ms": None, "max_ms": None,
                "limit_ms": limit, "pass": False}
    p95 = sorted(values)[math.ceil(.95 * len(values))-1]
    return {"n": len(values), "failed": failures, "p50_ms": round(statistics.median(values), 2),
            "p95_ms": round(p95, 2), "max_ms": round(max(values), 2), "limit_ms": limit,
            "pass": len(values) >= 30 and not failures and p95 <= limit}


def api_url(request):
    url = urlsplit(request.url)
    if url.path == "/api/desktop/analysis" and request.method == "POST":
        source = request.post_data_json.get("source", "")
        url = urlsplit(source)
    return url


def matches(request, path, **expected):
    url = api_url(request)
    values = parse_qs(url.query) if url.path == path else {}
    return all(values.get(k) == [str(v)] for k, v in expected.items())


class Activity:
    """Measure attempted API reads, concurrent requests and failures separately."""
    def __init__(self):
        self.probe = RequestProbe(monotonic)
        self.errors = Counter()
        self.stream_responses = Counter()

    def bind(self, page):
        def start(request):
            path = api_url(request).path
            if path.startswith("/api/") and path not in ("/api/stream", "/api/events", "/api/events/updates"):
                self.probe.start(request, path)
        page.on("request", start)
        page.on("requestfinished", self.probe.end)
        page.on("requestfailed", self.probe.end)
        def response(r):
            if urlsplit(r.url).path in ("/api/stream", "/api/events", "/api/events/updates"):
                self.stream_responses[r.status] += 1
            elif r.status >= 400 and r.request in self.probe.live:
                self.errors[api_url(r.request).path+"_http_"+str(r.status)] += 1
        page.on("response", response)
        page.on("pageerror", lambda _: self.errors.update(["pageerror"]))

    def drain(self, page):
        boundary = self.probe.outstanding_at_boundary()
        limit = monotonic() + 10
        while self.probe.waiting(boundary) and monotonic() < limit:
            page.wait_for_timeout(50)
        if self.probe.waiting(boundary):
            self.errors["queue_not_drained"] += 1

    def summary(self):
        return {"api_requests": dict(self.probe.events), "max_concurrent_api": self.probe.peak,
                "outstanding": len(self.probe.live), "oldest_seconds": round(self.probe.oldest(), 3),
                "errors": dict(self.errors), "notification_stream_responses": dict(self.stream_responses)}


def seed(root, stamp, day):
    """One deterministic fresh publication plus 24 complete hourly grids of fixture observations."""
    records = []
    for n in range(2000):
        ap = f"bench:02:00:00:00:{n // 256:02x}:{n % 256:02x}"
        for i, (band, channel) in enumerate((("5GHz", 44), ("2.4GHz", 1))):
            records.append(Radio(f"{ap}:{i}", ap, f"LAB-{n//100+1:02d}F-{n+1:04d}", SLOTS[n//500],
                                 band, channel, stamp, 30+n%60, 5, -96, n%10, source="aos8-cli-unvalidated"))
    store = Store(root / "data", mode="diagnostic")
    for i in range(0, len(records), 1000):
        store.save_batch(records[i:i+1000])
    view = DiagnosticView(store, lambda: stamp, selected_controllers=SLOTS)
    pipeline = {"connected": True, "generation": 1, "radio_worker_instance": "fixture",
                "commands": {RADIO_COMMAND: {"status": "success", "last_success_at": stamp,
                    "last_success_generation": 1, "sample_interval": 60, "scheduled_interval": 60}}}
    metadata = {"strict_fresh": True, "identified_count": 1000, "unidentified_count": 0,
                "raw_service_count": 1000, "db_status": "committed", "last_db_commit_at": stamp,
                "pipeline": pipeline}
    view.publish({"radio_observation": {"controllers": {slot: metadata.copy() for slot in SLOTS}},
                  "coherent_controllers": 4, "expected_controllers": 4, "mapped_radios": 4000},
                 [(r.radio_id, stamp) for r in records])
    assert view.page(size=1)["total"] == 4000 and len(set(view.ap_index.values())) == 2000
    svc = V15Services(root, root / "data", clock=lambda: stamp)
    try:
        for h in range(24):
            batch = [dict(site="bench", physical_ap_id=r.ap_id, radio_id=r.radio_id, band=r.band,
                          observed_at=day+h*3600+60, ap_name=r.ap_name, owner_wlc_id=r.controller,
                          utilization=r.utilization, interference=r.interference, noise=r.noise, clients=r.clients)
                     for r in records]
            assert svc.hourly_rf.ingest_samples(batch, now=stamp)["accepted"] == 4000
        result = svc.query_area_heatmap({"day_start": day, "band": "5GHz", "controller": "WLC-1"})
        assert result["total_areas"] == 5 and len(result["areas"][0]["hours"]) == 24
    finally:
        svc.close()
    return view


@contextmanager
def host(root, view, mode, pw):
    if mode == "desktop":
        with server(root) as (url, token, devices), patch.object(devices.operations.diagnostics, "view", return_value=view):
            devices.dispatch({"action": "configure", "username": "fixture", "password": "fixture-local",
                              "remember": False, "hosts": list(HOSTS)})
            with pw.chromium.launch() as browser:
                page = browser.new_page(viewport=VIEWPORT)
                page.goto(url+"#settings="+token)
                yield page, url+"#settings="+token, browser.version
            assert not devices.monitor.requests, "UI unexpectedly requested collection"
    else:
        targets = tuple(SimpleNamespace(id=s, ip=h) for s, h in zip(SLOTS, HOSTS))
        with service_fixture(root / "https", view, service_targets=targets,
                             interests=UserInterests(root / "interests.db")) as (url, cert):
            with pw.chromium.launch(args=["--ignore-certificate-errors-spki-list="+fixture_spki(cert)]) as browser:
                page = browser.new_page(viewport=VIEWPORT)
                login(page, url, "operator")
                yield page, url, browser.version


def measure(page, url, day, count, *, separate_loads=False):
    activity = Activity()
    activity.bind(page)
    page.set_default_timeout(8000)
    page.add_init_script("("+START+")()")
    date = datetime.fromtimestamp(day+32400, tz=timezone.utc).date().isoformat()
    samples = {key: [] for key in LIMITS_MS}
    failures = Counter()
    requests = {key: Counter() for key in LIMITS_MS}

    def complete(key, expected):
        page.wait_for_function(READY, arg={"key": key, "expected": expected})
        elapsed = page.evaluate("""initial => new Promise(resolve=>requestAnimationFrame(
            ()=>requestAnimationFrame(()=>resolve(performance.now()-(initial?0:window.awqmPerfStart)))))""",
                                key == "overview")
        assert elapsed and elapsed > 0
        samples[key].append(elapsed)

    for n in range(count):
        if separate_loads:
            # An SSE slot belongs to one authenticated session. In addition
            # to rapid reloads, measure distinct visits after socket teardown.
            # Navigation time still runs from the start of each new document.
            page.goto("about:blank")
            page.wait_for_timeout(2750)
        slot = SLOTS[n%4]
        prefix = f"LAB-{(n%4)*5+n//4%5+1:02d}F"
        key = "overview"
        before = activity.probe.events.copy()
        try:
            page.goto(url, wait_until="domcontentloaded")
            complete(key, list(SLOTS))
            requests[key].update(activity.probe.events - before)
            key = "wlc_summary"
            before = activity.probe.events.copy()
            page.locator(f'.controller-card[data-controller="{slot}"]').click()
            complete(key, slot)
            requests[key].update(activity.probe.events - before)
            key = "ap_search"
            page.locator('[data-wlc-shortcut="ap"]').click()
            expect(page.locator("#obs-hub-wlc")).to_have_value(slot)
            expect(page.locator('table[data-column-schema="obs-ap"] tbody tr')).to_have_count(25)
            before = activity.probe.events.copy()
            with page.expect_response(lambda r: r.ok and matches(r.request, "/api/observations/aps",
                                       q=prefix, page=1, controller=slot)) as response:
                page.locator("#obs-hub-query").fill(prefix)
            assert response.value.ok
            complete(key, prefix)
            requests[key].update(activity.probe.events - before)
            key = "area_heatmap"
            page.locator("#nav [data-view=overview]").click()
            expect(page.locator("#global-wlc")).to_have_value(slot)
            page.locator("#operator-overview-history > summary").click()
            controls = page.locator("#v15-area-heatmap-panel .v15-controls")
            controls.locator('input[type=date]').fill(date)
            band = "5GHz" if n%2 else "2.4GHz"
            controls.locator("select").select_option(band)
            controls.locator('input[type=search]').fill(prefix)
            before = activity.probe.events.copy()
            with page.expect_response(lambda r: r.ok and matches(r.request, "/api/v15/area-heatmap",
                                       search=prefix, day_start=day, band=band, controller=slot)):
                controls.get_by_role("button", name="조회", exact=True).click()
            complete(key, prefix)
            requests[key].update(activity.probe.events - before)
        except (Error, AssertionError):
            for item in list(LIMITS_MS)[list(LIMITS_MS).index(key):]:
                failures[item] += 1
            print("Unfinished gate:", key, "sample", n+1, page.evaluate("""() => ({
              rows:document.querySelectorAll('[data-column-schema=obs-ap] tbody tr').length,
              size:document.querySelector('#obs-ap-page-size')?.value,
              scope:document.querySelector('#obs-hub-wlc')?.value,
              status:document.querySelector('.obs-hub-status')?.textContent,
              pager:document.querySelector('.obs-hub-body .pager')?.textContent,
              count:document.querySelector('.obs-radio-count')?.textContent,
              areas:document.querySelectorAll('.v15-hm-cell').length,
              first:document.querySelector('.v15-hm-cell')?.title,
            })"""),flush=True)
    activity.drain(page)
    results = {key: {**describe(values, failures[key], LIMITS_MS[key]),
                     "requests": dict(requests[key])} for key, values in samples.items()}
    return {"gates": results, "activity": activity.summary(), "fixture_poll_jobs": 0,
            "actual_device_commands": 0, "pass": all(r["pass"] for r in results.values()) and not activity.errors}


def main():
    parser = ArgumentParser()
    parser.add_argument("--samples", type=int, default=30)
    parser.add_argument("--separate-loads", action="store_true",
                        help="Also allow the previous stream to close before each new visit")
    parser.add_argument("--mode", choices=("desktop", "service", "both"), default="both")
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    if not 1 <= args.samples <= 500:
        parser.error("--samples must be between 1 and 500")
    result = {**metadata(), "separate_loads": args.separate_loads, "samples_requested": args.samples, "smoke_only": args.samples < 30,
              "fixture": "fixed publication, 24 hourly observations per radio, no collector", "hosts": {}}
    with tempfile.TemporaryDirectory() as tmp, sync_playwright() as pw:
        root = Path(tmp).resolve() / "fixture"
        stamp = int(time())
        day = kst_day_start(stamp)-86400
        view = seed(root, stamp, day)
        try:
            for mode in (("desktop", "service") if args.mode == "both" else (args.mode,)):
                with host(root, view, mode, pw) as (page, url, version):
                    result["chromium"] = version
                    result["hosts"][mode] = measure(page, url, day, args.samples, separate_loads=args.separate_loads)
                    if mode == "service" and args.separate_loads:
                        record = result["hosts"][mode]
                        if record["activity"]["notification_stream_responses"] != {200: args.samples}:
                            record["pass"] = False
        finally:
            view.store.close()
    result["pass"] = all(host["pass"] for host in result["hosts"].values())
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(result, indent=2, ensure_ascii=False), encoding="utf-8")
    print(json.dumps(result, indent=2, ensure_ascii=False))
    if not result["pass"] and (args.samples >= 30 or any(
            h["activity"]["errors"] or g["failed"] for h in result["hosts"].values() for g in h["gates"].values())):
        raise SystemExit(1)


if __name__ == "__main__":
    main()
