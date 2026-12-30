"""Exercise stable physical AP pages on the production Desktop and authenticated Service routes."""
from tools.ui3_routes import open_ap_mode, expand_ap_secondary, expand_ap_filters
import argparse
import os
from contextlib import ExitStack
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from time import sleep, time
from unittest.mock import patch

from playwright.sync_api import expect, sync_playwright

from awqm.diagnostic_view import DiagnosticView
from awqm.model import Radio
from awqm.storage import Store
from awqm.user_interests import UserInterests
from tools.browser_device_validation import server
from tools.browser_validation import fixture_spki, login
from tools.ui3_incident_rf_filters import service_fixture
from tools.ui3_routes import open_secondary
from tools.overview_anchor_geometry import assert_overview_anchors


def verify_name_search(query, names):
    for text, expected in (("ㄱㅇㅎ", ["강의홀-동관"]),
                           ("labap002", ["LAB-AP-002"]),
                           ("ㄱㅇㅎ, labap002, LAB-AP-002, UNKNOWN-AP", ["LAB-AP-002", "강의홀-동관"])):
        query.fill("")
        if "," in text:
            query.evaluate("""(input,text)=>{
                const clipboard=new DataTransfer();
                clipboard.setData('text',text);
                input.dispatchEvent(new ClipboardEvent('paste',{bubbles:true,cancelable:true,clipboardData:clipboard}));
            }""", text)
        else:
            query.fill(text)
        query.press("Enter")
        expect(names).to_have_count(len(expected))
        for name in expected:
            expect(names.filter(has_text=name)).to_have_count(1)
        assert sorted(names.all_text_contents()) == expected


def exercise(pw, root, desktop):
    store = Store(root / "records", mode="diagnostic")
    # A Service event can arrive before fast_forward(). Keep the next 10 s
    # publication in the past even after the initial one-second pin update.
    # Future samples correctly clear NOC candidates and disable pagination.
    now = int(time()) - 15
    records = []
    for number in range(1, 206):
        physical = f"fixture:02:00:00:00:00:{number:02x}"
        name = "강의홀-동관" if number == 204 else f"LAB-AP-{number:03d}"
        for slot, band in enumerate(("5GHz", "2.4GHz")):
            records.append(Radio(f"{physical}:{slot}", physical, name, "WLC-1",
                                 band, 44 if slot == 0 else 1, now, 40, 2, -96, 3,
                                 source="aos8-cli-unvalidated"))
    view = DiagnosticView(store, lambda: now)

    def publish(changes, step=1):
        nonlocal records, now
        now += step
        records = [replace(r, observed_at=now, utilization=changes.get(r.ap_name, r.utilization))
                   for r in records]
        store.save_batch(records)
        pipeline = {"mode": "standard", "generation": 1, "connected": True, "commands": {
            "show ap radio-summary": {"status": "success", "last_success_at": now,
                                      "last_success_generation": 1, "sample_interval": 60, "scheduled_interval": 60}}}
        view.publish({"coherent_controllers": 1, "expected_controllers": 1, "radio_observation": {
            "controllers": {"WLC-1": {"pipeline": pipeline, "strict_fresh": True,
                                      "identified_count": len(records), "last_db_commit_at": now}}}},
                     [(r.radio_id, now) for r in records])

    publish({})
    with ExitStack() as stack:
        stack.callback(store.close)
        host = os.getenv("AWQM_VALIDATION_CHROMIUM")
        options = {"executable_path": host} if host else {}
        if desktop:
            base, token, devices = stack.enter_context(server(root / "desktop"))
            devices.profiles.configure_shared("fixture", "fixture-only", False, ["192.0.2.1"])
            stack.enter_context(patch.object(devices.operations.diagnostics, "view", return_value=view))
        else:
            base, cert = stack.enter_context(service_fixture(root / "service", view, interests=UserInterests(root / "interests.db")))
            options["args"] = ["--ignore-certificate-errors-spki-list=" + fixture_spki(cert)]
        browser = stack.enter_context(pw.chromium.launch(**options))
        page = browser.new_page(viewport={"width": 1366, "height": 700})
        errors = []
        page.on("pageerror", lambda exc: errors.append(exc.name))
        page.clock.install()
        if desktop:
            page.goto(base + "#settings=" + token)
        else:
            login(page, base, "operator")
        board = page.locator("#content")
        history = board.locator("#operator-overview-history")
        expect(history.locator(":scope > summary")).to_be_visible()
        for label in ("RF 품질 추세", "채널별 Radio 분포", "대역별 Radio 분포"):
            expect(board.get_by_role("heading",name=label)).to_have_count(0)
        history.locator(":scope > summary").click()
        page.locator("#rf-tab-distribution").click()
        expect(board.get_by_role("heading",name="대역별 Radio 분포")).to_have_count(1)
        history.locator(":scope > summary").click()
        # Older embedded browsers only implement insertBefore for a live row move.
        assert page.evaluate("""() => {
            const group=document.createElement('div'), fresh=document.createElement('div');
            group.moveBefore=undefined;
            for(const key of ['first','second']){
                const b=document.createElement('button');b.dataset.focusKey=key;group.append(b);
            }
            document.body.append(group);
            try{
                const focused=group.lastElementChild;
                focused.focus({preventScroll:true});
                fresh.append(focused.cloneNode(true),group.firstElementChild.cloneNode(true));
                window.AwqmDiagnosticDom.patchChildren(group,fresh);
                return group.firstElementChild===focused && document.activeElement===focused;
            }finally{group.remove();}
        }"""), "키보드 초점이 구형 브라우저의 행 이동 중 사라짐"
        for label in ("RF 품질 추세", "채널별 Radio 분포"):
            expect(board.get_by_role("heading", name=label)).to_have_count(0)
        for theme in ("light", "dark"):
            page.locator("html").evaluate("(e,theme)=>e.dataset.theme=theme", theme)
            assert board.locator(".ui-panel > h3").first.evaluate("""h=>{
                const card=getComputedStyle(h.parentElement), title=getComputedStyle(h);
                return card.borderTopStyle==='solid' && card.boxShadow!=='none'
                  && title.backgroundColor!==card.backgroundColor && title.borderBottomStyle==='solid';
            }""")
        page.locator("#nav [data-view=observations]").evaluate("b=>b.click()")
        page.get_by_role("button",name="전체 AP",exact=True).click()
        size = page.locator("#obs-ap-page-size")
        names = page.locator("table[data-column-schema=obs-ap] [data-physical-ap]")
        expect(size).to_have_value("25")
        expect(names).to_have_count(25)
        # Pin through the actual user action so a refresh must retain its live section.
        pin = names.first.locator("xpath=ancestor::tr[1]").locator(".operator-ap-pin")
        pin.click()
        expect(pin).to_have_attribute("aria-pressed", "true")
        publish({f"LAB-AP-{n:03d}": 80 for n in range(1, 17)})
        page.locator("#nav [data-view=overview]").click()
        page.locator("#nav [data-view=observations]").click()
        expand_ap_secondary(page)
        page.locator("#ap-interest-menu > summary").click()
        pins = board.locator("#operator-ap-pins")
        expect(pins).to_contain_text("LAB-AP-001")
        pins.locator(".operator-ap-pin").first.focus()
        page.get_by_role("button",name="새로고침",exact=True).evaluate("b=>b.click()")
        expect(page.locator(".obs-hub-body")).to_have_attribute("aria-busy", "false")
        expect(pins.locator(".operator-ap-pin").first).to_be_focused()
        page.locator("#nav [data-view=overview]").click()
        board.locator(".wlc-coverage-detail > summary").click()
        mini = board.locator(".operator-mini-trend").first
        expect(mini).to_be_visible()
        delayed_history=[]
        def defer_mini_history(route):
            if not delayed_history and ("/api/history?" in route.request.url
                    or "/api/history?" in (route.request.post_data or "")):
                delayed_history.append(route)
            else:
                route.continue_()
        page.route("**/api/**",defer_mini_history)
        mini.locator("summary").click()
        expect(mini.get_by_text("저장 RF 지표 조회 중",exact=True)).to_be_visible()
        hourly_reads=[]
        page.on("request",lambda r: hourly_reads.append(r.url) if
                "/api/rf/hourly" in r.url or "/api/rf/hourly" in (r.post_data or "") else None)
        history.locator(":scope > summary").click()
        hourly = board.locator(".operator-hourly-strip button:not(:disabled)").first
        expect(hourly).to_be_enabled()
        assert len(hourly_reads)==1, hourly_reads
        overview_scroll=page.evaluate("""() => {
            // The local status poll can arrive just before or after a board
            // refresh. Force a taller previous message above the reader.
            const banner=document.getElementById('notice');
            banner.replaceChildren("직전 수집 상태",document.createElement("br"),"첫 측정 대기");
            const b=document.querySelector('#content');
            window.fixtureBoard=[b.querySelector('.wlc-coverage-detail'),b.querySelector('.operator-mini-trend[open]'),
              b.querySelector('.operator-hourly-strip button:not(:disabled)')];
            window.fixtureHistory=b.querySelector('#operator-overview-history');
            window.fixtureHourly=fixtureBoard[2].closest('.operator-hourly-strip');
            fixtureBoard[2].scrollIntoView({block:"center"});
            fixtureBoard[2].focus({preventScroll:true});
            return scrollY;
        }""")
        assert overview_scroll>0, overview_scroll
        page.evaluate("""() => {
            window.fixtureOverviewGeometry=() => {
              const nodes=[fixtureBoard[0],fixtureBoard[1],fixtureBoard[2],fixtureHistory];
              const box=node=>{const r=node.getBoundingClientRect();return [r.top,r.height];};
              return {scroll:scrollY, viewport:innerHeight,
                      documentHeight:document.documentElement.scrollHeight,
                      elements:nodes.map(box),
                      anchors:[fixtureBoard[2],fixtureHistory.querySelector(':scope > summary')].map(box)};
            };
        }""")
        def overview_geometry():
            return page.evaluate("fixtureOverviewGeometry()")
        initial_geometry=overview_geometry()
        assert len(delayed_history)==1
        delayed_history[0].continue_()
        page.unroute("**/api/**",defer_mini_history)
        expect(mini.locator(".operator-rf-sparkline")).to_be_visible()
        page.clock.run_for(100)
        settled_geometry=overview_geometry()
        assert settled_geometry["documentHeight"]>initial_geometry["documentHeight"], (
            "deferred real history did not expand the fixture",initial_geometry,settled_geometry)
        assert_overview_anchors(initial_geometry,settled_geometry)
        print("controlled late mini trend geometry",{"before":initial_geometry,"after":settled_geometry},flush=True)
        previous_geometry=settled_geometry

        def board_publication(tick):
            # Don't advance the fixture clock while the preceding overview
            # request can still paint its earlier publication.
            expect(board).to_have_attribute("aria-busy", "false")
            before = page.locator("#last-published").text_content()
            assert now + 10 <= page.evaluate("Date.now()/1000"), "future board fixture"
            publish({"LAB-AP-001": 80 + tick}, step=10)
            if desktop:
                page.clock.fast_forward(10500)
            else:
                stepped = 0
                for _ in range(20):
                    if page.locator("#last-published").text_content() != before:
                        break
                    page.clock.fast_forward(500)
                    stepped += 500
                    sleep(0.03)
                if stepped < 10500:
                    page.clock.fast_forward(10500 - stepped)
            page.wait_for_function("""before=>{
                const label=document.querySelector('#last-published').textContent;
                return label!==before && label.endsWith(" KST") &&
                    document.querySelector('#content').getAttribute('aria-busy')==='false';
            }""", arg=before)
        for tick in range(1, 6):
            if tick == 3:
                # As in detailed NOC, a status reflow after the synchronous
                # board patch must not compete with explicit scroll restoration.
                page.evaluate("""() => {
                    const stamp=document.getElementById('last-published');
                    const observer=new MutationObserver(() => {
                        observer.disconnect();
                        window.beforeSyntheticMargin=fixtureOverviewGeometry();
                        document.getElementById('notice').style.marginBottom='52px';
                    });
                    observer.observe(stamp,{childList:true,subtree:true});
                }""")
            board_publication(tick)
            if tick == 1:
                expect(page.locator("#notice")).not_to_contain_text("직전 수집 상태")
            if tick == 3:
                expect(page.locator("#notice")).to_have_css("margin-bottom", "52px")
            page.clock.run_for(100)
            actual=page.evaluate("""() => [fixtureBoard.map(n=>n.isConnected),
              fixtureBoard[1].open,document.activeElement===fixtureBoard[2],
              fixtureHistory.isConnected,fixtureHistory.open,fixtureHourly.isConnected,
              fixtureBoard[2].closest('.operator-hourly-strip')===fixtureHourly]""")
            after_geometry=overview_geometry()
            assert actual==[[True,True,True],True,True,True,True,True,True],(
                tick,actual,{"before":initial_geometry,"after":after_geometry},
                hourly_reads,page.evaluate("""()=>{
              const newest=document.querySelector('.operator-hourly-strip button:not(:disabled)');
              return [fixtureHistory.isConnected,fixtureHistory.open,fixtureHourly.isConnected,
                      fixtureBoard[2].outerHTML,newest?.outerHTML,document.activeElement?.outerHTML.slice(0,180)];
            }"""))
            if tick==3:
                # A real Desktop notice may have changed height in the same
                # publication. Check its focus anchors first, then isolate the
                # injected margin and require exactly zero scroll for it.
                before_margin=page.evaluate("beforeSyntheticMargin")
                assert_overview_anchors(previous_geometry,before_margin)
                synthetic_delta=after_geometry["documentHeight"]-before_margin["documentHeight"]
                assert synthetic_delta>0 and after_geometry["scroll"]==before_margin["scroll"], (
                    before_margin,after_geometry)
                for (top0,h0),(top1,h1) in zip(before_margin["anchors"],after_geometry["anchors"],strict=True):
                    assert abs(h1-h0)<=1 and abs((top1-top0)-synthetic_delta)<=1, (
                        before_margin,after_geometry)
            else:
                assert_overview_anchors(previous_geometry,after_geometry)
            previous_geometry=after_geometry
        assert len(hourly_reads)==1, hourly_reads
        page.locator("#notice").evaluate("node=>node.style.removeProperty('margin-bottom')")
        # Also preserve focus inside the async-owned disclosure itself.
        mini.locator("summary").focus()
        board_publication(6)
        expect(mini.locator("summary")).to_be_focused()
        page.locator("#noc-mode").click()
        root_noc = board.locator(".operator-noc")
        expect(root_noc).to_be_visible()
        # Entering NOC initially renders the cached Overview, then requests
        # noc_current. Choose the evidence list only after that response.
        expect(board).to_have_attribute("aria-busy", "false")
        # The minimal Service fixture has no shared incident projection;
        # the legacy evidence list is already the active list in that case.
        evidence = root_noc.get_by_role("button",name="RF·연결 전체 근거 보기",exact=True)
        if desktop or evidence.count():
            expect(evidence).to_be_visible()
            evidence.click()
        cycle = root_noc.locator("[data-focus-key=noc-auto-turn]")
        expect(cycle).to_have_attribute("aria-pressed", "false")
        expect(root_noc.locator(".operator-noc-card")).to_have_count(12)
        root_noc.locator("[data-focus-key=noc-next]").click()
        expect(root_noc.locator(".operator-noc-card")).to_have_count(4)
        root_noc.locator("[data-focus-key=noc-prev]").click()
        cycle.click()
        expect(cycle).to_have_attribute("aria-pressed", "true")
        cycle.focus()
        page.evaluate("window.fixtureNoc=document.querySelector('.operator-noc')")
        for tick in range(1, 6):
            board_publication(tick)
            expect(cycle).to_be_focused()
            expect(cycle).to_have_attribute("aria-pressed", "true")
            assert page.evaluate("fixtureNoc.isConnected")
        page.locator("#noc-detail-mode").click()
        expect(board).to_have_attribute("aria-busy", "false")
        detail_btn = board.locator('[data-focus-key="open-rf-candidates"]')
        expect(detail_btn).to_be_visible()
        page.evaluate("""() => {
          window.fixtureDetail=document.querySelector('[data-focus-key="open-rf-candidates"]');
          fixtureDetail.focus({preventScroll:true});
          window.fixtureNocScroll=document.fullscreenElement||document.scrollingElement;
          fixtureNocScroll.scrollTop=175;
        }""")
        for tick in range(1, 6):
            if tick == 3:
                # Model a status message changing height after the synchronous
                # board patch. Native scroll anchoring must not move the viewport.
                page.evaluate("""() => {
                    const stamp=document.getElementById('last-published');
                    const observer=new MutationObserver(() => {
                        observer.disconnect();
                        document.getElementById('notice').style.marginBottom='52px';
                    });
                    observer.observe(stamp,{childList:true,subtree:true});
                }""")
            board_publication(tick)
            if tick == 3:
                expect(page.locator("#notice")).to_have_css("margin-bottom", "52px")
            page.clock.run_for(100)
            detail_state=page.evaluate("""() => [fixtureDetail.isConnected,
                document.activeElement===fixtureDetail,fixtureNocScroll.scrollTop]""")
            assert detail_state == [True,True,175], (tick,detail_state)
        page.locator("#noc-mode").click()
        publish({f"LAB-AP-{n:03d}": 40 for n in range(1, 17)})
        page.locator("#nav [data-view=observations]").click()
        page.get_by_role("button",name="전체 AP",exact=True).click()
        page.set_viewport_size({"width": 390, "height": 540})
        expect(names).to_have_count(25)
        # The row count can already match before Chromium finishes applying
        # the viewport media query. Assert the exact same grid layout as a
        # browser condition rather than a single immediate style snapshot.
        body=page.locator('table[data-column-schema=obs-ap] tbody')
        try:
            expect(body).to_have_css("display","grid")
        except AssertionError:
            # Bounded structural timing evidence; no AP names or values.
            print("OBS_NARROW_LAYOUT",page.evaluate("""() => {
                const b=document.querySelector('table[data-column-schema=obs-ap] tbody');
                return {width:innerWidth,media:matchMedia('(max-width:820px)').matches,
                    display:b?getComputedStyle(b).display:null,
                    adaptive:!!b?.closest('.obs-adaptive-table'),
                    rowCount:b?.rows.length??null,screen:document.body.dataset.screen};
            }"""),flush=True)
            raise
        # Mobile cards wrap instead of requiring horizontal scrolling. Check
        # stable scroll coordinates on the desktop table immediately above
        # the responsive breakpoint.
        page.set_viewport_size({"width": 830, "height": 540})
        # A deliberate page-size action must commit a pending query draft
        # immediately, just like a band/controller filter. Dispatch both
        # actual DOM events in one task to reproduce a pending debounce.
        expect(page.locator(".obs-hub-body")).to_have_attribute("aria-busy","false")
        immediate=page.evaluate("""() => {
          const q=document.querySelector('#obs-hub-query'),size=document.querySelector('#obs-ap-page-size');
          q.dispatchEvent(new Event('input',{bubbles:true}));
          size.value='50';size.dispatchEvent(new Event('change',{bubbles:true}));
          return [size.value,document.querySelector('.obs-hub-body').getAttribute('aria-busy')];
        }""")
        assert immediate==["50","true"],("explicit page size lost behind pending query",immediate)
        expect(names).to_have_count(50)
        size.select_option("25")
        expect(names).to_have_count(25)
        # Original ordinary native selection loop still runs unchanged, and
        # failures report only finite fixture page-size/status facts.
        from urllib.parse import urlsplit,parse_qs
        # Capture a bounded passive-refresh timeline without changing the clock,
        # request path, or five-second locator acceptance. Keep response bodies
        # unread until a failure so successful measurements are not serialized.
        import json
        from collections import deque
        from time import monotonic
        trace_start = monotonic()
        ap_reads = deque(maxlen=24)
        def ap_read(request):
            path = urlsplit(request.url).path
            if path == "/api/desktop/analysis":
                try:
                    path = urlsplit(json.loads(request.post_data or "{}").get("source", "")).path
                except (AttributeError, TypeError, ValueError):
                    return
            if path == "/api/observations/aps":
                ap_reads.append({"request": request, "start_ms": round((monotonic()-trace_start)*1000)})
        def ap_phase(request, phase, response=None):
            for item in reversed(ap_reads):
                if item["request"] == request:
                    item[phase+"_ms"] = round((monotonic()-trace_start)*1000)
                    if response is not None:
                        item["response"] = response
                        item["status"] = response.status
                    break
        page.on("request", ap_read)
        page.on("response", lambda response: ap_phase(response.request, "headers", response))
        page.on("requestfinished", lambda request: ap_phase(request, "finished"))
        page.on("requestfailed", lambda request: ap_phase(request, "failed"))
        def passive_state():
            return page.evaluate("""() => ({clock:Date.now(), performanceMs:Math.round(performance.now()),
              screen:document.body.dataset.screen,hidden:document.hidden,
              contentBusy:document.querySelector('#content')?.getAttribute('aria-busy'),
              apBusy:document.querySelector('.obs-hub-body')?.getAttribute('aria-busy'),
              apRefreshing:!!document.querySelector('.obs-hub-body[data-operator-refreshing]'),
              selectionDialog:!!document.querySelector('[data-ap-selection] dialog[open]'),
              staleWarning:!document.querySelector('#operator-display-stale')?.hidden,
              focusQuery:document.activeElement?.id==='obs-hub-query'})""")
        page_size_requests=[]
        def remember_ap_response(response):
            url=urlsplit(response.url)
            if url.path=="/api/observations/aps":
                value=parse_qs(url.query).get("size",[""])[0]
                if value in ("25","50","100","200"):
                    page_size_requests.append((value,response.status))
        page.on("response",remember_ap_response)
        try:
            for count in (50, 100, 200, 25):
                size.select_option(str(count))
                expect(size).to_have_value(str(count))
                expect(names).to_have_count(count)
        except AssertionError:
            print("fixture page size diagnostics",{"responses":page_size_requests[-12:],
                "selected_size":size.input_value(),"busy":page.locator(".obs-hub-body").get_attribute("aria-busy"),
                "rows":names.count()},flush=True)
            raise
        finally:page.remove_listener("response",remember_ap_response)
        query = page.locator("#obs-hub-query")
        first_row = page.locator("tr").filter(has=page.locator("[data-physical-ap]", has_text="LAB-AP-001"))
        all_names = names.all_text_contents()
        # Operators can expose all RF columns on a narrow monitor.
        page.locator(".ap-metadata-filters > summary").press("Enter")
        page.locator("button[data-schema=obs-ap]").click()
        dialog = page.get_by_role("dialog")
        for checkbox in dialog.locator("input:enabled").all():
            checkbox.check()
        dialog.get_by_role("button", name="적용", exact=True).click()
        expect(dialog).to_have_count(0)
        details = page.locator("#obs-radio-filter-details")
        details.locator("summary").evaluate("b=>b.click()")
        state = page.evaluate("""() => {
            const table=document.querySelector('table[data-column-schema=obs-ap]');
            const wrap=table.closest('.table-wrap');
            wrap.scrollTo(48,84);window.scrollTo(0,90);
            document.querySelector('#obs-hub-query').focus({preventScroll:true});
            window.fixtureRow=table.tBodies[0].rows[0];
            window.fixtureTable=table;
            window.fixtureColumns=wrap.querySelector('button.column-settings');
            return [scrollY,wrap.scrollLeft,wrap.scrollTop];
        }""")
        assert min(state) > 0, (state,page.evaluate("""() => {
          const t=document.querySelector('table[data-column-schema=obs-ap]'),w=t.closest('.table-wrap');
          return [t.hasAttribute('data-wide-columns'),t.offsetWidth,w.scrollWidth,w.clientWidth,
                  [...t.tHead.rows[0].cells].map(c=>[c.textContent,c.hidden]),innerWidth];
        }"""))
        for tick in range(1, 6):
            # Desktop's ordinary 10s passive timer intentionally skips a
            # still-running read. Playwright fast_forward delivers that timer
            # once, not every interval while the browser clock jumps.
            # Start the synthetic publication from a settled AP read; if an
            # already scheduled read begins during the DB commit, let it
            # drain before advancing the one simulated timer. Do not trigger
            # a manual refresh or change the five-second latest-value check.
            ap_body=page.locator(".obs-hub-body")
            if desktop:
                expect(ap_body).to_have_attribute("aria-busy","false")
            before_passive = passive_state()
            publish_started_ms=round((monotonic()-trace_start)*1000)
            publish({"LAB-AP-001": 40 + tick, "LAB-AP-205": 99}, step=10)
            publish_committed_ms=round((monotonic()-trace_start)*1000)
            published_fixture_at = now
            if desktop:
                expect(ap_body).to_have_attribute("aria-busy","false")
                tick_ready=passive_state()
                page.clock.fast_forward(10500)
            else:
                tick_ready=passive_state()
                target_pct = str(40 + tick) + "%"
                stepped = 0
                for _ in range(20):
                    if target_pct in (first_row.text_content() or ""):
                        break
                    page.clock.fast_forward(500)
                    stepped += 500
                    sleep(0.03)
                if stepped < 10500:
                    page.clock.fast_forward(10500 - stepped)
            try:
                expect(first_row).to_contain_text(str(40 + tick) + "%")
            except AssertionError:
                phases = []
                for item in list(ap_reads):
                    summary = {k: v for k, v in item.items() if k not in ("request", "response")}
                    if "finished_ms" in item and "response" in item:
                        try:
                            data = item["response"].json()
                            summary.update(published_at=data.get("published_at"), available=data.get("available"),
                                           total=data.get("total"))
                            row = next((r for r in data.get("rows", []) if r.get("ap_name")=="LAB-AP-001"), {})
                            op = row.get("operator_reading", {})
                            summary["fixture_ap_present"] = bool(row)
                            summary["fixture_utilization"] = op.get("utilization")
                            summary["fixture_observed_at"] = op.get("oldest_observed_at")
                        except Exception as exc:
                            summary["decode_error"] = type(exc).__name__
                    phases.append(summary)
                print("OBS_PASSIVE_FAILURE", {"host":"desktop" if desktop else "service", "tick":tick,
                      "expected_utilization":40+tick, "published_fixture_at":published_fixture_at,
                      "publish_started_ms":publish_started_ms, "publish_committed_ms":publish_committed_ms,
                      "before":before_passive, "tick_ready":tick_ready, "after":passive_state(), "reads":phases,
                      "page_errors":len(errors)}, flush=True)
                raise
            expect(query).to_be_focused()
            expect(details).to_have_attribute("open", "")
            assert names.all_text_contents() == all_names
            after = page.evaluate("""() => {
                const t=document.querySelector('table[data-column-schema=obs-ap]'), w=t.closest('.table-wrap');
                return [t===fixtureTable,t.tBodies[0].rows[0]===fixtureRow,
                        w.querySelector('button.column-settings')===fixtureColumns,scrollY,w.scrollLeft,w.scrollTop];
            }""")
            assert after == [True, True, True, *state], (tick, after, state)
        page.locator("button[data-schema=obs-ap]").click()
        dialog.get_by_role("checkbox", name="WLC", exact=True).uncheck()
        dialog.get_by_role("button", name="적용", exact=True).click()
        expect(page.locator("table[data-column-schema=obs-ap] thead").get_by_text("WLC", exact=True)).to_be_hidden()
        expand_ap_secondary(page)
        page.locator("#obs-reorder").click()
        # Reorder updates the live severity order under the pinned AP, rather
        # than dropping the earlier user choice to keep that AP at the top.
        expect(names.first).to_have_text("LAB-AP-001")
        expect(names.nth(1)).to_have_text("LAB-AP-205")
        for count in (3, 20):
            terms = [f"LAB-AP-{i:03d}" if i % 2 else f"02-00-00-00-00-{i:02x}" for i in range(1, count + 1)]
            text = "".join(t + (", " if i % 3 == 0 else "\n" if i % 3 == 1 else " ") for i, t in enumerate(terms)).strip()
            query.fill("")
            query.evaluate("""(input, text) => {
                const cb=new DataTransfer();cb.setData('text',text);
                input.dispatchEvent(new ClipboardEvent('paste',{bubbles:true,cancelable:true,clipboardData:cb}));
            }""", text)
            query.press("Enter")
            expect(names).to_have_count(count)
            assert set(names.all_text_contents()) == {f"LAB-AP-{i:03d}" for i in range(1, count + 1)}
        verify_name_search(query, names)
        query.fill("")
        query.press("Enter")
        size.select_option("100")
        expect(names).to_have_count(100)
        page.reload()
        page.locator("#nav [data-view=observations]").evaluate("b=>b.click()")
        page.get_by_role("button",name="전체 AP",exact=True).click()
        expect(size).to_have_value("100")
        expect(names).to_have_count(100)
        # An AP-only quick filter must not leak into the Radio query.
        expand_ap_filters(page)
        page.locator('[data-radio-quick="intermittent"]').click()
        open_ap_mode(page, "radios")
        expect(page.locator('table[data-column-schema="obs-radios"] tbody tr')).to_have_count(50)
        if desktop:
            devices.operations.interventions.record_intervention(
                kind="stop_wlc", target="WLC-1", detail="fixture-stop")
            devices.operations.interventions.record_intervention(
                kind="pause_wlc", target="WLC-2", detail="fixture-pause")
            open_secondary(page, "diagnostics")
            log = page.locator("#diag-user-interventions")
            expect(log).to_contain_text("fixture-pause")
            log.get_by_label("개입 이력 장비 필터").select_option("WLC-1")
            expect(log).not_to_contain_text("fixture-pause")
            expect(log).to_contain_text("fixture-stop")
            log.get_by_label("개입 유형 필터").select_option("pause_wlc")
            expect(log).to_contain_text("기록된 사용자 개입 미수집 이력이 없습니다.")
            log.get_by_label("개입 이력 장비 필터").select_option("all")
            expect(log).to_contain_text("fixture-pause")
            expect(log).not_to_contain_text("fixture-stop")
        assert not errors, errors


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--host", choices=("both", "desktop", "service"), default="both")
    args = parser.parse_args()
    with TemporaryDirectory() as tmp, sync_playwright() as pw:
        for host in ("desktop", "service"):
            if args.host in ("both", host):
                exercise(pw, Path(tmp) / host, host == "desktop")
                print(f"{host}: PASS, five publications per Overview/NOC/observation view, retained live row/scroll/focus, reorder, page sizes and bulk AP search")


if __name__ == "__main__":
    main()
