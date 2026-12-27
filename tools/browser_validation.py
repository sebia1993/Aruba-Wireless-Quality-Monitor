"""Actual headless Chromium UI test against isolated loopback diagnostic HTTPS.

Run only in the separate browser-test environment. Browser dependencies are
not shipped in AWQM. All identities, measurements and certificates invented.
"""
from tools.ui3_routes import expand_observation_backup, open_service_control, open_ap_mode, open_interest, expand_ap_secondary
from tools.ui3_routes import expand_advanced_settings, expand_incident_tools, open_display_options, open_secondary, open_settings_category
import argparse
import base64
import csv
import hashlib
import io
import json
import os
import ssl
import tempfile
import threading
import time
from datetime import datetime, timedelta, timezone
from http.client import HTTPSConnection
from ipaddress import IPv4Network
from pathlib import Path
from dataclasses import replace
from types import SimpleNamespace
from urllib.parse import parse_qs, urlsplit, urljoin
from cryptography import x509
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat

from playwright.sync_api import sync_playwright, expect
from awqm import __version__
from awqm.audit import AuditLog
from awqm.aos8 import ControllerSnapshot
from tools.fixtures.https.auth import Auth
from awqm.diagnostic_view import DiagnosticView
from tools.fixtures.https.diagnostic_web import RestrictedTLS, handler_for
from tools.https_validation import certificate
from awqm.maintenance import write_json
from awqm.model import Radio
from awqm.quality_ledger import QualityLedger
from awqm.user_interests import UserInterests
from awqm.storage import Store
from awqm.selected_history import SelectedHistory, Receipt, PORT, STATS, RF, ARM
from tools.fixtures.https.web_config import WebConfig, cert_expiry, tls_context

PASSWORD="synthetic-browser-only"
ROLES={"fixture-operator":"operator","fixture-admin":"admin"}


def require(condition,message):
    if not condition:
        raise RuntimeError(message)


def fixture_spki(cert):
    # Chromium's download path may not honor a page-level TLS exception.
    # Scope the exception to this ephemeral fixture key, never all hosts.
    key=x509.load_pem_x509_certificate(cert.read_bytes()).public_key()
    der=key.public_bytes(Encoding.DER,PublicFormat.SubjectPublicKeyInfo)
    return base64.b64encode(hashlib.sha256(der).digest()).decode("ascii")


def verified_get(context,url,path,cert):
    """Independent HTTPS response check using the exact fixture trust anchor."""
    u=urlsplit(urljoin(url,path))
    require(u.scheme=="https" and u.netloc==urlsplit(url).netloc,
            "fixture request escaped the approved authority")
    cookies=context.cookies(url)
    headers={"Cookie":"; ".join(c["name"]+"="+c["value"] for c in cookies)}
    trust=ssl.create_default_context(cafile=str(cert))
    connection=HTTPSConnection(u.hostname,u.port,context=trust,timeout=5)
    try:
        connection.request("GET",u.path+("?"+u.query if u.query else ""),headers=headers)
        response=connection.getresponse()
        data=response.read(2*1024*1024+1)
        require(len(data)<=2*1024*1024,"unexpected fixture response size")
        return response.status,dict(response.getheaders()),data
    finally:
        connection.close()


def validate_csv(data):
    require(b"browser-fixture-" not in data,"raw Radio identity leaked to export")
    rows=list(csv.DictReader(io.StringIO(data.decode("utf-8-sig"))))
    require(len(rows)==1 and rows[0]["mode"]=="diagnostic" and
            rows[0]["ap_name"]=="DEMO-BROWSER-0001" and rows[0]["source"]=="aos8-cli-unvalidated",
            "downloaded CSV row or provenance mismatch")
    require(rows[0]["record_type"]=="observation" and rows[0]["returned_rows"]=="1"
            and rows[0]["returned_observed_samples"]=="1" and rows[0]["returned_valid_samples"]==""
            and rows[0]["coverage_scope"]=="returned_rows_only" and rows[0]["service_impact"]=="unverified",
            "downloaded CSV coverage mismatch")


def fixture(root):
    now=int(time.time())
    store=Store(root/"data",mode="diagnostic")
    rows=[]
    for n in range(1,103):
        ident=f"browser-fixture-{n:04d}"
        # Two Radio observations of one physical AP (rename between observations).
        # Keep list size, individual names and existing history fixtures unchanged.
        ap="fixture:02:00:00:00:00:01" if n in (1,2) else ident
        rid=ap+":"+str(n-1) if n in (1,2) else ident
        rows.append(Radio(rid,ap,f"DEMO-BROWSER-{n:04d}","WLC-1","5GHz",44,
                          now,40,5,-94,2,source="aos8-cli-unvalidated",epoch="fixture-1"))
    ledger=QualityLedger(store)
    # Earlier policy-resolved episode on the same private Radio/context;
    # distinct fixture display alias avoids duplicate current-name buttons.
    for offset in (-1080,-900,-720,-540,-360,-180):
        old=replace(rows[-1],ap_name="FIXTURE-PRIOR-RF",observed_at=now+offset,
                    utilization=85 if offset<=-720 else 20)
        store.save(old)
        old_snap=ControllerSnapshot(old.controller,old.observed_at,[],[],[],field_tag="fixture",
                            field_until=now+3600,field_connection="fixture",field_profile="safe")
        ledger.evaluate([old],[old_snap],old.observed_at,{old.radio_id:old.observed_at})
    store.save_batch(rows)
    risk=replace(rows[-1],utilization=85,observed_at=now+1)
    store.save(risk)
    rows[-1]=risk
    snap=ControllerSnapshot(risk.controller,risk.observed_at,[],[],[],field_tag="fixture",
                            field_until=now+3600,field_connection="fixture",field_profile="safe")
    quality=ledger.evaluate([risk],[snap],now+1,{risk.radio_id:risk.observed_at})
    archive=SelectedHistory(store)
    for n in range(21):
        payload={"schema":1,"controller":"WLC-1","command":PORT,"received_at":now,
                 "source":"selected-cli-unvalidated","ap_binding":"a"*64,
                 "measurement_start":None,"measurement_end":None,"counter_epoch":None,
                 "connection":"PRIVATE-HISTORY-CONNECTION","observation":{
                     "ap_name":"PRIVATE-HISTORY-AP","received_at":now,"field_validated":False,
                     "sample_time_verified":False,"row_count_verified":False,
                     "physical_uplink_verified":False,"ports":[
                         {"port":0,"admin":"enabled","oper":"up","speed_mbps":2500,
                          "duplex":"full","tx_packets":"0","tx_bytes":"18446744073709551615",
                          "rx_packets":None,"rx_bytes":"300","stp":"PRIVATE-HISTORY-STP",
                           "counter_boundary_hint":"reported_decrease"}]
                     + ([{"port":1,"admin":"disabled","oper":"down","speed_mbps":None,
                          "duplex":None,"tx_packets":None,"tx_bytes":None,
                          "rx_packets":"0","rx_bytes":None}] if n==20 else [])}}
        archive.save(Receipt(f"{n+1:032x}","WLC-1",PORT,now,json.dumps(payload)))
    stats_payload={"schema":1,"controller":"WLC-1","command":STATS,"received_at":now,
                   "source":"selected-cli-unvalidated","ap_binding":"b"*64,
                   "measurement_start":None,"measurement_end":None,"counter_epoch":None,
                   "observation":{"ap_name":"PRIVATE-HISTORY-RADIO","received_at":now,
                       "field_validated":False,"sample_time_verified":False,"requested_radio":1,
                       "observed_field_count":5,"ignored_row_count":0,
                       "counter_boundary_hint":"reported_decrease",
                       "counters":{"radio_resets":"18446744073709551615","tx_timeouts":None,
                                   "rx_crc_errors":"0","private":"PRIVATE-HISTORY-VALUE"},
                       "radio_percentages":{"channel_busy_1s_percent":50,
                                            "channel_busy_4s_percent":42.5,
                                            "channel_busy_64s_percent":0}}}
    archive.save(Receipt(f"{22:032x}","WLC-1",STATS,now,json.dumps(stats_payload)))
    rf_payload={"schema":1,"controller":"WLC-1","command":RF,"received_at":now,
                "source":"selected-cli-unvalidated","ap_binding":"c"*64,
                "measurement_start":None,"measurement_end":None,"counter_epoch":None,
                "observation":{"ap_name":"PRIVATE-HISTORY-RF","received_at":now,
                    "field_validated":False,"sample_time_verified":False,
                    "layout":"band","row_count":2,"channels":[
                        {"channel":36,"reported_band":"5GHz","noise_raw":"92*",
                         "split_scan_reported":True,"retry_raw":"18446744073709551615",
                         "phy_error_raw":"0","mac_error_raw":None,
                         "utilization":{"channel_utilization":8,"rx":3,"tx":2,
                             "extension_channel_utilization":1,"quality":95,
                             "private":"PRIVATE-HISTORY-VALUE"},
                         "coverage_index":{"components":["18446744073709551615","1"],"reported_total":"0",
                             "total_consistent":False,"private":"PRIVATE-HISTORY-VALUE"},
                         "interference_index":{"components":["18","11","4","1"],"reported_total":"34","total_consistent":True}},
                        {"channel":44,"reported_band":"5GHz","noise_raw":None,
                         "split_scan_reported":None,"retry_raw":None,
                         "phy_error_raw":"0","mac_error_raw":None,"utilization":None,
                         "coverage_index":None,"interference_index":None}]}}
    archive.save(Receipt(f"{23:032x}","WLC-1",RF,now,json.dumps(rf_payload)))
    arm_time=now-7200
    arm_payload={"schema":1,"controller":"WLC-1","command":ARM,"received_at":arm_time,
                 "source":"selected-cli-unvalidated","ap_binding":"d"*64,
                 "measurement_start":None,"measurement_end":None,"counter_epoch":None,
                 "observation":{"ap_name":"PRIVATE-HISTORY-ARM","received_at":arm_time,
                     "field_validated":False,"sample_time_verified":False,"target_verified":False,
                     "radio_binding_verified":False,"completeness_verified":False,"event_time_verified":False,
                     "interface_count":2,"event_count":1,"truncated":False,"interfaces":[
                         {"interface":"wifi0","phy_type":"5GHz","table_present":True,"event_count":1,
                          "events":[{"reason_code":"OFF(R)","old_channel":"44-","new_channel":"0",
                                     "old_power":None,"new_power":"0","reported_age_seconds":62,
                                     "private":"PRIVATE-HISTORY-ARM-EVENT"}]},
                         {"interface":"wifi1","phy_type":"2.4GHz","table_present":False,
                          "event_count":0,"events":[]}]}}
    archive.save(Receipt(f"{24:032x}","WLC-1",ARM,arm_time,json.dumps(arm_payload)))
    # Actual archive/API path: historical aggregate receipts, not live input.
    from awqm.cluster_transition_archive import ClusterTransitionArchive
    from unittest.mock import patch
    cl02=ClusterTransitionArchive(store)
    outcomes={"normal_to_normal":1,"normal_to_risk":2,"risk_to_normal":0,"risk_to_risk":0}
    unchanged={"normal_to_normal":1,"normal_to_risk":0,"risk_to_normal":0,"risk_to_risk":0}
    with patch("awqm.cluster_transition_archive.shutil.disk_usage",
               return_value=type("Space",(),{"free":100*10**9,"total":200*10**9})()):
        for n in range(21):
            t=now-2*86400+n
            receipt={"code":"CL02","status":"comparison_observation","verified":False,
                     "cause_assessment":"withheld_epoch_change","service_impact":"unverified",
                     "prior_start":t-120,"prior_end":t-60,"current_start":t-30,"current_end":t,
                     "valid_until":t+300,"private":"PRIVATE-CL02-FIXTURE",
                     "comparison_coverage":{"scope":"accepted_radio_records_only",
                         "prior_accepted_radio_count":5,"current_accepted_radio_count":5,
                         "prior_only_radio_count":1,"current_only_radio_count":1,
                         "incompatible_radio_count":0,"ambiguous_radio_count":0,"comparable_radio_count":4},
                     "comparison_outcomes":{"aac_changed":outcomes,"aac_unchanged":unchanged}}
            require(cl02.record(receipt,t)=="recorded","CL02 fixture archive failed")
    view=DiagnosticView(store,lambda:now+1,incidents=ledger.incidents,
                        selected_history=archive,selected_controllers=("WLC-1",))
    meta={"coherent_controllers":1,"expected_controllers":4,"mapped_radios":len(rows),
          "active_clients":204}
    client = dict(id="c"*32, ap_name=risk.ap_name, controller=risk.controller, band=risk.band,
                  valid_until=now+300, observed_at=now, health=72, snr=19, last_phy_rate=144,
                  quality_score=63, quality_status="degraded", private_marker="internal-client-fixture")
    filtered=rows[0]
    quality[filtered.radio_id]={"observed_at":filtered.observed_at,"valid_until":now+3600,"approval":"fixture"}
    claim=(filtered.controller,filtered.ap_id.split(":",1)[1],filtered.ap_name,filtered.band,filtered.channel,filtered.observed_at)
    view.publish(meta,[(r.radio_id,r.observed_at) for r in rows],quality=quality,
                 inventory_claims={claim:("192.0.2.15","fixture-private-group",now+300,"fixture")},
                 client_views=[client],client_enabled=True)
    return view


def submit_form(page,url,action,button):
    # Observe, never inject, the native browser's Origin. Log only status
    # and the origin classification, not request headers/bodies/cookies.
    with page.expect_response(lambda r:r.url==url+action and r.request.method=="POST") as pending:
        button.click()
    response=pending.value
    origin=response.request.header_value("origin")
    classification="same-origin" if origin==url else "null" if origin=="null" else "missing" if origin is None else "unexpected"
    print(f"Native form {action}: status={response.status}, origin={classification}",flush=True)
    require(classification=="same-origin" and response.status==303,
            f"native form rejected: {action}, status={response.status}, origin={classification}")


def login(page,url,role,fragment=""):
    response=page.goto(url+fragment,wait_until="domcontentloaded")
    require(response is not None and response.header_value("referrer-policy")=="same-origin",
            "login document referrer policy mismatch")
    expect(page.locator('input[name="username"]')).to_be_visible()
    page.locator('input[name="username"]').fill("fixture-"+role)
    page.locator('input[name="password"]').fill(PASSWORD)
    submit_form(page,url,"/auth/login",page.get_by_role("button",name="로그인",exact=True))
    expect(page.locator("#role")).to_have_text("권한: "+{"operator":"운영자","admin":"관리자","viewer":"조회 전용"}[role])
    if not fragment:expect(page.locator("#nav")).to_be_visible()


def check_collection_reauthentication(page,operations):
    page.get_by_role("button",name="수집 보호·점검 상태 조회").click()
    def control(label):
        button=page.get_by_role("button",name=label,exact=True)
        return page.get_by_role("row").filter(has_text="WLC-1").filter(has=button).get_by_role("button",name=label,exact=True)
    control("일시정지").click()
    password=page.get_by_label("Aruba 개인 계정 비밀번호")
    expect(password).to_have_attribute("type","password")
    password.fill(PASSWORD)
    page.get_by_role("button",name="취소",exact=True).click()
    expect(password).to_have_count(0)
    require(operations.snapshot()["revision"]==0,"cancelled collection action changed state")
    for label,paused in (("일시정지",True),("재개",False)):
        control(label).click()
        password.fill(PASSWORD)
        with page.expect_response(lambda r:r.url.endswith("/api/admin/collection") and r.request.method=="POST") as applied:
            with page.expect_response(lambda r:r.url.endswith("/api/admin/collection/reauth")) as verified:
                page.get_by_role("button",name="재인증 후 적용").click()
        require(verified.value.status==200 and applied.value.status==200,"collection reauthentication failed")
        require(operations.paused("WLC-1")==paused,"unexpected collection state")
        expect(password).to_have_count(0)
    require(len(operations.recent())==2,"unexpected number of collection changes")


def check_anchor_and_rf_evidence(page, view):
    from awqm.association_history import AssociationHistory, HistoryApproval, MAPPING_PREFIX
    from awqm.arm_rf_summary import rf_summary
    from awqm.live_rf_summary import RFSummary
    now=int(view.clock())
    history=AssociationHistory(view.store,"fixture",b"a"*32,
        {"WLC-1":HistoryApproval("fixture",now-300,now+300)})
    states=(("positive_table_observation","WLC-1","사용자 테이블에서 관측"),
            ("unknown",None,"관측 자료 없음"),("conflict",None,"역할 관측 충돌"),
            ("not_applicable_or_unverified",None,"터널 모드 미확인 또는 비대상"))
    with view.store.lock, view.store._db(view.store.root/"association.db") as db:
        for i,(state,active,_) in enumerate(states):
            db.execute("INSERT INTO association_segments VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (f"{i:032x}",now-1,now,"ap",f"UAC-AP-{i}","radio","5GHz","bss",
                 history.token("network","fixture-network"),"WLC-1",MAPPING_PREFIX+"0"*32,
                 active,None,state,"first_observation"))
    view.association_history=history
    region=page.get_by_role("region",name="보호된 단말 접속 이력")
    region.get_by_role("button",name="접속 이력 조회").click()
    expect(region.get_by_role("columnheader",name="UAC 판정 상태")).to_be_visible()
    for i,(_,_,label) in enumerate(states):
        row=region.get_by_role("row").filter(has_text=f"UAC-AP-{i}")
        expect(row.get_by_role("cell",name=label,exact=True)).to_be_visible()

    client_mac = "02:00:00:10:20:30"
    with view.store.lock, view.store._db(view.store.root/"association.db") as db:
        for i, ap in enumerate(("Fixture-A", "Fixture-B", "Fixture-C")):
            at = now - 180 + i * 60
            db.execute("INSERT INTO association_segments VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                       (history.token("device", client_mac),at,at,ap,ap,"radio","5GHz","bss",
                        history.token("network","fixture-network"),"WLC-1",MAPPING_PREFIX+"0"*32,
                        None,None,"unknown","first_observation" if i == 0 else "attachment_changed"))
    mac_field = region.get_by_label("단말 MAC 또는 보호된 단말 ID")
    region.get_by_label("정확한 SSID").fill("")
    mac_field.fill(client_mac)
    with page.expect_response(lambda response: response.url.endswith("/api/association-history/search")) as result:
        region.get_by_role("button",name="접속 이력 조회").click()
    require(result.value.ok and client_mac not in result.value.text(),"private timeline read failed")
    records = result.value.json()["rows"]
    require([row["first_at"] for row in records] == [now-180,now-120,now-60],"timeline clock order")
    expect(region.locator("tbody tr td:nth-child(3)")).to_have_text(["Fixture-A","Fixture-B","Fixture-C"])
    expect(region.get_by_role("cell", name="접속 AP 변경",exact=True)).to_have_count(2)
    mac_field.fill("")

    # The same worker projection is exercised with live target, freshness and
    # approval gates in test_live_rf_summary. Here a synthetic AP receipt drives the GUI.
    header="channel band retry phy-err mac-err noise util(Qual) cov-idx(Total) intf_idx(Total)"
    data=" 0 0 0 92 8/3/2/1/95 7/1(8) 18/11//4/1(34)"
    command="\n".join(("Channel Summary","----------------",header," ".join(["---"]*9),
                       "149 6GHz"+data,"149 5GHz"+data,"Columns:util(Qual): ch-util/rx/tx/ext-ch-util/quality"))
    path=RFSummary(None)
    target=("RF-AP", "synthetic-private-binding")
    trigger=(None,None,((0,"5GHz",149,"AP:149"),))
    path.record(target,trigger,now,rf_summary(command,target[0]))
    legacy=("RF-LEGACY","another-private-binding")
    no_band="\n".join(("Channel Summary","----------------",header.replace("channel band","channel"),
                       " ".join(["---"]*8),"149"+data,"Columns:util(Qual): ch-util/rx/tx/ext-ch-util/quality"))
    path.record(legacy,trigger,now,rf_summary(no_band,legacy[0]))
    evidence={"configured":True,"selected_count":2,"rows":[
        {"ap_name":ap,"received_at":now,**record[2]} for (ap,_),record in path.records.items()]}
    version = {"id":"C01", "command":"show version", "implementation":"base", "configured":True,
               "observation":"parsed_response", "observed_at":now, "firmware":"8.10.0.23"}
    with view.lock:
        view.meta["operations"]={"controllers":[{"controller":"WLC-1","rf_summary_evidence":evidence,
                                                "cli_capabilities":[version]}]}
    open_service_control(page)
    page.get_by_role("button",name="수집 보호·점검 상태 조회").click()
    matrix=page.locator("details").filter(has=page.get_by_text("WLC별 CLI 지원·관측 매트릭스",exact=True))
    matrix.locator("summary").click()
    expect(matrix.get_by_text("기준 ArubaOS 8.10.0.24 · 현재 연결에서 관측한 버전 8.10.0.23",exact=False)).to_be_visible()
    expect(matrix.get_by_text("기준 ArubaOS 8.10.0.24 · 현재 연결에서 관측한 버전 미확인",exact=True)).to_be_visible()
    rf=page.locator("details").filter(has=page.get_by_text("AP 주변 채널 RF 관측 (D04)",exact=True))
    rf.locator("summary").click()
    marked=rf.get_by_role("row").filter(has_text="조회 조건과 일치")
    expect(marked).to_have_count(1)
    expect(marked.get_by_role("cell",name="5GHz",exact=True)).to_be_visible()
    expect(marked.get_by_role("cell",name="149",exact=True)).to_be_visible()
    expect(rf.get_by_role("row").filter(has_text="6GHz")).not_to_contain_text("조회 조건과 일치")
    expect(rf.get_by_text("대조 미확인",exact=True)).to_have_count(1)
    expect(rf).to_contain_text("같은 채널 번호의 보고 대역 미확인")


def open_advanced(page):
    settings=page.locator('#nav [data-view="settings"]')
    settings.click()
    expect(settings).to_have_attribute("aria-current","page")
    open_settings_category(page, "데이터 관리")
    data_tab = page.locator('[data-settings-tab="data"]')
    expect(data_tab).to_have_attribute("aria-pressed","true")
    expand_observation_backup(page)
    page.get_by_role("button", name="관리자 상태 화면 열기", exact=True).click()


def cross_menu_search(page):
    page.locator('#nav [data-view="settings"]').click()
    open_settings_category(page, "장비 관리")
    expect(page.locator("#global-search")).to_be_hidden()
    page.locator('#nav [data-view="observations"]').click()
    search = page.get_by_role("search", name="통합 검색")
    page.locator("#global-wlc").select_option("WLC-1")
    advanced = page.locator("#global-search-advanced")
    if advanced.get_attribute("open") is None:
        advanced.locator("summary").click()
    search.get_by_role("searchbox").fill("DEMO-BROWSER-0102")
    page.locator("#global-band").select_option("5GHz")
    search.get_by_role("button", name="검색", exact=True).click()
    for heading in ("AP / Radio", "사용자 단말", "장애 이력"):
        expect(page.get_by_role("region", name=heading).get_by_role("button", name="상세 보기")).to_be_visible()
    radios = page.get_by_role("region", name="AP / Radio")
    clients = page.get_by_role("region", name="사용자 단말")
    radios.get_by_role("button", name="관심 추가", exact=True).click()
    expect(radios.get_by_role("button", name="관심 해제", exact=True)).to_have_attribute("aria-pressed", "true")
    clients.get_by_role("button", name="관심 추가", exact=True).click()
    open_interest(page)
    interests = page.get_by_role("region", name="관심 대상 목록")
    expect(interests.get_by_text("2 / 20건", exact=True)).to_be_visible()
    expect(interests.get_by_text("DEMO-BROWSER-0102 · 5GHz", exact=True)).to_be_visible()
    expect(interests.get_by_text("단말 (임시 ID)", exact=True)).to_be_visible()
    expect(interests).not_to_contain_text("internal-client-fixture")
    interests.get_by_role("button", name="단말만", exact=True).click()
    expect(interests.get_by_text("DEMO-BROWSER-0102 · 5GHz", exact=True)).to_have_count(0)
    expect(interests.get_by_text("단말 (임시 ID)", exact=True)).to_be_visible()
    interests.get_by_role("button", name="물리 AP만", exact=True).click()
    expect(interests.get_by_text("선택한 구분의 관심 대상 없음", exact=True)).to_be_visible()
    interests.get_by_role("button", name="전체", exact=True).click()
    with page.expect_response(lambda reply: "/api/radio?" in reply.url):
        interests.get_by_role("button", name="정밀 분석 예약", exact=True).click()
    expect(page.locator("#detailBody .manual-jobs-panel")).to_be_visible()
    expect(page.locator("#detailBody").get_by_role("button", name="관심 해제", exact=True)).to_have_attribute("aria-pressed", "true")
    page.locator("#close").click()
    with page.expect_response(lambda reply: "/api/radio?" in reply.url):
        interests.get_by_role("button", name="현재 관측 조회").first.click()
    expect(page.locator("#detailBody").get_by_role("button", name="이력 조회", exact=True)).to_be_visible()
    page.locator("#close").click()
    with page.expect_response(lambda reply: "/api/interests/add" in reply.url and reply.status == 200):
        interests.get_by_role("button", name="서버 저장", exact=True).click()
    expect(interests.get_by_text("계정 저장 · 관측 중", exact=True)).to_be_visible()
    expect(interests.get_by_role("button", name="계정 저장 삭제", exact=True)).to_be_visible()
    expect(interests.get_by_role("button", name="탭에서 제외", exact=True)).to_be_visible()
    interests.get_by_role("button", name="관심 해제", exact=True).first.click()
    expect(interests.get_by_text("1 / 20건", exact=True)).to_be_visible()
    expect(page.locator("#detail")).to_be_hidden()
    wlc = page.locator("#global-wlc")
    expect(wlc).to_have_value("WLC-1")
    bulk_delete = interests.get_by_role("button", name="계정 저장 전체 삭제", exact=True)
    expect(bulk_delete).to_have_count(0)
    expect(interests.get_by_role("button", name="관심 전체 해제", exact=True)).to_have_count(0)
    interests.get_by_role("button", name="선택 범위의 탭 목록 비우기", exact=True).click()
    expect(interests.get_by_text("선택 범위에서 확인된 관심 대상 없음", exact=True)).to_be_visible()
    expect(page.locator("#notice")).to_contain_text("계정 저장 목록은 유지됩니다.")
    with page.expect_response(lambda reply: urlsplit(reply.url).path == "/api/interests"
                              and parse_qs(urlsplit(reply.url).query).get("controller") == ["WLC-1"]
                              and reply.status == 200):
        interests.get_by_role("button", name="서버 저장 목록 불러오기", exact=True).click()
    expect(interests.get_by_text("DEMO-BROWSER-0102 · 5GHz", exact=True)).to_be_visible()
    expect(bulk_delete).to_have_count(0)

    # Account-wide actions require an explicit switch back to all WLCs.
    wlc.select_option("")
    open_interest(page)
    expect(wlc).to_have_value("")
    expect(bulk_delete).to_be_enabled()
    interests.get_by_role("button", name="관심 전체 해제", exact=True).click()
    expect(interests.get_by_text("등록된 관심 대상 없음", exact=True)).to_be_visible()
    with page.expect_response(lambda reply: reply.url.endswith("/api/interests") and reply.status == 200):
        interests.get_by_role("button", name="서버 저장 목록 불러오기", exact=True).click()
    expect(interests.get_by_text("1 / 20건", exact=True)).to_be_visible()
    expect(interests.get_by_text("DEMO-BROWSER-0102 · 5GHz", exact=True)).to_be_visible()
    expect(interests.get_by_text("계정 저장 · 관측 중", exact=True)).to_be_visible()
    interests.get_by_role("button", name="탭에서 제외", exact=True).click()
    expect(interests.get_by_text("등록된 관심 대상 없음", exact=True)).to_be_visible()
    expect(page.locator("#notice")).to_contain_text("계정 저장 항목은 유지됩니다.")
    with page.expect_response(lambda reply: "/api/interests" in reply.url and reply.status == 200):
        interests.get_by_role("button", name="서버 저장 목록 불러오기", exact=True).click()
    expect(interests.get_by_text("1 / 20건", exact=True)).to_be_visible()
    with page.expect_response(lambda reply: "/api/interests/remove" in reply.url and reply.status == 200):
        bulk_delete.click()
    expect(interests.get_by_text("등록된 관심 대상 없음", exact=True)).to_be_visible()
    expect(page.locator("#notice")).to_contain_text("계정 저장 관심 대상 1건을 모두 삭제했습니다.")
    with page.expect_response(lambda reply: "/api/interests" in reply.url and reply.status == 200):
        interests.get_by_role("button", name="서버 저장 목록 불러오기", exact=True).click()
    expect(interests.get_by_text("등록된 관심 대상 없음", exact=True)).to_be_visible()
    expect(page.locator("#notice")).to_contain_text("계정에 저장된 관심 대상이 없습니다.")
    wlc.select_option("WLC-1")
    search.get_by_role("button", name="검색", exact=True).click()
    radios = page.get_by_role("region", name="AP / Radio")
    expect(radios.get_by_role("button", name="관심 추가", exact=True)).to_be_visible()
    radios.get_by_role("button", name="상세 보기").click()
    expect(page.locator("#detailBody").get_by_role("button", name="이력 조회", exact=True)).to_be_visible()
    page.locator("#close").click()
    page.get_by_role("region", name="장애 이력").get_by_role("button", name="상세 보기").click()
    expect(page.locator("#detailBody").get_by_role("link", name="CSV 보고서")).to_be_visible()
    page.locator("#close").click()
    clients = page.get_by_role("region", name="사용자 단말")
    clients.get_by_role("button", name="상세 보기").click()
    expect(page.locator("#detailBody").get_by_text("72%")).to_be_visible()
    with page.expect_popup() as popup:
        page.locator("#detailBody").get_by_role("link", name="전체 페이지에서 열기").click()
    detail = popup.value
    try:
        expect(detail.get_by_role("heading", name="단말 관측 상세", exact=True).first).to_be_visible()
        detail.reload()
        expect(detail.locator("#detailBody").get_by_text("72%")).to_be_visible()
        expect(detail.locator("body")).not_to_contain_text("internal-client-fixture")
    finally:
        detail.close()
    page.locator("#close").click()
    page.locator("#global-band").select_option("2.4GHz")
    search.get_by_role("button", name="검색", exact=True).click()
    for heading in ("AP / Radio", "사용자 단말", "장애 이력"):
        expect(page.get_by_role("region", name=heading).get_by_text("검색 결과 없음")).to_be_visible()
    page.locator("#global-band").select_option("5GHz")
    page.locator("#global-radio-freshness").select_option("stale_or_unconfirmed")
    page.locator("#global-incident-status").select_option("open")
    with page.expect_response(lambda reply: "/api/incidents?" in reply.url and "status=open" in reply.url) as filtered_history:
        search.get_by_role("button", name="검색", exact=True).click()
    result=filtered_history.value.json()
    require(result["total"]>0 and all(r["ended_at"] is None for r in result["rows"]),
            "open Incident filter did not restrict the stored lifecycle")
    expect(page.get_by_role("region",name="AP / Radio").get_by_text("검색 결과 없음")).to_be_visible()
    expect(page.get_by_role("region",name="사용자 단말").get_by_role("button",name="상세 보기")).to_be_visible()
    page.locator("#global-radio-freshness").select_option("observed")
    search.get_by_role("button",name="검색",exact=True).click()
    expect(page.get_by_role("region",name="AP / Radio").get_by_role("button",name="상세 보기")).to_be_visible()
    page.locator("#global-radio-risk").select_option("UNKNOWN")
    search.get_by_role("button",name="검색",exact=True).click()
    expect(page.get_by_role("region",name="AP / Radio").get_by_text("검색 결과 없음")).to_be_visible()
    expect(page.get_by_role("region",name="사용자 단말").get_by_role("button",name="상세 보기")).to_be_visible()
    page.locator("#global-radio-risk").select_option("DETECTED")
    with page.expect_response(lambda reply: "/api/radios?" in reply.url and "risk_status=DETECTED" in reply.url) as filtered_radio:
        search.get_by_role("button",name="검색",exact=True).click()
    result=filtered_radio.value.json()
    require(result["total"]==1 and result["rows"][0]["risk_status"]=="DETECTED",
            "Radio policy filter did not restrict the public state")
    expect(page.get_by_role("region",name="AP / Radio").get_by_text("최초 위험",exact=True)).to_be_visible()
    page.locator("#global-radio-risk").select_option("")
    page.locator("#global-radio-freshness").select_option("")
    page.locator("#global-incident-status").select_option("")
    page.locator("#global-wlc").select_option("")
    page.locator("#global-band").select_option("")
    search.get_by_role("searchbox").fill("DEMO-BROWSER")
    search.get_by_role("searchbox").press("Enter")
    radios = page.get_by_role("region", name="AP / Radio")
    expect(radios.get_by_text("1 / 13 · 102건")).to_be_visible()
    radios.get_by_role("button", name="다음").click()
    expect(radios.get_by_text("2 / 13 · 102건")).to_be_visible()
    expect(radios.locator("tbody tr td:first-child")).to_have_text(
        [f"DEMO-BROWSER-{n:04d}" for n in range(9,17)])
    search.get_by_role("searchbox").fill("MISSING-FIXTURE-ONLY")
    search.get_by_role("searchbox").press("Enter")
    for heading in ("AP / Radio", "사용자 단말", "장애 이력"):
        expect(page.get_by_role("region", name=heading).get_by_text("검색 결과 없음")).to_be_visible()
    expect(page.locator("#detail")).to_be_hidden()


def browser_test(output, display_channels=()):
    output=Path(output).absolute()
    output.mkdir(parents=True,exist_ok=False)
    result_path=output/"browser-result.json"
    result={"kind":"synthetic_actual_chromium_ui","version":__version__,"result":"incomplete",
            "real_device_validated":False,"real_aaa_validated":False,
            "windows_11_browser_validated":False,"full_capacity_browser_load_validated":False,
            "scm_validated":False,"soak_validated":False,"scenarios":{}}
    write_json(result_path,result)
    with tempfile.TemporaryDirectory(prefix="awqm-browser-") as tmp:
        root=Path(tmp)
        view=fixture(root)
        audit=AuditLog(root/"audit.db")
        auth=Auth(ROLES,lambda u,p:p==PASSWORD,audit_sink=audit.auth_event)
        cert,key=certificate(root)
        cfg=SimpleNamespace(**vars(WebConfig("127.0.0.1","127.0.0.1:0",0,
            (IPv4Network("127.0.0.1/32"),),"fixture",cert,key,ROLES,
            cert_expiry(cert,"127.0.0.1"))))
        stop=threading.Event()
        interests_store=UserInterests(root/"interests.db")
        from tools.fixtures.https.operations import Operations
        operations=Operations(root/"operations.db",("WLC-1","WLC-2"),"fixture")
        server=RestrictedTLS(cfg,handler_for(view,auth,audit,cfg,operations=operations,stop=stop,interests=interests_store),tls_context(cert,key))
        cfg.authority=f"127.0.0.1:{server.server_port}"
        url="https://"+cfg.authority
        thread=threading.Thread(target=server.serve_forever,daemon=True)
        thread.start()
        try:
            with sync_playwright() as p:
                browser=p.chromium.launch(headless=True,executable_path=os.environ.get("AWQM_TEST_CHROMIUM"),args=[
                    "--ignore-certificate-errors-spki-list="+fixture_spki(cert)])
                try:
                    result["browser_version"]=browser.version
                    # Only the ephemeral fixture certificate's SPKI is accepted
                    # by the test Chromium process. Independent HTTPS checks
                    # verify the exact certificate and host; no product TLS
                    # setting or operating-system trust store is changed.
                    for width,height,theme in ((1440,900,"light"),(390,844,"dark")):
                        context=browser.new_context(viewport={"width":width,"height":height},
                            color_scheme=theme,accept_downloads=True)
                        try:
                            external=[]
                            def outside_fixture(target_url):
                                target=urlsplit(target_url)
                                return target.scheme in ("http","https") and (
                                    target.scheme!="https" or target.netloc!=cfg.authority)
                            def reject_external(route):
                                external.append(True);route.abort()
                            # Do not intercept approved native downloads; route
                            # interception itself can alter download behavior.
                            context.route(outside_fixture,reject_external)
                            page=context.new_page()
                            page.set_default_timeout(12000)
                            errors=[];frames=[]
                            page.on("pageerror",lambda error:errors.append(True))
                            client = context.new_cdp_session(page)
                            stream_ids = set()
                            def observe_response(event):
                                if event["response"]["url"] == url + "/api/events/updates" and event["response"]["status"] == 200:
                                    stream_ids.add(event["requestId"])
                            def observe_sse(event):
                                if event["requestId"] in stream_ids:
                                    frames.append(event["data"])
                            client.on("Network.responseReceived", observe_response)
                            client.on("Network.eventSourceMessageReceived", observe_sse)
                            client.send("Network.enable")
                            login(page,url,"operator")
                            expect(page.locator("#content .kpis")).to_be_visible()
                            toggle=page.locator("#theme-toggle")
                            expect(toggle).to_have_text("테마: 다크")
                            require(page.evaluate("document.documentElement.dataset.theme")=="dark",
                                    "a new account must default to dark")
                            if theme=="light":
                                toggle.click()
                                expect(toggle).to_have_text("테마: 라이트")
                            expect(page.locator("#nav [data-view]")).to_have_count(3)
                            for removed in ("radios","clients","rf","admin","operations","noc"):
                                expect(page.locator(f'#nav [data-view="{removed}"]')).to_have_count(0)
                            page.locator('#nav [data-view="observations"]').click()
                            open_ap_mode(page, "ap")
                            expect(page.locator('#obs-hub .ap-mode-actions [data-ap-subview]')).to_have_text(
                                ["AP 목록", "전체 Radio 비교", "SSID·BSSID 검색"])
                            open_ap_mode(page, "radios")
                            table=page.locator("#obs-hub .obs-hub-body .table-wrap tbody tr")
                            expect(table).to_have_count(50)
                            page.locator("#obs-hub").get_by_role("button",name="다음",exact=True).click()
                            expect(page.locator("#obs-hub .pager span")).to_have_text("2 / 3 · 102건")
                            expect(table).to_have_count(50)
                            page.locator("#obs-hub").get_by_role("button",name="다음",exact=True).click()
                            expect(table).to_have_count(2)
                            page.locator("#obs-hub-query").fill("DEMO-BROWSER-0001")
                            page.locator('#obs-hub .obs-hub-filters button[type="submit"]').click()
                            expect(table).to_have_count(1)
                            page.locator("#obs-hub").get_by_role("button",name="DEMO-BROWSER-0001",exact=True).click()
                            expect(page.locator("#detail")).to_be_visible()
                            page.get_by_role("button",name="동일 물리 AP Radio 조회",exact=True).click()
                            related=page.locator(".physical-ap-panel tbody tr")
                            expect(related).to_have_count(2)
                            expect(related).to_contain_text(["DEMO-BROWSER-0001","DEMO-BROWSER-0002"])
                            page.get_by_role("button",name="물리 AP 관심 추가",exact=True).click()
                            expect(page.get_by_role("button",name="물리 AP 관심 해제",exact=True)).to_have_attribute("aria-pressed","true")
                            related.last.get_by_role("button",name="Radio 상세",exact=True).click()
                            page.get_by_role("button",name="동일 물리 AP Radio 조회",exact=True).click()
                            # Renamed sibling resolves to the same opaque physical group.
                            expect(page.get_by_role("button",name="물리 AP 관심 해제",exact=True)).to_be_visible()
                            page.locator("#close").click()
                            open_interest(page)
                            interests=page.get_by_role("region",name="관심 대상 목록")
                            expect(interests.get_by_text("1 / 20건",exact=True)).to_be_visible()
                            expect(interests.get_by_text("물리 AP",exact=True)).to_be_visible()
                            expect(interests).not_to_contain_text("02:00:00:00:00:01")
                            with page.expect_response(lambda r: "/api/interests/add-ap" in r.url and r.status == 200):
                                interests.get_by_role("button",name="서버 저장",exact=True).click()
                            page.reload()
                            open_interest(page)
                            interests.get_by_role("button",name="서버 저장 목록 불러오기",exact=True).click()
                            expect(interests.get_by_text("물리 AP",exact=True)).to_be_visible()
                            expect(interests.get_by_text("계정 저장 · 관측 중",exact=True)).to_be_visible()
                            with page.expect_response(lambda reply:"/api/ap-radios?" in reply.url):
                                interests.get_by_role("button",name="현재 관측 조회",exact=True).click()
                            expect(page.locator(".physical-ap-panel tbody tr")).to_have_count(2)
                            page.locator("#close").click()
                            with page.expect_response(lambda r: "/api/interests/remove" in r.url and r.status == 200):
                                interests.get_by_role("button",name="계정 저장 삭제",exact=True).click()
                            expect(interests.get_by_text("등록된 관심 대상 없음",exact=True)).to_be_visible()
                            page.locator('#nav [data-view="observations"]').click()
                            open_ap_mode(page, "ap")
                            open_ap_mode(page, "radios")
                            page.locator("#obs-hub-query").fill("DEMO-BROWSER-0001")
                            page.locator('#obs-hub .obs-hub-filters button[type="submit"]').click()
                            expect(table).to_have_count(1)
                            page.locator("#obs-hub").get_by_role("button",name="DEMO-BROWSER-0001",exact=True).click()
                            expect(page.get_by_role("link",name="전체 페이지에서 열기")).to_be_visible()
                            with page.expect_popup() as popup:
                                page.get_by_role("link", name="전체 페이지에서 열기").click()
                            detail_page = popup.value
                            try:
                                expect(detail_page.locator("#detailBody h3").first).to_contain_text("DEMO-BROWSER-0001")
                                expect(detail_page.locator("#content")).to_be_hidden()
                                detail_page.reload()
                                detail_page.get_by_role("button", name="이력 조회", exact=True).click()
                                expect(detail_page.get_by_role("link", name="CSV 다운로드")).to_be_visible()
                                detail_page.get_by_role("link", name="목록으로 돌아가기").click()
                                expect(detail_page.locator("#content .kpis")).to_be_visible()
                            finally:
                                detail_page.close()
                            page.get_by_role("button",name="이력 조회",exact=True).click()
                            expect(page.get_by_role("link",name="CSV 다운로드")).to_be_visible()
                            link=page.get_by_role("link",name="CSV 다운로드")
                            href=link.get_attribute("href")
                            require(href is not None,"missing CSV export link")
                            status,headers,expected_csv=verified_get(context,url,href,cert)
                            print(f"Verified CSV endpoint: status={status}, bytes={len(expected_csv)}",flush=True)
                            require(status==200 and headers.get("Content-Type","").startswith("text/csv")
                                    and "attachment" in headers.get("Content-Disposition","")
                                    and int(headers.get("Content-Length","-1"))==len(expected_csv),
                                    "invalid CSV response headers")
                            validate_csv(expected_csv)
                            with page.expect_response(lambda response: response.url.endswith("/api/report-jobs")) as queued, page.expect_download() as pending:
                                link.click()
                            require(queued.value.status==202,"Radio export was not accepted by the report queue")
                            download=pending.value
                            require(download.suggested_filename=="awqm-diagnostic-history.csv",
                                    "wrong export filename")
                            failure=download.failure()
                            print("Native CSV download: "+("complete" if failure is None else "failed"),flush=True)
                            require(failure is None,"native CSV download failed after verified server response")
                            actual_csv=Path(download.path()).read_bytes()
                            validate_csv(actual_csv)
                            require(actual_csv==expected_csv,"native CSV bytes differ from HTTPS response")
                            result["scenarios"][f"{width}x{height}-{theme}-csv"]="pass"
                            page.locator("#close").click()
                            expand_ap_secondary(page)
                            page.locator('#ap-client-mode').click()
                            expect(page.locator("#detail")).to_be_hidden()
                            expect(page.locator("#detailBody")).to_be_empty()
                            disclosure=page.locator('#obs-hub [data-diagnostic-note="client-observation"]')
                            expect(disclosure.get_by_text("임시 관측 · 현장 미검증 · 원인 미확정",exact=True)).to_be_visible()
                            explanation=disclosure.get_by_text("AP 정밀 조회의 임시 단말 관측",exact=False)
                            expect(explanation).to_have_count(1)
                            expect(explanation).to_be_hidden()
                            disclosure.get_by_text("계산 기준과 미저장 항목",exact=True).click()
                            expect(explanation).to_be_visible()
                            expect(explanation).to_contain_text("DB에 저장하지 않으며 MAC·SSID 원문도 표시하지 않습니다")
                            expect(page.locator("#obs-hub")).not_to_contain_text("별도 승인")
                            expect(page.locator("#obs-hub")).not_to_contain_text("별도 현장 검증")
                            expect(page.locator("#obs-hub")).to_contain_text("현장 미검증")
                            page.locator("#obs-hub-query").fill("DEMO-BROWSER-0102")
                            page.locator('#obs-hub .obs-hub-filters button[type="submit"]').click()
                            page.locator('#nav [data-view=observations]').click()
                            expect(page.locator("#obs-hub-query")).to_have_value("")
                            open_ap_mode(page, "radios")
                            expect(page.locator("#obs-hub-query")).to_have_value("DEMO-BROWSER-0001")
                            expect(table).to_have_count(1)
                            page.locator("#obs-hub-query").fill("DEMO-BROWSER-0102")
                            page.locator('#obs-hub .obs-hub-filters button[type="submit"]').click()
                            expect(page.locator("#obs-hub").get_by_role("button",name="DEMO-BROWSER-0102",exact=True)).to_be_visible()
                            open_secondary(page, "incidents")
                            expect(page.locator('#incidents-hub .inc-tabs button[role="tab"]')).to_have_text([
                                "미종결 기록", "기간별 기록"])
                            page.locator('#incidents-hub button[data-inc-tab="history"]').click()
                            expect(page.locator("#search")).to_be_disabled()
                            cutoff_field = page.get_by_label("조회 기준 시각 KST",exact=True)
                            expect(cutoff_field).to_be_hidden()
                            expand_incident_tools(page)
                            expect(cutoff_field).to_be_visible()
                            # At this cutoff only the previous fixture episode existed.
                            cutoff=int(view.clock())-650
                            when=datetime.fromtimestamp(cutoff,timezone(timedelta(hours=9))).strftime("%Y-%m-%dT%H:%M:%S")
                            cutoff_field.fill(when)
                            with page.expect_response(lambda r: "/api/incidents/as-of?" in r.url) as cutoff_read:
                                page.get_by_role("button",name="과거 시점 조회",exact=True).click()
                            require(cutoff_read.value.status==200,"historical incident lookup failed")
                            expect(page.locator("#content")).to_contain_text("FIXTURE-PRIOR-RF")
                            expect(page.locator("#content")).not_to_contain_text("DEMO-BROWSER-0102")
                            expect(page.locator("#content").get_by_role("button",name="FIXTURE-PRIOR-RF")).to_have_count(0)
                            expect(page.get_by_role("link",name="CSV 보고서")).to_have_count(0)
                            page.get_by_role("button",name="현재 이력 조회",exact=True).click()
                            page.locator("#content").get_by_role("button",name="DEMO-BROWSER-0102").click()
                            detail = page.locator("#detailBody")
                            detail.get_by_role("button", name="장애 이력 상세", exact=True).click()
                            with page.expect_popup() as popup:
                                detail.get_by_role("link", name="전체 페이지에서 열기", exact=True).click()
                            incident_page=popup.value
                            try:
                                expect(incident_page.get_by_role("heading",name="위험 이력 상세")).to_be_visible()
                                expect(incident_page.locator("#detailBody .kpis .kpi span")).to_have_text(
                                    ["상태", "최초 관측", "마지막 관측", "서비스 영향"])
                                with incident_page.expect_response(lambda reply: "/api/incident?" in reply.url):
                                    incident_page.get_by_role("button",name="상세 다시 조회").click()
                                expect(incident_page.get_by_role("link",name="CSV 보고서")).to_be_visible()
                                expect(incident_page.get_by_text("무선 혼잡 (채널 사용률 높음)",exact=True).first).to_be_visible()
                                expect(incident_page.get_by_text("이전 동일 관측 문맥 정상화 이력",exact=True)).to_be_visible()
                                expect(incident_page.get_by_text("동일 원인·서비스 장애·실제 정상화 여부는 미확인입니다.",exact=False)).to_be_visible()
                                expect(incident_page.get_by_role("button",name="이전 정상화 이력 상세")).to_be_visible()
                                expect(incident_page.get_by_role("heading",name="30분 이내 반복 RF 위험 관측")).to_be_visible()
                                expect(incident_page.get_by_role("button",name="반복 관측의 이전 이력 상세")).to_be_visible()
                                expect(incident_page.get_by_text("동일 원인 및 실제 서비스 장애는 미확인입니다.",exact=False)).to_be_visible()
                            finally:
                                incident_page.close()
                            result["scenarios"][f"{width}x{height}-{theme}-detail-pages"]="pass"
                            page.locator("#close").click()
                            cross_menu_search(page)
                            result["scenarios"][f"{width}x{height}-{theme}-global-search-client-detail"]="pass"
                            page.locator('#nav [data-view="settings"]').click()
                            open_settings_category(page, "장비 관리")
                            expect(page.locator('[data-settings-tab="advanced"]')).to_have_count(0)
                            open_settings_category(page,"데이터 및 백업")
                            expect(page.get_by_role("button",name="관리자 상태 화면 열기",exact=True)).to_have_count(0)
                            expect(page.locator("#search")).to_be_disabled()
                            expect(page.locator("#selected-history")).to_have_count(0)
                            expect(page.get_by_role("button",name="관리자 상태 조회",exact=True)).to_have_count(0)
                            expect(page.get_by_role("region",name="보호된 단말 접속 이력")).to_have_count(0)
                            expect(page.locator("#inventory-ip")).to_have_count(0)
                            expect(page.locator("#cl02-history")).to_have_count(0)
                            require(verified_get(context,url,"/api/admin/cl02-history?start=0&end=1",cert)[0]==403,
                                    "operator CL02 history endpoint not denied")
                            require(verified_get(context,url,"/api/admin/selected-history?controller=WLC-1&command=D07&start=0&end=1",cert)[0]==403,
                                    "operator selected history endpoint not denied")
                            require(verified_get(context,url,"/api/admin/status",cert)[0]==403,
                                    "operator admin endpoint not denied")
                            page.locator('#nav [data-view="observations"]').click()
                            expect(page.locator("#obs-hub-query")).to_be_enabled()
                            # The revised AP entry opens the default review set.
                            # Explicitly reopen the existing Radio comparison
                            # instead of expecting the old implicit Radio mode.
                            open_ap_mode(page,"radios")
                            expect(table).to_have_count(1)
                            # The table has its own intentional horizontal scroll;
                            # the page itself must fit the selected viewport.
                            require(page.evaluate("document.documentElement.scrollWidth <= innerWidth + 1"),
                                    "page overflows viewport")
                            until=time.monotonic()+5
                            while not frames and time.monotonic()<until:
                                page.wait_for_timeout(100)
                            require(bool(frames),"no actual browser SSE message")
                            require(any(json.loads(frame).get("type")=="publication" for frame in frames
                                        if isinstance(frame,str) and frame.startswith("{")),
                                    "missing publication event")
                            expect(page.locator("#ws-status")).to_have_text("실시간 갱신: 연결됨", timeout=12000)
                            if theme=="dark":
                                toggle.click()
                            expect(toggle).to_have_text("테마: 라이트")
                            open_display_options(page).locator("#v15-display-theme").locator('[data-setting-value="system"]').click()
                            expect(toggle).to_have_text("테마: 시스템")
                            require(page.evaluate("document.documentElement.dataset.theme === undefined"),
                                    "explicit system mode did not clear the override")
                            page.emulate_media(color_scheme="light")
                            toggle.click()
                            expect(toggle).to_have_text("테마: 다크")
                            require(page.evaluate("document.documentElement.dataset.theme")=="dark","dark theme not applied")
                            toggle.click()
                            expect(toggle).to_have_text("테마: 라이트")
                            require(page.evaluate("document.documentElement.dataset.theme")=="light","light theme not applied")
                            open_display_options(page).locator("#v15-display-theme").locator('[data-setting-value="system"]').click()
                            expect(toggle).to_have_text("테마: 시스템")
                            require(page.evaluate("document.documentElement.dataset.theme === undefined"),"system theme not restored")
                            # The AP list and Radio comparison retain separate search state.
                            # Verify the Radio fallback against its own published table.
                            page.locator('#nav [data-view="observations"]').click()
                            open_ap_mode(page,"radios")
                            expect(page.locator("table[data-column-schema=obs-radios] tbody tr").first).to_be_visible()
                            # Closing the live EventSource must not break HTTP fallback queries.
                            page.evaluate("if(updateSocket)updateSocket.close()")
                            with page.expect_response(lambda reply: "/api/radios?" in reply.url and reply.status == 200):
                                page.get_by_role("button", name="새로고침", exact=True).click()
                            expect(page.locator("#content table tbody tr").first).to_be_visible()
                            if theme=="light":
                                # Revoke when the submitted Radio request crosses the
                                # boundary. Revoking before typing lets a background check
                                # remove the form before the intended action is sent.
                                page.locator("#obs-hub-query").fill("DEMO-BROWSER-0002")

                                def is_submitted_radio(url):
                                    parsed = urlsplit(url)
                                    return (parsed.path == "/api/radios"
                                            and parse_qs(parsed.query).get("q") == ["DEMO-BROWSER-0002"])

                                def revoke_before_radio_query(route):
                                    with auth.lock:
                                        auth.sessions.clear()
                                    route.continue_()

                                page.route(is_submitted_radio, revoke_before_radio_query, times=1)
                                with page.expect_response(lambda reply: is_submitted_radio(reply.url)) as rejected:
                                    page.locator('#obs-hub .obs-hub-filters button[type="submit"]').click()
                                require(rejected.value.status == 401, "revoked Radio query was not rejected")
                                expect(page.get_by_text("인증 만료. 새로고침 후 다시 로그인하세요.",exact=True)).to_be_visible()
                                expect(page.locator("#ws-status")).to_have_text("실시간 갱신: 세션 만료")
                                expect(page.locator("#detail")).to_be_hidden()
                                expect(page.locator("#ap-interest-menu")).to_have_count(0)
                            else:
                                submit_form(page,url,"/auth/logout",page.get_by_role("button",name="로그아웃",exact=True))
                                expect(page.locator('input[name="username"]')).to_be_visible()
                                require(verified_get(context,url,"/api/radios?q=&page=1",cert)[0]==401,
                                        "logout did not revoke API access")
                            require(not errors and not external,"browser script error or external request")
                            result["scenarios"][f"{width}x{height}-{theme}"]="pass"
                        finally:
                            context.close()
                    context=browser.new_context()
                    try:
                        page=context.new_page()
                        # Derive the public deep link from the actual published
                        # fixture, not the obsolete pre-physical-ID string.
                        radio=view.page("DEMO-BROWSER-0001")
                        require(radio["total"]==1,"ambiguous deep-link fixture")
                        fragment="#radio/"+radio["rows"][0]["id"]
                        login(page,url,"admin",fragment)
                        expect(page.locator("#detailBody h3").first).to_contain_text("DEMO-BROWSER-0001")
                        page.get_by_role("link",name="목록으로 돌아가기").click()
                        adv = page.locator("#global-search-advanced")
                        if adv.get_attribute("open") is None:
                            adv.locator("summary").click()
                        page.get_by_label("AP 관리 IP (정확히)").fill("192.0.2.15")
                        page.get_by_label("AP 그룹 (정확히)").fill("fixture-private-group")
                        with page.expect_response(lambda r: r.url.endswith("/api/admin/radio-inventory/search")) as filtered:
                            page.get_by_role("search",name="통합 검색").get_by_role("button",name="검색",exact=True).click()
                        require(filtered.value.status==200,"admin AP inventory search failed")
                        found=page.get_by_role("region",name="AP / Radio")
                        expect(found.get_by_text("DEMO-BROWSER-0001",exact=True)).to_be_visible()
                        expect(found).not_to_contain_text("fixture-private-group")
                        open_advanced(page)
                        page.get_by_role("button",name="관리자 상태 조회",exact=True).click()
                        expect(page.get_by_text("감사 기록",exact=False)).to_be_visible()
                        expect(page.get_by_text("7일 이내 만료 임박",exact=False)).to_be_visible()
                        expect(page.get_by_text("등록 계정 · 관리자 1명 · 운영자 1명",exact=True)).to_be_visible()
                        open_service_control(page)
                        check_collection_reauthentication(page,operations)
                        result["scenarios"]["admin_collection_reauthentication"]="pass"
                        open_advanced(page)
                        page.get_by_role("button",name="관리자 상태 조회",exact=True).click()
                        association=page.get_by_role("region",name="보호된 단말 접속 이력")
                        association.get_by_role("textbox",name="정확한 SSID").fill("fixture-network")
                        with page.expect_response(lambda r: r.url.endswith("/api/association-history/search")) as filtered:
                            association.get_by_role("button",name="접속 이력 조회").click()
                        require(filtered.value.status==200,"admin association history filter failed")
                        expect(association).to_contain_text("접속 이력 수집이 비활성 상태입니다.")
                        check_anchor_and_rf_evidence(page,view)
                        result["scenarios"]["authenticated_local_mac_roaming_timeline"]="pass"
                        result["scenarios"]["uac_status_and_trigger_channel"]="pass"
                        expand_advanced_settings(page)
                        open_settings_category(page,"데이터 및 백업")
                        expand_observation_backup(page)
                        with page.expect_response(lambda response: response.url.endswith("/api/admin/status")) as retention_status:
                            page.get_by_role("button", name="백업 상태 및 보존 정책 조회",exact=True).click()
                        require(retention_status.value.ok, "authenticated retention status read")
                        expect(page.get_by_role("heading",name="DB 백업 및 데이터 보존",exact=True)).to_be_visible()
                        expect(page.locator("#raw-history-days, #save-raw-history-days")).to_have_count(0)
                        result["scenarios"]["service_admin_retention_read_only"]="pass"
                        open_advanced(page)
                        page.get_by_role("button",name="관리자 상태 조회",exact=True).click()
                        capacity=page.locator("#selected-history-capacity")
                        expect(capacity).to_contain_text("저장 이력 24 / 50000건")
                        expect(capacity).to_contain_text("조회 범위 밖에 보존된 이력 0건")
                        expect(capacity).to_contain_text("디스크 저장 대기 0 / 4건")
                        expect(capacity).not_to_contain_text("PRIVATE-HISTORY")
                        require(verified_get(context,url,"/api/admin/status",cert)[0]==200,
                                "admin endpoint unavailable")
                        history=page.locator("#selected-history")
                        expect(history.get_by_role("heading",name="정밀 수집 이력")).to_be_visible()
                        history.get_by_label("이력 WLC ID").fill("WLC-1")
                        history.get_by_label("정밀 이력 수집 항목").select_option("D07")
                        with page.expect_response(lambda r: "/api/admin/selected-history?" in r.url) as first:
                            history.get_by_role("button",name="정밀 이력 조회").click()
                        require(first.value.status==200,"selected history request failed")
                        expect(history).to_contain_text("조회 허용 하한:")
                        expect(history).to_contain_text("서버 기준 최근 30일")
                        expect(history.locator("tbody tr")).to_have_count(20)
                        expect(history.get_by_text("미검증 · 측정 시각/Counter Epoch/완전성 미확인",exact=True)).to_have_count(20)
                        expect(history).not_to_contain_text("PRIVATE-HISTORY")
                        expect(history).not_to_contain_text("a"*64)
                        with page.expect_response(lambda r: "/api/admin/selected-history?" in r.url) as second:
                            history.get_by_role("button",name="다음 이력").click()
                        require(second.value.status==200,"selected history cursor failed")
                        q1=parse_qs(urlsplit(first.value.url).query)
                        q2=parse_qs(urlsplit(second.value.url).query)
                        require(all(q1[k]==q2[k] for k in ("start","end","command","controller","limit")),
                                "selected history page changed query bounds")
                        require("after_time" in q2 and "after_id" in q2,"cursor missing")
                        expect(history.locator("tbody tr")).to_have_count(1)
                        expect(history.locator("tbody td").nth(2)).to_have_text("2")
                        history.get_by_text("포트 보고값 2행",exact=True).click()
                        expect(history.get_by_text("포트 0 · Admin enabled / Oper up",exact=True)).to_be_visible()
                        expect(history.get_by_text("속도: 2500 Mbps · Duplex: full",exact=True)).to_be_visible()
                        expect(history.get_by_text("TX packets: 0 · TX bytes: 18446744073709551615 · RX packets: 미확인 · RX bytes: 300",exact=True)).to_be_visible()
                        expect(history.get_by_text("포트 카운터 경계 참고: 보고 포트 카운터 감소 · 비교 보류 (실제 Epoch 미검증)",exact=True)).to_be_visible()
                        expect(history.get_by_text("포트 카운터 경계 참고: 비교 미평가 (실제 Epoch 미검증)",exact=True)).to_be_visible()
                        expect(history.get_by_text("포트 1 · Admin disabled / Oper down",exact=True)).to_be_visible()
                        expect(history.get_by_text("속도: 미확인 · Duplex: 미확인",exact=True)).to_be_visible()
                        expect(history).not_to_contain_text("PRIVATE-HISTORY")
                        expect(history).not_to_contain_text("a"*64)
                        expect(history.get_by_role("button",name="다음 이력")).to_be_disabled()
                        history.get_by_label("정밀 이력 수집 항목").select_option("D03")
                        expect(history.locator("tbody tr")).to_have_count(0)
                        history.get_by_role("button",name="정밀 이력 조회").click()
                        expect(history.get_by_text("Radio reset: 18446744073709551615",exact=True)).to_be_visible()
                        expect(history.get_by_text("TX timeout: 미확인",exact=True)).to_be_visible()
                        expect(history.get_by_text("RX CRC error: 0",exact=True)).to_be_visible()
                        expect(history.get_by_text("카운터 경계 참고: 보고 카운터 감소 · 비교 보류 (실제 Epoch 미검증)",exact=True)).to_be_visible()
                        expect(history.get_by_text("채널 Busy 4초 %: 42.5",exact=True)).to_be_visible()
                        expect(history.get_by_text("채널 Busy 64초 %: 0",exact=True)).to_be_visible()
                        expect(history).not_to_contain_text("PRIVATE-HISTORY")
                        expect(history).not_to_contain_text("b"*64)
                        history.get_by_label("정밀 이력 수집 항목").select_option("D04")
                        expect(history.locator("tbody tr")).to_have_count(0)
                        history.get_by_role("button",name="정밀 이력 조회").click()
                        history.get_by_text("채널 보고값 2행",exact=True).click()
                        expect(history.get_by_text("채널 36 · 대역 5GHz",exact=True)).to_be_visible()
                        expect(history.get_by_text("Retry: 18446744073709551615 · PHY error: 0 · MAC error: 미확인",exact=True)).to_be_visible()
                        expect(history.get_by_text("Noise 원문: 92*",exact=True)).to_be_visible()
                        expect(history.get_by_text("Util/Quality 보고값: 채널 8 / RX 3 / TX 2 / 확장 채널 1 / Quality 95",exact=True)).to_be_visible()
                        expect(history.get_by_text("Noise 원문: 미확인",exact=True)).to_be_visible()
                        expect(history.get_by_text("Coverage 보고값: 18446744073709551615/1 (0) · 합계 불일치",exact=True)).to_be_visible()
                        expect(history.get_by_text("Interference 보고값: 18/11/4/1 (34) · 합계 일치",exact=True)).to_be_visible()
                        expect(history.get_by_text("Coverage 보고값: 미확인",exact=True)).to_be_visible()
                        expect(history.get_by_text("Interference 보고값: 미확인",exact=True)).to_be_visible()
                        expect(history).not_to_contain_text("PRIVATE-HISTORY")
                        expect(history).not_to_contain_text("c"*64)
                        history.get_by_label("정밀 이력 수집 항목").select_option("D08")
                        expect(history.locator("tbody tr")).to_have_count(0)
                        history.get_by_label("정밀 이력 조회 기간").select_option("3600")
                        history.get_by_role("button",name="정밀 이력 조회").click()
                        expect(history).to_contain_text("조회 범위에 저장 기록 없음")
                        history.get_by_label("정밀 이력 조회 기간").select_option("86400")
                        history.get_by_role("button",name="정밀 이력 조회").click()
                        history.get_by_text("ARM 보고값 1행",exact=True).click()
                        expect(history.get_by_text("wifi0 · PHY 5GHz",exact=True)).to_be_visible()
                        expect(history.get_by_text("Reason: OFF(R) · 채널: 44- → 0 · Power 원문: 미확인 → 0 · 보고된 상대 경과: 62초",exact=True)).to_be_visible()
                        expect(history.get_by_text("wifi1 · PHY 2.4GHz",exact=True)).to_be_visible()
                        expect(history.get_by_text("이벤트 표 미보고 · 변경 없음으로 판단 불가",exact=True)).to_be_visible()
                        expect(history).not_to_contain_text("PRIVATE-HISTORY")
                        expect(history).not_to_contain_text("d"*64)
                        history.get_by_label("이력 WLC ID").fill("not-configured")
                        history.get_by_role("button",name="정밀 이력 조회").click()
                        expect(history).to_contain_text("이력 조회 실패")
                        expect(history.locator("tbody tr")).to_have_count(0)
                        view.selected_disclosure_days=7
                        try:
                            history.get_by_label("이력 WLC ID").fill("WLC-1")
                            history.get_by_label("정밀 이력 조회 기간").select_option("2592000")
                            history.get_by_role("button",name="정밀 이력 조회").click()
                            expect(history).to_contain_text("서버 기준 최근 7일")
                            expect(history).to_contain_text("요청 기간이 조회 제한됨")
                            expect(history.get_by_text("ARM 보고값 1행",exact=True)).to_be_visible()
                        finally:
                            view.selected_disclosure_days=30
                        archive=view.selected_history
                        try:
                            view.selected_history=None
                            history.get_by_label("이력 WLC ID").fill("WLC-1")
                            history.get_by_role("button",name="정밀 이력 조회").click()
                            expect(history).to_contain_text("정밀 이력 보존 비활성")
                            expect(history.locator("tbody tr")).to_have_count(0)
                        finally:
                            view.selected_history=archive
                        result["scenarios"]["admin_selected_history_index"]="pass"
                        cl02=page.locator("#cl02-history")
                        expect(cl02.get_by_role("heading",name="CL02 클러스터 전환 비교 이력")).to_be_visible()
                        expect(cl02.locator("tbody tr")).to_have_count(0)
                        cl02.get_by_label("CL02 종료 기준 며칠 전").fill("1")
                        cl02.get_by_label("CL02 조회 기간").select_option("7")
                        with page.expect_response(lambda r: "/api/admin/cl02-history?" in r.url) as cl_first:
                            cl02.get_by_role("button",name="CL02 이력 조회",exact=True).click()
                        require(cl_first.value.status==200,"CL02 history request failed")
                        expect(cl02.locator("tbody tr")).to_have_count(20)
                        expect(cl02).to_contain_text("페이지 간 스냅샷 아님")
                        expect(cl02).to_contain_text("서버 기준 최근 365일")
                        expect(cl02.get_by_text("비교 가능: 4",exact=True)).to_have_count(20)
                        expect(cl02.get_by_text("정상→위험: 2",exact=True)).to_have_count(20)
                        expect(cl02.get_by_text("과거 정책 관측 · 원인/서비스 영향 미검증",exact=True)).to_have_count(20)
                        expect(cl02).not_to_contain_text("PRIVATE-CL02-FIXTURE")
                        with page.expect_response(lambda r: "/api/admin/cl02-history?" in r.url) as cl_second:
                            cl02.get_by_role("button",name="CL02 다음",exact=True).click()
                        require(cl_second.value.status==200,"CL02 next page failed")
                        c1=parse_qs(urlsplit(cl_first.value.url).query)
                        c2=parse_qs(urlsplit(cl_second.value.url).query)
                        require(all(c1[k]==c2[k] for k in ("start","end","size")) and c2["page"]==["2"],
                                "CL02 pagination changed query bounds")
                        expect(cl02.locator("tbody tr")).to_have_count(1)
                        expect(cl02.get_by_role("button",name="CL02 다음",exact=True)).to_be_disabled()
                        export_link=cl02.get_by_role("link",name="CL02 CSV 페이지 다운로드",exact=True)
                        export_path=export_link.get_attribute("href")
                        require(parse_qs(urlsplit(export_path).query)==c2,"CL02 export changed page bounds")
                        status,headers,expected=verified_get(context,url,export_path,cert)
                        require(status==200 and "attachment" in headers.get("Content-Disposition",""),
                                "CL02 export not downloadable")
                        exported=list(csv.DictReader(io.StringIO(expected.decode("utf-8-sig"))))
                        require(len(exported)==2 and exported[0]["record_type"]=="page_metadata" and
                                exported[1]["page"]=="2" and exported[1]["comparable_radio_count"]=="4" and
                                exported[1]["service_impact"]=="unverified" and b"PRIVATE-CL02-FIXTURE" not in expected,
                                "CL02 exported receipt or privacy mismatch")
                        with page.expect_response(lambda response: response.url.endswith("/api/report-jobs")) as queued, page.expect_download() as pending:
                            export_link.click()
                        require(queued.value.status==202,"CL02 export was not accepted by the report queue")
                        download=pending.value
                        require(download.suggested_filename=="awqm-cl02-history-page.csv" and download.failure() is None,
                                "CL02 native download failed")
                        require(Path(download.path()).read_bytes()==expected,"CL02 native download differed from HTTPS")
                        cl02.get_by_role("button",name="CL02 이전",exact=True).click()
                        expect(cl02.locator("tbody tr")).to_have_count(20)
                        cl02.get_by_label("CL02 종료 기준 며칠 전").fill("10")
                        expect(cl02.locator("tbody tr")).to_have_count(0)
                        expect(cl02.get_by_role("link",name="CL02 CSV 페이지 다운로드",exact=True)).to_have_count(0)
                        cl02.get_by_role("button",name="CL02 이력 조회",exact=True).click()
                        expect(cl02).to_contain_text("허용된 조회 범위에 표시 가능한 기록 없음")
                        # Failure must clear results, not display stale or synthetic rows.
                        pattern="**/api/admin/cl02-history?*"
                        page.route(pattern,lambda route:route.fulfill(status=503,content_type="application/json",body='{}'))
                        try:
                            cl02.get_by_role("button",name="CL02 이력 조회",exact=True).click()
                            expect(cl02).to_contain_text("CL02 이력 조회 실패")
                            expect(cl02.locator("tbody tr")).to_have_count(0)
                            expect(cl02.get_by_role("button",name="CL02 다음",exact=True)).to_be_disabled()
                        finally:
                            page.unroute(pattern)
                        result["scenarios"]["admin_cl02_historical_index"]="pass"
                        if display_channels:
                            from .browser_display_validation import display_matrix
                            result["display_matrix"]=display_matrix(
                                p,display_channels,root,url,fixture_spki(cert),context.cookies(url))
                        submit_form(page,url,"/auth/logout",page.get_by_role("button",name="로그아웃",exact=True))
                        expect(page.locator('input[name="username"]')).to_be_visible()
                        result["scenarios"]["admin_login_status_logout"]="pass"
                        client_id="c"*32
                        require(verified_get(context,url,"/api/client?id="+client_id,cert)[0]==401,
                                "client detail exposed without session")
                        page=context.new_page()
                        login(page,url,"operator","#client/"+client_id)
                        expect(page.locator("#detailBody").get_by_text("72%")).to_be_visible()
                        require(verified_get(context,url,"/api/association-history?id=&page=1",cert)[0]==403,
                                "operator may not consult protected client history")
                        view.publish({},client_views=[],client_enabled=False)
                        page.get_by_role("button",name="상세 다시 조회").click()
                        expect(page.locator("#detailBody")).to_contain_text("현재 단말 관측을 조회할 수 없습니다.")
                        expect(page.locator("#detailBody")).not_to_contain_text("72%")
                        require(verified_get(context,url,"/api/client?id="+client_id,cert)[0]==404,
                                "withdrawn client observation exposed")
                        result["scenarios"]["client_deep_link_role_and_withdrawal"]="pass"
                    finally:
                        context.close()
                finally:
                    browser.close()
            result["result"]="pass"
            write_json(result_path,result)
            return result
        except BaseException:
            write_json(result_path,result)
            raise
        finally:
            stop.set();server.shutdown();server.server_close();thread.join(5)


if __name__=="__main__":
    parser=argparse.ArgumentParser()
    parser.add_argument("--output",type=Path,required=True)
    parser.add_argument("--display-channels",choices=("chrome","msedge"),nargs="+")
    args=parser.parse_args()
    print(json.dumps(browser_test(args.output,args.display_channels),ensure_ascii=False))
