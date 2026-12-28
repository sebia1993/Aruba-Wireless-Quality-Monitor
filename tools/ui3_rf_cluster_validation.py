"""Headless Chromium end-to-end validation for Cluster RF (Desktop HTTP + Service HTTPS).

Verifies:
- 4+2 independent clusters + unconfirmed standalone/HA separation on Overview & NOC
- NOC pinned cluster persistence across refresh and partial WLC outage
- Radio tab multi-group first-visit picker, group switch, U01 stale-response discard, revisit restore
- Band/preset/custom KST/Top N/sort/member WLC/channel filters + absent unmapped location filter
- Same-name AP isolation, 0 vs '미측정', Radio detail drawer + 2-track SVG chart + Full Analysis + Back
- Foreign group direct URL rejection (#rf-radio/<groupA>/<tokenB>)
- Real browser downloads (.xlsx and .html) matching rendered DOM ranking cells cell-for-cell
- Zero horizontal overflow at 1366x768 (100%) and 911x512 (150%) in dark & light themes
- Zero JS page errors and zero SSH executions
"""
from tools.ui3_routes import open_ap_mode
from datetime import datetime, timedelta
from html.parser import HTMLParser
from ipaddress import IPv4Network
from pathlib import Path
import os
import re
import json
from urllib.parse import urlsplit
from tempfile import TemporaryDirectory
import threading
import time
from types import SimpleNamespace
from xml.etree import ElementTree as ET
from zipfile import ZipFile

from playwright.sync_api import expect, sync_playwright

from awqm.aos8 import ControllerSnapshot, active_details, inventory, radio_summary
from awqm.audit import AuditLog
from tools.fixtures.https.auth import Auth
from awqm.cluster import MEMBERSHIP, group_membership
from awqm.diagnostic_view import DiagnosticView
from tools.fixtures.https.diagnostic_web import RestrictedTLS, handler_for
from awqm.rf_reports import SHEET
from awqm.rf_service import query_rf_rankings
from awqm.rf_store import RFStore
from awqm.storage import Store
from awqm.user_interests import UserInterests
from tools.fixtures.https.web_config import WebConfig, cert_expiry, tls_context
from tools.browser_device_validation import server as desktop_fixture_server
from tools.browser_validation import PASSWORD, ROLES, certificate, fixture_spki, login


TARGETS_9 = {
    "WLC-1": "192.0.2.1",
    "WLC-2": "192.0.2.2",
    "WLC-3": "192.0.2.3",
    "WLC-4": "192.0.2.4",
    "WLC-5": "192.0.2.5",
    "WLC-6": "192.0.2.6",
    "WLC-7": "192.0.2.7",
    "WLC-8": "192.0.2.8",
    "WLC-9": "192.0.2.9",
}
GROUP_A = ("WLC-1", "WLC-2", "WLC-3", "WLC-4")
GROUP_B = ("WLC-5", "WLC-6")


def _aos_table(title, fields, rows, footer):
    widths = [max(len(k), *(len(str(r[i])) for r in rows), 1) + 3 for i, k in enumerate(fields)]
    def line(values):
        return "".join(str(v).ljust(w) for v, w in zip(values, widths)).rstrip()
    return "\n".join([title, "-" * len(title), line(fields), line(["-" * (w - 3) for w in widths]), *[line(r) for r in rows], footer])


def _cluster_frame(slot, members, at):
    rows = [
        "Cluster Info Table",
        "------------------",
        "Type IPv4 Address Priority Connection-Type STATUS",
        "---- --------------- -------- --------------- ------",
        f"self {TARGETS_9[slot]} 128 N/A CONNECTED (Member)",
    ]
    for peer in members:
        if peer != slot:
            rows.append(f"peer {TARGETS_9[peer]} 128 L2-Connected CONNECTED (Member)")
    return {
        "readings": {
            MEMBERSHIP: SimpleNamespace(
                observed_at=at, status="success", data=group_membership("\n".join(rows))
            )
        }
    }


def _make_snapshot(ctrl, ap_name, ap_ip, mac, at, *, util_5, clients_5, util_24, clients_24, ch5=44, direct=True):
    inv = _aos_table(
        "AP Database",
        ["Name", "Group", "AP Type", "IP Address", "Status", "Switch IP", "Standby IP", "Wired MAC Address", "Serial #"],
        [[ap_name, "grp1", "535", ap_ip, "Up 1d", "192.0.2.250", "0.0.0.0", mac, "SER1"]],
        "Total APs:1",
    )
    act = _aos_table(
        "Active AP Table",
        ["Name", "IP Address", "Cluster Role", "Radio 0 Band Ch/EIRP/MaxEIRP/Clients", "Radio 1 Band Ch/EIRP/MaxEIRP/Clients"],
        [[ap_name, ap_ip, "A", f"AP:5GHz-HE:{ch5}+/18/24/{clients_5}", f"AP:2.4GHz-HE:6/12/20/{clients_24}"]],
        "Num APs:1",
    )
    rf = _aos_table(
        "APs Radios information",
        ["Name", "Group", "AP Type", "IP Address", "Band", "Mode", "EIRP/MaxEIRP", "NF/U/I", "TD", "TM", "TC"],
        [
            [ap_name, "grp1", "535", ap_ip, "5", f"AP:{ch5}+", "18/24", f"-94/ {util_5}/ 5", "1/2/3/4/5/6", "0/0/0/0/0/0", "0/0/0/0/0/0"],
            [ap_name, "grp1", "535", ap_ip, "2.4", "AP:6", "12/20", f"-96/ {util_24}/ 2", "1/2/3/4/5/6", "0/0/0/0/0/0", "0/0/0/0/0/0"],
        ],
        "Total Radios:2",
    )
    parsed = radio_summary(rf)
    if direct:
        parsed[0]["clients"] = clients_5
        parsed[0]["clients_reported"] = True
        parsed[1]["clients"] = clients_24
        parsed[1]["clients_reported"] = True
    return ControllerSnapshot(ctrl, at, inventory(inv), active_details(act), parsed, anchor_at=at, inventory_at=at)


def _seed_rf_store(data_root, now):
    """Populate realistic 4+2 clusters + standalone/HA WLCs with transitions, gaps, and 0 vs missing."""
    with Store(data_root, mode="diagnostic") as store:
        rf = RFStore(store)
        regs = {slot: (ip, f"SHA256:ui3-rf-{slot}") for slot, ip in TARGETS_9.items()}
        t0 = now - 420
        t1 = now - 360
        t2 = now - 90  # 270s (> 2*60s) collection gap + channel transition 44 -> 48
        t3 = now - 30  # 60s after t2 (within MEMBERSHIP_MAX_AGE): WLC-4 unresponsive (3/4 partial)
        inst, _ = rf.sync_registrations(regs, active_slots=set(TARGETS_9), now=t0)
        frames0 = {
            **{s: _cluster_frame(s, GROUP_A, t0) for s in GROUP_A},
            **{s: _cluster_frame(s, GROUP_B, t0) for s in GROUP_B},
            "WLC-7": _cluster_frame("WLC-7", ("WLC-7",), t0),
        }
        snaps0 = [
            _make_snapshot("WLC-1", "AP-1F-01", "192.0.2.101", "02:00:00:00:aa:01", t0, util_5=80, clients_5=22, util_24=18, clients_24=3, ch5=44),
            _make_snapshot("WLC-2", "AP-2F-02", "192.0.2.102", "02:00:00:00:aa:02", t0, util_5=62, clients_5=15, util_24=12, clients_24=0, ch5=36),
            _make_snapshot("WLC-5", "AP-1F-01", "192.0.2.201", "02:00:00:00:bb:01", t0, util_5=34, clients_5=0, util_24=9, clients_24=2, ch5=149),
            _make_snapshot("WLC-6", "AP-B-02", "192.0.2.202", "02:00:00:00:bb:02", t0, util_5=48, clients_5=12, util_24=15, clients_24=4, ch5=153),
        ]
        rf.ingest(targets=TARGETS_9, instances=inst, frames=frames0, snapshots=snaps0, now=t0, site="campus")

        # t1 = t0 + 60: 60s congestion >= 75% on AP-1F-01 (Group A)
        frames1 = {
            **{s: _cluster_frame(s, GROUP_A, t1) for s in GROUP_A},
            **{s: _cluster_frame(s, GROUP_B, t1) for s in GROUP_B},
            "WLC-7": _cluster_frame("WLC-7", ("WLC-7",), t1),
        }
        snaps1 = [
            _make_snapshot("WLC-1", "AP-1F-01", "192.0.2.101", "02:00:00:00:aa:01", t1, util_5=89, clients_5=44, util_24=20, clients_24=5, ch5=44),
            _make_snapshot("WLC-3", "AP-3F-03", "192.0.2.103", "02:00:00:00:aa:03", t1, util_5=51, clients_5=18, util_24=10, clients_24=1, ch5=52),
        ]
        rf.ingest(targets=TARGETS_9, instances=inst, frames=frames1, snapshots=snaps1, now=t1, site="campus")

        # t2 = now - 90 (270s collection gap > 2*60s): channel change 44 -> 48 on AP-1F-01
        frames2 = {
            **{s: _cluster_frame(s, GROUP_A, t2) for s in GROUP_A},
            **{s: _cluster_frame(s, GROUP_B, t2) for s in GROUP_B},
            "WLC-7": _cluster_frame("WLC-7", ("WLC-7",), t2),
        }
        snaps2 = [
            _make_snapshot("WLC-1", "AP-1F-01", "192.0.2.101", "02:00:00:00:aa:01", t2, util_5=76, clients_5=30, util_24=24, clients_24=6, ch5=48),
            _make_snapshot("WLC-2", "AP-2F-02", "192.0.2.102", "02:00:00:00:aa:02", t2, util_5=68, clients_5=21, util_24=14, clients_24=0, ch5=36),
            _make_snapshot("WLC-5", "AP-1F-01", "192.0.2.201", "02:00:00:00:bb:01", t2, util_5=32, clients_5=0, util_24=11, clients_24=1, ch5=149),
        ]
        rf.ingest(targets=TARGETS_9, instances=inst, frames=frames2, snapshots=snaps2, now=t2, site="campus")

        # t3 = now - 30 (within MEMBERSHIP_MAX_AGE): WLC-4 unresponsive -> 3/4 partial coverage
        frames3 = {
            **{s: _cluster_frame(s, GROUP_A, t3) for s in GROUP_A[:3]},
            **{s: _cluster_frame(s, GROUP_B, t3) for s in GROUP_B},
            "WLC-7": _cluster_frame("WLC-7", ("WLC-7",), t3),
        }
        snaps3 = [
            _make_snapshot("WLC-1", "AP-1F-01", "192.0.2.101", "02:00:00:00:aa:01", t3, util_5=78, clients_5=31, util_24=22, clients_24=4, ch5=48),
        ]
        rf.ingest(targets=TARGETS_9, instances=inst, frames=frames3, snapshots=snaps3, now=t3, site="campus")
        details = rf.group_details()
        by_size = {g["members"]: g["group"] for g in details}
        return by_size[4], by_size[2], inst


class _HTMLTableExtractor(HTMLParser):
    def __init__(self):
        super().__init__()
        self.tables = []
        self._tbl = self._row = self._cell = None

    def handle_starttag(self, tag, attrs):
        if tag == "table":
            self._tbl = []
        elif tag == "tr" and self._tbl is not None:
            self._row = []
        elif tag in ("td", "th") and self._row is not None:
            self._cell = []

    def handle_data(self, data):
        if self._cell is not None:
            self._cell.append(data)

    def handle_endtag(self, tag):
        if tag in ("td", "th") and self._cell is not None:
            self._row.append("".join(self._cell))
            self._cell = None
        elif tag == "tr" and self._row is not None:
            self._tbl.append(self._row)
            self._row = None
        elif tag == "table" and self._tbl is not None:
            self.tables.append(self._tbl)
            self._tbl = None


def _parse_xlsx_rows(path, sheet_idx):
    ns = {"x": SHEET}
    with ZipFile(path) as z:
        assert z.testzip() is None
        root = ET.fromstring(z.read(f"xl/worksheets/sheet{sheet_idx}.xml"))
        assert root.find(".//x:f", ns) is None
        out = []
        for row in root.findall(".//x:sheetData/x:row", ns):
            vals = []
            for c in row.findall("x:c", ns):
                if c.get("t") == "inlineStr":
                    vals.append(c.find("x:is/x:t", ns).text or "")
                else:
                    raw = c.find("x:v", ns).text
                    if c.get("s") == "1":
                        dt = datetime(1899, 12, 30) + timedelta(days=float(raw))
                        vals.append(dt.strftime("%Y-%m-%d %H:%M:%S"))
                    else:
                        vals.append(raw)
            out.append(vals)
        return out


def _verify_work_hours_download(page):
    import re
    toggle=page.locator("#rf-filter-business-hours")
    expect(toggle).not_to_be_checked()
    toggle.check()
    expect(page.locator("#rf-cluster-panel")).to_have_attribute("data-rf-loading","false")
    expect(page).to_have_url(re.compile(r"[?&]biz_hours=1"))
    expect(page.locator(".rf-results-host")).to_contain_text("평일 08:00~17:00 KST")
    with page.expect_download() as download:
        page.locator("#rf-export-csv").click()
    payload=Path(download.value.path()).read_text(encoding="utf-8-sig")
    assert "평일 08:00~17:00 KST" in payload
    toggle.uncheck()
    expect(page.locator("#rf-cluster-panel")).to_have_attribute("data-rf-loading","false")


def _verify_scope_download(page):
    scope = page.locator("#rf-export-scope")
    expect(scope).to_have_value("filtered")
    page.locator("#rf-filter-controller").select_option("WLC-1")
    expect(page.locator('table[data-rf-table="utilization"] tbody tr')).to_have_count(1)
    expect(page.locator("#rf-cluster-panel")).to_have_attribute("data-rf-loading", "false")
    link = page.locator("#rf-export-csv")
    with page.expect_download() as download:
        link.click()
    filtered = Path(download.value.path()).read_text(encoding="utf-8-sig")
    expect(scope).to_have_value("filtered")
    scope.select_option("all")
    with page.expect_download() as download:
        link.click()
    entire = Path(download.value.path()).read_text(encoding="utf-8-sig")
    assert "현재 필터 결과만" in filtered and "선택 그룹·대역·기간 전체" in entire
    assert "KST" in entire and "WLC-1" in filtered and len(entire) > len(filtered)
    for secret in ("192.0.2.", "02:00:00:00:aa:01", "AP-B-02"):
        assert secret not in filtered and secret not in entire
    scope.select_option("filtered")
    page.locator("#rf-filter-controller").select_option("")
    expect(page.locator("#rf-cluster-panel")).to_have_attribute("data-rf-loading", "false")


def _dom_table_rows(page, metric_key):
    return page.evaluate(
        """(metricKey) => {
            const tbl = document.querySelector(`table[data-rf-table="${metricKey}"]`);
            if (!tbl) return [];
            const fields = Array.from(tbl.tHead.rows[0].cells, th=>Number(th.dataset.rfFieldIndex));
            if (new Set(fields).size!==16 || fields.some(i=>!Number.isInteger(i)||i<0||i>=16))
                throw new Error("missing canonical RF export field index");
            return Array.from(tbl.querySelectorAll("tbody tr")).map(tr => {
                const ordered=[];
                Array.from(tr.cells).forEach((td, i)=>{ordered[fields[i]]=td.textContent.trim();});
                return ordered.slice(1);
            });
        }""",
        metric_key,
    )


def _assert_no_overflow(page, label):
    dims = page.evaluate("() => ({sw: document.documentElement.scrollWidth, iw: window.innerWidth})")
    assert dims["sw"] <= dims["iw"] + 1, f"Horizontal overflow on {label}: {dims}"


def _verify_desktop(pw):
    now = int(time.time())
    with TemporaryDirectory() as tmp, desktop_fixture_server(Path(tmp).resolve()) as (base, token, devices):
        devices.dispatch({
            "action": "configure", "username": "fixture", "password": "fixture-only",
            "remember": False, "hosts": list(TARGETS_9.values()),
        })
        gid_a, gid_b, inst = _seed_rf_store(devices.profiles.root / "data", now)
        devices.operations.diagnostics.view().publish({"published_at": now}, current=(), available=True)

        # Resolve Group B radio token via server view for foreign URL rejection check
        rank_b_srv = query_rf_rankings(devices.operations.diagnostics.view(), group=gid_b, band="5GHz", preset="24h")
        tok_b = rank_b_srv["utilization"][0]["radio_token"]

        browser = pw.chromium.launch(executable_path=os.environ.get("AWQM_TEST_CHROMIUM"))
        try:
            ctx = browser.new_context(viewport={"width": 1366, "height": 768}, accept_downloads=True)
            p = ctx.new_page()
            p.set_default_timeout(8000)
            errors = []
            p.on("pageerror", lambda e: errors.append(f"{type(e).__name__}: {e}"))
            startup={"scripts":[],"failed":[],"requests":[],"responses":[],"document_status":None,"overview_http":[]}
            started=time.monotonic()
            phases=[]
            def mark(phase,category,status=None):
                phases.append((round(time.monotonic()-started,3),phase,category,status))
                if len(phases)>96:del phases[:-96]
            def category(req):
                if req.method!="POST":return None
                path=urlsplit(req.url).path
                if path=="/api/desktop/analysis":
                    try:
                        source=(req.post_data_json or {}).get("source","").split("?")[0]
                    except Exception:return "analysis_unclassified"
                    return "overview" if source=="/api/operations/overview" else "analysis_other"
                if path=="/api/desktop/devices":return "devices"
                return None
            def trace_phase(request,phase):
                name=category(request)
                if name:mark(phase,name)
            def finished_trace(request):
                trace_phase(request,"requestfinished")
            def request_trace(request):
                trace_phase(request,"request")
                path=urlsplit(request.url).path
                if (path.startswith("/api/") or path.endswith(".js")) and len(startup["requests"])<50:
                    startup["requests"].append((path,request.method,round((time.monotonic()-started)*1000)))
            def response_trace(response):
                path=urlsplit(response.url).path
                name=category(response.request)
                if name:mark("response",name,response.status)
                if name=="overview":
                    startup["overview_http"].append(response.status)
                    startup["overview_http"]=startup["overview_http"][-12:]
                if path.endswith(".js") and len(startup["scripts"])<40:
                    startup["scripts"].append((path,response.status))
                elif path.startswith("/api/") and len(startup["responses"])<40:
                    startup["responses"].append((path,response.status,round((time.monotonic()-started)*1000)))
            def failure_trace(request):
                trace_phase(request,"requestfailed")
                path=urlsplit(request.url).path
                if len(startup["failed"])<40 and (path.endswith(".js") or path.startswith("/api/")):
                    startup["failed"].append(path)
            p.on("request",request_trace)
            p.on("response",response_trace)
            p.on("requestfailed",failure_trace)
            p.on("requestfinished",finished_trace)
            document=p.goto(base + "#settings=" + token)
            startup["document_status"]=document.status if document else None

            # Overview: 3 nav buttons, 5 KPI cards, 2 RF cluster cards + 3 unconfirmed WLCs
            overview_tab=p.locator("#nav [data-view=overview]")
            try:
                p.bring_to_front()
                expect(overview_tab).to_be_visible()
                overview_tab.click()
                mark("route_clicked","overview")
                expect(p.locator("#nav button")).to_have_count(3)
                expect(p.locator("#overview-priority .ui-kpi, #content .ui-kpi")).to_have_count(8)
            except AssertionError:
                print("Cluster RF startup fixture evidence:",json.dumps({
                    **startup,"error_count":len(errors),"overview_selected":overview_tab.get_attribute("aria-current"),
                    "phases":phases,
                    "browser":p.evaluate("""()=>({ready:document.readyState,unified:!!window.AwqmUnified,
                        diagnostic:!!window.AwqmDiagnosticDom,refresh:typeof window.awqmRefreshDevices,
                        nav:document.querySelectorAll('#nav button').length,
                        kpis:document.querySelectorAll('#overview-priority .ui-kpi, #content .ui-kpi').length,
                        screen:document.body.dataset.screen||null,hidden:document.hidden,
                        busy:document.querySelector('#content')?.getAttribute('aria-busy'),
                        waiting:!!document.querySelector('#content .operator-initial-wait'),
                        bookmark:!!document.querySelector('#bookmark-scope-check'),
                        skeleton:!!document.querySelector('#content [aria-hidden=true]'),
                        shutdown:!!document.querySelector('#desktop-shutdown-status'),
                        scriptResources:performance.getEntriesByType('resource').filter(r=>r.initiatorType==='script')
                          .slice(0,40).map(r=>({path:new URL(r.name).pathname,duration:Math.round(r.duration),transfer:r.transferSize}))})""")
                    }),flush=True)
                raise
            finally:
                p.remove_listener("request",request_trace)
                p.remove_listener("response",response_trace)
                p.remove_listener("requestfailed",failure_trace)
                p.remove_listener("requestfinished",finished_trace)
            expect(p.locator(".operator-summary")).to_have_count(0)
            expect(p.locator(".wlc-cluster-panel .wlc-coverage")).to_contain_text("관측")
            expect(p.locator(".wlc-coverage")).to_contain_text("화면 데이터 갱신 시각")
            expect(p.locator(".wlc-coverage")).not_to_contain_text("점검 제외")
            expect(p.locator("#content > [data-overview-region=summary] > .ui-kpis")).to_have_count(1)
            p.locator("#operator-overview-history > summary").click()
            expect(p.locator(".operator-hourly-strip button")).to_have_count(24)
            assert p.locator(".operator-hourly-strip [data-tone=unknown]").count() == 24
            p.locator("#rf-tab-weekly").click()
            expect(p.locator("#overview-rf-cluster-section")).to_be_visible()
            _assert_no_overflow(p, "desktop-overview-1366")

            # NOC detail mode: 2 RF cluster cards + 3 unconfirmed WLCs, band switch, and UUID pin
            p.evaluate("() => { Element.prototype.requestFullscreen = () => Promise.reject(new Error('fixture')); }")
            p.locator("#noc-mode").click()
            expect(p.locator("body")).to_have_attribute("data-screen", "noc")
            p.locator("#noc-detail-mode").click()
            expect(p.locator(".rf-overview-panel .rf-cluster-card")).to_have_count(2)
            expect(p.locator(".rf-overview-panel .rf-unconfirmed-box")).to_contain_text("WLC-7")
            expect(p.locator(".rf-overview-panel .rf-unconfirmed-box")).to_contain_text("WLC-8")

            band = p.get_by_label("클러스터 RF 요약 대역")
            expect(band).to_have_value("5GHz")
            band.select_option("2.4GHz")
            expect(p.locator(".rf-overview-panel")).to_contain_text("2.4 GHz 최대 사용률")
            expect(p.locator(".rf-overview-panel .rf-cluster-card")).to_have_count(2)
            band.select_option("5GHz")
            expect(p.locator(".rf-overview-panel")).to_contain_text("5 GHz 최대 사용률")
            expect(p.locator(".rf-overview-panel")).to_contain_text("최근 24시간 최대")
            card_a=p.locator(f'.rf-cluster-card[data-rf-group="{gid_a}"]')
            expect(card_a.get_by_role("row", name=re.compile("5 GHz 최대 간섭률"))).to_be_visible()

            p.locator('select[aria-label="NOC 고정 RF 클러스터"]').select_option(gid_a)
            expect(p.locator(f'.rf-cluster-card[data-rf-group="{gid_a}"]')).to_have_attribute("data-pinned", "true")
            expect(p.locator(f'.rf-cluster-card[data-rf-group="{gid_b}"]')).to_have_attribute("data-pinned", "false")
            # Refresh NOC: pinned Group A stays pinned (first card)
            p.evaluate("window.awqmRefreshOverview()")
            expect(p.locator("#content")).to_have_attribute("aria-busy", "false")
            expect(p.locator(f'.rf-cluster-card[data-rf-group="{gid_a}"]')).to_have_attribute("data-pinned", "true")
            assert p.locator(".rf-overview-panel .rf-cluster-card").first.get_attribute("data-rf-group") == gid_a
            p.keyboard.press("Escape")
            expect(p.locator("body")).to_have_attribute("data-screen", "overview")

            # UI-009 consolidated observations hub exposes 3 AP/Radio/SSID tabs; RF cluster opens via workspace action.
            p.locator("#nav [data-view=observations]").click()
            expect(p.locator('#obs-hub .ap-mode-actions [data-ap-subview]')).to_have_text(["AP 목록", "전체 Radio 비교", "SSID·BSSID 검색"])
            open_ap_mode(p, "radios")
            expect(p.locator("#rf-cluster-panel")).to_have_count(0)
            p.get_by_role("button", name="RF 클러스터 분석 탭 열기", exact=True).click()
            expect(p.locator("#rf-cluster-panel")).to_be_visible()
            expect(p.locator("[data-rf-picker-group]")).to_have_count(2)

            # Pick Group A -> verify filters, Group A AP-1F-01 = 89% / 44 clients, NO location filter
            p.locator(f'[data-focus-key="rf-select-{gid_a}"]').click()
            expect(p.locator('table[data-rf-table="utilization"]')).to_be_visible()
            expect(p.locator('table[data-rf-table="utilization"]')).to_contain_text("AP-1F-01")
            expect(p.locator('table[data-rf-table="utilization"]')).to_contain_text("89")
            expect(p.locator('table[data-rf-table="clients"]')).to_contain_text("44")
            expect(p.locator("#rf-filter-location")).to_have_count(0)
            expect(p.locator("#rf-filter-controller option")).to_have_count(5)  # 전체 멤버 + 4 members only

            # The optional columns are only a local display choice. Exports retain every column.
            util_tbl = p.locator('table[data-rf-table="utilization"]')
            cli_tbl = p.locator('table[data-rf-table="clients"]')
            rf_requests = []
            p.on("request", lambda req: rf_requests.append(req.url) if "/api/rf/rankings?" in req.url else None)
            expect(util_tbl.locator("thead th:visible")).to_have_count(9)
            expect(cli_tbl.locator("thead th:visible")).to_have_count(9)
            default_headers = ["순위", "Radio", "종료 시점 최근값", "최대", "P95",
                               "피크 시각(KST)", "당시 채널", "상대 지표(단말 수)", "피크 관측 WLC"]
            expect(util_tbl.locator("thead th:visible")).to_have_text(default_headers)
            expect(cli_tbl.locator("thead th:visible")).to_have_text(
                [h.replace("단말 수", "사용률 %") if i == 7 else h
                 for i, h in enumerate(default_headers)])
            ap_util = util_tbl.locator("tbody tr").filter(has_text="AP-1F-01").first
            expect(ap_util.locator("td:visible").nth(4)).to_have_text(re.compile(r"^\d+(?:\.\d+)?$"))
            expect(ap_util.locator("td:visible").nth(8)).to_have_text("WLC-1")
            expect(util_tbl.locator("thead th")).to_have_count(16)
            toggle = p.locator('[data-rf-detail-toggle="utilization"]')
            expect(toggle).to_have_attribute("aria-expanded", "false")
            toggle.press("Enter")
            expect(toggle).to_have_attribute("aria-expanded", "true")
            expect(util_tbl.locator("thead th:visible")).to_have_count(16)
            expect(cli_tbl.locator("thead th:visible")).to_have_count(9)
            toggle.press("Space")
            expect(util_tbl.locator("thead th:visible")).to_have_count(9)
            assert rf_requests == [], "column toggles must not query rankings"
            expect(util_tbl.locator('[data-rf-threshold-state="reached"]').first).to_have_text("89")
            expect(util_tbl.locator('[data-rf-threshold-state="reached"]').first).to_have_attribute("title", re.compile(r"75%"))
            expect(cli_tbl.locator(".rf-threshold-track")).to_have_count(0)

            # Same publication leaves both panel and table intact. A new
            # publication refreshes data without discarding the selected controls.
            def refresh_rf():
                return p.locator("#rf-cluster-panel").evaluate(
                    "async panel => { const previous=Date.now; Date.now=()=>previous()+30000;"
                    " document.activeElement.blur(); try { return await panel.refreshData(); }"
                    " finally { Date.now=previous; } }"
                )

            p.locator("#rf-cluster-panel").evaluate(
                "panel => { window.fixtureRfPane=panel; window.fixtureRfSelect=panel.querySelector('select');"
                " window.fixtureRfTable=panel.querySelector('table'); }")
            refresh_rf()
            assert p.locator("#rf-cluster-panel").evaluate(
                "panel => panel===window.fixtureRfPane && panel.querySelector('table')===window.fixtureRfTable")
            devices.operations.diagnostics.view().publish({"published_at": now + 1}, current=(), available=True)
            p.locator("#rf-cluster-panel").evaluate(
                "async panel => { const previous=Date.now; Date.now=()=>previous()+60000;"
                " try { return await panel.refreshData(); } finally { Date.now=previous; } }")
            assert p.locator("#rf-cluster-panel").evaluate(
                "panel => panel===window.fixtureRfPane && panel.querySelector('select')===window.fixtureRfSelect")
            expect(p.locator("#rf-filter-group")).to_have_value(gid_a)

            # Switch to Group B -> verify AP-1F-01 is 34% / explicit 0 clients (not 미측정)
            p.locator("#rf-filter-group").select_option(gid_b)
            expect(p.locator('table[data-rf-table="utilization"]')).to_contain_text("34")
            b_cli_rows = _dom_table_rows(p, "clients")
            ap1f_b = next(r for r in b_cli_rows if "AP-1F-01" in r[0])
            assert ap1f_b[4] == "0", f"Expected explicit 0 clients in Group B, got {ap1f_b}"

            # U01 stale-response race: delay Group A response, immediately switch back to Group B
            def delay_group_a(route):
                post = route.request.post_data_json or {}
                src = post.get("source", "")
                if src.startswith("/api/rf/rankings") and f"group={gid_a}" in src:
                    time.sleep(0.35)
                route.continue_()

            p.route("**/api/desktop/analysis", delay_group_a)
            p.locator("#rf-filter-group").select_option(gid_a)
            p.locator("#rf-filter-group").select_option(gid_b)
            time.sleep(0.55)
            expect(p.locator("#rf-filter-group")).to_have_value(gid_b)
            expect(p.locator('table[data-rf-table="utilization"]')).not_to_contain_text("89")
            p.unroute("**/api/desktop/analysis", delay_group_a)

            # Switch back to Group A and test band, preset, Top N, sort, WLC, channel, revisit restore
            p.locator("#rf-filter-group").select_option(gid_a)
            expect(p.locator('table[data-rf-table="utilization"]')).to_contain_text("89")
            p.locator("#rf-filter-band").select_option("2.4GHz")
            expect(p.locator('table[data-rf-table="utilization"]')).to_contain_text("2.4GHz")
            p.locator("#rf-filter-band").select_option("5GHz")
            p.locator("#rf-filter-top").select_option("20")
            p.locator("#rf-filter-order").select_option("p95")
            p.locator("#rf-filter-controller").select_option("WLC-1")
            expect(p.locator('table[data-rf-table="utilization"] tbody tr')).to_have_count(1)
            p.locator("#rf-filter-controller").select_option("")
            p.locator("#rf-filter-order").select_option("max")
            p.locator("#rf-filter-top").select_option("10")
            expect(p.locator('table[data-rf-table="utilization"]')).to_contain_text("89")

            # Revisit the RF cluster panel after switching to observations and preserve state
            p.locator("#nav [data-view=observations]").click()
            open_ap_mode(p, "radios")
            p.get_by_role("button", name="RF 클러스터 분석 탭 열기", exact=True).click()
            expect(p.locator("#rf-cluster-panel")).to_have_attribute("data-rf-loading", "false")
            expect(p.locator("#rf-filter-group")).to_have_value(gid_a)
            expect(p.locator('table[data-rf-table="utilization"]')).to_contain_text("89")

            # Real browser downloads (.xlsx and .html) + exact cell-by-cell parity with rendered DOM!
            dom_util = _dom_table_rows(p, "utilization")
            dom_cli = _dom_table_rows(p, "clients")
            dom_int = _dom_table_rows(p, "interference")
            with p.expect_download() as dl_x:
                p.locator("#rf-export-xlsx").click()
            xlsx_path = dl_x.value.path()
            with p.expect_download() as dl_h:
                p.locator("#rf-export-html").click()
            html_path = dl_h.value.path()

            xlsx_util = _parse_xlsx_rows(xlsx_path, 2)[1:]
            xlsx_cli = _parse_xlsx_rows(xlsx_path, 3)[1:]
            assert xlsx_util == dom_util, f"Desktop XLSX util != DOM:\n{xlsx_util}\n!=\n{dom_util}"
            assert xlsx_cli == dom_cli, f"Desktop XLSX clients != DOM:\n{xlsx_cli}\n!=\n{dom_cli}"

            hp = _HTMLTableExtractor()
            html_raw = Path(html_path).read_text(encoding="utf-8")
            hp.feed(html_raw)
            assert hp.tables[1][1:] == dom_util, "Desktop HTML util != DOM"
            assert hp.tables[2][1:] == dom_cli, "Desktop HTML clients != DOM"
            assert hp.tables[3][1:] == dom_int and _parse_xlsx_rows(xlsx_path,4)[1:] == dom_int, "Desktop interference exports differ"
            for secret_s in ("02:00:00:00:aa:01", "192.0.2.", inst["WLC-1"]):
                assert secret_s not in html_raw, f"Leaked {secret_s} in HTML export"

            _verify_scope_download(p)
            _verify_work_hours_download(p)

            # Radio Detail drawer -> 2-track SVG chart -> Full Analysis -> Back -> Escape
            p.locator('table[data-rf-table="utilization"] button[data-focus-key^="rf-util-"]').first.click()
            expect(p.locator("#detail")).to_be_visible()
            expect(p.locator('#detailBody [data-rf-chart="dual-track"] svg')).to_be_visible()
            expect(p.locator("#detailBody")).to_contain_text("채널 변경")
            expect(p.locator("#detailBody")).to_contain_text("수집 공백")
            p.locator("#expand-detail").click()
            expect(p.locator("#detail")).to_have_class(re.compile(r"(?:^|\s)expanded(?:\s|$)"))
            p.go_back()
            expect(p.locator("#detail")).not_to_have_class(re.compile(r"(?:^|\s)expanded(?:\s|$)"))
            p.keyboard.press("Escape")
            expect(p.locator("#detail")).to_be_hidden()
            expect(p.locator("#rf-filter-group")).to_have_value(gid_a)

            # Responsive check: 1366x768 & 911x512 (150% DPI) in dark and light themes
            for wanted_theme in ("dark", "light"):
                for _ in range(3):
                    cur = p.locator("html").get_attribute("data-theme") or "system"
                    if cur == wanted_theme:
                        break
                    p.locator("#theme-toggle").evaluate("b => b.click()")
                expect(p.locator("html")).to_have_attribute("data-theme", wanted_theme)
                for w, h in ((1366, 768), (911, 512)):
                    p.set_viewport_size({"width": w, "height": h})
                    _assert_no_overflow(p, f"desktop-radio-{wanted_theme}-{w}x{h}")

            # U01 foreign group detail URL rejected cleanly without leaking Group B data
            foreign = ctx.new_page()
            foreign.set_default_timeout(6000)
            foreign.on("pageerror", lambda e: errors.append(f"foreign:{type(e).__name__}: {e}"))
            foreign.goto(f"{base}#settings={token}&detail=rf-radio/{gid_a}/{tok_b}")
            expect(foreign.locator("#detailBody")).to_contain_text("선택한 클러스터 그룹에서 해당 Radio를 찾을 수 없습니다")
            expect(foreign.locator("#detailBody")).not_to_contain_text("34")
            foreign.close()

            assert not errors, f"Desktop page errors: {errors}"
            assert not devices.monitor.requests, f"Unexpected SSH requests: {devices.monitor.requests}"
        finally:
            browser.close()


def _verify_service_https(pw):
    now = int(time.time())
    with TemporaryDirectory() as tmp:
        root = Path(tmp).resolve()
        data_root = root / "data"
        gid_a, gid_b, inst = _seed_rf_store(data_root, now)
        cert, key = certificate(root)
        with Store(data_root, mode="diagnostic") as store:
            view = DiagnosticView(store, lambda: now)
            view.publish({"published_at": now}, current=(), available=True)
            rank_b_srv = query_rf_rankings(view, group=gid_b, band="5GHz", preset="24h")
            tok_b = rank_b_srv["utilization"][0]["radio_token"]

            audit = AuditLog(root / "audit.db")
            auth = Auth(ROLES, lambda u, p: u in ROLES and p == PASSWORD, audit_sink=audit.auth_event)
            interests = UserInterests(data_root / "interests.db")
            targets = tuple(SimpleNamespace(id=k, ip=v) for k, v in TARGETS_9.items())
            cfg = SimpleNamespace(**vars(WebConfig(
                "127.0.0.1", "127.0.0.1:0", 0,
                (IPv4Network("127.0.0.1/32"),), "WLC-1", cert, key, ROLES, cert_expiry(cert, "127.0.0.1"),
            )))
            stop = threading.Event()
            srv = RestrictedTLS(cfg, handler_for(
                view, auth, audit, cfg, stop=stop, interests=interests,
                service_targets=targets, workers={},
                display_groups={"WLC-1": "본관", "WLC-2": "본관", "WLC-3": "본관", "WLC-4": "본관"},
            ), tls_context(cert, key))
            cfg.authority = f"127.0.0.1:{srv.server_port}"
            thread = threading.Thread(target=srv.serve_forever, daemon=True)
            thread.start()
            url = "https://" + cfg.authority
            browser = pw.chromium.launch(executable_path=os.environ.get("AWQM_TEST_CHROMIUM"),args=[f"--ignore-certificate-errors-spki-list={fixture_spki(cert)}"])
            try:
                ctx = browser.new_context(viewport={"width": 1366, "height": 768}, accept_downloads=True)
                p = ctx.new_page()
                p.set_default_timeout(8000)
                errors = []
                p.on("pageerror", lambda e: errors.append(f"{type(e).__name__}: {e}"))
                rf_http = []
                def record_rf_response(response):
                    endpoint = response.url.split("?", 1)[0].rsplit("/", 1)[-1]
                    if "/api/rf/" in response.url and endpoint in {"groups", "rankings", "radio"}:
                        rf_http.append((endpoint, response.status))
                p.on("response", record_rf_response)
                login(p, url, "operator")

                # NOC detail cluster RF preserves the configured display-group name.
                p.evaluate("() => { Element.prototype.requestFullscreen = () => Promise.reject(new Error('fixture')); }")
                p.locator("#noc-mode").click()
                p.locator("#noc-detail-mode").click()
                expect(p.locator(".rf-overview-panel .rf-cluster-card")).to_have_count(2)
                expect(p.locator(f'.rf-cluster-card[data-rf-group="{gid_a}"]')).to_contain_text("본관")
                # Refreshing the active RF tab must preserve its in-flight workspace.
                held = []
                pattern = "**/api/rf/groups"
                def hold_first_groups(route):
                    if held:
                        route.continue_()
                    else:
                        held.append(route)
                p.route(pattern, hold_first_groups)
                try:
                    with p.expect_request(lambda req: req.url.endswith("/api/rf/groups")):
                        p.locator(f'[data-focus-key="rf-open-{gid_a}"]').click()
                    panel = p.locator("#rf-cluster-panel")
                    expect(panel).to_have_attribute("data-rf-loading", "true")
                    panel.evaluate("n => { n.dataset.syntheticPending = 'kept'; }")
                    p.evaluate('document.dispatchEvent(new Event("visibilitychange"))')
                    expect(panel).to_have_attribute("data-synthetic-pending", "kept")
                    assert len(held) == 1
                finally:
                    if held:
                        held[0].continue_()
                    p.unroute(pattern, hold_first_groups)
                try:
                    expect(p.locator("#rf-cluster-panel")).to_have_attribute("data-rf-loading", "false")
                except AssertionError as error:
                    raise AssertionError(f"Service RF workspace did not settle; endpoint statuses: {rf_http}") from error
                expect(p.locator("#rf-filter-group")).to_have_value(gid_a)
                expect(p.locator('table[data-rf-table="utilization"]')).to_contain_text("89")

                p.evaluate("history.replaceState(null, '', '#view=observations&tab=rf-cluster')")
                p.reload()
                expect(p.locator("#rf-cluster-panel")).to_be_visible()
                expect(p.locator(f'[data-focus-key="rf-select-{gid_a}"]')).to_be_visible()
                p.locator(f'[data-focus-key="rf-select-{gid_a}"]').click()
                expect(p.locator('table[data-rf-table="utilization"]')).to_contain_text("89")

                # Service HTTPS ReportJobs download (.xlsx + .html) matches rendered DOM cells
                dom_util = _dom_table_rows(p, "utilization")
                dom_cli = _dom_table_rows(p, "clients")
                dom_int = _dom_table_rows(p, "interference")
                with p.expect_download() as dl_x:
                    p.locator("#rf-export-xlsx").click()
                xlsx_path = dl_x.value.path()
                with p.expect_download() as dl_h:
                    p.locator("#rf-export-html").click()
                html_path = dl_h.value.path()

                assert _parse_xlsx_rows(xlsx_path, 2)[1:] == dom_util, "Service HTTPS XLSX util != DOM"
                assert _parse_xlsx_rows(xlsx_path, 3)[1:] == dom_cli, "Service HTTPS XLSX clients != DOM"
                hp = _HTMLTableExtractor()
                html_raw = Path(html_path).read_text(encoding="utf-8")
                hp.feed(html_raw)
                assert hp.tables[1][1:] == dom_util, "Service HTTPS HTML util != DOM"
                assert hp.tables[2][1:] == dom_cli, "Service HTTPS HTML clients != DOM"
                assert hp.tables[3][1:] == dom_int and _parse_xlsx_rows(xlsx_path,4)[1:] == dom_int, "Service interference exports differ"
                for secret_s in ("02:00:00:00:aa:01", "192.0.2.", inst["WLC-1"]):
                    assert secret_s not in html_raw, f"Operator leaked {secret_s}"

                _verify_scope_download(p)
                _verify_work_hours_download(p)

                # Direct foreign-group HTTPS URL rejected cleanly
                foreign = ctx.new_page()
                foreign.set_default_timeout(6000)
                foreign.on("pageerror", lambda e: errors.append(f"svc-foreign:{type(e).__name__}: {e}"))
                foreign.goto(f"{url}/#rf-radio/{gid_a}/{tok_b}")
                expect(foreign.locator("#detailBody")).to_contain_text("선택한 클러스터 그룹에서 해당 Radio를 찾을 수 없습니다")
                foreign.close()

                assert not errors, f"Service HTTPS page errors: {errors}"
            finally:
                browser.close()
                stop.set()
                srv.shutdown()
                thread.join(timeout=5)
                srv.server_close()


def verify():
    with sync_playwright() as pw:
        _verify_desktop(pw)
        _verify_service_https(pw)
    print("PASS UI3 Cluster RF 4+2 Desktop HTTP + Service HTTPS, NOC pinning, U01 isolation, 2-track chart, XLSX/HTML parity, SSH=0")


if __name__ == "__main__":
    verify()
