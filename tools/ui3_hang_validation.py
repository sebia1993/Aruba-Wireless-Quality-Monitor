"""Exercise operator actions and masked downloads through both loopback hosts."""
from contextlib import ExitStack, contextmanager
import argparse
from ipaddress import IPv4Network
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event, Thread
import time
from urllib.parse import urlsplit
from types import SimpleNamespace

from playwright.sync_api import TimeoutError, expect, sync_playwright

from awqm.audit import AuditLog
from tools.fixtures.https.auth import Auth
from tools.fixtures.https.diagnostic_web import RestrictedTLS, handler_for
from awqm.service_config import HangPolicy, set_hang_pilot
from tools.fixtures.https.web_config import WebConfig, cert_expiry, tls_context
from tools.browser_device_validation import server as desktop_server
from tools.browser_validation import PASSWORD, ROLES, certificate, fixture, fixture_spki, login
from tools.ui3_routes import open_secondary, expand_incident_tools


def populate(root):
    view = fixture(root)
    set_hang_pilot(root, True)
    view.store.hang.record_observation(dict(
        ap_key="fixture:02:00:00:00:00:01", owner_wlc_ip="192.0.2.2",
        observation_quality="OBSERVED", entry_reason="H03_CLIENT_ANOMALY", stage="WATCH",
        source_cmd="association", run_id="synthetic-hang-1", observed_utc=int(time.time()),
        snapshot={"packet_stall_quality":"UNKNOWN"},
        evidence={"baseline":10,"client_count":2,"client_ip":"192.0.2.77",
                  "username":"fixture-local-user","raw":"fixture-local-capture"},
    ))
    return view


@contextmanager
def service_server(root, view, *, service_targets=()):
    audit = AuditLog(root / "browser-audit.db")
    auth = Auth(ROLES, lambda u, p: p == PASSWORD, audit_sink=audit.auth_event)
    cert, key = certificate(root)
    cfg = SimpleNamespace(**vars(WebConfig("127.0.0.1","127.0.0.1:0",0,
        (IPv4Network("127.0.0.1/32"),), "fixture", cert, key, ROLES, cert_expiry(cert,"127.0.0.1"))))
    service = SimpleNamespace(root=root, hang_detection=HangPolicy(), targets=service_targets)
    stop = Event()
    with RestrictedTLS(cfg, handler_for(view,auth,audit,cfg,stop=stop,service_config=service,
                                       service_targets=service_targets),
                       tls_context(cert,key)) as http:
        cfg.authority = "127.0.0.1:" + str(http.server_port)
        thread = Thread(target=http.serve_forever, daemon=True)
        thread.start()
        try:
            yield "https://" + cfg.authority, fixture_spki(cert)
        finally:
            stop.set()
            http.shutdown()
            thread.join()


def open_joined_tray_case(page, devices, base, token, incident):
    """Production balloon callback and window route, real browser and HTTP app.

    The shell balloon and shell browser spawn are isolated test adapters.
    The tray entry is intentionally read-only; operator edits subsequently
    use the authorized Settings session on the very same local incident.
    """
    import sys
    from unittest.mock import Mock, patch
    from awqm.desktop_app import DesktopWindow

    opened = Event()
    destinations = []

    def browser_open(url):
        destinations.append(url)
        opened.set()
        return True

    local_url = base + "#settings=" + token
    window = object.__new__(DesktopWindow)
    window.dashboard = SimpleNamespace(devices=devices,
                                       browser_url=lambda url, **_: url)
    window.browser = SimpleNamespace(open=browser_open, closed=Event())
    window.url = local_url
    window.hwnd = 0  # No host window posts.
    window.live = window._first_controller = False
    window._browser_pending = window._shutting_down = False
    window.refresh = Mock()
    window.tray_icon = Mock(registered=True)
    window.tray_icon.show_alert.return_value = True
    now = int(time.time())
    modules = {} if sys.platform == "win32" else {
        "pywintypes": SimpleNamespace(error=OSError),
        "win32gui": SimpleNamespace(IsWindow=lambda hwnd: False),
    }
    with patch.dict(sys.modules, modules):
        window.show_alert(dict(kind="hang_suspect", masked_tray=True, incident_id=incident,
            observed_at=now, expires_at=now+60, symptom_type="data_stall"))
        window._open_balloon_deep_link()
        assert opened.wait(5), "tray route did not reach browser launch adapter"
    assert destinations == [local_url + "&hang_incident=" + incident], "tray selected wrong case"
    from urllib.parse import parse_qs, urlsplit

    def case_request(response):
        if not response.url.endswith("/api/desktop/analysis"):
            return False
        try:
            source = urlsplit(response.request.post_data_json["source"])
        except (KeyError, TypeError):
            return False
        return source.path == "/api/hang/detail" and parse_qs(source.query).get("id")==[incident]

    with page.expect_response(case_request) as pending:
        page.goto(destinations[0])
    assert pending.value.ok
    quick = page.get_by_role("region", name="AP 상태 요약")
    expect(quick).to_contain_text("서비스 영향 미확인")
    expect(page.get_by_role("button", name="기록 저장", exact=True)).to_have_count(0)
    # A fragment-only goto returns while the previous, read-only tray document
    # still owns its visible quality navigation. The real hashchange handler
    # reloads to admit the ordinary Settings session. Wait for that document,
    # not an old incident button, before the operator chooses the next screen.
    previous_document = page.evaluate("performance.timeOrigin")
    with page.expect_event("domcontentloaded"):
        page.goto(local_url)
    assert page.evaluate("performance.timeOrigin") != previous_document
    expect(page.locator('#nav [data-view="observations"]')).to_be_enabled()


def save_first_report(page, panel, store):
    """Capture bounded failure-only milestones; never print request data."""
    observed = []
    responses = []
    allowed = {"/api/hang/action": "write", "/api/hang/detail": "readback"}

    def receipt(response):
        try:
            req = response.request
            path = urlsplit(req.url).path
            if path == "/api/desktop/analysis":
                path = urlsplit(req.post_data_json.get("source", "")).path
            kind = allowed.get(path)
            if kind and len(observed) < 12:
                observed.append({"stage":kind, "http_status":response.status})
                responses.append((kind,response))
        except (AttributeError, TypeError, ValueError):
            pass

    page.on("response", receipt)
    try:
        panel.get_by_role("button", name="기록 저장", exact=True).click()
        expect(panel).to_contain_text("연결 후 통신 불가")
        # The form selector already contains the label: require a saved row.
        expect(panel.get_by_role("cell", name="연결 후 통신 불가", exact=True)).to_have_count(1)
        from urllib.parse import parse_qs
        writes=[r for kind,r in responses if kind=="write"]
        reads=[r for kind,r in responses if kind=="readback"]
        assert len(writes)==len(reads)==1 and writes[0].status==reads[0].status==200
        req=writes[0].request
        fields=(req.post_data_json["fields"] if urlsplit(req.url).path=="/api/desktop/analysis" else
                {k:v[0] for k,v in parse_qs(req.post_data or "").items()})
        header=writes[0].json();detail=reads[0].json();stored=store.hang.detail(header["incident_id"])
        assert header["current_revision"]==detail["current_revision"]==stored["current_revision"]==2
        assert header["incident_id"]==detail["incident_id"]==stored["incident_id"]
        assert len(stored["actions"])==1 and stored["actions"][0]["request_id"]==fields["request_id"]
        assert stored["actions"][0]["action_type"]=="REPORT" and len(detail["actions"])==1
        print("STAB08_REPORT "+json.dumps({"write":200,"readback":200,"revision":2,"same_request_incident":True,"db_actions":1,"ui_rows":1}),flush=True)
    except (AssertionError, TimeoutError):
        rows = store.hang.list_incidents()
        detail = {"source":"synthetic", "step":"first_report",
                  "observed_http":observed,
                  "revision":rows[0].get("current_revision") if len(rows)==1 else None,
                  "incident_count":len(rows),
                  "detail_present":bool(panel.count()),
                  "form_present":bool(panel.get_by_role("button",name="기록 저장",exact=True).count())}
        print("HANG_FIRST_REPORT_FAILURE " + json.dumps(detail), flush=True)
        raise
    finally:
        page.remove_listener("response", receipt)


def observed_impact(page, panel, store):
    """Correlate real impact POST, durable request, detail read and existing row gate."""
    from urllib.parse import parse_qs, urlencode
    from uuid import uuid4
    seen=[]
    def route(response):
        req=response.request; path=urlsplit(req.url).path
        if path=="/api/desktop/analysis":
            data=req.post_data_json; path=urlsplit(data.get("source", "")).path
            fields=data.get("fields",{})
        else:fields={k:v[0] for k,v in parse_qs(req.post_data or "").items()}
        if path in ("/api/hang/action","/api/hang/detail"):
            seen.append((path,response,fields))
    page.on("response",route)
    action_row=panel.get_by_role("row").filter(has=page.get_by_role("cell",name="영향 확인",exact=True)).filter(has_text="연결 후 통신 불가")
    def evidence():
        rows=store.hang.list_incidents(); item=store.hang.detail(rows[0]["incident_id"]) if len(rows)==1 else {}
        writes=[(response,fields) for path,response,fields in seen if path=="/api/hang/action"]
        details=[response for path,response,_ in seen if path=="/api/hang/detail"]
        result={"http_write":[r.status for r,_ in writes],"http_detail":[r.status for r in details],
                "db_revision":item.get("current_revision"),"ui_rows":action_row.count(),
                "db_actions":[[a["action_type"],a["revision"]] for a in sorted(item.get("actions",[]),key=lambda a:a["revision"])]}
        if writes:
            r,fields=writes[-1]
            result["same_request"]=any(a["request_id"]==fields.get("request_id") and a["incident_id"]==fields.get("incident_id") for a in item.get("actions",[]))
            if r.ok:
                body=r.json();result["write_revision"]=body.get("current_revision");result["same_incident"]=body.get("incident_id")==item.get("incident_id")
        if details and details[-1].ok:
            body=details[-1].json();result["detail_revision"]=body.get("current_revision");result["detail_impact_rows"]=sum(a.get("action_type")=="CONFIRM_IMPACT" and a.get("symptom_type")=="DATA_STALL" for a in body.get("actions",[]))
        return result,writes
    try:
        panel.get_by_role("button",name="기록 저장",exact=True).click()
        expect(action_row).to_have_count(1)
        result,writes=evidence()
        assert result=={"http_write":[200],"http_detail":[200],"db_revision":3,"ui_rows":1,"db_actions":[["REPORT",2],["CONFIRM_IMPACT",3]],"same_request":True,"write_revision":3,"same_incident":True,"detail_revision":3,"detail_impact_rows":1},result
        request= writes[0][0].request
        header={k:v for k,v in request.all_headers().items() if k in ("content-type","origin","x-awqm-settings","x-awqm-view","sec-fetch-site")}
        # Replay original exact request and a new request from the same old revision.
        # Use a separate real tab with the same authenticated browser context.
        other=page.context.new_page()
        try:
            other.goto(page.url)
            original=request.post_data
            if urlsplit(request.url).path=="/api/desktop/analysis":
                body=json.loads(original);body["fields"]["request_id"]=str(uuid4());stale=json.dumps(body)
            else:
                body={k:v[0] for k,v in parse_qs(original).items()};body["request_id"]=str(uuid4());stale=urlencode(body)
            def post(body):
                # Browser trusted fixture certificate, its own Origin and cookie.
                return other.evaluate("""async ({url,headers,body}) => (await fetch(url,{method:'POST',headers,body})).status""",
                    {"url":request.url,"headers":{k:v for k,v in header.items() if k not in ("origin","sec-fetch-site")},"body":body})
            replay, conflict=post(original),post(stale)
            assert (replay,conflict)==(200,409),(replay,conflict)
            item=store.hang.detail(store.hang.list_incidents()[0]["incident_id"])
            assert item["current_revision"]==3 and len(item["actions"])==2
            result.update(replay_status=200,stale_status=409,db_revision_after_replay=3,db_action_count=2)
        finally:other.close()
        print("STAB08_IMPACT " + json.dumps(result),flush=True)
    except BaseException:
        try:print("STAB08_IMPACT_FAILURE " + json.dumps(evidence()[0]),flush=True)
        except Exception:pass
        raise
    finally:page.remove_listener("response",route)


def exercise(page, store):
    open_secondary(page, "incidents")
    expand_incident_tools(page)
    page.locator("[data-inc-panel=hang]").click()
    page.get_by_role("button", name="근거 보기", exact=True).click()
    panel = page.locator("#incidents-hub .obs-detail-section")
    quick = panel.get_by_role("region", name="AP 상태 요약")
    expect(quick).to_be_visible()
    expect(quick).to_contain_text("서비스 영향 미확인")
    expect(quick).to_contain_text("최근 관측")
    expect(quick).to_contain_text("판단할 자료 부족")
    expect(quick).to_contain_text("수집 상태")
    evidence = panel.locator("details").filter(has=page.locator("summary", has_text="기술 근거"))
    expect(evidence.locator(":scope > summary")).to_be_visible()
    assert not evidence.evaluate("node => node.open")
    evidence.locator(":scope > summary").press("Enter")
    expect(evidence.get_by_text("단말 동시 정체", exact=True)).to_be_visible()
    expect(evidence).to_contain_text("기준선 10")
    record = panel.locator("details.field-record")
    expect(record.get_by_text("현장 기록", exact=True)).to_be_visible()
    def open_record():
        assert not record.evaluate("node => node.open")
        record.locator(":scope > summary").press("Enter")
    open_record()
    panel.get_by_role("combobox", name="증상", exact=True).select_option("DATA_STALL")
    panel.get_by_label("실제 접수 시각", exact=False).fill("2025-01-02T12:34:00")
    save_first_report(page, panel, store)
    item = store.hang.list_incidents()[0]
    assert item["first_report_utc"] == 1735788840, item["first_report_utc"]
    assert item["first_registered_utc"] > item["first_report_utc"]
    assert item["current_revision"] == 2

    timeline = panel.get_by_role("region", name="사건 진행 이력")
    expect(timeline).to_contain_text("최초 징후")
    for action, action_label, revision in (("CONFIRM_IMPACT", "영향 확인", 3),
                                           ("MITIGATION", "현장 조치", 4),
                                           ("RETEST", "재시험", 7)):
        open_record()
        if action == "RETEST":
            store.hang.record_observation(dict(
                ap_key="fixture:02:00:00:00:00:01", owner_wlc_ip="192.0.2.2",
                observation_quality="OBSERVED",stage="RECOVERED",close_reason="RECOVERED_OBSERVED",
                source_cmd="association",run_id="synthetic-recovered",observed_utc=int(time.time())))
            panel.get_by_role("combobox", name="기록 종류", exact=True).select_option("RETEST")
            panel.get_by_role("combobox", name="증상", exact=True).select_option("DATA_STALL")
            panel.get_by_role("combobox", name="재시험 대상", exact=True).select_option("true")
            panel.get_by_role("combobox", name="재시험 결과", exact=True).select_option("FAILURE")
            panel.get_by_role("button", name="기록 저장", exact=True).click()
            expect(panel.get_by_role("status").filter(has_text="다른 근거가 추가됐습니다")).to_be_visible()
            # Reopen the precise case after the real revision-conflict guard.
            page.get_by_role("button",name="근거 보기",exact=True).click()
            expect(timeline).to_contain_text("관측상 회복")
            expect(timeline).not_to_contain_text("서비스 복구 확인")
            open_record()
            panel.get_by_role("combobox",name="기록 종류",exact=True).select_option("RETEST")
            panel.get_by_role("combobox",name="증상",exact=True).select_option("DATA_STALL")
            panel.get_by_role("combobox",name="재시험 대상",exact=True).select_option("true")
            panel.get_by_role("combobox",name="재시험 결과",exact=True).select_option("FAILURE")
            panel.get_by_role("button",name="기록 저장",exact=True).click()
            expect(timeline).to_contain_text("원래 AP 재시험 실패")
            expect(timeline).not_to_contain_text("서비스 복구 확인")
            open_record()
            interim=store.hang.list_incidents()[0]
            assert interim["current_revision"]==6 and interim["service_recovered_utc"] is None
            assert interim["closed_utc"] is None
        panel.get_by_role("combobox", name="기록 종류", exact=True).select_option(action)
        panel.get_by_role("combobox", name="증상", exact=True).select_option("DATA_STALL")
        if action == "MITIGATION":
            panel.get_by_label("현장 메모", exact=True).fill("fixture-private-field-note")
        if action == "RETEST":
            panel.get_by_role("combobox", name="재시험 대상", exact=True).select_option("true")
            panel.get_by_role("combobox", name="재시험 결과", exact=True).select_option("SUCCESS")
        if action=="CONFIRM_IMPACT":
            observed_impact(page,panel,store)
        else:
            panel.get_by_role("button", name="기록 저장", exact=True).click()
        action_row = panel.get_by_role("row").filter(has=page.get_by_role("cell", name=action_label, exact=True))
        expect(action_row.filter(has_text="연결 후 통신 불가")).to_have_count(2 if action=="RETEST" else 1)
        item = store.hang.list_incidents()[0]
        assert item["current_revision"] == revision and item["first_report_utc"] == 1735788840
        if action == "RETEST":
            label, impact = "서비스 복구 확인", "RECOVERY_CONFIRMED"
            assert item["service_recovered_utc"] is not None and item["recovered_utc"] is not None
            expect(timeline).to_contain_text("원래 AP 재시험 성공")
            expect(timeline).to_contain_text("서비스 복구 확인")
            labels=timeline.locator("li strong").all_text_contents()
            assert labels.index("관측상 회복")<labels.index("원래 AP 재시험 실패")<labels.index("원래 AP 재시험 성공")
        else:
            label, impact = "서비스 영향 확인", "IMPACT_CONFIRMED"
        impact_row = panel.get_by_role("row").filter(has=page.get_by_role("cell",name="서비스 영향",exact=True))
        expect(quick).to_contain_text(label)
        if not evidence.evaluate("node => node.open"):
            evidence.locator(":scope > summary").press("Enter")
        expect(impact_row.get_by_role("cell", name=label, exact=True)).to_be_visible()
        assert item["service_impact"] == impact

    if not evidence.evaluate("node => node.open"):
        evidence.locator(":scope > summary").press("Enter")
    with page.expect_download() as saved:
        panel.get_by_role("button", name="마스킹한 근거 내려받기", exact=True).click()
    download = saved.value
    assert download.suggested_filename == "AWQM-AP-incident.json" and download.failure() is None, (download.suggested_filename, download.failure())
    serialized = Path(download.path()).read_text(encoding="utf8")
    exported = json.loads(serialized)
    assert exported["masked"] is True and exported["current_revision"] == 7
    assert exported["events"][0]["evidence"] == {"baseline":10, "client_count":2}
    assert [row["action_type"] for row in exported["actions"]] == ["REPORT","CONFIRM_IMPACT","MITIGATION","RETEST","RETEST"]
    retest = exported["actions"][-1]
    assert retest["original_ap"] and retest["retest_result"] == "SUCCESS"
    for private in ("192.0.2.77","192.0.2.2","02:00:00:00:00:01","fixture-local-user",
                    "fixture-local-capture","fixture-private-field-note"):
        assert private not in serialized
    return {"report_revision":2, "revision":7, "masked_download":"pass", "source":"synthetic", "result":"pass"}


def passive_review_fixture(root,view):
    """Persist real normalized H1 evidence and H4 scoped hold reasons (no transport)."""
    from unittest.mock import Mock,patch
    from awqm.hang_optional import FailureEvidence,FailureRow,FailureTable,OptionalRuntime
    from awqm.hang_site_failure import CHECKS,MANIFEST,SiteFailureAdapter,set_node_opt_in
    from awqm.hang_observations import AP
    owner="192.0.2.2";fingerprint="SHA256:"+"A"*43
    approved="fixture:02:00:00:00:00:10";unapproved="fixture:02:00:00:00:00:20"
    now=int(time.time())
    policy=HangPolicy(enabled=True,allow_bulk_assoc_failure=True,allow_targeted_detail=True)
    manifest=dict(owner=owner,fingerprint=fingerprint,account="fixture_reader",model="fixture",build="8.0.0.1",
        approved_target_aps=[approved],scope="synthetic-scope",revision="review-1",
        approved_utc=now-60,expires_utc=now+3600,checks=dict.fromkeys(CHECKS,True),physical_aps_compared=2,
        bulk_syntax="show ap debug association-failure",targeted_syntax="show ap debug association-failure",
        mac_syntax=False,quoted_names=False,idle_recurrence=False,count_recurrence=False,
        title="Synthetic failures",footer_label="Synthetic rows:",columns=dict(ap_name="AP",bssid="BSS",
        client_mac="Client",reason="Reason",ssid="SSID"),reasons={"Synthetic timeout":"AP_TIMEOUT"})
    (root/"config").mkdir(exist_ok=True)
    (root/MANIFEST).write_text(json.dumps({"version":2,"nodes":[manifest]}),encoding="utf8")
    set_node_opt_in(root,owner,bulk=True,targeted=True)
    adapter=SiteFailureAdapter(root,view.store,"fixture",{"WLC-1":owner},lambda:policy)
    runtime=OptionalRuntime(adapter,lambda:policy)
    transport=Mock()
    worker=SimpleNamespace(controller="WLC-1",instance_id="fixture",generation=3,session=transport,wall=lambda:now)
    aps={approved:AP(members=frozenset({("0","02:00:00:00:00:11")}),name="FIXTURE-APPROVED"),
         unapproved:AP(members=frozenset({("0","02:00:00:00:00:21")}),name="FIXTURE-UNAPPROVED")}
    proof=(owner,fingerprint)
    with patch("awqm.hang_site_failure.confirmed_md",return_value=proof), \
         patch.object(adapter,"verified_build",return_value=manifest["build"]),patch.object(adapter,"_bss",return_value=aps):
        reasons={ap:runtime.passive_hold_reason(worker,proof,ap) for ap in aps}
        assert reasons=={approved:None,unapproved:"TARGET_AP_APPROVAL_REQUIRED"},reasons
        decoder=FailureEvidence(lambda *_:False,lambda *_:None)
        approval=adapter.approval(owner)
        def sample(at,rows):
            data=FailureTable(owner,"fixture:3",approval.scope,str(at),at,2,100,len(rows),tuple(rows))
            current={(r.ap,r.radio,r.bssid):True for r in rows}
            return decoder.ingest(approval,policy,proof,manifest["build"],data,current,set(aps))
        assert not sample(now-10,[])
        rows=[FailureRow(ap,"0",f"fixture-private-bssid-{i}",f"fixture-private-client-{i}","fixture-private-ssid",
            "AP_TIMEOUT",stable_id=f"fixture-private-event-{i}") for ap,count in ((approved,65),(unapproved,2)) for i in range(count)]
        events=sample(now,rows)
        assert len(events)==2
        for e in events:
            ap=e["ap_key"]
            e["snapshot"]={**e.get("snapshot",{}),"ap_name":aps[ap].name,"investigation_wait_reason":reasons[ap]}
        ids=view.store.hang.record_observations(events)
        transport.run_response.assert_not_called()
    return {e["ap_key"]:(identifier,reasons[e["ap_key"]],e["evidence"]) for e,identifier in zip(events,ids)}


def verify_passive_evidence(page,records,*,desktop_url=None,token=None,require_download=True):
    """Use the real Hang panel/GET/export rather than a DOM or API stub."""
    from urllib.parse import parse_qs,urlsplit
    for ap,(identifier,reason,expected) in records.items():
        if desktop_url:
            page.goto(desktop_url+"#settings="+token+"&hang_incident="+identifier)
        else:
            # Reopen the actual list so each case is separately selected.
            open_secondary(page,"incidents")
            expand_incident_tools(page)
            page.locator("[data-inc-panel=hang]").click()
            row=page.get_by_role("row").filter(has_text="AP 사건 "+identifier[:8])
            row.get_by_role("button",name="근거 보기",exact=True).click()
        panel=page.locator("#incidents-hub .obs-detail-section")
        expect(panel.get_by_role("region",name="AP 상태 요약")).to_be_visible()
        technical=panel.locator("details").filter(has=page.locator("summary",has_text="기술 근거"))
        technical.locator(":scope > summary").press("Enter")
        expect(technical).to_contain_text("해당 AP의 별도 조회 승인 없음" if reason else "기록 없음")
        if expected.get("attachment_counts_incomplete"):
            expect(technical).to_contain_text("실패 관측 BSSID 수 65")
            expect(technical).to_contain_text("실패 관측 고유 단말 65")
            expect(technical).to_contain_text("BSSID별 근거 상한 초과 · 상세 일부 미제공")
            expect(technical).not_to_contain_text("이 관측의 BSSID별(익명)")
        else:
            expect(technical).to_contain_text("이 관측의 BSSID별(익명)")
            expect(technical).not_to_contain_text("BSSID별 근거 상한 초과")
        def exported(response):
            if desktop_url:
                if not response.url.endswith("/api/desktop/analysis"):return False
                try:requested=urlsplit(response.request.post_data_json["source"])
                except (KeyError,TypeError):return False
            else:
                requested=urlsplit(response.url)
            return requested.path=="/api/hang/export" and parse_qs(requested.query).get("id")==[identifier]
        with page.expect_response(exported) as result, page.expect_download() as received:
            technical.get_by_role("button",name="마스킹한 근거 내려받기",exact=True).click()
        assert result.value.status==200
        body=result.value.json()
        raw=json.dumps(body,ensure_ascii=False)
        if require_download:
            assert received.value.failure() is None,received.value.failure()
            assert json.loads(Path(received.value.path()).read_text("utf8"))==body
        assert body["masked"] is True
        event=body["events"][0]["evidence"]
        for k,v in expected.items():
            if k in ("distinct_clients","observed_bssid_count","attachment_counts","attachment_counts_incomplete"):
                assert event[k]==v,(k,event.get(k))
        if expected.get("attachment_counts_incomplete"):assert "attachment_counts" not in event
        for secret in ("fixture-private-bssid","fixture-private-client","fixture-private-ssid","fixture-private-event",ap):
            assert secret not in raw
    return {"mixed_scope":True,"bssid_overflow":True,"masked_export":True,"masked_download":require_download}


def run():
    with ExitStack() as resources:
        root = Path(resources.enter_context(TemporaryDirectory()))
        pw = resources.enter_context(sync_playwright())
        local = root / "desktop"
        local.mkdir()
        view = populate(local)
        resources.callback(view.store.close)
        base, token, devices = resources.enter_context(desktop_server(local))
        devices.operations.diagnostics._view = view
        remote = root / "service"
        remote.mkdir()
        service_view = populate(remote)
        resources.callback(service_view.store.close)
        url, key = resources.enter_context(service_server(remote, service_view))
        import os
        browser = pw.chromium.launch(executable_path=os.environ.get("AWQM_TEST_CHROMIUM"),
                                     args=["--ignore-certificate-errors-spki-list=" + key])
        resources.callback(browser.close)
        context=browser.new_context()
        resources.callback(context.close)
        page = context.new_page()
        errors = []
        page.on("pageerror",lambda err:errors.append(type(err).__name__))
        selected = view.store.hang.list_incidents()[0]["incident_id"]
        open_joined_tray_case(page, devices, base, token, selected)
        desktop_result = exercise(page, view.store)
        verified_case = view.store.hang.detail(selected)
        assert verified_case["service_impact"] == "RECOVERY_CONFIRMED"
        desktop_result["same_incident_tray_to_retest"] = True
        desktop_result["native_shell_balloon_and_spawn"] = "test_adapters"
        assert not devices.monitor.requests
        page.close()
        # A new profile opened by the tray sees only the selected incident.
        tray_page = browser.new_page(forced_colors="active")
        tray_page.on("pageerror",lambda err:errors.append(type(err).__name__))
        selected = view.store.hang.list_incidents()[0]["incident_id"]
        tray_page.goto(base + "#settings=" + token + "&hang_incident=" + selected)
        opened = tray_page.get_by_role("region", name="AP 상태 요약")
        expect(opened).to_contain_text("서비스 복구 확인")
        expect(tray_page.get_by_role("button", name="기록 저장", exact=True)).to_have_count(0)
        assert not devices.monitor.requests
        tray_page.close()
        service_context=browser.new_context()
        resources.callback(service_context.close)
        page = service_context.new_page()
        page.on("pageerror",lambda err:errors.append(type(err).__name__))
        login(page,url,"operator")
        # The navigation markup is visible before the dashboard binds its handlers.
        expect(page.locator("body")).to_have_attribute("data-screen", "overview")
        service_result = exercise(page,service_view.store)
        desktop_review=passive_review_fixture(local,view)
        service_review=passive_review_fixture(remote,service_view)
        desk=browser.new_page()
        desk.on("pageerror",lambda err:errors.append(type(err).__name__))
        desk_result=verify_passive_evidence(desk,desktop_review,desktop_url=base,token=token)
        remote_result=verify_passive_evidence(page,service_review)
        assert not errors, errors
        assert not devices.monitor.requests
        return {"desktop":desktop_result,"authenticated_service":service_result,"desktop_ssh":0,
                "passive_review_desktop":desk_result,"passive_review_service":remote_result}


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    evidence = json.dumps(run(), ensure_ascii=False)
    if args.output:
        args.output.write_text(evidence + "\n", encoding="utf-8")
    print(evidence)
