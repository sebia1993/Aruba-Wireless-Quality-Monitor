"""Ten isolated Chromium sessions rendering a full synthetic AWQM inventory."""
import argparse
import asyncio
import json
import platform
import sys
import tempfile
import threading
import time
import traceback
from contextlib import contextmanager
from ipaddress import IPv4Network
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

from playwright.async_api import Error as BrowserError, async_playwright

from awqm import __version__
from awqm.audit import AuditLog
from tools.fixtures.https.auth import Auth
from awqm.diagnostic_view import DiagnosticView
from tools.fixtures.https.diagnostic_web import RestrictedTLS, handler_for
from awqm.engine import Engine
from tools.https_validation import certificate
from awqm.maintenance import write_json
from tools.scale_validation import p95, scale_test, win11, workers
from awqm.diagnostic_runtime import DashboardPublication
from awqm.storage import Store
from tools.fixtures.https.web_config import WebConfig, cert_expiry, tls_context
from tools.browser_validation import PASSWORD, fixture_spki, require
from tools.browser_ingestion_validation import committed_timestamps, radio_error


USERS = 10
ROUNDS = 5

# Compare the visible table to the independent scale_fixtures naming scheme.
# A matching prior render cannot satisfy the next action: each round switches
# between the full dashboard and a different exact AP query.
MATCHES = """query => {
  if (document.hidden) return false;
  const rows = [...document.querySelectorAll('#obs-hub .obs-hub-body .table-wrap tbody tr')];
  if (rows.length !== (query ? 2 : 50)) return false;
  const pager = document.querySelector('#obs-hub .obs-hub-body .pager span');
  if (pager?.textContent !== (query ? '1 / 1 · 2건' : '1 / 80 · 4000건')) return false;
  return rows.every((row, i) => {
    const name = query || ('DEMO-AP-' + String(1 + Math.floor(i/2)).padStart(4,'0'));
    const band = i % 2 ? '2.4GHz' : '5GHz';
    return row.cells[0]?.innerText === name && row.cells[2]?.textContent.split(' / ')[0] === band;
  });
}"""


class Signals:
    def __init__(self):
        self.ready = asyncio.Event()
        self.received = asyncio.Event()
        self.closed = asyncio.Event()
        self.wanted = None
        self.received_at = None

    def arm(self, revision):
        self.received.clear()
        self.received_at = None
        self.wanted = revision

    def observe(self, client, endpoint):
        stream_ids = set()

        def response(event):
            if event["response"]["url"] == endpoint and event["response"]["status"] == 200:
                stream_ids.add(event["requestId"])

        def frame(event):
            raw = event["data"]
            if event["requestId"] not in stream_ids or not isinstance(raw, str) or len(raw) > 256:
                return
            message = json.loads(raw)
            if message.get("type") != "publication" or message.get("available") is not True:
                return
            self.ready.set()
            if message.get("revision") == self.wanted and not self.received.is_set():
                self.received_at = time.perf_counter()
                self.received.set()

        def end(event):
            if event["requestId"] in stream_ids:
                self.closed.set()

        client.on("Network.responseReceived", response)
        client.on("Network.eventSourceMessageReceived", frame)
        client.on("Network.loadingFinished", end)
        client.on("Network.loadingFailed", end)


class TimedStore(Store):
    """Timestamp successful writer returns after raw/latest commit and queue recovery."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.committed_at = {}

    def _save_observations(self, rows, max_items):
        rows = tuple(rows)
        advanced = super()._save_observations(rows, max_items)
        committed = time.perf_counter()
        if advanced != len(rows):
            raise RuntimeError("fixture expected a new durable observation for every Radio")
        self.committed_at.update({r.radio_id: (r.observed_at, committed) for r in rows})
        return advanced


@contextmanager
def fixture_server(root, report):
    fixture = root / "capacity"
    capacity = scale_test(fixture)
    require(capacity["result"] == "pass", "full synthetic ingestion failed")
    # Match build_diagnostic_runtime: keep the writer pool open throughout
    # concurrent RF metadata reads and close it after the HTTPS server drains.
    with TimedStore(fixture / "data", mode="diagnostic", pooled=True) as store:
        with serve_inventory(root, store, capacity, report) as fixture_state:
            yield fixture_state


@contextmanager
def serve_inventory(root, store, capacity, report):
    data = store.snapshot()
    current = [(r["radio_id"], r["observed_at"]) for r in data["radios"]]
    require(len(current) == 4000 and data["pending_writes"] == 0, "unexpected stored inventory")
    view = DiagnosticView(store, time.time)
    # scale_test completes only once every controller contributes the expected client population.
    meta = {"coherent_controllers": 4, "expected_controllers": 4, "association_coverage": capacity["controllers"],
            "mapped_radios": len(current),
            "active_clients": capacity["client_count"]}
    def publish():
        view.publish(meta, current)
    publish()
    roles = {f"fixture-load-{n}": "operator" for n in range(USERS)}
    audit = AuditLog(root / "audit.db")
    auth = Auth(roles, lambda user, secret: secret == PASSWORD, audit_sink=audit.auth_event)
    cert, key = certificate(root)
    cfg = SimpleNamespace(**vars(WebConfig("127.0.0.1", "127.0.0.1:0", 0,
        (IPv4Network("127.0.0.1/32"),), "fixture", cert, key, roles, cert_expiry(cert, "127.0.0.1"))))
    stop = threading.Event()

    # Diagnostic-only bounded times for the active Radio HTTPS path.
    # No URLs, queries, scopes, account IDs or payloads are retained.
    request_timing=threading.local()
    timing_lock=threading.Lock()
    page_impl=DiagnosticView.page
    def traced_page(self,*args,**kwargs):
        data=getattr(request_timing,"data",None)
        if data is None:
            return page_impl(self,*args,**kwargs)
        entered=time.perf_counter()
        data["before_page_seconds"]=entered-data["start"]
        try:
            return page_impl(self,*args,**kwargs)
        finally:
            data["page_seconds"]=time.perf_counter()-entered
            data["page_end"]=time.perf_counter()

    class ObservedHandler(handler_for(view, auth, audit, cfg, stop=stop)):
        def do_GET(self):
            if (urlsplit(self.path).path!="/api/radios" or
                    report.get("phase")!="active_collection_with_ten_browsers"):
                return super().do_GET()
            record={"start":time.perf_counter()}
            request_timing.data=record
            try:
                return super().do_GET()
            finally:
                total=time.perf_counter()-record["start"]
                record["total_seconds"]=total
                record.pop("start",None);record.pop("page_end",None)
                with timing_lock:
                    entries=report.setdefault("slow_active_server_radios",[])
                    entries.append({k:round(v,6) if type(v) is float else v for k,v in record.items()})
                    entries[:]=sorted(entries,key=lambda row:row["total_seconds"],reverse=True)[:16]
                request_timing.data=None

        def _send(self, status, *args, **kwargs):
            if (status != 200 and report.get("phase") != "session_revocation"
                    and urlsplit(self.path).path == "/api/radios"):
                report.setdefault("first_radio_error",radio_error(status,sys.exception()))
            record=getattr(request_timing,"data",None)
            if record is None:
                return super()._send(status,*args,**kwargs)
            started=time.perf_counter()
            if "page_end" in record:
                record["after_page_before_send_seconds"]=started-record["page_end"]
            record["status"]=status
            try:
                return super()._send(status,*args,**kwargs)
            finally:
                record["send_seconds"]=time.perf_counter()-started

    server = RestrictedTLS(cfg, ObservedHandler, tls_context(cert, key))
    dispatcher=server.wsgi_dispatcher
    if dispatcher is not None:
        dispatch_impl=dispatcher.run
        def traced_dispatch(route,*args,**kwargs):
            data=getattr(request_timing,"data",None)
            if data is None:
                return dispatch_impl(route,*args,**kwargs)
            queued_at=time.perf_counter()
            def traced_route():
                previous=getattr(request_timing,"data",None)
                request_timing.data=data
                data["worker_queue_seconds"]=time.perf_counter()-queued_at
                try:
                    return route()
                finally:
                    data["worker_seconds"]=time.perf_counter()-queued_at-data["worker_queue_seconds"]
                    request_timing.data=previous
            return dispatch_impl(traced_route,*args,**kwargs)
        dispatcher.run=traced_dispatch
    cfg.authority = f"127.0.0.1:{server.server_port}"
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        with patch.object(DiagnosticView,"page",traced_page):
            yield "https://" + cfg.authority, cert, auth, view, publish
    finally:
        stop.set()
        server.shutdown()
        server.server_close()
        thread.join()


async def login(context, url, number, signal, report):
    report.update(login_index=number+1,login_stage="open_login_page")
    page = await context.new_page()
    client = await context.new_cdp_session(page)
    signal.observe(client, url + "/api/events/updates")
    await client.send("Network.enable")
    def failed(request):
        # Count only the relevant endpoints. Do not retain URLs, queries or
        # browser exception text. An aborted TLS connection has no HTTP status.
        key = {"/api/radios": "radio_transport_failures",
               "/api/ui-session": "session_transport_failures"}.get(urlsplit(request.url).path)
        if key:
            report[key] = report.get(key, 0) + 1
    page.on("requestfailed", failed)
    page.set_default_timeout(15000)
    await page.goto(url)
    await page.locator('input[name=username]').fill(f"fixture-load-{number}")
    await page.locator('input[name=password]').fill(PASSWORD)
    report["login_stage"] = "native_form_response"
    async with page.expect_response(lambda response: response.url == url + "/auth/login") as pending:
        await page.locator('form[action="/auth/login"] button').click()
    response = await pending.value
    require(response.status == 303 and await response.request.header_value("origin") == url,
            "native login rejected")
    report["login_stage"] = "overview_dom"
    await page.wait_for_function("""() => {
        const cards = [...document.querySelectorAll('#content .inventory-summary .ui-kpi strong')];
        const counts = cards.slice(0,4).map(node => node.textContent.replaceAll(',',''));
        return counts.join('|') === '4|2000|4000|20000';
    }""")
    await page.locator('#nav [data-view="observations"]').click()
    await page.locator("#ap-mode-ap").wait_for(state="attached")
    tools = page.locator("#ap-secondary-tools")
    if not await tools.evaluate("n=>n.open"):
        await tools.locator(":scope > summary").click()
    compare = page.locator("#ap-compare-search")
    if not await compare.evaluate("n=>n.open"):
        await compare.locator(":scope > summary").click()
    modes = page.locator("#obs-hub .ap-mode-actions [data-ap-subview]")
    require(await modes.all_text_contents() ==
            ["AP 목록", "전체 Radio 비교", "SSID·BSSID 검색"], "AP comparison actions missing")
    await page.locator("#ap-mode-radios").click()
    require(await page.locator("#ap-mode-radios").get_attribute("aria-pressed") == "true",
            "radio comparison not active")
    report["login_stage"] = "radio_table_dom"
    # MATCHES checks the fixture's AP name order across successive publications.
    await page.locator("#obs-radio-filter-details > summary").click()
    await page.locator("#obs-hub-radio-sort").select_option("name")
    await page.locator('#obs-hub .obs-hub-filters button[type="submit"]').click()
    await page.wait_for_function(MATCHES, arg="")
    report["login_stage"] = "initial_publication_sse"
    await asyncio.wait_for(signal.ready.wait(), 8)
    report["login_stage"] = "operator_identity"
    require(await page.locator("#role").inner_text() == "권한: 운영자", "operator identity missing")
    report["login_stage"] = "complete"
    return page


class RadioSearchError(RuntimeError):
    def __init__(self, status):
        self.status = status
        super().__init__("dashboard search failed")


async def render_read(page, url, query, *, timing=None):
    def target(response):
        location = urlsplit(response.url)
        return (location.netloc == urlsplit(url).netloc and location.path == "/api/radios"
                and parse_qs(location.query, keep_blank_values=True) == {
                    "q": [query], "page": ["1"], "size": ["50"], "sort": ["name"],
                    "service_scope": ["all"]})
    start = time.perf_counter()
    await page.locator("#obs-hub-query").fill(query)
    filled=time.perf_counter()
    async with page.expect_response(target) as pending:
        await page.locator('#obs-hub .obs-hub-filters button[type="submit"]').click()
    clicked=time.perf_counter()
    status = (await pending.value).status
    received=time.perf_counter()
    if status != 200:
        raise RadioSearchError(status)
    try:
        await page.wait_for_function(MATCHES, arg=query)
    except BrowserError as exc:
        try:
            async with asyncio.timeout(1):
                exc.radio_dom = await page.evaluate("""query => ({
                    hidden: document.hidden,
                    session_pending: !!document.body.dataset.sessionPending,
                    busy: document.querySelector('.obs-hub-body')?.getAttribute('aria-busy') === 'true',
                    query_current: document.querySelector('#obs-hub-query')?.value === query,
                    expect_rows: query ? 2 : 50,
                    radio_rows: document.querySelectorAll('#obs-hub table[data-column-schema="obs-radios"] tbody tr').length,
                    all_rows: document.querySelectorAll('#obs-hub .obs-hub-body .table-wrap tbody tr').length
                })""", query)
        except (BrowserError, TimeoutError):
            pass
        raise
    # Include a rendering opportunity after the correct DOM was observed.
    dom=time.perf_counter()
    await page.evaluate("() => new Promise(done => requestAnimationFrame(() => requestAnimationFrame(done)))")
    paint=time.perf_counter()
    if timing is not None:
        timing.update(kind="search" if query else "full",fill=filled-start,clicked=clicked-start,
                      response=received-start,dom=dom-start,paint=paint-start)
    return start,paint


async def publication_during_read(page, signal, url, view, publish):
    """Hold an old HTTP result while the real SSE listener sees a new publication."""
    ready, release = threading.Event(), threading.Event()
    original = view.page
    query = "DEMO-AP-1987"

    def target(request):
        return (request.url.startswith(url + "/api/radios?")
                and parse_qs(urlsplit(request.url).query).get("q") == [query])

    def delayed(*args, **kwargs):
        result = original(*args, **kwargs)
        # Neither the initial empty search nor RF group lookups may arm this test.
        if args != (query, 1, 50) or kwargs.get("sort") != "name":
            return result
        ready.set()
        require(release.wait(5), "held Radio response never released")
        return result

    with patch.object(view, "page", delayed):
        try:
            # Let the normal input debounce issue one uniquely identifiable read.
            await page.locator("#obs-hub-query").fill(query)
            require(await asyncio.to_thread(ready.wait, 2), "Radio read did not start")
            signal.arm(view.notification()["revision"] + 1)
            await asyncio.to_thread(publish)
            await asyncio.wait_for(signal.received.wait(), 2)
            # Inject latency longer than the UI's 120 ms publication coalescing window.
            await asyncio.sleep(0.35)
            require(await page.locator(".obs-hub-body").get_attribute("aria-busy") == "true",
                    "expected a pending observation read")
            # The held request predates this listener. Only a new read can satisfy it.
            async with page.expect_request(target, timeout=2000) as pending:
                release.set()
        finally:
            release.set()
    request = await pending.value
    response = await request.response()
    require(response is not None and response.status == 200, "deferred publication refresh failed")
    await page.locator('.obs-hub-body[aria-busy="false"]').wait_for(timeout=2000)
    await page.wait_for_function(MATCHES, arg=query)
    await render_read(page, url, "")


async def expose_radio_sample_columns(page):
    """Use supported column preferences to inspect the visible exact sample time."""
    table = page.locator('#obs-hub table[data-column-schema="obs-radios"]')
    await table.wait_for()
    await page.locator('#obs-hub button.column-settings[data-schema="obs-radios"]').click()
    editor = page.locator(".column-editor")
    for label in ("WLC", "관측 시각 KST"):
        await editor.get_by_role("checkbox", name=label, exact=True).check()
    await editor.get_by_role("button", name="적용", exact=True).click()
    await editor.wait_for(state="detached")
    for label in ("WLC", "관측 시각 KST"):
        await table.get_by_role("columnheader", name=label, exact=True).wait_for(state="visible")


async def active_collection(pages, signals, url, view, report):
    """Two real standard-mode poll cycles while ten authenticated operators read."""
    metrics = report["active_collection"] = {"completed_cycles": 0, "fresh_radio_observations": 0, "read_rounds": 0,
                                            "clock": "real_monotonic_and_wall", "gate": "baseline",
                                            "cycle_timings": []}
    seed = await asyncio.to_thread(view.store.snapshot)
    previous = {row["radio_id"]: row["observed_at"] for row in seed["radios"]}
    require(len(previous) == 4000 and not seed["pending_writes"], "unexpected pre-collection inventory")
    fleet = await asyncio.to_thread(workers, time.monotonic, time.time, anomaly_stride=20)
    engine = Engine(fleet, view.store, site="synthetic-validation")
    publication = DashboardPublication(view)
    finished = asyncio.Event()
    operator_actions = asyncio.Lock()
    reader_round = None
    last_reader_round = None
    browser_per_page=[[] for _ in pages]
    slots={id(page):i for i,page in enumerate(pages)}
    network_open=[{} for _ in pages]
    browser_dom={}
    boundary_start=time.perf_counter()
    def trace_request(i, request):
        if urlsplit(request.url).path!="/api/radios":
            return
        item={"request":time.perf_counter()-boundary_start}
        network_open[i][request]=item
        browser_per_page[i].append(item)
    def trace_response(i, response):
        item=network_open[i].get(response.request)
        if item is not None:
            item["response"]=time.perf_counter()-boundary_start
            item["status"]=response.status
    def trace_end(i, request):
        item=network_open[i].pop(request,None)
        if item is not None:
            item["end"]=time.perf_counter()-boundary_start
    for i,page in enumerate(pages):
        page.on("request",lambda request,i=i:trace_request(i,request))
        page.on("response",lambda response,i=i:trace_response(i,response))
        page.on("requestfinished",lambda request,i=i:trace_end(i,request))
        page.on("requestfailed",lambda request,i=i:trace_end(i,request))
    samples, notifications, visible, committed_to_visible = [], [], [], []
    started = time.perf_counter()

    async def read_continuously():
        nonlocal reader_round,last_reader_round
        while not finished.is_set():
            cycle = metrics["read_rounds"]
            queries = ["" if (n + cycle) % 2 == 0 else f"DEMO-AP-{n*199+11+cycle%4:04d}" for n in range(USERS)]
            stages=[{} for _ in pages]
            async with operator_actions:
                reader_round=(cycle,time.perf_counter())
                try:
                    intervals = await asyncio.gather(*(render_read(page,url,query,timing=stage) for page,query,stage in zip(pages,queries,stages)))
                finally:
                    last_reader_round=(*reader_round,time.perf_counter())
                    reader_round=None
            require(max(a for a, b in intervals) < min(b for a, b in intervals), "operator reads did not overlap")
            samples.extend(b-a for a, b in intervals)
            slow=metrics.setdefault("slow_active_reads",[])
            for index,((a,b),stage) in enumerate(zip(intervals,stages,strict=True)):
                requests=[{key: (round(value-(a-boundary_start),6) if key!="status" else value)
                           for key,value in item.items()}
                          for item in browser_per_page[index]
                          if a-boundary_start<=item["request"]<=b-boundary_start]
                slow.append({"round":cycle,"session":index,**{k:round(v,6) if type(v) is float else v for k,v in stage.items()},
                             "radio_requests":requests[-4:]})
            slow[:]=sorted(slow,key=lambda item:item["paint"],reverse=True)[:16]
            metrics["read_rounds"] += 1
            await asyncio.sleep(0.75)

    async def observe_dom(page, stamps, start):
        await page.wait_for_function("""stamps => {
          if (document.hidden) return false;
          const table=document.querySelector('#obs-hub table[data-column-schema="obs-radios"]');
          const headings=[...(table?.tHead?.rows[0]?.cells||[])];
          const columns=["WLC","관측 시각 KST","관측 상태"].map(label=>headings.findIndex(cell=>
            !cell.hidden && cell.textContent.trim()===label));
          if(columns.some(index=>index<0))return false;
          const [wlc,time,status]=columns, rows=[...(table?.tBodies[0]?.rows||[])];
          return rows.length > 0 && rows.every(row => {
            const at = stamps[row.cells[wlc]?.textContent];
            const cell = row.cells[time], mark = cell?.querySelector('time[data-operator-observed-at]');
            if (!at || !mark || !mark.getClientRects().length) return false;
            const date = new Date(at*1000);
            const exactKst = date.toLocaleString('ko-KR',{timeZone:'Asia/Seoul',hour12:false}) + ' KST';
            // The operator sees relative age; absolute KST is retained in the
            // accessible timestamp. Reject stale ages and mismatched samples.
            return mark.dateTime === date.toISOString()
              && mark.dataset.operatorObservedAt === String(at)
              && mark.dataset.operatorObservedCurrent === 'true'
              && mark.getAttribute('aria-label')?.endsWith(exactKst)
              && mark.textContent.trim() !== ''
              && row.cells[status]?.textContent.includes('최근 관측');
          });
        }""", arg=stamps, timeout=8000)
        dom=time.perf_counter()
        await page.evaluate("() => new Promise(done => requestAnimationFrame(() => requestAnimationFrame(done)))")
        paint=time.perf_counter()
        browser_dom[slots[id(page)]]=(dom,paint)
        metrics["cycle_visible"] += 1
        return time.perf_counter()-start

    async def collect():
        nonlocal previous
        rounds_at_previous = 0
        last_receipts = {}
        previous_stamps = {}
        try:
            while metrics["completed_cycles"] < 2:
                require(time.perf_counter()-started < 110, "second complete standard poll did not arrive")
                metrics["gate"] = "scheduled_ingestion"
                state = await asyncio.to_thread(engine.pulse) or {}
                require(not engine.error, "fixture collection failed")
                for controller, reading in state.get("controllers", {}).items():
                    if reading.get("command") == "show ap radio-summary":
                        require(reading["status"] == "success", "scheduled Radio poll failed")
                        last_receipts[controller] = reading["observed_at"]
                current = dict(engine.published_radios)
                full = (state.get("mapped_radios") == 4000 and state.get("active_clients") == 20000
                        and state.get("coherent_controllers") == 4 and previous.keys() == current.keys())
                if full and all(at > previous[rid] for rid, at in current.items()):
                    metrics["gate"] = "durable_full_generation"
                    commit_clock = view.store.committed_at
                    require(all(commit_clock[rid][0] == at for rid, at in current.items()),
                            "durable writer has no receipt for this sample")
                    full_commit = max(commit_clock[rid][1] for rid in current)
                    # Reserve the passive refresh before the independent DB
                    # check yields. Otherwise an entirely new simulated search
                    # round can jump ahead of an already committed generation.
                    # In-flight reads still finish and all wait/verification
                    # time remains in the original commit-to-paint measurement.
                    lock_start = time.perf_counter()
                    overlapping_round = reader_round
                    async with operator_actions:
                        lock_acquired = time.perf_counter()
                        snapshot_start = time.perf_counter()
                        data = await asyncio.to_thread(view.store.snapshot)
                        snapshot_end = time.perf_counter()
                        stamps = committed_timestamps(previous, current, data)
                        anomalous = {r["ap_id"] for r in data["radios"] if r["utilization"] == 80}
                        require(stamps == last_receipts and len(stamps) == 4 and len(anomalous) == 100,
                                "stored samples do not match four successful Radio polls at the expected scale")
                        require(metrics["read_rounds"] > rounds_at_previous, "no concurrent browser reads during poll")
                        rounds_at_previous = metrics["read_rounds"]
                        checks_end = time.perf_counter()
                        # No search/click may refresh the DOM during this timer.
                        # The ordinary SSE listener and HTTPS refresh must do it.
                        revision = view.notification()["revision"] + 1
                        for signal in signals:
                            signal.arm(revision)
                        metrics.update(gate="socket_and_visible_update", publication_sent=False,
                                       cycle_visible=0, cycle_notifications=0, closed_sockets=0)
                        start = time.perf_counter()
                        sent = await asyncio.to_thread(publication.publish_if_due, engine, state, "normal",
                                                       time.monotonic(), time.time)
                        publication_end = time.perf_counter()
                        timing = {
                            "cycle": metrics["completed_cycles"] + 1,
                            "commit_to_snapshot_start_seconds": round(snapshot_start-full_commit, 6),
                            "snapshot_seconds": round(snapshot_end-snapshot_start, 6),
                            "post_snapshot_checks_seconds": round(checks_end-snapshot_end, 6),
                            "fixture_operator_lock_wait_seconds": round(lock_acquired-lock_start, 6),
                            "overlapping_operator_read": ({"round":overlapping_round[0],
                                "read_started_relative_to_commit":round(overlapping_round[1]-full_commit,6),
                                "read_finished_relative_to_commit":round(last_reader_round[2]-full_commit,6)}
                                if overlapping_round and last_reader_round and overlapping_round[0]==last_reader_round[0] else None),
                            "lock_acquired_to_publication_start_seconds": round(start-lock_acquired, 6),
                            "publication_call_seconds": round(publication_end-start, 6),
                            "commit_to_publication_start_seconds": round(start-full_commit, 6),
                        }
                        metrics["cycle_timings"].append(timing)
                        metrics["publication_sent"] = sent
                        require(sent, "service did not publish the newly committed generation")
                        socket_wait = asyncio.wait_for(asyncio.gather(*(s.received.wait() for s in signals)), 8)
                        try:
                            _, dom_times = await asyncio.gather(socket_wait,
                                asyncio.gather(*(observe_dom(page, stamps, start) for page in pages)))
                        finally:
                            metrics["cycle_notifications"] = sum(s.received.is_set() for s in signals)
                            metrics["closed_sockets"] = sum(s.closed.is_set() for s in signals)
                    # Match SSE and paint durations for the same fixture session.
                    # Store durations only, not authenticators, addresses or query data.
                    socket_times = [s.received_at-start for s in signals]
                    start_offset=start-boundary_start
                    stage_details=[]
                    for i,(dom,paint) in sorted(browser_dom.items()):
                        end_offset=paint-boundary_start
                        requests=[{k: (round(v-start_offset,6) if k!="status" else v)
                                   for k,v in item.items()}
                                  for item in browser_per_page[i]
                                  if start_offset<=item["request"]<=end_offset]
                        stage_details.append({"session":i,"sse":round(socket_times[i],6),
                                              "dom":round(dom-start,6),"paint":round(paint-start,6),
                                              "radio_requests":requests})
                    timing["diagnostic_browser_stages"]=stage_details
                    browser_dom.clear()
                    timing["samples"] = [
                        {"publication_start_to_sse_seconds": round(socket_time, 6),
                         "publication_start_to_visible_seconds": round(dom_time, 6),
                         "commit_to_visible_seconds": round(start-full_commit+dom_time, 6)}
                        for socket_time, dom_time in zip(socket_times, dom_times)
                    ]
                    notifications.extend(socket_times)
                    visible.extend(dom_times)
                    committed_to_visible.extend(start-full_commit+duration for duration in dom_times)
                    if previous_stamps:
                        gaps = {wlc: at-previous_stamps[wlc] for wlc, at in stamps.items()}
                        metrics["radio_interval_seconds_by_wlc"] = gaps
                        require(min(gaps.values()) >= 59, "Radio poll preceded the next standard-mode cycle")
                    previous_stamps = stamps
                    previous = current
                    metrics["completed_cycles"] += 1
                    metrics["fresh_radio_observations"] += len(current)
                    metrics.update(high_utilization_aps=len(anomalous), active_clients=state["active_clients"],
                                   controllers=len(stamps), pending_writes=data["pending_writes"])
                elif full:
                    await asyncio.to_thread(publication.publish_if_due, engine, state, "normal",
                                            time.monotonic(), time.time)
                await asyncio.sleep(0.1)
        finally:
            finished.set()

    try:
        async with asyncio.TaskGroup() as group:
            group.create_task(read_continuously())
            group.create_task(collect())
    finally:
        await asyncio.to_thread(engine.close)
    metrics.update(reads=len(samples), render_p95_seconds=p95(samples), notifications=len(notifications),
                   notification_p95_seconds=p95(notifications), notification_max_seconds=max(notifications),
                   visible_updates=len(visible), publication_to_visible_p95_seconds=p95(visible),
                   full_commit_to_visible_p95_seconds=p95(committed_to_visible), visible_p95_limit_seconds=2,
                   elapsed_seconds=round(time.perf_counter()-started, 3), gate="latency")
    require(len(visible) == len(notifications) == USERS*2 and metrics["render_p95_seconds"] <= 2
            and metrics["notification_max_seconds"] <= 2 and metrics["publication_to_visible_p95_seconds"] <= 2
            and metrics["full_commit_to_visible_p95_seconds"] <= 2, "active browser load timing gate failed")
    report["concurrent_ingestion"] = True
    metrics["gate"] = "pass"


async def exercise(root, report, with_collection=False):
    with fixture_server(root, report) as (url, cert, auth, view, publish):
        async with async_playwright() as runner:
            browser = await runner.chromium.launch(args=["--ignore-certificate-errors-spki-list=" + fixture_spki(cert)])
            report["chromium_version"] = browser.version
            try:
                contexts, pages = [], []
                external_requests = []
                def outside_fixture(target):
                    location = urlsplit(target)
                    return location.scheme in ("https", "http") and (
                        location.scheme != "https" or location.netloc != urlsplit(url).netloc)
                async def deny_external(route):
                    external_requests.append(True)
                    await route.abort()
                signals = [Signals() for _ in range(USERS)]
                last_publish = time.monotonic()
                report["phase"] = "native_login_and_sse"
                for index, signal in enumerate(signals):
                    if time.monotonic() - last_publish >= 6:
                        await asyncio.to_thread(publish)
                        last_publish = time.monotonic()
                    context = await browser.new_context(viewport={"width": 1440, "height": 900})
                    await context.route(outside_fixture, deny_external)
                    contexts.append(context)
                    pages.append(await login(context, url, index, signal, report))
                    report["authenticated_sessions"] = len(pages)
                    if with_collection and index == 0:
                        report["phase"] = "publication_during_read"
                        await publication_during_read(pages[0], signal, url, view, publish)
                        report["deferred_refresh"] = True
                        report["phase"] = "native_login_and_sse"
                report["authenticated_sessions"] = len(pages)
                report["phase"] = "concurrent_browser_render"
                samples, searches, dashboards = [], [], []
                for cycle in range(ROUNDS):
                    queries = [f"DEMO-AP-{(n * 199 + cycle + 1):04d}" if cycle % 2 == 0 else ""
                               for n in range(USERS)]
                    if cycle == 0:
                        revision = view.notification()["revision"] + 1
                        for signal in signals:
                            signal.arm(revision)
                        start = time.perf_counter()
                        result = await asyncio.gather(asyncio.to_thread(publish),
                            *(render_read(page, url, query) for page, query in zip(pages, queries)))
                        intervals = result[1:]
                        await asyncio.wait_for(asyncio.gather(*(s.received.wait() for s in signals)), 8)
                        sse = [signal.received_at - start for signal in signals]
                        report.update(sse_notifications=len(sse), sse_max_seconds=round(max(sse), 6))
                    else:
                        intervals = await asyncio.gather(*(render_read(page, url, query)
                                                           for page, query in zip(pages, queries)))
                    require(max(start for start, end in intervals) < min(end for start, end in intervals),
                            "ten timed operations did not overlap")
                    durations = [end - start for start, end in intervals]
                    samples.extend(durations)
                    (searches if queries[0] else dashboards).extend(durations)
                    report["rendered_reads"] = len(samples)
                report.update(render_p95_seconds=p95(samples), render_max_seconds=round(max(samples), 6),
                              exact_ap_searches=len(searches), search_p95_seconds=p95(searches),
                              full_dashboard_reads=len(dashboards), dashboard_p95_seconds=p95(dashboards),
                              overlapping_ten_reader_rounds=ROUNDS)
                if with_collection:
                    report["phase"] = "passive_adjacent_publications"
                    for count in range(2):
                        # A heartbeat just before a Radio change must not swallow the
                        # next SSE-triggered read. No operator action or timer advance.
                        async with pages[0].expect_response(lambda r: r.url.startswith(url + "/api/radios?"),
                                                           timeout=2000) as pending:
                            await asyncio.to_thread(publish)
                        require((await pending.value).status == 200, "passive publication refresh failed")
                        report["passive_revision_refreshes"] = count+1
                    report["phase"] = "operator_visible_sample_columns"
                    await asyncio.gather(*(expose_radio_sample_columns(page) for page in pages))
                    report["phase"] = "active_collection_with_ten_browsers"
                    await active_collection(pages, signals, url, view, report)
                report["phase"] = "operator_role_boundary"
                status_of = "async path => (await fetch(path, {cache:'no-store'})).status"
                denials = await asyncio.gather(*(page.evaluate(status_of, "/api/admin/status") for page in pages))
                require(all(status == 403 for status in denials), "operator role boundary failed")
                require(not any(signal.closed.is_set() for signal in signals), "publication connection lost")
                report.update(operator_denials=len(denials), phase="session_revocation")
                cookies = await contexts[0].cookies(url)
                token = next(c["value"] for c in cookies if c["name"] == "__Host-awqm_session")
                auth.logout(token, auth.session(token, touch=False).csrf)
                await asyncio.wait_for(signals[0].closed.wait(), 8)
                statuses = await asyncio.gather(*(page.evaluate(status_of, "/api/radios?q=&page=1") for page in pages))
                require(statuses == [401] + [200] * (USERS - 1), "session isolation failed")
                require(not any(signal.closed.is_set() for signal in signals[1:]), "unrelated publication socket closed")
                require(not external_requests, "fixture attempted external network access")
                report.update(external_http_requests=0, revoked_sessions=1, remaining_sessions=9,
                              phase="timing_gate")
                require(report["render_p95_seconds"] <= 2 and report["sse_max_seconds"] <= 2,
                        "browser render or publication latency exceeded two seconds")
            finally:
                await browser.close()


def failure_sites(exc):
    """Keep nested failure types and harness locations, never request data or messages."""
    if isinstance(exc, BaseExceptionGroup):
        for child in exc.exceptions:
            yield from failure_sites(child)
        return
    lines = [line for frame, line in traceback.walk_tb(exc.__traceback__) if frame.f_code.co_filename == __file__]
    site = {"type": type(exc).__name__, "line": lines[-1] if lines else None}
    if isinstance(exc, RadioSearchError):
        site["status"] = exc.status
    if isinstance(exc, BrowserError) and hasattr(exc, "radio_dom"):
        site["radio_dom"] = exc.radio_dom
    yield site


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--active-collection", action="store_true",
                        help="also run two real standard-mode Radio cycles with the ten authenticated readers")
    args = parser.parse_args()
    root = args.output.absolute()
    root.mkdir(parents=True, exist_ok=False)
    report = {"kind": "synthetic_chromium_concurrent_dashboard", "version": __version__,
              "platform": platform.system(), "platform_release": platform.release(),
              "platform_version": platform.version(), "architecture": platform.machine(),
              "windows_11_x64": win11(), "ap_count": 2000, "radio_count": 4000, "client_count": 20000,
              "controllers": 4, "browser_processes": 1, "rendered_reads": 0, "render_p95_limit_seconds": 2,
              "live_devices": False, "enterprise_aaa": False, "concurrent_ingestion": False,
              "full_retained_database": False, "soak": False, "phase": "capacity_fixture", "result": "incomplete"}
    path = root / "browser-load-result.json"
    write_json(path, report)
    try:
        with tempfile.TemporaryDirectory(prefix="awqm-browser-load-") as tmp:
            asyncio.run(exercise(Path(tmp), report, with_collection=args.active_collection))
    except Exception as exc:
        report.update(result="fail", error_type=type(exc).__name__, failures=list(failure_sites(exc)))
    else:
        report.update(result="pass", phase="complete")
    write_json(path, report)
    print(json.dumps(report, sort_keys=True))
    return 0 if report["result"] == "pass" else 1


if __name__ == "__main__":
    raise SystemExit(main())
