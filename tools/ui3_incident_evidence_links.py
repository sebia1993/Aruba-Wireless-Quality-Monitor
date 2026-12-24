"""I02: actual two incident records, owner-bound AP and original evidence routes."""
from pathlib import Path
from tempfile import TemporaryDirectory
from time import time
from types import SimpleNamespace
from unittest.mock import patch
import os

from playwright.sync_api import expect,sync_playwright
from awqm.hang_store import HangStore
from awqm.model import Radio
from tests.test_incident_workspace import synthetic_inventory
from tests.test_hang_store import sample
from tools.desktop_http_fixture import server
from tools.ui3_routes import open_secondary
from tools.ui3_incident_rf_filters import service_fixture
from tools.browser_validation import fixture_spki, login
from urllib.parse import parse_qs, urlsplit


def exercise(page,view,hid,rid,h_ap,r_ap,now,vid,*,service=False):
    page.set_default_timeout(7000)
    def request_path(req):
        if service:return req.url
        if req.url.endswith('/api/desktop/analysis') and req.method=='POST':
            return req.post_data_json.get('source','')
        return ''
    panel=page.locator('#incident-index')
    expect(panel).to_contain_text('영향 확인 1건')
    expect(panel).to_contain_text('RF 서비스 영향 확인 0건')
    h=panel.locator('tbody tr').filter(has_text='TEST-AP-0001')
    r=panel.locator('tbody tr').filter(has_text='TEST-AP-0002')
    expect(h).to_have_count(1);expect(r).to_have_count(1)
    expect(h).to_contain_text('장애 확인');expect(r).to_contain_text('장애 의심')
    expect(r).not_to_contain_text('장애 확인')
    h.locator('details > summary').click();r.locator('details > summary').click()
    expect(h).to_contain_text(hid);expect(r).to_contain_text(rid)
    v=panel.locator('tbody tr').filter(has_text='TEST-AP-0003')
    expect(v).to_have_count(1);expect(v).to_contain_text("사건 경과")
    v.locator('details > summary').click()
    expect(v).to_contain_text(vid);expect(v).to_contain_text("조사 작업 상태 · 대기")
    for row,name,physical in ((h,'TEST-AP-0001',h_ap),(r,'TEST-AP-0002',r_ap)):
        with page.expect_request(lambda req:urlsplit(request_path(req)).path=='/api/observations/ap') as pending:
            opener=row.get_by_role('button',name='현재 AP 요약',exact=True)
            expect(opener).to_have_count(1)
            opener.click()
        q=parse_qs(urlsplit(request_path(pending.value)).query)
        assert q['id']==[view.token('obs-ap\0'+physical)] and q['controller']==['WLC-1'],q
        expect(page.locator('#detailBody h3').first).to_contain_text(name)
        expect(page.locator('#detailBody')).to_contain_text('AP 요약')
        page.locator('#close').click()
        expect(page.locator('#detail')).to_be_hidden()
        expect(opener).to_be_focused()
    if not h.locator('details').evaluate('(node)=>node.open'):h.locator('details > summary').click()
    h.get_by_role('button',name='사건·조치 기록',exact=True).click()
    expect(panel).to_contain_text('서비스 영향 확인')
    expect(panel).to_contain_text('synthetic original AP retest pending')
    if not h.locator('details').evaluate('(node)=>node.open'):h.locator('details > summary').click()
    with page.expect_request(lambda req:urlsplit(request_path(req)).path=='/api/v15/comparison') as pending:
        h.get_by_role('button',name='전후 비교',exact=True).click()
    comparison=parse_qs(urlsplit(request_path(pending.value)).query)
    assert comparison.get('t_utc')==[str(now-180)] and comparison.get('physical_ap_id')==[view.token('obs-ap\0'+h_ap)] and comparison.get('controller')==['WLC-1'],comparison
    expect(page.locator('#v15-comparison-panel h4').first).to_contain_text('TEST-AP-0001')
    page.locator('#v15-comparison-panel').get_by_role('button',name='이전 화면으로 돌아가기').click()
    if not r.locator('details').evaluate('(node)=>node.open'):r.locator('details > summary').click()
    r.get_by_role('button',name='정책 근거 열기',exact=True).click()
    expect(page.locator('#detailBody h3').first).to_contain_text('TEST-AP-0002')
    expect(page.locator('#detailBody')).to_contain_text('미검증 (원인 미확정)')
    expect(page.locator('#detailBody')).to_contain_text('91')
    page.locator('#close').click()
    if not r.locator('details').evaluate('(node)=>node.open'):r.locator('details > summary').click()
    with page.expect_request(lambda req:urlsplit(request_path(req)).path=='/api/v15/comparison') as pending:
        r.get_by_role('button',name='전후 비교',exact=True).click()
    comparison=parse_qs(urlsplit(request_path(pending.value)).query)
    assert comparison.get('t_utc')==[str(now-120)] and comparison.get('physical_ap_id')==[view.token('obs-ap\0'+r_ap)] and comparison.get('controller')==['WLC-1'],comparison
    expect(page.locator('#v15-comparison-panel h4').first).to_contain_text('TEST-AP-0002')


def main():
    with TemporaryDirectory() as temp,sync_playwright() as pw:
        root=Path(temp);now=int(time());view=synthetic_inventory(root,now,3)
        hang=HangStore(view.store,clock=lambda:now-10)
        h_ap='site:02:00:00:00:00:01';r_ap='site:02:00:00:00:00:02'
        hid=hang.record_observation(sample('synthetic-H-104',at=now-180,ap_key=h_ap,
                owner_wlc_ip='192.0.2.1',stage='SUSTAINED',entry_reason='H03_CLIENT_ANOMALY'))
        report=hang.operator_action(dict(request_id='H-104-confirm', action_type='CONFIRM_IMPACT',
                incident_id=hid,base_revision=hang.detail(hid)['current_revision'],
                symptom_type='CONNECTION_FAILURE',note='synthetic original AP retest pending'),actor='fixture')
        assert report['service_impact']=='IMPACT_CONFIRMED'
        radio=Radio(r_ap+':0',r_ap,'TEST-AP-0002','WLC-1','5GHz',44,now-120,91,5,-94)
        with view.incidents.transaction() as db:
            rid=view.incidents.observe(db,radio,'synthetic-R-207',SimpleNamespace(status='PERSISTENT'),50)
        from awqm.hang_investigation import HangInvestigationManager
        manager=HangInvestigationManager(root,clock=lambda:now-10)
        key=next(row["id"] for row in view.rows if row["ap_name"]=="TEST-AP-0003")
        report=manager.register_manual_report(physical_ap_id=key,ap_name="TEST-AP-0003",owner_wlc_id="WLC-1")
        vid=report["incident_id"]
        manager.approve_and_queue(vid,physical_ap_id=key,ap_name="TEST-AP-0003",owner_wlc_id="WLC-1")
        with (server(root) as (base,token,devices),
                pw.chromium.launch(executable_path=os.environ.get('AWQM_TEST_CHROMIUM')) as browser,
                patch.object(devices.operations.diagnostics,'view',return_value=view)):
            devices.profiles.configure_shared('fixture','fixture-only',False,['192.0.2.1'])
            page=browser.new_page(viewport={'width':1366,'height':768})
            page.goto(base+'#settings='+token);open_secondary(page,'incidents')
            exercise(page,view,hid,rid,h_ap,r_ap,now,vid)
            assert not devices.monitor.requests
            page.close()
        with service_fixture(root/'service',view,service_targets=[SimpleNamespace(id='WLC-1',ip='192.0.2.1')]) as (url,cert), pw.chromium.launch(
                executable_path=os.environ.get('AWQM_TEST_CHROMIUM'),args=['--ignore-certificate-errors-spki-list='+fixture_spki(cert)]) as browser:
            page=browser.new_page(viewport={'width':1366,'height':768});login(page,url,'operator')
            open_secondary(page,'incidents');exercise(page,view,hid,rid,h_ap,r_ap,now,vid,service=True);page.close()
        view.store.close()
    print('I02 passed: exact Hang/RF source, distinct impact, linked AP, evidence and comparison; no SSH')

if __name__=='__main__':main()
