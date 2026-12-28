"""X02: real four-screen Desktop journeys; DPR is browser emulation, not Win11 DPI."""
from tools.ui3_routes import open_secondary
import argparse
from datetime import datetime, timezone
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from time import time
from types import SimpleNamespace
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

from playwright.sync_api import TimeoutError as BrowserTimeout, expect, sync_playwright

from awqm.diagnostic_view import DiagnosticView
from awqm.incidents import Incidents
from awqm.model import Radio
from awqm.storage import Store
from tools.desktop_http_fixture import server
from tools.ui3_noc_pager import publish_exact_demo_case


def exercise(page, url, key, stamp, *, touch, delay_cases=False, delay_at_top=False):
    page.set_default_timeout(6500)
    page.clock.install(time=datetime.fromtimestamp(stamp + 1, tz=timezone.utc))
    errors = []
    page.on("pageerror", lambda error: errors.append(str(error)))

    def reachable(locator):
        expect(locator).to_be_visible()
        locator.scroll_into_view_if_needed()
        # After normal scroll, at least one position in the middle third of the
        # control must receive pointer input, and its width must fit the viewport.
        target = locator.element_handle()
        try:
            page.wait_for_function("""node => {
              const r = node.getBoundingClientRect();
              const y = (Math.max(0, r.top) + Math.min(innerHeight, r.bottom))/2;
              return r.width > 0 && r.left >= -1 && r.right <= innerWidth + 1 &&
                y > r.top && y < r.bottom &&
                [1/3,1/2,2/3].some(f => node.contains(document.elementFromPoint(r.left+r.width*f,y)));
            }""", arg=target, timeout=1800)
        except BrowserTimeout:
            # Distinguish a replaced DOM node from an obscured live control.
            # Only fixed state and geometry, never text or page content.
            geometry = """node => {
              const r = node.getBoundingClientRect();
              const y = (Math.max(0, r.top) + Math.min(innerHeight, r.bottom))/2;
              const hits = [1/3,1/2,2/3].map(f => {
                const hit = document.elementFromPoint(r.left+r.width*f,y);
                return !hit ? 'none' : node.contains(hit) ? 'target' :
                  hit.closest('.workspace-heading') ? 'sticky-heading' : 'other';
              });
              return {connected:node.isConnected, box:[r.left,r.top,r.right,r.bottom],
                      viewport:[innerWidth,innerHeight], hits, modal:!!node.closest('dialog')};
            }"""
            try:
                original = target.evaluate(geometry)
                current = locator.evaluate(geometry, timeout=250)
                print("X02_REACHABILITY", json.dumps({"original":original,"current":current}), flush=True)
            except Exception as error:
                print("X02_REACHABILITY", type(error).__name__, flush=True)
            raise

    def activate(locator):
        reachable(locator)
        if touch:
            locator.tap()
        else:
            locator.focus()
            expect(locator).to_be_focused()
            locator.press("Enter")

    def no_page_overflow():
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth + 1")

    page.goto(url + "#settings=" + key)
    activate(page.locator("#nav [data-view=observations]"))
    expect(page.locator("#quality-pages")).to_have_count(0)
    reachable(page.locator("#nav [data-view=observations]"))
    controls = page.get_by_role("group", name="AP 상태별 조회")
    for name in ("확인 필요 AP", "정상 AP", "판단 불가 AP", "전체 AP"):
        reachable(controls.get_by_role("button", name=name, exact=True))
    no_page_overflow()
    filters = page.locator("#obs-radio-filter-details > summary")
    activate(filters)
    reachable(page.get_by_role("button", name="서비스 영향 확인 AP", exact=True))
    # Return to the disclosure after scrolling through expanded controls.
    filters.evaluate("node=>node.scrollIntoView({block:'center'})")
    activate(filters)
    activate(controls.get_by_role("button", name="전체 AP", exact=True))
    expect(page.locator("table[data-column-schema=obs-ap] [data-physical-ap]")).to_have_count(25)
    expect(page.locator(".obs-hub-body")).to_have_attribute("aria-busy", "false")

    row = page.locator('table[data-column-schema="obs-ap"] tbody tr').filter(has_text="TEST-AP-02")
    activate(row.locator("[data-physical-ap]"))
    detail = page.locator("#detailBody")
    expect(detail.get_by_role("region", name="AP 요약", exact=True)).to_be_visible()
    reachable(detail.locator(".ap-summary-total"))
    activate(detail.get_by_text("Radio 근거 및 상세", exact=True))
    reachable(detail.get_by_role("button", name="Radio 상세·이력", exact=True))
    activate(page.locator("#close"))
    no_page_overflow()

    activate(page.locator("#nav [data-view=overview]"))
    held=[]
    pending_ap=[]
    def delay_case(route):
        body=route.request.post_data_json or {}
        source=str(body.get("source",""))
        # Leave the overview preview alone. Delay the returning AP table so
        # the operator reaches the investigation before its counts arrive.
        parsed=urlsplit(source)
        if (delay_cases and parsed.path=="/api/observations/aps"
                and parse_qs(parsed.query).get("size")!=["3"] and not pending_ap):
            pending_ap.append(route)
        elif source.startswith("/api/incidents/cases?") and not held:
            held.append(route)
        else:
            route.continue_()
    if delay_cases:
        page.route("**/api/desktop/analysis",delay_case)
    open_secondary(page, "incidents")
    summary=page.locator("#incident-investigation-tools > summary")
    # Loading case results cannot move the investigation control, even on
    # narrow touch layouts where a single result wraps onto several lines.
    assert summary.evaluate("""node => Boolean(node.compareDocumentPosition(
        document.getElementById('incident-index')) & Node.DOCUMENT_POSITION_FOLLOWING)""")
    if delay_cases:
        # Commit AP counts and cases separately while the same control
        # remains on screen, including touch and high-contrast displays.
        reachable(summary)
        assert held,"case route not captured"
        geometry="""node=>{const r=node.getBoundingClientRect();return {
          top:r.top,bottom:r.bottom,viewport:innerHeight,scrollY:window.scrollY}}"""
        assert pending_ap, "AP list was not held"
        before_ap=summary.evaluate(geometry)
        pending_ap[0].continue_()
        expect(page.locator("#obs-panel > .obs-hub-body")).to_have_attribute("aria-busy","false")
        page.evaluate("() => new Promise(done => requestAnimationFrame(() => requestAnimationFrame(() => done(true))))")
        after_ap=summary.evaluate(geometry)
        print("X02_LATE_AP_LIST",json.dumps({"before":before_ap,"after":after_ap}),flush=True)
        assert abs(after_ap["top"]-before_ap["top"])<=2, "late AP list displaced investigation control"
        assert 0 < (after_ap["top"]+after_ap["bottom"])/2 < after_ap["viewport"]
        original_size=page.viewport_size
        if delay_at_top:
            # Deterministic extra case: the actual control is visible at the
            # lower edge while the page has never been scrolled. Adapt only
            # viewport height, not content or measurements; restore it after
            # the asynchronous layout assertion.
            page.evaluate("() => window.scrollTo(0,0)")
            bottom=summary.evaluate("n=>n.getBoundingClientRect().bottom")
            page.set_viewport_size({"width":original_size["width"],"height":max(300,int(bottom)+2)})
            page.evaluate("() => window.scrollTo(0,0)")
            assert abs(page.evaluate("window.scrollY"))<=1
            assert summary.evaluate("n=>{let r=n.getBoundingClientRect();return r.top>=0&&r.bottom<=innerHeight+1}")
        before=summary.evaluate(geometry)
        with page.expect_response(lambda r:r.request.post_data_json and str(r.request.post_data_json.get("source","")).startswith("/api/incidents/cases?")):
            held[0].continue_()
        expect(page.locator("#incident-index [role=status]")).not_to_contain_text("사건 기록을 확인하는 중입니다.")
        after=summary.evaluate(geometry)
        print("X02_DELAYED_CASE_GEOMETRY",json.dumps({"before":before,"after":after}),flush=True)
        assert abs(after["top"]-before["top"])<=2, "visible investigation control shifted after async index response"
        if delay_at_top:page.set_viewport_size(original_size)
        page.unroute("**/api/desktop/analysis",delay_case)
    activate(summary)
    action = page.locator("#inc-current-formal").get_by_role("button", name="TEST-AP-02", exact=True)
    activate(action)
    expect(detail.get_by_role("heading", name="TEST-AP-02 · 현재 AP 요약", exact=True)).to_be_visible()
    expect(detail).to_contain_text("장애 발생 시점이 아닌 현재 수집 결과입니다.")
    activate(page.locator("#close"))
    no_page_overflow()

    activate(page.locator("#nav [data-view=overview]"))
    activate(page.locator("#noc-mode"))
    page.evaluate("() => window.awqmRefreshOverview()")
    activate(page.get_by_role("button",name="RF·연결 전체 근거 보기",exact=True))
    expect(page.locator(".operator-noc")).to_have_attribute("data-evidence-mode","true")
    cards = page.locator(".operator-noc-card")
    expect(cards).to_have_count(4)
    expect(page.locator('[aria-label="관제 현황 집계"] dd')).to_have_text(
        ["4 / 4대", "126 / 128대", "1대", "1대", "1대", "1대"])
    activate(cards.first.get_by_text("최근 24시간 연결 이력", exact=True))
    expect(cards.first.get_by_role("cell", name="끊김 확인")).to_be_visible()
    reachable(cards.get_by_role("button", name="Hang 근거 보기", exact=True))
    reachable(cards.get_by_role("button", name="AP 요약 보기", exact=True))
    no_page_overflow()
    assert not errors, errors


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--case", type=int, choices=range(14), help="Run one numbered diagnostic case.")
    parser.add_argument("--evidence", type=Path, help="Directory for screenshots of layout failures.")
    parser.add_argument("--top-only", action="store_true", help="Run only the extra zero-scroll delayed index case.")
    args = parser.parse_args()
    if args.evidence:
        args.evidence.mkdir(parents=True, exist_ok=True)
    # Exact physical viewport divided by device scale, matching the CSS area
    # available at equivalent display scaling without changing OS settings.
    cases = [(360, 800, 1, True, False), (768, 1024, 1, True, False)]
    cases += [(w, h, dpr, False, forced) for w, h in ((1366, 768), (1920, 1080))
              for dpr in (1, 1.25, 1.5) for forced in (False, True)]
    if args.case is not None:
        cases = [cases[args.case]]
    with TemporaryDirectory() as tmp, sync_playwright() as pw:
        root, stamp = Path(tmp), int(time()) - 10
        with Store(root / "data", mode="diagnostic") as store, server(root / "desktop") as (url, key, devices), \
                pw.chromium.launch(executable_path=os.environ.get("AWQM_TEST_CHROMIUM")) as browser:
            devices.profiles.configure_shared("fixture", "fixture-only", False, ["192.0.2.1"])
            view = DiagnosticView(store, lambda: stamp)
            publish_exact_demo_case(view, stamp)
            ledger = Incidents(store, clock=lambda: stamp)
            view.incidents = ledger
            rid = "test:02:00:00:00:00:02"
            radio = Radio(rid + ":0", rid, "TEST-AP-02", "WLC-1", "5GHz", 44, stamp, 91, 5, -96)
            with ledger.transaction() as db:
                ledger.observe(db, radio, "fixture", SimpleNamespace(status="DETECTED"), 50)
            with patch.object(devices.operations.diagnostics, "view", return_value=view):
                for width, height, dpr, touch, forced in ([] if args.top_only else cases):
                    page = browser.new_page(
                        viewport={"width": int(width/dpr), "height": int(height/dpr)},
                        device_scale_factor=dpr, has_touch=touch,
                        forced_colors="active" if forced else "none")
                    try:
                        assert page.evaluate("matchMedia('(forced-colors: active)').matches") == forced
                        exercise(page, url, key, stamp, touch=touch,
                                 delay_cases=(width==768) or ((width,height,dpr)==(1366,768,1.5) and not forced) or ((width,height,dpr)==(1366,768,1) and forced))
                    except Exception:
                        if args.evidence:
                            filename = f"x02-{width}x{height}-{dpr}-touch{touch}-forced{forced}.png"
                            page.screenshot(path=str(args.evidence / filename), animations="disabled")
                        raise
                    finally:
                        page.close()
                    print(json.dumps({"size": [width, height], "scale": dpr,
                                      "touch": touch, "forced_colors": forced, "screens": 4}),
                          flush=True)
                if args.case is None or args.top_only:
                    page=browser.new_page(viewport={"width":1366,"height":768},forced_colors="active")
                    try:exercise(page,url,key,stamp,touch=False,delay_cases=True,delay_at_top=True)
                    finally:page.close()
                    print("X02 extra zero-scroll delayed case passed",flush=True)
            assert not devices.monitor.requests
    print("X02 synthetic Desktop: four screens, zero collector requests; native Windows DPI not tested.")


if __name__ == "__main__":
    main()
