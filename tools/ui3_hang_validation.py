"""Exercise operator actions and masked downloads through both loopback hosts."""
from contextlib import ExitStack, contextmanager
import argparse
from ipaddress import IPv4Network
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event, Thread
import time
from types import SimpleNamespace

from playwright.sync_api import expect, sync_playwright

from awqm.audit import AuditLog
from awqm.auth import Auth
from awqm.diagnostic_web import RestrictedTLS, handler_for
from awqm.service_config import HangPolicy, set_hang_pilot
from awqm.web_config import WebConfig, cert_expiry, tls_context
from tools.browser_device_validation import server as desktop_server
from tools.browser_validation import PASSWORD, ROLES, certificate, fixture, fixture_spki, login
from tools.ui3_routes import open_secondary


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


def exercise(page, store):
    open_secondary(page, "incidents")
    page.locator("[data-case-kind=hang]").click()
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
    panel.get_by_role("combobox", name="증상", exact=True).select_option("DATA_STALL")
    panel.get_by_label("실제 접수 시각", exact=False).fill("2025-01-02T12:34:00")
    panel.get_by_role("button", name="기록 저장", exact=True).click()
    expect(panel).to_contain_text("연결 후 통신 불가")
    # Wait for the new event and action rows (the symptom selector already contains its label).
    expect(panel.get_by_role("cell", name="연결 후 통신 불가", exact=True)).to_have_count(1)
    item = store.hang.list_incidents()[0]
    assert item["first_report_utc"] == 1735788840, item["first_report_utc"]
    assert item["first_registered_utc"] > item["first_report_utc"]
    assert item["current_revision"] == 2

    timeline = panel.get_by_role("region", name="사건 진행 이력")
    expect(timeline).to_contain_text("최초 징후")
    for action, action_label, revision in (("CONFIRM_IMPACT", "영향 확인", 3),
                                           ("MITIGATION", "현장 조치", 4),
                                           ("RETEST", "재시험", 7)):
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
            panel.get_by_role("combobox",name="기록 종류",exact=True).select_option("RETEST")
            panel.get_by_role("combobox",name="증상",exact=True).select_option("DATA_STALL")
            panel.get_by_role("combobox",name="재시험 대상",exact=True).select_option("true")
            panel.get_by_role("combobox",name="재시험 결과",exact=True).select_option("FAILURE")
            panel.get_by_role("button",name="기록 저장",exact=True).click()
            expect(timeline).to_contain_text("원래 AP 재시험 실패")
            expect(timeline).not_to_contain_text("서비스 복구 확인")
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
    assert download.suggested_filename == "AWQM-AP-incident.json" and download.failure() is None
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
        page = browser.new_page()
        errors = []
        page.on("pageerror",lambda err:errors.append(type(err).__name__))
        page.goto(base + "#settings=" + token)
        desktop_result = exercise(page, view.store)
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
        page = browser.new_page()
        page.on("pageerror",lambda err:errors.append(type(err).__name__))
        login(page,url,"operator")
        # The navigation markup is visible before the dashboard binds its handlers.
        expect(page.locator("body")).to_have_attribute("data-screen", "overview")
        service_result = exercise(page,service_view.store)
        assert not errors, errors
        return {"desktop":desktop_result,"authenticated_service":service_result,"desktop_ssh":0}


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    evidence = json.dumps(run(), ensure_ascii=False)
    if args.output:
        args.output.write_text(evidence + "\n", encoding="utf-8")
    print(evidence)
