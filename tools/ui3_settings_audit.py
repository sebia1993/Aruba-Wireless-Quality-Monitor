"""Read-only synthetic settings audit in admitted Desktop and HTTPS Service."""
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.parse import urlsplit

from playwright.sync_api import expect, sync_playwright

from awqm.audit import AuditLog
from tools.browser_device_validation import server
from tools.browser_validation import fixture_spki, login
from tools.ui3_incident_rf_filters import service_fixture
from tools.ui3_routes import open_settings_category
from tools.ui3_wlc_scope_tabs import synthetic_view


def data_tab(page):
    page.locator('#nav [data-view="settings"]').click()
    open_settings_category(page,"데이터 및 백업")
    if page.locator("#settings-storage-details").count():
        page.locator("#settings-storage-details > summary").click()
    else:
        from tools.ui3_routes import expand_observation_backup
        expand_observation_backup(page)


def is_audit(request):
    path=urlsplit(request.url).path
    if path=="/api/admin/settings-audit":
        return True
    return path=="/api/desktop/analysis" and request.post_data_json.get("source") == "/api/operations/settings-audit"


def check(page, changed=False):
    seen=[]
    page.on("request",lambda request:seen.append(request) if is_audit(request) else None)
    data_tab(page)
    panel=page.locator("#operator-settings-audit")
    load=panel.get_by_role("button",name="최근 운영 변경 기록 조회")
    expect(load).to_be_visible()
    assert not seen
    with page.expect_response(lambda response:is_audit(response.request)) as received:
        load.click()
    assert received.value.status==200
    expect(panel.get_by_role("columnheader",name="시각 (KST)")).to_be_visible()
    expect(panel.locator("tbody tr")).to_have_count(2 if changed else 1)
    if changed:
        expect(panel.locator("tbody tr").first).to_contain_text("수집 주기 변경")
    expect(panel).to_contain_text("WLC 수집 일시 정지 요청")
    expect(panel).not_to_contain_text("PRIVATE_")
    assert len(seen)==1


def main():
    with TemporaryDirectory() as tmp, sync_playwright() as pw:
        root=Path(tmp)
        view=synthetic_view(root/"records")
        with server(root/"desktop") as (base,token,devices), pw.chromium.launch() as browser:
            devices.operations.audit_log().record("PRIVATE_ACTOR","wlc_pause_requested","PRIVATE_DEVICE")
            page=browser.new_page(viewport={"width":390,"height":840})
            page.goto(base+"#settings="+token)
            devices.dispatch({"action":"interval","seconds":120})
            check(page,changed=True)
            assert not devices.monitor.requests
        with service_fixture(root/"service",view) as (base,cert), pw.chromium.launch(args=[
            "--ignore-certificate-errors-spki-list="+fixture_spki(cert)]) as browser:
            AuditLog(root/"service"/"audit.db").record("PRIVATE_ACTOR","wlc_pause_requested","PRIVATE_DEVICE")
            admin=browser.new_page()
            login(admin,base,"admin")
            check(admin)
            operator=browser.new_page()
            login(operator,base,"operator")
            data_tab(operator)
            expect(operator.locator("#operator-settings-audit")).to_have_count(0)
    print("Audit Desktop and HTTPS Service PASS; no background read, role and redaction enforced")


if __name__=="__main__":
    main()
