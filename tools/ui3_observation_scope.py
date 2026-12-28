"""REQ-11/15. Drive Desktop and authenticated Service with synthetic local publications only."""
from tools.ui3_routes import expand_ap_secondary, open_all_ap
from tools.ui3_ap_failure_diagnostics import ap_failure_diagnostics
from functools import partial
from pathlib import Path
from tempfile import TemporaryDirectory
from time import time, monotonic
from types import SimpleNamespace
from urllib.parse import parse_qs, urlsplit
import json
from unittest.mock import patch

from playwright.sync_api import expect, sync_playwright

from awqm.cluster import MEMBERSHIP, MEMBERSHIP_MAX_AGE, group_membership
from awqm.rf_store import RFStore
from awqm.diagnostic_view import DiagnosticView
from tools.fixtures.https.diagnostic_web import handler_for
from awqm.display_settings import index_groups
from awqm.model import Radio
from awqm.storage import Store
from awqm.user_interests import UserInterests
from tools.browser_device_validation import server
from tools.browser_validation import fixture_spki, login
from tools.ui3_incident_rf_filters import service_fixture


def verify(page, *, service):
    page.set_default_timeout(5000)
    errors = []
    page.on("pageerror", lambda exc: errors.append(str(exc)))
    # The login form can return before the asynchronous startup route is
    # applied. Wait for the initial dashboard to mount before navigating.
    # Failure-only evidence: bounded route phases and counts; never log
    # URLs, tokens, identifiers, raw query values or response row contents.
    started=monotonic()
    phases=[]
    finished=[]
    def classify(req):
        path=urlsplit(req.url)
        if req.method=="POST" and path.path=="/api/desktop/analysis":
            try:path=urlsplit((req.post_data_json or {}).get("source",""))
            except (TypeError,ValueError,AttributeError):return None
        if path.path not in ("/api/operations/overview","/api/observations/aps"):
            return None
        if path.path=="/api/operations/overview":return {"route":"overview"}
        params=parse_qs(path.query,keep_blank_values=True)
        review=params.get("review",[""])[0]
        return {"route":"aps","review":review if review in ("review","all","confirmed","unknown") else "other",
                "filtered":any(k in params for k in ("q","controller","band","freshness","risk_status","scope_primary","scope_rf_group","pins_only"))}
    def mark(phase,req,status=None):
        category=classify(req)
        if category:
            phases.append({"at":round(monotonic()-started,3),"phase":phase,**category,"http":status})
            if len(phases)>48:del phases[:-48]
    def sent(req):mark("request",req)
    def failed(req):mark("failed",req)
    def response(resp):mark("response",resp.request,resp.status)
    def complete(req):
        mark("finished",req)
        category=classify(req)
        if category and category["route"]=="aps":
            finished.append(req)
            if len(finished)>8:del finished[:-8]
    for name,listener in (("request",sent),("requestfailed",failed),("response",response),("requestfinished",complete)):
        page.on(name,listener)
    primary = page.locator("#global-cluster-scope")
    table = page.locator('table[data-column-schema="obs-ap"] tbody tr')
    try:
        expect(page.locator("#overview-priority .ui-kpi, #content .ui-kpi")).to_have_count(6)
        expect(page.locator("#content .inventory-summary .ui-kpi")).to_have_count(4)
        status_region = "#content" if service else "#overview-priority"
        expect(page.locator(status_region+" .status-cards .ui-kpi")).to_have_count(2)
        expect(page.locator("[data-focus-key=overview-quality]")).to_contain_text("확인 필요 AP")
        expect(page.locator("[data-focus-key=overview-incidents]")).to_have_count(0)
        if service:
            # Hold the genuine initial review request. The selected status must
            # reflect actual review mode even before the inventory arrives.
            held = []
            def initial_review(url):
                parts = urlsplit(url)
                return parts.path == "/api/observations/aps" and parse_qs(parts.query).get("review") == ["review"]
            page.route(initial_review, lambda route: held.append(route), times=1)
            try:
                with page.expect_request(lambda request: initial_review(request.url)):
                    page.locator("#nav [data-view=observations]").click()
                expect(page.locator("body")).to_have_attribute("data-screen", "observations")
                expect(page.locator('#obs-hub [data-ap-review-mode="review"]')).to_have_attribute("aria-pressed","true")
                card=page.locator('#obs-hub [data-ap-review-mode="all"]')
                expect(card).to_be_visible()
                assert held, "initial genuine review request not held"
                assert card.get_attribute("aria-pressed")=="false", "all card announced selected during review request"
            finally:
                for route in held:
                    route.continue_()
            def all_response(response):
                parts=urlsplit(response.url)
                return parts.path=="/api/observations/aps" and parse_qs(parts.query).get("review")==["all"]
            with page.expect_response(all_response) as all_receipt:
                open_all_ap(page)
            assert all_receipt.value.status==200
            assert all_receipt.value.json()["total"]==8
            expect(card).to_have_attribute("aria-pressed","true")
        else:
            page.locator("#nav [data-view=observations]").click()
            expect(page.locator("body")).to_have_attribute("data-screen", "observations")
            open_all_ap(page)
        expect(primary).to_be_visible()
        expect(table).to_have_count(8)
    except AssertionError:
        completed=[]
        for req in finished:
            item=classify(req)
            try:
                reply=req.response()
                item["http"]=reply.status
                if reply.ok:
                    value=reply.json()
                    if type(value.get("total")) is int:item["total"]=value["total"]
                    if type(value.get("rows")) is list:item["rows"]=len(value["rows"])
                    scope=value.get("observation_scope")
                    item["scope_problem"]=bool(isinstance(scope,dict) and scope.get("problem"))
            except Exception:
                item["receipt"]="unavailable"
            completed.append(item)
        dom=page.evaluate("""()=>({screen:document.body.dataset.screen||null,
          hidden:document.hidden,busy:document.querySelector('#obs-hub .obs-hub-body')?.getAttribute('aria-busy'),
          allSelected:document.querySelector('#obs-hub [data-ap-review-mode="all"]')?.getAttribute('aria-pressed'),
          rows:document.querySelectorAll('table[data-column-schema="obs-ap"] tbody tr').length,
          table:!!document.querySelector('table[data-column-schema="obs-ap"]'),
          skeleton:!!document.querySelector('#obs-hub .operator-initial-wait'),
          bookmark:!!document.querySelector('#bookmark-scope-check'),
          failure:[...document.querySelectorAll('#obs-hub .obs-hub-status')].some(n=>n.textContent.includes('관측 자료를 불러오지 못했습니다')),
          denied:[...document.querySelectorAll('#obs-hub .obs-hub-status')].some(n=>n.textContent.includes('조회 권한이 없습니다'))})""")
        print("OBSERVATION_SCOPE_INITIAL_FAILURE",json.dumps({"service":service,"phases":phases,
          "completed":completed,"dom":dom,"page_error_count":len(errors)}),flush=True)
        raise
    finally:
        for name,listener in (("request",sent),("requestfailed",failed),("response",response),("requestfinished",complete)):
            page.remove_listener(name,listener)
    expect(page.locator("#obs-scope-note")).to_contain_text("소속 미확인 1대")
    expect(primary).to_have_value("all")
    primary.select_option("group:east")
    expect(table).to_have_count(4)
    expect(page.locator("#obs-panel")).not_to_contain_text("west-only")
    wlc = page.locator("#global-wlc")
    expect(wlc.locator("option")).to_have_count(5)
    if not wlc.is_visible():
        page.locator("#obs-radio-filter-details > summary").click()
    wlc.select_option("WLC-3")
    expect(table).to_have_count(1)
    expect(page.locator("#scope-summary")).to_contain_text("WLC 한정 WLC-3")
    stale = page.locator("#operator-display-stale")
    expect(stale).to_be_visible()
    expect(stale).to_contain_text("10분 전")
    wlc.select_option("WLC-2")
    expect(table).to_contain_text("ap-WLC-2")
    expect(stale).to_be_hidden()
    wlc.select_option("WLC-3")
    expect(table).to_contain_text("ap-WLC-3")
    expect(stale).to_be_visible()
    page.locator("#clear-global-wlc").click()
    expect(primary).to_have_value("group:east")
    expect(table).to_have_count(4)
    expect(stale).to_be_hidden()
    primary.select_option("group:west")
    expect(table).to_have_count(2)
    expect(page.locator("#obs-panel")).to_contain_text("west-only")
    expect(stale).to_be_visible()
    primary.select_option("standalone")
    expect(table).to_have_count(1)
    expect(page.locator("#obs-panel")).to_contain_text("solo-only")
    expect(stale).to_be_hidden()
    primary.select_option("group:east")
    expect(table).to_have_count(4)
    page.locator("#nav [data-view=overview]").click()
    expect(page.locator(".controller-card")).to_have_count(4)
    page.locator("#operator-overview-history > summary").click()
    expect(page.locator("#v15-area-heatmap-panel")).to_contain_text("당시 WLC 소속 미확인")
    page.go_back()
    expect(primary).to_have_value("group:east")
    expect(table).to_have_count(4)
    expect(stale).to_be_hidden()
    page.go_forward()
    expect(page.locator(".controller-card")).to_have_count(4)
    page.go_back()
    expect(primary).to_have_value("group:east")
    expect(table).to_have_count(4)
    folded = page.locator("#obs-inventory-summary")
    expect(folded).to_be_visible()
    assert not folded.evaluate("node=>node.open")
    if not service:
        expect(folded).to_have_attribute("data-attention", "true")
        expect(folded.locator("summary")).to_contain_text("동시 이탈 1구역")
        folded.locator("summary").click()
        expect(folded).to_contain_text("LAB-3F")
        expect(folded).to_contain_text("IDLE-07")
        folded.locator("summary").click()
    query = page.locator("#obs-hub-query")
    query.fill("same")
    expect(table).to_have_count(1)
    expect(page.locator('#obs-hub [data-ap-review-mode="all"]')).to_have_attribute("aria-pressed","true")
    down = page.locator("#obs-open-down")
    expand_ap_secondary(page)
    down.click()
    dialog = page.locator("#obs-down-dialog")
    status = dialog.locator("#obs-down-status")
    expect(dialog.locator("#obs-down-search")).to_have_value("same")
    if service:
        expect(status).to_contain_text("지원하지 않습니다")
        expect(status).not_to_contain_text("0대")
    else:
        expect(status).to_contain_text("Down AP 1대 · Down 보고 2건")
        dialog.locator("#obs-down-search").fill("")
        expect(status).to_contain_text("Down AP 12대 · Down 보고 13건")
        expect(status).to_contain_text("일부 미수집")
        expect(dialog.locator("tbody tr")).to_have_count(12)
        expect(dialog).to_contain_text("59분 59초")
        expect(dialog).to_contain_text("0초")
        expect(dialog).not_to_contain_text("west-only")
        dialog.locator("#obs-down-mode").select_option("hour")
        expect(status).to_contain_text("Down AP 10대 · Down 보고 10건")
        expect(dialog.locator("tbody tr")).to_have_count(10)
        dialog.locator("#obs-down-search").fill("missing")
        expect(status).to_contain_text("Down AP 0대")
        expect(dialog).to_contain_text("1시간 이상 연속")
    page.keyboard.press("Escape")
    expect(dialog).to_have_count(0)
    expect(down).to_be_focused()
    expect(query).to_have_value("same")
    expect(primary).to_have_value("group:east")
    expect(table).to_have_count(1)
    assert not errors, errors


def verify_private_scope(page, service):
    primary=page.locator("#global-cluster-scope")
    rows=page.locator('table[data-column-schema="obs-ap"] tbody tr')
    page.locator("#obs-hub-query").fill("")
    page.locator("#obs-hub-query").press("Enter")
    expect(rows).to_have_count(4)
    primary.select_option("all")
    expect(rows).to_have_count(8)
    for name in ("west-only","ap-WLC-2","solo-only"):
        button=rows.filter(has_text=name).locator(".operator-ap-pin")
        button.click()
        expect(button).to_have_attribute("aria-pressed","true")

    primary_tags = {}
    for value,count,allowed in (("group:east",4,"ap-WLC-2"),("standalone",1,"solo-only")):
        primary.select_option(value)
        expect(rows).to_have_count(count)
        primary_tags[value] = page.wait_for_function("""()=> {
            const p=new URLSearchParams(location.hash.slice(1));
            const b=p.get("bm")?new URLSearchParams(p.get("bm")):p;
            const tag=b.get("primary");
            return tag && tag!=="0".repeat(32) && tag;
        }""").json_value()
        assert value.split(":")[-1] not in page.url
        menu=page.locator("#ap-interest-menu")
        expand_ap_secondary(page)
        menu.locator(":scope > summary").click()
        pins=menu.locator("#operator-ap-pins")
        expect(pins.locator("li")).to_have_count(1)
        expect(pins).to_contain_text(allowed)
        expect(pins).not_to_contain_text("west-only")
        menu.get_by_role("button", name="내 관심 장비", exact=True).click()
        panel=page.locator(".pinned-devices-panel")
        expect(panel).to_contain_text(allowed)
        expect(panel).not_to_contain_text("west-only")
        page.locator("#nav [data-view=observations]").click()
        open_all_ap(page)
        expect(primary).to_have_value(value)
        expect(rows).to_have_count(count)
        page.reload()
        expect(primary).to_have_value(value)
        expect(rows).to_have_count(count)
        expect(rows.filter(has_text="west-only")).to_have_count(0)
        expand_ap_secondary(page)
        page.locator("#ap-interest-menu > summary").click()
        menu.get_by_role("button", name="관심 대상", exact=True).click()
        panel=page.get_by_role("region", name="관심 대상 목록")
        panel.get_by_role("button",name="서버 저장 목록 불러오기" if service else "이 PC의 저장 목록 불러오기").click()
        expect(panel).to_contain_text(allowed)
        expect(panel).not_to_contain_text("west-only")
        expect(panel.get_by_role("button",name="계정 저장 전체 삭제")).to_have_count(0)
        page.locator("#nav [data-view=observations]").click()
        open_all_ap(page)
        expect(rows).to_have_count(count)
    primary.select_option("group:east")
    expect(rows).to_have_count(4)
    # Verify the primary bookmark has actually replaced the standalone one
    # before requesting a second, controller-specific bookmark.
    expect(page.locator(".obs-hub-body")).to_have_attribute("aria-busy", "false")
    page.wait_for_function("""tag=>{
        const p=new URLSearchParams(location.hash.slice(1));
        const b=p.get("bm")?new URLSearchParams(p.get("bm")):p;
        return b.get("primary")===tag && !b.has("wlc");
    }""", arg=primary_tags["group:east"])
    selector=page.locator("#global-wlc")
    if not selector.is_visible():
        page.locator("#obs-radio-filter-details > summary").click()
    selector.select_option("WLC-2")
    expect(rows).to_have_count(1)
    page.wait_for_function("""()=> {
        const p=new URLSearchParams(location.hash.slice(1));
        const b=p.get("bm")?new URLSearchParams(p.get("bm")):p;
        return ["primary","wlc"].every(name=>b.get(name)&&b.get(name)!=="0".repeat(32));
    }""")
    assert "WLC-2" not in page.url and "east" not in page.url
    page.reload()
    expect(primary).to_have_value("group:east")
    expect(selector).to_have_value("WLC-2")
    expect(rows).to_have_count(1)
    expect(rows).to_contain_text("ap-WLC-2")
    expect(page.locator("#operator-display-stale")).to_be_hidden()
    page.locator("#clear-global-wlc").click()
    expect(primary).to_have_value("group:east")
    expect(rows).to_have_count(4)
    # An unresolvable tag must not reveal a broader AP list on reload.
    # Wait for the asynchronous replacement of the WLC bookmark before
    # corrupting the primary tag, or the real save can overwrite the fixture.
    page.wait_for_function("""()=>{
        const p=new URLSearchParams(location.hash.slice(1));
        const b=p.get("bm")?new URLSearchParams(p.get("bm")):p;
        return !b.has("wlc") && b.get("primary") && b.get("primary")!=="0".repeat(32);
    }""")
    target=page.evaluate("""()=>{
        const target=new URL(location.href);
        const p=new URLSearchParams(target.hash.slice(1));
        const b=p.get("bm")?new URLSearchParams(p.get("bm")):p;
        b.set("primary","f".repeat(32));
        if(p.has("bm"))p.set("bm",b.toString());
        target.hash=p.toString();
        return target.href;
    }""")
    # Keep the exact invalid input outside the live document. Its asynchronous
    # bookmark writer could otherwise restore a valid hash before reload.
    # Hard-navigate within the same tab and authenticated context.
    page.goto("about:blank")
    page.goto(target)
    expect(page).to_have_url(target)
    expect(page.locator("#bookmark-scope-check")).to_contain_text("저장된 조회 범위를 복원할 수 없습니다")
    expect(rows).to_have_count(0)
    page.locator("#bookmark-scope-check button").click()
    expect(rows).to_have_count(8)


def verify_observed_primary(page, view, store, now, targets):
    """Use real synthetic mutual membership, not a mock HTTP catalog."""
    prefix = (
        "Cluster Info Table", "------------------",
        "Type IPv4 Address Priority Connection-Type STATUS",
        "---- --------------- -------- --------------- ------",
    )
    frames = {}
    slots = tuple(targets)
    for group in (slots[:4], slots[4:6]):
        for source in group:
            entries = [f"self {targets[source]} 128 N/A CONNECTED (Member)"]
            entries.extend(f"peer {targets[peer]} 128 L2-Connected CONNECTED (Member)"
                           for peer in group if peer != source)
            parsed = group_membership("\n".join((*prefix, *entries)))
            frames[source] = {"readings": {MEMBERSHIP: SimpleNamespace(
                observed_at=now, status="success", data=parsed)}}
    rf = RFStore(store)
    west = tuple(slots[4:6])
    cohorts = ({"members": west, "observed_members": west, "active": 5, "conflicts": 0,
                "observed_at": now, "newest_at": now},)
    rf.ingest(targets=targets, instances={slot: slot+"-test" for slot in targets},
              frames=frames, snapshots=[], now=now, site="synthetic", cluster_client_cohorts=cohorts)
    group = next(row for row in rf.group_details() if set(row["member_slots"]) == set(slots[4:6]))
    chosen = "rf:"+group["group"]
    base = page.url.split("#", 1)[0]
    page.goto(base)
    expect(page.locator("#global-cluster-scope option", has_text="west (2대)")).to_have_count(1)
    page.locator("#nav [data-view=overview]").click()
    expect(page.locator("body")).to_have_attribute("data-screen", "overview")
    page.locator("#global-cluster-scope").select_option(chosen)
    expect(page.locator(".controller-card")).to_have_count(2)
    expect(page.locator("#cluster-resource-summary")).to_contain_text("WLC 2대")
    expect(page.locator("#cluster-resource-summary")).to_contain_text("CPU 미측정")
    expect(page.locator("#cluster-resource-summary")).to_contain_text("고유 단말 최대 5대")
    diagnostics = page.evaluate(
        """async id => {
          const response=await fetch("/api/observations/diagnostics?rf_group="+encodeURIComponent(id));
          if(!response.ok)throw Error("diagnostics "+response.status);
          return (await response.json()).controllers.map(row=>row.controller);
        }""", group["group"])
    assert set(diagnostics) == set(slots[4:6])
    from awqm.hang_store import HangStore
    hang = HangStore(store)
    def hang_row(slot, ident):
        return hang.record_observation(dict(
            ap_key=f"synthetic:02:00:00:00:01:{ident:02x}", owner_wlc_ip=targets[slot],
            cluster_group="synthetic", session_gen="1", run_id=f"synthetic-{ident}",
            source_cmd="association", radio_id="fixture-radio", observed_utc=now,
            observation_quality="OBSERVED", entry_reason="H03_CLIENT_ANOMALY", stage="WATCH",
            evidence={"before": 25, "after": 3},
        ))
    inside, outside = hang_row(slots[4], 1), hang_row(slots[0], 2)
    hang_results = page.evaluate("""async ({group,inside,outside})=>{
      const scope="scope_rf_group="+encodeURIComponent(group);
      const request=async (path,extra="")=>{
        const response=await fetch("/api/hang/"+path+"?"+scope+extra);
        return [response.status,await response.json()];
      };
      const [stat,list]=await request("incidents");
      const [ok,detail]=await request("detail","&id="+inside);
      const [masked,exported]=await request("export","&id="+inside);
      const [blocked]=await request("detail","&id="+outside);
      return [stat,list.rows?.map(row=>row.incident_id),ok,detail.owner_label,masked,exported.masked,blocked];
    }""", {"group":group["group"], "inside":inside, "outside":outside})
    assert hang_results == [200,[inside],200,slots[4],200,True,404], hang_results
    from tools.ui3_routes import open_secondary, expand_incident_tools
    open_secondary(page,"incidents")
    expand_incident_tools(page)
    page.locator('[data-inc-panel="hang"]').click()
    expect(page.locator("#incident-page")).to_contain_text("AP 사건 "+inside[:8])
    expect(page.locator("#incident-page")).not_to_contain_text(outside[:8])
    page.locator("#incident-page").get_by_role("button",name="근거 보기").click()
    page.locator("#incident-page details > summary").get_by_text("기술 근거", exact=True).click()
    expect(page.locator("#incident-page").get_by_role("button",name="마스킹한 근거 내려받기")).to_be_visible()
    expect(page.locator("#incident-page").get_by_role("button",name="기록 저장")).to_have_count(0)


    page.locator("#nav [data-view=observations]").click()
    open_all_ap(page)
    expect(page.locator("#global-cluster-scope")).to_have_value(chosen)
    expect(page.locator('table[data-column-schema="obs-ap"] tbody tr')).to_have_count(2)
    expect(page.locator("#obs-panel")).to_contain_text("west-only")
    page.reload()
    open_all_ap(page)
    expect(page.locator("#global-cluster-scope")).to_have_value(chosen)
    expect(page.locator('table[data-column-schema="obs-ap"] tbody tr')).to_have_count(2)
    clock = view.clock
    try:
        view.clock = lambda: now + MEMBERSHIP_MAX_AGE + 1
        page.reload()
        expect(page.locator("#global-cluster-scope")).to_have_value(chosen)
        expect(page.locator("#global-cluster-scope option:checked")).to_contain_text("갱신 대기")
        expect(page.locator("#obs-panel")).not_to_contain_text("west-only")
        expect(page.locator("#obs-panel")).not_to_contain_text("ap-WLC-2")
    finally:
        view.clock = clock
    # A verified membership closure is different from a stale observation.
    with store._db(rf.path) as db:
        db.execute("UPDATE rf_membership_v1 SET end_at=? WHERE group_id=?",
                   (now+1, group["group"]))
    try:
        view.clock = lambda: now+2
        page.reload()
        expect(page.locator("#global-cluster-scope")).to_have_value("all")
        expect(page.locator("#notice")).to_contain_text("소속이 종료")
    finally:
        view.clock = clock


def main():
    with TemporaryDirectory() as tmp, sync_playwright() as pw:
        root = Path(tmp)
        now = int(time())
        slots = [f"WLC-{i}" for i in range(1, 9)]
        hosts = [f"192.0.2.{i}" for i in range(1, 9)]
        groups = [{"id": key, "type": "cluster", "name": key,
                   "members": [{"controller": s, "role": ""} for s in members]}
                  for key, members in (("east", slots[:4]), ("west", slots[4:6]))]
        store = Store(root / "records", mode="diagnostic")
        rows = []
        for i, slot in enumerate(slots, 1):
            ap = f"site:02:00:00:00:00:{i:02x}"
            name = {1: "same", 5: "same", 6: "west-only", 7: "solo-only"}.get(i, "ap-" + slot)
            rows.append(Radio(ap+":0", ap, name, slot, "5GHz", 44, now,
                              35, 5, -96, 3, source="aos8-cli-unvalidated"))
        store.save_batch(rows)
        view = DiagnosticView(store, lambda: now, selected_controllers=slots)
        def radio_status(slot):
            stale = slot in {"WLC-3", "WLC-5", "WLC-6"}
            at = now - (600 if stale else 5)
            command = {"status":"success", "last_success_at":at, "last_success_generation":1,
                       "sample_interval":60, "scheduled_interval":60 if stale else 120}
            return {"pipeline":{"mode":"standard", "generation":1, "connected":True,
                                "commands":{"show ap radio-summary":command}},
                    "strict_fresh":not stale, "identified_count":1, "last_db_commit_at":at}
        view.publish({"radio_observation":{"controllers":{s:radio_status(s) for s in slots}},
                      "cluster": {"nodes": [
            {"controller": slot, "observed_at": now, "membership_affiliation":
             "standalone" if slot == slots[6] else "awaiting" if slot == slots[7] else "confirmed"}
            for slot in slots]}}, [(r.radio_id, now) for r in rows])
        with server(root / "desktop") as (url, token, devices), patch.object(
                devices.operations.diagnostics, "view", return_value=view):
            devices.dispatch({"action": "configure", "username": "fixture", "password": "fixture-local",
                              "remember": False, "hosts": hosts})
            devices.profiles.set_display_groups(groups, devices.profiles.display_groups()["revision"])
            with devices.profiles._database() as db:
                db.execute("INSERT INTO ssh_host_keys(host,port,fingerprint) VALUES(?,22,?)",
                           (hosts[1], "synthetic-key"))
            elapsed = [3600]*10 + [3599, 0]
            reports = [(i, "same" if i == 0 else "east-" + str(i), d) for i, d in enumerate(elapsed)]
            devices.monitor.down_inventory = lambda slot: {
                "WLC-1": (reports, now), "WLC-2": ([(0, "same", 0)], now), "WLC-4": None,
                "WLC-5": ([(99, "west-only", 7200)], now),
            }.get(slot, ([], now))
            devices.monitor.ap_area_loss_reports = lambda s: (("LAB-3F", 3, now-5),) if s == "WLC-1" else ()
            devices.monitor.ap_idle_reports = lambda s: (("IDLE-07", 86400),) if s == "WLC-1" else ()
            with pw.chromium.launch() as browser:
                page = browser.new_page(viewport={"width": 1200, "height": 850})
                page.goto(url + "#settings=" + token)
                with ap_failure_diagnostics(page, "observation-scope", False):
                    verify(page, service=False)
                    verify_private_scope(page, False)
            assert not devices.monitor.requests
        targets = tuple(SimpleNamespace(id=s, ip=h) for s, h in zip(slots, hosts))
        fixture = partial(handler_for, display_groups=index_groups(groups, set(slots)))
        with patch("tools.ui3_incident_rf_filters.handler_for", fixture), service_fixture(
                root / "service", view, service_targets=targets, interests=UserInterests(root/"interests.db"),
                wlc_note_proofs={"WLC-2":"synthetic-key"}) as (url, cert):
            with pw.chromium.launch(args=["--ignore-certificate-errors-spki-list=" + fixture_spki(cert)]) as browser:
                page = browser.new_page(viewport={"width": 1200, "height": 850})
                with ap_failure_diagnostics(page, "observation-scope", True):
                    login(page, url, "operator")
                    verify(page, service=True)
                    verify_private_scope(page, True)
                    verify_observed_primary(page, view, store, now, dict(zip(slots, hosts)))
        store.close()
        print("PASS Desktop and Service observation scope, strict intersection, history navigation, SSH=0")


if __name__ == "__main__":
    main()
