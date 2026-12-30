"""Synthetic Desktop layout backed by real approved show-switches parsing."""
import argparse
import csv
import io
from itertools import permutations
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from types import SimpleNamespace
from time import time
from unittest.mock import patch

from playwright.sync_api import expect, sync_playwright
from awqm.aos8 import merge_association_tables
from awqm.ap_client_surge import SurgeSource
from awqm.desktop_client_cohort import DesktopInventoryIdentity
from awqm.regular_connections import RegularConnections
from awqm.cli_command_keys import MM_QUERY
from awqm.cli_response import CliReply, ReceiveEvidence
from awqm.cluster import ClusterMonitor
from tests.test_cluster_load_distribution import make_cluster_frame
from awqm.rf_store import RFStore
from awqm.diagnostic_view import DiagnosticView
from awqm.model import Radio
from awqm.storage import Store
from awqm.mm_collection import Grant, MMCollection, SWITCHES
from tools.desktop_http_fixture import Monitor, server
from tools.ui3_incident_rf_filters import sample_view


class OverviewMonitor(Monitor):
    def overview_metadata(self, ids):
        return tuple({"id":slot,**self.state(slot)} for slot in ids)


def roster(mm, peer, expected, included, *, standby):
    addresses=tuple(w.host for w in expected)
    lines=[(mm.host,"standby" if standby else "conductor"),(peer.host,"conductor" if standby else "standby")]
    lines.extend((w.host,"MD") for w in included)
    body="\n".join(["All Switches","------------","IP Address          Type          Status",
        "----------          ----          ------"]+[f"{ip:20}{role:14}up" for ip,role in lines]+
        [f"Total Switches: {len(lines)}"])
    receipt=ReceiveEvidence(SWITCHES,source="ssh",sequence=1,received_bytes=len(body),
                            prompt_status="matched",echo_status="matched")
    def reply(name, *, target, **_timing):
        assert (name,target) == (SWITCHES, MM_QUERY)
        return CliReply(body,receipt)

    at = time()
    collector = MMCollection(records={SWITCHES:{}})
    grant = Grant(SWITCHES,180,addresses,int(at+300),mm.host)
    assert not collector.run(grant,SimpleNamespace(run_response=reply),wall=lambda:at,clock=lambda:0)
    evidence = collector.area_roster
    assert set(evidence["members"]) == {w.host for w in included}
    return {**evidence,"self_status":collector.details[SWITCHES]["self_status"]}


def publish_clusters(view, groups, *, extra=None, current=()):
    at=int(view.clock())
    view.publish({"cluster":{
        "nodes":[{"controller":d.id,"state":"connected_observed","role":"leader" if i==0 else "member",
                  "observed_at":at} for rows in groups for i,d in enumerate(rows)],
        "links":[{"from":a.id,"to":b.id,"state":"CONNECTED","observed_at":at}
                 for rows in groups for a,b in permutations(rows,2)],
    },**(extra or {})},current=current)


def demo_telemetry(root, groups):
    """Synthetic work-order-scale publication through Store and the normal read model."""
    store = Store(root, mode="diagnostic")
    at = int(time())
    view = DiagnosticView(store, lambda: at, key=b"mm-layout-telemetry-test")
    wlcs = tuple(d for cluster in groups for d in cluster)
    aps_per_wlc = (162, 162, 156, 160, 152, 152, 152, 152)
    clients_per_wlc = (1162, 1162, 1122, 1162, 560, 560, 557, 557)
    rows, stations, radio, ap_no, client_no = [], {}, {}, 0, 0
    for device, ap_count, clients in zip(wlcs, aps_per_wlc, clients_per_wlc, strict=True):
        stations[device.id] = []
        for _ in range(ap_count):
            ap_no += 1
            suffix = f"{ap_no//256:02x}:{ap_no%256:02x}"
            ap = "fixture:02:00:00:02:" + suffix
            for radio_no, (band, channel) in enumerate((("2.4GHz", 6), ("5GHz", 44))):
                rows.append(Radio(ap+":"+str(radio_no), ap, f"SYNTHETIC-AP-{ap_no}", device.id, band,
                                  channel, at, 98 if ap_no in {1,325,641} else 20, 2, -95, 1, source="aos8-cli-unvalidated"))
        for _ in range(clients):
            client_no += 1
            mac = f"02:20:00:00:{client_no//256:02x}:{client_no%256:02x}"
            stations[device.id].append(dict(active=True, client_mac=mac, ap_name=rows[-1].ap_name,
                                            bssid="02:30:00:00:"+suffix, ssid="synthetic"))
        result = dict(status="success", last_success_at=at, last_success_generation=1,
                      generation=1, sample_interval=60, scheduled_interval=60)
        pipeline = dict(mode="standard", generation=1, connected=True, commands={
            key: result for key in ("show ap radio-summary", "show ap active", "show ap database")})
        radio[device.id] = dict(pipeline=pipeline, strict_fresh=True,
                                identified_count=ap_count*2, last_db_commit_at=at)

    def aggregate(targets):
        active, conflicts = merge_association_tables(stations[dev.id] for dev in targets)
        assert not conflicts
        return len(active)

    assert (aggregate(wlcs), *(aggregate(g) for g in groups)) == (6842, 4608, 2234)
    stations[wlcs[0].id].append(stations[wlcs[1].id][0])
    assert sum(len(v) for v in stations.values()) == 6843 and aggregate(wlcs) == 6842
    cohorts = []
    for group in groups:
        members = tuple(sorted(d.id for d in group))
        cohorts.append(dict(members=members, observed_members=members, active=aggregate(group),
                            conflicts=0, observed_at=at, newest_at=at))
    client_count = dict(
        expected_controllers=8, cohort_controllers=tuple(sorted(d.id for d in wlcs)),
        cohort_active_clients=aggregate(wlcs), cohort_observed_at=at, cohort_newest_observed_at=at,
        cluster_cohorts=tuple(cohorts), controllers={
            d.id: dict(active_clients=aggregate((d,)), snapshot=dict(connected=True,
                status="success", generation=1, last_success_generation=1, last_success_at=at))
            for d in wlcs})
    frames = {}
    ap_counts = dict(zip((d.id for d in wlcs), aps_per_wlc, strict=True))
    for group in groups:
        addresses = {d.id: d.host for d in group}
        loads = {
            "ap_counts": {d.id: (ap_counts[d.id], ap_counts[group[(idx+1)%4].id])
                          for idx, d in enumerate(group)},
            "client_counts": {
                d.id: (len(stations[d.id]), len(stations[group[(idx+1)%4].id]))
                for idx, d in enumerate(group)},
        }
        for idx, node in enumerate(group):
            frames[node.id] = make_cluster_frame(node.id, addresses, at, **(loads if idx == 0 else {}))
    monitor = ClusterMonitor({d.id: d.host for d in wlcs})
    monitor.choose(frames, at)
    cluster = monitor.report(frames, at)
    rf = RFStore(store)
    rf.ingest(targets={d.id:d.host for d in wlcs}, instances={d.id:d.id+"-fixture" for d in wlcs},
              now=at, frames=frames, snapshots=[], site="synthetic")
    assert {frozenset(r["member_slots"]) for r in rf.current_rosters()} == {
        frozenset(d.id for d in group) for group in groups}
    assert store.save_cycle(rows)==2496
    # Each controller has a fresh regular inventory except for its last AP.
    # This exercises all three disjoint status counts in the real join.
    tracker = RegularConnections(store, "fixture")
    workers = {}
    for device in wlcs:
        instance = device.id+"-fixture"
        workers[device.id] = SimpleNamespace(instance_id=instance, generation=1, session=object(),
            blocked=False, maintenance_requested=False, schedule=SimpleNamespace(paused=False))
        inventory = tuple(dict(name=r.ap_name, mac=r.ap_id.partition(":")[2], model="535",
                               switch_ip=device.host, status="Up")
                          for r in rows[::2] if r.controller==device.id)[:-1]
        receipt = DesktopInventoryIdentity((device.id, device.host, instance, 1), 1,
                                          str(at), SurgeSource(at, inventory, {}))
        tracker.accept(device.id, receipt, "fixture", 60)
    tracker.tick(workers, at)
    view.publish(dict(cluster=cluster, coherent_controllers=8, expected_controllers=8,
        mapped_radios=len(rows), client_count=client_count, radio_observation={"controllers":radio}),
        current=[(r.radio_id, r.observed_at) for r in rows], regular_connections=tracker.snapshot)
    return view


def verify_single_cluster(root, browser):
    """A single complete observed scope opens once, even without a manual alias."""
    with server(root/"one-host", monitor_factory=OverviewMonitor) as (url, token, devices):
        devices.profiles.configure_shared("fixture", "fixture-only", False, ["192.0.2.1", "192.0.2.2"])
        targets = {d.id: d.host for d in devices.profiles.list()}
        at = int(time())
        store = Store(root/"one-telemetry", mode="diagnostic")
        try:
            view = DiagnosticView(store, lambda: at)
            frames = {slot:make_cluster_frame(slot, targets, at) for slot in targets}
            rf = RFStore(store)
            rf.ingest(targets=targets, instances={s:s+"-fixture" for s in targets}, now=at,
                      frames=frames, snapshots=[], site="synthetic")
            group, = rf.current_rosters()
            publish_clusters(view, [devices.profiles.list()])
            with patch.object(devices.operations.diagnostics, "view", return_value=view):
                page = browser.new_page()
                page.goto(url+"#settings="+token)
                scope = page.locator("#global-cluster-scope")
                expect(scope).to_have_value("rf:"+group["group"])
                expect(page.locator("#global-wlc")).to_be_hidden()
                expect(page.locator("#overview-clusters")).to_be_hidden()
                expect(page.locator('[data-focus-key="overview-quality"]')).to_be_visible()
                scope.select_option("all")
                expect(page.locator("#overview-clusters")).to_be_visible()
                expect(scope).to_have_value("all")
                page.close()
            assert not devices.monitor.requests
        finally:
            store.close()


def verify_cluster_selection(page, group_id, output):
    """Two APs inside one LC can be compared, exported and pinned without the third."""
    operations = []
    def observe(request):
        if request.url.endswith("/api/desktop/analysis"):
            operations.append(request.post_data_json)
    page.on("request", observe)
    toolbar = page.locator("[data-ap-selection]")
    expected = {"SYNTHETIC-AP-1", "SYNTHETIC-AP-325"}
    for name in sorted(expected):
        page.get_by_label(name+" 선택", exact=True).check()
    expect(toolbar).to_contain_text("AP 2대 선택")
    expect(toolbar.get_by_role("button", name="선택 AP 일괄 고정")).to_be_enabled()
    if output:
        page.screenshot(path=str(output/"cluster-selected-aps.png"))
    with page.expect_download() as download:
        toolbar.get_by_role("button", name="선택 AP CSV 다운로드").click()
    raw = download.value.path().read_text(encoding="utf-8-sig")
    rows = list(csv.reader(io.StringIO(raw)))
    assert len(rows)==3 and {r[0] for r in rows[1:]}==expected
    toolbar.get_by_role("button", name="선택한 AP 2대 비교").click()
    compare = page.locator("#operator-ap-comparison")
    for name in expected:
        expect(compare.get_by_role("columnheader",name=name,exact=True)).to_be_visible()
    if output:
        page.screenshot(path=str(output/"cluster-comparison.png"))
    compare.get_by_role("button",name="비교 닫기").click()
    toolbar.get_by_role("button", name="선택 AP 일괄 고정").click()
    dialog = page.get_by_role("dialog", name="선택 AP 일괄 고정")
    dialog.get_by_role("button", name="고정", exact=True).click()
    expect(page.locator("#notice")).to_contain_text("새 고정 2대")
    expect(page.locator('table[data-column-schema="obs-ap"] .operator-ap-pin[aria-pressed=true]')).to_have_count(2)
    expect(page.locator("[data-ap-statistics-checkbox]:checked")).to_have_count(0)
    page.remove_listener("request",observe)
    for prefix in ("/api/observations/ap?", "/api/observations/aps?"):
        reads = [q["source"] for q in operations if q["source"].startswith(prefix)]
        assert reads and all("rf_group="+group_id in path for path in reads)
    writes = [q["fields"] for q in operations if q["source"]=="/api/interests/add-ap"]
    assert len(writes)==2 and all(f["rf_group"]==group_id for f in writes)


def verify_demo_telemetry(root, browser, output):
    with server(root/"telemetry-host", monitor_factory=OverviewMonitor) as (url, token, devices):
        p = devices.profiles
        p.configure_shared("fixture", "fixture-only", False, [f"192.0.2.{n}" for n in range(1,11)])
        a,b,*w = p.list()
        groups = (w[:4], w[4:])
        for mm in (a,b):
            p.set_device_role(mm,"mm")
        view = demo_telemetry(root/"real-telemetry", groups)
        with patch.object(devices.operations.diagnostics, "view", return_value=view):
            page = browser.new_page(viewport={"width":1366,"height":768})
            def overview(res):
                return (res.status==200 and res.url.endswith("/api/desktop/analysis")
                        and res.request.post_data_json.get("source","").startswith("/api/operations/overview?"))
            with page.expect_response(overview) as observed:
                page.goto(url+"#settings="+token)
            before = observed.value.json()
            expect(page.locator(".wlc-management-area")).to_have_count(0)

            def capture_load(groups_locator):
                expect(groups_locator).to_have_count(2)
                result = {}
                for i in range(2):
                    card = groups_locator.nth(i)
                    expect(card.locator(".wlc-summary")).to_contain_text("피어 확인 6/6")
                    section = card.locator(".group-load-details")
                    section.locator("summary").click()
                    expect(section.locator("tbody tr")).to_have_count(4)
                    rows = section.locator("tbody tr").evaluate_all(
                        "rows=>rows.map(r=>Array.from(r.cells,c=>c.textContent.trim()))")
                    result[frozenset(r[0] for r in rows)] = (
                        section.locator("small").inner_text(), rows)
                    section.locator("summary").click()
                return result

            baseline_load = capture_load(page.locator('.wlc-cluster-panel [data-type="cluster"]'))
            assert set(baseline_load) == {frozenset(d.id for d in group) for group in groups}
            for group, totals in zip(groups, ((640, 4609), (608, 2234)), strict=True):
                summary, rows = baseline_load[frozenset(d.id for d in group)]
                assert f"AP Active 분모 {totals[0]:,}대 / Standby 분모 {totals[0]:,}대" in summary, summary
                assert f"단말 Active 분모 {totals[1]:,}대 / Standby 분모 {totals[1]:,}대" in summary, summary
                assert all("미측정" not in cell for row in rows for cell in row[1:]), rows
            for idx,(mm,peer) in enumerate(((a,b),(b,a))):
                cap = roster(mm,peer,w,w,standby=mm==b)
                assert p.record_management_roster(mm,cap,Event())
                stamp = int(view.clock())
                devices.monitor.states[mm.id] = dict(
                    running=True, status="조회 완료", connection="SSH 인증 성공",
                    mm_live_area_at=cap["observed_at"],
                    hostname=f"MM-0{idx+1}", hostname_status="confirmed", cpu=(18,12)[idx],
                    memory={"status":"parsed", "data":{"percent":(42,38)[idx]}, "observed_at":stamp},
                    sources=[{"command":"show cpuload", "status":"parsed", "last_success_at":stamp}],
                    mm_details={SWITCHES:{"observed_at":cap["observed_at"],"self_status":{
                        **cap["self_status"],"valid_until":cap["valid_until"]}}})
            with page.expect_response(overview) as observed:
                page.reload()
            data = observed.value.json()
            assert data["load"] == before["load"]
            assert data["topology"]["links"] == before["topology"]["links"]
            assert capture_load(page.locator('.wlc-management-area [data-type="cluster"]')) == baseline_load
            assert "192.0.2." not in str(data["load"])
            kpis = data["kpis"]
            assert tuple(kpis[k] for k in ("wlcs", "aps", "radios", "clients")) == (8, 1248, 2496, 6842), kpis
            area = page.locator(".wlc-management-area")
            expect(area.locator(".controller-card")).to_have_count(10)
            expect(area.locator(".is-mm-card .wlc-role")).to_have_text(["Conductor","Standby"])
            expect(area.locator(".wlc-management-ha-unverified")).to_have_text("이중화(HA) 미확인")
            expect(area.locator(".is-mm-card .wlc-values")).to_have_text(["CPU 18% · MEM 42%","CPU 12% · MEM 38%"])
            for key,value in zip(("wlc","ap","radios","client"),("8","1,248","2,496","6,842"),strict=True):
                expect(page.locator(f'[data-focus-key="kpi-{key}"] strong')).to_have_text(value)
            expect(page.locator('[data-focus-key="overview-quality"] strong')).to_have_text("3대")
            expect(page.get_by_text("데모 상황", exact=True)).to_have_count(0)
            if output:
                page.screenshot(path=str(output/"demo-matching-telemetry-1366.png"),full_page=True)
                area.screenshot(path=str(output/"management-area-normal-1366.png"))
                page.set_viewport_size({"width":1920,"height":1080})
                page.screenshot(path=str(output/"demo-matching-telemetry-1920.png"),full_page=True)
                page.set_viewport_size({"width":1366,"height":768})
            conflicting = roster(b,a,w,w[:-1],standby=True)
            assert p.record_management_roster(b,conflicting,Event())
            devices.monitor.states[b.id]["mm_live_area_at"] = conflicting["observed_at"]
            with page.expect_response(overview) as observed:
                page.reload()
            conflicted = observed.value.json()
            expect(area.locator(".wlc-management-state")).to_contain_text("목록 충돌")
            expect(area.locator(".controller-card")).to_have_count(10)
            assert conflicted["load"] == data["load"] and conflicted["kpis"] == kpis
            if output:
                area.screenshot(path=str(output/"management-area-conflict-1366.png"))
            # Even before the cache invalidation is applied, a changed monitor
            # witness must downgrade both connected MMs without shrinking either LC.
            for mm in (a,b):
                devices.monitor.states[mm.id]["mm_live_area_at"] = None
            with page.expect_response(overview):
                page.reload()
            expect(area.locator(".wlc-management-state")).to_contain_text("마지막 확인")
            expect(area.locator(".controller-card")).to_have_count(10)
            for mm,other in ((a,b),(b,a)):
                recovered = roster(mm,other,w,w,standby=mm==b)
                assert p.record_management_roster(mm,recovered,Event())
                devices.monitor.states[mm.id]["mm_live_area_at"] = recovered["observed_at"]
            with page.expect_response(overview):
                page.reload()
            expect(area.locator(".wlc-management-state")).to_contain_text("소속 확인")
            rosters = {frozenset(r["member_slots"]): r["group"] for r in RFStore(view.store).current_rosters()}
            scope = page.locator("#global-cluster-scope")
            directory = page.locator("#overview-clusters")
            expect(directory).to_be_visible()
            expect(directory.locator('[data-cluster-id^="rf:"]')).to_have_count(2)
            expect(page.locator("#global-wlc")).to_be_hidden()
            expect(page.locator("#overview-review-preview")).to_be_hidden()
            if output:
                directory.screenshot(path=str(output/"cluster-ap-directory.png"))
                page.screenshot(path=str(output/"cluster-overview.png"))
            for members, counts in zip(groups, ((640,1280,4608,2), (608,1216,2234,1)), strict=True):
                ids = frozenset(d.id for d in members)
                group_id = rosters[ids]
                expect(scope.locator(f'option[value="rf:{group_id}"]')).to_have_count(1)
                choice=directory.locator(f'[data-cluster-id="rf:{group_id}"]')
                expect(choice.locator(".cluster-stat-all")).to_contain_text(f"{counts[0]}대")
                expect(choice.locator(".cluster-stat-review")).to_contain_text(f"{counts[-1]}대")
                expect(choice.locator(".cluster-stat-normal")).to_contain_text(f"{counts[0]-counts[-1]-4}대")
                expect(choice.locator(".cluster-stat-unknown")).to_contain_text("4대")
                expect(choice.locator(".cluster-stat-collection")).to_contain_text("4/4대")
                # Both exception counts share the same absolute scale, not a percentage of APs.
                for key, expected in (("review",counts[-1]),("unknown",4)):
                    bar = choice.locator(f".cluster-stat-{key} progress")
                    expect(bar).to_have_attribute("max","4")
                    expect(bar).to_have_attribute("value",str(expected))
                    expect(bar).to_have_attribute("aria-hidden","true")
                expect(choice.locator(".cluster-reasons")).to_contain_text(f"{counts[-1]}대")
                with page.expect_response(lambda res: overview(res) and
                        f"rf_group={group_id}" in res.request.post_data_json["source"]) as observed:
                    choice.press("Enter")
                expect(directory).to_be_hidden()
                expect(scope).to_have_value("rf:"+group_id)
                expect(page.locator("#global-wlc")).to_be_hidden()
                group = observed.value.json()
                assert {row["id"] for row in group["controllers"]} == ids
                actual = (group["kpis"]["aps"], group["kpis"]["radios"],
                          group["client_count"]["full"]["active_clients"], group["rf_candidates"]["suspected_aps"]["total"])
                assert actual == counts, actual
                for key, value in zip(("kpi-ap","kpi-radios","kpi-client","overview-quality"),
                                      (f"{counts[0]:,}",f"{counts[1]:,}",f"{counts[2]:,}",f"{counts[3]}대"),strict=True):
                    expect(page.locator(f'[data-focus-key="{key}"] strong')).to_have_text(value)
                if counts[0] == 640:
                    page.wait_for_function("""() => {
                        const ref=new URLSearchParams(new URLSearchParams(location.hash.slice(1)).get("bm")).get("primary");
                        return ref && ref !== "0".repeat(32);
                    }""")
                    saved_cluster = page.url
                    if output:
                        page.screenshot(path=str(output/"selected-cluster.png"))
                    page.locator('[data-focus-key="overview-quality"]').press("Enter")
                    expect(page.locator("button[data-physical-ap]")).to_have_count(2)
                    expect(page.locator("#global-wlc")).to_be_hidden()
                    expect(scope).to_have_value("rf:"+group_id)
                    expect(page.locator('[data-filter-key="rf_group"]')).to_have_count(0)
                    if output:
                        page.screenshot(path=str(output/"selected-status.png"))
                    verify_cluster_selection(page,group_id,output)
                    page.locator("#ap-time-search").click()
                    expect(page.locator("#manual-report-at")).to_be_visible()
                    expect(scope).to_have_value("rf:"+group_id)
                    second = rosters[frozenset(d.id for d in groups[1])]
                    scope.select_option("rf:"+second)
                    expect(page.locator("button[data-physical-ap]")).to_have_count(1)
                    expect(page.locator("#manual-report-at")).to_be_visible()
                    expect(page.locator('[data-filter-key="rf_group"]')).to_have_count(0)
                    page.locator("#nav [data-view=overview]").click()
                    expect(page.locator('[data-focus-key="overview-quality"] strong')).to_have_text("1대")
                with page.expect_response(lambda res: overview(res) and
                        "rf_group=" not in res.request.post_data_json["source"]):
                    scope.select_option("all")
                expect(directory).to_be_visible()
            expect(page.locator('[data-focus-key="kpi-client"] strong')).to_have_text("6,842")
            selected = w[2].id
            # WLC-specific checks still apply in the MM management area.
            scope.select_option("management:ma-"+a.id)
            with page.expect_response(lambda res: overview(res) and
                    f"controller={selected}" in res.request.post_data_json["source"]) as observed:
                page.locator("#global-wlc").select_option(selected)
            single = observed.value.json()
            assert (single["kpis"]["aps"], single["kpis"]["radios"],
                    single["operator_integrated_summary"]["clients"]) == (156,312,1122), single["kpis"]
            for key,value in (("kpi-ap","156"),("kpi-radios","312"),("kpi-client","1,122"),("overview-quality","1대")):
                expect(page.locator(f'[data-focus-key="{key}"] strong')).to_have_text(value)
            verify_collection_bookmark(page, saved_cluster, devices, groups, output)
            assert not devices.monitor.requests
            page.close()


def verify_collection_bookmark(page, saved, devices, groups, output):
    """A pending or lost cluster reference must never offer the whole roster."""
    page.goto("about:blank")
    devices.monitor.states.clear()
    pending = []
    def hold_catalog(route):
        if "scope_only=1" in route.request.post_data_json.get("source", ""):
            pending.append(route)
        else:
            route.continue_()

    header = page.locator("#header-collection-action")
    targets = page.locator("#overview-start-options input")
    warning = page.locator("#bookmark-scope-check")
    def blocked(name):
        expect(page.locator("#global-cluster-scope")).to_have_value("")
        expect(page.locator("#operator-collection-status")).to_have_text(
            "조회 범위 확인 중" if name=="pending" else "조회 범위 확인 필요")
        expect(header).to_be_disabled()
        expect(header).to_have_text("소속 확인 필요")
        expect(page.locator("#overview-device-control")).to_be_hidden()
        expect(page.locator("#start-selected")).to_be_disabled()
        expect(targets).to_have_count(0)
        expect(page.locator("#header-stop-all-confirm")).to_have_count(0)
        if output:
            page.screenshot(path=str(output/f"bookmark-{name}.png"))

    page.route("**/api/desktop/analysis", hold_catalog)
    page.goto(saved)
    expect(warning).to_contain_text("조회 범위와 접근 권한을 확인하고 있습니다")
    blocked("pending")
    assert pending
    for route in pending:
        route.continue_()
    page.unroute("**/api/desktop/analysis", hold_catalog)
    expect(warning).to_have_count(0)
    expect(targets).to_have_count(4)
    expect(page.locator("#start-selected")).to_be_enabled()
    assert set(targets.evaluate_all("items=>items.map(e=>e.value)")) == {d.id for d in groups[0]}
    if output:
        page.screenshot(path=str(output/"bookmark-restored.png"))

    lost = page.evaluate("""() => {
        const target=new URL(location.href), params=new URLSearchParams(target.hash.slice(1));
        const ref=new URLSearchParams(params.get("bm"));
        ref.set("primary","f".repeat(32));
        params.set("bm",ref.toString());
        target.hash=params.toString();
        return target.href;
    }""")
    page.goto("about:blank")
    page.goto(lost)
    expect(warning).to_contain_text("저장된 조회 범위를 복원할 수 없습니다")
    blocked("failed")
    warning.get_by_role("button").click()
    expect(warning).to_have_count(0)
    expect(targets).to_have_count(10)
    expect(header).to_be_enabled()

    # Simulate existing collector state without starting a device session.
    for group in groups:
        for d in group:
            devices.monitor.states[d.id] = dict(profile=d, running=True, observed_at=int(time()), connection="SSH 인증 성공")
            devices.monitored.add(d.id)
    page.goto("about:blank")
    page.goto(lost)
    expect(warning).to_contain_text("저장된 조회 범위를 복원할 수 없습니다")
    blocked("running")
    scope = page.locator("#global-cluster-scope")
    scope.select_option(scope.locator('option[value^="rf:"]').first.get_attribute("value"))
    expect(warning).to_have_count(0)
    expect(header).to_be_enabled()
    header.click()
    expect(page.locator("#header-stop-confirm-popover li[data-controller]")).to_have_count(4)
    expect(page.locator("#header-stop-all-confirm")).to_have_count(0)


def verify_transitions(page, area, lc, devices, mms, wlcs):
    stops={}
    a,b=mms
    def observe(reverse):
        for mm,peer in ((a,b),(b,a)):
            cap=roster(mm,peer,wlcs,wlcs,standby=(mm==b)!=reverse)
            stop=stops[mm.id]=Event()
            assert devices.profiles.record_management_roster(mm,cap,stop)
            stamp=cap["observed_at"]
            devices.monitor.states[mm.id]=dict(profile=mm,running=True,status="조회 완료",collection_role="mm",
                connection="SSH 인증 성공",cpu=22,sources=[dict(command="show cpuload",status="parsed",last_success_at=stamp)],
                memory={"status":"parsed","data":{"percent":37},"observed_at":stamp},
                mm_details={SWITCHES:{"observed_at":stamp,"self_status":{
                    **cap["self_status"],"valid_until":cap["valid_until"]}}})
    def refresh():
        def is_overview(res):
            return (res.status==200 and res.url.endswith("/api/desktop/analysis")
                    and res.request.post_data_json.get("source","").startswith("/api/operations/overview?"))
        with page.expect_response(is_overview,timeout=8000):
            page.evaluate("document.dispatchEvent(new Event('visibilitychange'))")
    page.set_viewport_size({"width":1366,"height":768})
    cards=[area.locator(f'.is-mm-card[data-controller="{mm.id}"]') for mm in mms]
    observe(False)
    refresh()
    expect(cards[0].locator(".wlc-role")).to_have_text("Conductor")
    expect(cards[1].locator(".wlc-role")).to_have_text("Standby")
    order=area.locator(".controller-card").evaluate_all("nodes=>nodes.map(n=>n.dataset.controller)")
    fold=lc.first.locator(".wlc-group-toggle");fold.click();fold.focus()
    observe(True)
    refresh()
    expect(cards[0].locator(".wlc-role")).to_have_text("Standby")
    expect(cards[1].locator(".wlc-role")).to_have_text("Conductor")
    expect(area.locator(".wlc-management-role-change")).to_have_text("역할 전환")
    expect(fold).to_be_focused()
    expect(fold).to_have_attribute("aria-expanded","false")
    assert order==area.locator(".controller-card").evaluate_all("nodes=>nodes.map(n=>n.dataset.controller)")
    observe(True);refresh()
    expect(area.locator(".wlc-management-role-change")).to_have_count(0)
    # Three genuine overview responses must keep independent folds and
    # identify the same manager from its stable slot even as its name changes.
    area_fold = area.locator(".wlc-management-toggle")
    area_fold.click()
    expect(area_fold).to_have_attribute("aria-expanded", "false")
    expect(area.locator(".controller-card:visible")).to_have_count(0)
    for n in range(3):
        observe(True)
        devices.monitor.states[b.id].update(
            hostname=f"Renamed fixture MM {n}", hostname_status="confirmed")
        refresh()
        expect(cards[1].locator(".wlc-host-line strong")).to_have_text(f"Renamed fixture MM {n}")
        expect(area_fold).to_have_attribute("aria-expanded", "false")
        expect(area_fold).to_be_focused()
        expect(fold).to_have_attribute("aria-expanded", "false")
        expect(area.locator(".controller-card:visible")).to_have_count(0)
    area_fold.press("Enter")
    expect(area.locator(".controller-card:visible")).to_have_count(6)
    expect(cards[1].locator(".wlc-host-line strong")).to_be_visible()
    assert order==area.locator(".controller-card").evaluate_all("nodes=>nodes.map(n=>n.dataset.controller)")
    last=area.locator(".wlc-management-state").inner_text().split(" · ")[-1]
    for mm in mms:
        stops[mm.id].set()
        devices.monitor.states[mm.id].update(running=False,stale=True,connection="연결 끊김")
    refresh()
    expect(area.locator(".wlc-management-state")).to_have_text("마지막 확인 · "+last)
    for card in cards:
        expect(card.locator(".wlc-role")).to_have_text("역할 미확인")
        expect(card.locator(".wlc-values")).to_contain_text("CPU — · MEM —")
    expect(area.locator(".controller-card")).to_have_count(10)
    expect(area.locator('.controller-card[data-device-role="wlc"] .observation-state',has_text="Down")).to_have_count(0)
    observe(True);refresh()
    expect(area.locator(".wlc-management-state")).to_contain_text("소속 확인")
    expect(cards[1].locator(".wlc-role")).to_have_text("Conductor")
    fold.click()


def verify_filtered_overview(page, area, manager, wlcs):
    """Do not infer fresh peer metadata or change old fixed-card semantics."""
    def wait_overview(filter_key, filter_value):
        def accept(res):
            if res.status!=200 or not res.url.endswith("/api/desktop/analysis"):
                return False
            source=res.request.post_data_json.get("source","")
            return source.startswith("/api/operations/overview?") and (
                filter_key is None or f"{filter_key}={filter_value}" in source)
        return page.expect_response(accept,timeout=12000)

    from urllib.parse import quote
    key="ma-"+manager.id
    picker=page.locator("#global-cluster-scope")
    expect(picker.locator(f'option[value="management:{key}"]')).to_have_count(1)
    with wait_overview("management_area",quote(key)) as pending:
        picker.select_option("management:"+key)
    area_view=pending.value.json()
    subset={row.id for row in wlcs}
    assert area_view["registered_wlc_count"]==len(subset)
    assert {row["id"] for row in area_view["controllers"]}==subset
    [group]=area_view["management_area_groups"]
    assert set(group["wlc_ids"])==subset and not group["manager_ids"]
    expect(page.locator(".controller-card")).to_have_count(8)
    expect(area.locator(".wlc-management-evidence")).to_have_count(0)

    selected=wlcs[2].id
    with wait_overview("controller",quote(selected)) as pending:
        page.locator("#global-wlc").select_option(selected)
    single=pending.value.json()
    [projection]=single["management_area_groups"]
    assert projection["wlc_ids"]==[selected] and not projection["manager_ids"]
    assert not projection["manager_proofs"] and projection["confirmed_at"] is None
    expect(page.locator("#scope-summary")).to_contain_text(selected)
    expect(page.locator(".controller-card[data-device-role=mm]")).to_have_count(0)

    with wait_overview(None,None):
        picker.select_option("all")
    expect(area.locator(".controller-card")).to_have_count(10)
    expect(page.locator("#scope-summary")).to_have_text("적용 범위: 전체 등록 WLC (8대 전체 집계)")

def verify_local_diagnostics(page, manager):
    trigger = page.locator(f'.is-mm-card[data-controller="{manager.id}"] .cmd-status-bar')
    dlg = page.locator("#awqm-cmd-diag-modal")
    trigger.focus()
    trigger.press("Enter")
    expect(dlg).to_be_visible()
    expect(dlg.get_by_role("heading")).to_contain_text(manager.id + " (MM) · 명령 수집 진단")
    row = dlg.locator('tr[data-command="show switches"]')
    expect(row).to_contain_text("비활성화")
    expect(dlg.get_by_role("button", name="원문 보기")).to_have_count(0)
    page.keyboard.press("Escape")
    expect(dlg).to_be_hidden()
    expect(trigger).to_be_focused()


def verify_desktop_noc_round_trip(page, area):
    page.evaluate("() => { Element.prototype.requestFullscreen = () => Promise.reject(new Error('fixture')); }")
    toggle = page.locator("#noc-mode")
    toggle.click()
    expect(page.locator("body")).to_have_attribute("data-screen", "noc")
    expect(page.locator(".wlc-management-area")).to_have_count(0)
    page.keyboard.press("Escape")
    expect(page.locator("body")).to_have_attribute("data-screen", "overview")
    expect(toggle).to_be_focused()
    expect(area.locator(".controller-card")).to_have_count(10)


def verify_split(root,browser):
    with server(root/"split") as (url,token,devices):
        p=devices.profiles
        p.configure_shared("fixture","fixture-only",False,[f"192.0.2.{n}" for n in range(1,11)])
        a,b,*w=p.list()
        groups=(w[:4],w[4:])
        for mm,peer,part in ((a,b,groups[0]),(b,a,groups[1])):
            p.set_device_role(mm,"mm")
            assert p.record_management_roster(mm,roster(mm,peer,w,part,standby=mm==b),Event())
        p.set_wlc_sites({row.id:"공통 합성 지점" for row in w},p.wlc_sites()["revision"])
        view=sample_view(root/"split-fixture")
        publish_clusters(view,groups)
        with patch.object(devices.operations.diagnostics,"view",return_value=view):
            page=browser.new_page(viewport={"width":1366,"height":768})
            page.goto(url+"#settings="+token)
            areas=page.locator(".wlc-management-area")
            expect(areas).to_have_count(2)
            expect(areas.locator(".wlc-site-heading h4",has_text="공통 합성 지점")).to_have_count(2)
            for i in range(2):
                expect(areas.nth(i).locator(".controller-card")).to_have_count(5)
                expect(areas.nth(i).locator(".wlc-group[data-type=cluster]")).to_have_count(1)
            toggle=areas.first.locator(".wlc-management-toggle")
            toggle.click()
            expect(page.locator(".controller-card:visible")).to_have_count(5)
            toggle.click()
            expect(page.locator(".controller-card:visible")).to_have_count(10)

            # Reconciled management membership must not split a verified LC.
            crossed=(w[1:5],[w[0],*w[5:]])
            publish_clusters(view,crossed)
            page.reload()
            expect(areas).to_have_count(2)
            expect(page.locator(".wlc-group[data-type=cluster]")).to_have_count(2)
            expect(areas.locator(".wlc-group[data-type=cluster]")).to_have_count(0)
            expect(areas.locator(".wlc-management-bridge")).to_have_count(0)
            seen=[]
            for g in range(len(crossed)):
                existing=page.locator(".wlc-group[data-type=cluster]").nth(g)
                expect(existing).to_contain_text("관리 영역 확인 필요")
                ids=existing.locator(".controller-card").evaluate_all("cards=>cards.map(n=>n.dataset.controller)")
                seen.append(tuple(sorted(ids)))
            assert sorted(seen)==sorted(tuple(sorted(row.id for row in part)) for part in crossed)
            expect(page.locator(".controller-card")).to_have_count(10)
            assert not devices.monitor.requests
            page.close()


def run(output):
    with TemporaryDirectory() as home, sync_playwright() as pw:
        root=Path(home)
        with server(root/"desktop",monitor_factory=OverviewMonitor) as (url,token,devices):
            p=devices.profiles
            p.configure_shared("fixture","fixture-only",False,[f"192.0.2.{n}" for n in range(1,11)])
            a,b,*w=p.list()
            for mm in (a,b):p.set_device_role(mm,"mm")
            devices.monitor.states[a.id] = {"sources": [{"command": SWITCHES, "status": "disabled"}]}
            view=sample_view(root/"samples")
            publish_clusters(view,[w[:4],w[4:]])
            launch={"executable_path":item} if (item:=os.environ.get("AWQM_TEST_CHROMIUM_PATH")) else {}
            with patch.object(devices.operations.diagnostics,"view",return_value=view), pw.chromium.launch(**launch) as browser:
                page=browser.new_page(viewport={"width":1366,"height":768})
                errors=[]
                page.on("pageerror",lambda error:errors.append(str(error)))
                page.goto(url+"#settings="+token)
                area=page.locator(".wlc-management-area")
                expect(area).to_have_count(0)
                expect(page.locator(".mm-section")).to_contain_text("관리 영역 확인 대기")
                verify_local_diagnostics(page, a)
                for mm,peer in ((a,b),(b,a)):
                    assert p.record_management_roster(mm,roster(mm,peer,w,w,standby=mm is b),Event())
                # The device catalog and the overview have independent reads.
                # Keep the catalog pending until the first overview has painted.
                deferred = []
                def delay_catalog(route):
                    source = route.request.post_data_json.get("source", "")
                    if source.startswith("/api/interests?") and "scope_only=1" in source:
                        deferred.append(route)
                    else:
                        route.continue_()
                page.route("**/api/desktop/analysis", delay_catalog)
                page.reload()
                expect(area).to_have_count(1)
                expect(area.locator(".controller-card")).to_have_count(10)
                expect(page.locator("#scope-summary")).to_have_text(
                    "적용 범위: 전체 등록 WLC (8대 전체 집계)",timeout=2000)
                assert deferred
                for route in deferred:
                    route.continue_()
                expect(page.locator("#global-wlc")).to_be_visible()
                page.unroute("**/api/desktop/analysis", delay_catalog)
                expect(page.locator("#scope-summary")).to_have_text("적용 범위: 전체 등록 WLC (8대 전체 집계)")
                lc=area.locator('[data-type="cluster"]')
                expect(lc).to_have_count(2)
                bridge=area.locator(".wlc-management-bridge")
                expect(bridge).to_be_visible(timeout=1500)
                expect(bridge).to_have_attribute("aria-hidden","true")
                assert bridge.evaluate("(n)=>getComputedStyle(n).pointerEvents")=="none"
                expect(bridge).to_have_attribute("data-branches","two")
                expect(area.get_by_text("HA",exact=True)).to_have_count(0)
                for i, expected in enumerate((w[:4],w[4:])):
                    expect(lc.nth(i).locator(".wlc-summary")).to_contain_text("피어 확인 6/6")
                    ids=lc.nth(i).locator(".controller-card").evaluate_all("items=>items.map(c=>c.dataset.controller)")
                    assert set(ids)=={row.id for row in expected}
                toggle=area.locator(".wlc-management-toggle")
                unfold=lc.first.locator(".wlc-group-toggle")
                unfold.click()
                expect(area.locator(".controller-card:visible")).to_have_count(6)
                if output:page.screenshot(path=str(output/"lc-collapsed-1366.png"),full_page=True)
                toggle.focus()
                toggle.press("Enter")
                expect(area.locator(".controller-card:visible")).to_have_count(0)
                expect(bridge).to_be_hidden()
                if output:page.screenshot(path=str(output/"area-collapsed-1366.png"),full_page=True)
                toggle.press("Space")
                expect(area.locator(".controller-card:visible")).to_have_count(6)
                unfold.click()
                expect(area.locator(".controller-card:visible")).to_have_count(10)
                untrusted = "SYNTHETIC-" + "LongName"*12 + '<img data-mm-probe src=x>'
                for device in (a,w[-1]):
                    devices.monitor.states.setdefault(device.id,{}).update(
                        hostname=untrusted, hostname_status="confirmed")
                page.reload()
                labels = area.locator(".wlc-host-line strong", has_text=untrusted)
                expect(labels).to_have_count(2)
                expect(area.locator("[data-mm-probe]")).to_have_count(0)

                def names_fit():
                    return labels.evaluate_all("""names=>names.every(n=>{
                        const r=document.createRange();r.selectNodeContents(n);
                        const bounds=n.closest('.controller-card').getBoundingClientRect();
                        return Array.from(r.getClientRects()).every(t=>
                            t.left>=bounds.left-1 && t.right<=bounds.right+1 &&
                            t.top>=bounds.top-1 && t.bottom<=bounds.bottom+1);
                    })""")

                for width,height in ((1366,768),(1920,1080),(800,1280),(390,844)):
                    page.set_viewport_size({"width":width,"height":height})
                    expect(area).to_be_visible()
                    fits=lc.evaluate_all("""nodes=>{
                        const [a,b]=nodes.map(n=>n.getBoundingClientRect());
                        return [document.documentElement.scrollWidth<=innerWidth+1,a.right<=b.left,a.bottom<=b.top];
                    }""")
                    assert fits[0] and fits[1 if width>900 else 2], (width, fits, page.evaluate(
                        """Array.from(document.querySelectorAll('body *')).filter(n=>n.checkVisibility()
                            && n.getBoundingClientRect().right>innerWidth+2).slice(0,20)
                            .map(n=>[n.tagName,n.id,String(n.className),Math.round(n.getBoundingClientRect().right)])"""))
                    assert names_fit(), width
                    if output:page.screenshot(path=str(output/f"desktop-{width}.png"),full_page=True)
                theme=page.locator("#theme-toggle")
                if theme.get_attribute("data-effective-theme")!="light":
                    theme.click()
                expect(theme).to_have_attribute("data-effective-theme","light")
                page.get_by_role("button",name="글자 크게",exact=True).click()
                expect(area.locator(".controller-card:visible")).to_have_count(10)
                assert page.evaluate("document.documentElement.scrollWidth<=innerWidth+1")
                assert names_fit()
                if output:page.screenshot(path=str(output/"desktop-light-large-390.png"),full_page=True)
                page.get_by_role("button",name="글자 보통",exact=True).click()
                theme.click()
                expect(theme).to_have_attribute("data-effective-theme","dark")
                for device in (a,w[-1]):
                    devices.monitor.states[device.id].pop("hostname")
                assert p.record_management_roster(b,roster(b,a,w,w[:-1],standby=True),Event())
                page.reload()
                expect(area.locator(".wlc-management-state")).to_contain_text("목록 충돌")
                details=area.locator(".wlc-management-evidence")
                details.locator("summary").click()
                expect(details.locator("tbody tr")).to_have_count(8)
                row=details.locator("tbody tr").filter(has=page.get_by_role("rowheader",name=w[-1].id,exact=True))
                expect(row.get_by_role("cell").nth(0)).not_to_have_text("미확인")
                col=details.get_by_role("columnheader",name=b.id,exact=True).evaluate("n=>n.cellIndex")
                expect(row.get_by_role("cell").nth(col-1)).to_contain_text("승인 범위의 완전한 목록에 없음")
                expect(details.get_by_text("승인 범위의 완전한 목록에 없음",exact=False)).to_have_count(1)
                expect(bridge).to_have_class("wlc-management-bridge is-retained")
                if output:
                    page.set_viewport_size({"width":1366,"height":768})
                    page.screenshot(path=str(output/"conflict-details-1366.png"),full_page=True)
                assert p.record_management_roster(b,roster(b,a,w,w,standby=True),Event())
                page.reload()
                expect(area.locator(".wlc-management-state")).to_contain_text("소속 확인")
                verify_transitions(page,area,lc,devices,(a,b),w)
                verify_filtered_overview(page,area,a,w)
                verify_desktop_noc_round_trip(page, area)
                assert not devices.monitor.requests and not errors, errors
                page.close()
                verify_split(root,browser)
                verify_single_cluster(root,browser)
                verify_demo_telemetry(root,browser,output)
    print("Desktop verified: pending, approved 2+8 with independent LC 4+4, folds, widths, exact conflict row, role swap/loss/recovery, scoped area/single restoration, split and crossed LC, MM-local keyboard diagnosis, NOC round trip, and exact total, LC 4+4, and single-WLC demo counts with deduplicated clients, unchanged official LC load, and safe long names.")


if __name__=="__main__":
    parser=argparse.ArgumentParser()
    parser.add_argument("--output",type=Path)
    args=parser.parse_args()
    if args.output:args.output.mkdir(parents=True,exist_ok=True)
    run(args.output)
