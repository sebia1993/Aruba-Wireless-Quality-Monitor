"""Actual synthetic browser startup scenes; never connects to operating devices."""
import argparse
from contextlib import closing
import os,sqlite3,unittest
from pathlib import Path
from playwright.sync_api import expect,sync_playwright
from tests.test_startup_recovery import StartupRecoveryTests,until
from tests.test_startup_recovery_cohort import exercise_cohort



def verify_startup_capability(browser):
    # A bare desktop URL never held a capability. Preserve the reopening
    # guidance, rather than manufacturing a session expiry from startup poll.
    test=StartupRecoveryTests();test.setUp()
    try:
        base=f'http://127.0.0.1:{test.port}/'
        page=browser.new_page()
        try:
            page.goto(base+'devices')
            expect(page.locator('#notice')).to_contain_text('Windows AWQM')
            page.wait_for_timeout(1450)  # two ordinary startup poll intervals
            expect(page.locator('#notice')).to_contain_text('Windows AWQM')
            expect(page.locator('#startup-recovery-panel')).to_have_count(0)
            assert not test.logins
        finally:page.close()
        page=browser.new_page()
        try:
            page.goto(base+'#settings='+test.token)
            panel=page.locator('#startup-recovery-panel')
            expect(panel).to_contain_text('점검 준비 완료')
            # Send the next real status request with a revoked grant. The
            # unchanged HTTP auth policy must return 403 and retire the panel.
            def revoke(route):
                data=route.request.post_data_json if route.request.method=='POST' else None
                if isinstance(data,dict) and data.get('action')=='startup_status':
                    route.continue_(headers={**route.request.headers,'x-awqm-settings':'revoked-fixture'})
                else:route.continue_()
            page.route('**/api/desktop/devices',revoke)
            with page.expect_response(lambda r:r.status==403 and r.url.endswith('/api/desktop/devices')) as denied:
                expect(page.locator('#notice')).to_contain_text('인증 세션 만료')
            assert denied.value.status==403
            expect(panel).to_be_hidden()
            page.wait_for_timeout(850)
            expect(panel).to_be_hidden()
            assert not test.logins
        finally:page.close()
    finally:test.doCleanups()
    print('Startup capability browser PASS: bare URL guidance, valid capability, real 403 expiry, zero SSH')



def verify_unknown_service(browser):
    from contextlib import contextmanager
    from awqm.collection_owner import CollectionBusy
    test=StartupRecoveryTests();test.setUp()
    test.service_state='unknown'
    @contextmanager
    def unknown_owner():
        raise CollectionBusy(reason='service_unknown')
        yield
    test.monitor._owner_factory=unknown_owner
    page=browser.new_page()
    try:
        page.goto(f'http://127.0.0.1:{test.port}/#settings={test.token}')
        panel=page.locator('#startup-recovery-panel')
        expect(panel).to_contain_text('점검 준비 확인 필요')
        expect(panel).to_contain_text('Windows 서비스 확인 필요')
        page.locator('#header-collection-action').click()
        expect(panel).to_contain_text('점검 시작 보류')
        expect(panel).to_contain_text('service_unknown')
        assert not test.logins
        test._assert_preserved()
    finally:
        page.close()
        test.doCleanups()
    print('Startup service readiness browser PASS: unknown service not ready, actual start blocked, zero SSH')


def verify(browser,output=None):
    verify_startup_capability(browser)
    verify_unknown_service(browser)
    test=StartupRecoveryTests();test.setUp()
    def capture(page,name):
        if output:page.screenshot(path=output/(name+'.png'))
    try:
        page=browser.new_page(viewport={'width':1366,'height':820});errors=[]
        page.on('pageerror',lambda error:errors.append(type(error).__name__))
        page.goto(f'http://127.0.0.1:{test.port}/#settings={test.token}')
        panel=page.locator('#startup-recovery-panel');start=page.locator('#header-collection-action')
        expect(panel).to_contain_text('점검 준비 완료');assert not test.logins;capture(page,'ready')
        with closing(sqlite3.connect(test.core)) as writer:
            writer.execute('BEGIN IMMEDIATE');start.click()
            expect(panel).to_contain_text('DB 검사 중');capture(page,'db')
            expect(panel).to_contain_text('자동 복구 중');capture(page,'auto')
            expect(panel).to_contain_text('점검 시작 보류',timeout=10000)
            expect(panel).to_contain_text('storage_locked');expect(panel).to_contain_text('2/2');capture(page,'fail')
            assert not test.logins;writer.rollback()
        panel.get_by_role('button',name='복구 후 다시 시작').click()
        expect(panel).to_contain_text('첫 수집 완료 1/1대',timeout=10000)
        assert len(test.logins)==1;test._assert_preserved();capture(page,'actual-lock-result')
        page.set_viewport_size({'width':390,'height':750})
        expect(panel).to_be_visible();assert panel.evaluate('n=>n.scrollWidth<=n.clientWidth+1')
        capture(page,'narrow')
        # Normal host controls remain active and the receipt is retired on stop.
        expect(start).to_contain_text('점검 중지');start.click()
        page.locator('#header-stop-all-confirm').click();expect(start).to_contain_text('점검 시작')
        expect(panel).not_to_contain_text('첫 수집 완료 1/1대')
        assert not errors,errors
        page.close()
    finally:test.doCleanups()
    def progress(url,key,web):
        page=browser.new_page(viewport={'width':1280,'height':840})
        try:
            page.goto(url+'#settings='+key)
            panel=page.locator('#startup-recovery-panel')
            expect(panel).to_contain_text('인증 완료 8대 · 첫 수집 완료 6/10대')
            expect(panel).to_contain_text('연결 대기');expect(panel).to_contain_text('인증 중')
            expect(panel).to_contain_text('show cpuload');capture(page,'progress')
            page.locator('#noc-mode').click();expect(panel).to_be_hidden()
            page.wait_for_timeout(850);expect(panel).to_be_hidden()
            page.keyboard.press('Escape');expect(panel).to_be_visible()
        finally:page.close()
    exercise_cohort(unittest.TestCase(),progress)
    def complete(url,key,web):
        page=browser.new_page(viewport={'width':1280,'height':840})
        try:
            page.goto(url+'#settings='+key);panel=page.locator('#startup-recovery-panel')
            expect(panel).to_contain_text('인증 완료 10대 · 첫 수집 완료 10/10대')
            expect(panel.get_by_text('장비별 수집 결과')).to_be_visible();expect(page.locator('#header-collection-action')).to_contain_text('점검 중지')
            capture(page,'ok')
        finally:page.close()
    exercise_cohort(unittest.TestCase(),on_complete=complete)
    print('Startup recovery browser PASS: preflight, held DB, automatic retries, blocked/recovery, actual first result, 8/10 and 6/10, narrow viewport, NOC hide, stop; no real SSH')

if __name__=='__main__':
    parser=argparse.ArgumentParser();parser.add_argument('--output',type=Path);args=parser.parse_args()
    if args.output:args.output.mkdir(parents=True,exist_ok=True)
    path=os.environ.get('AWQM_VALIDATION_CHROMIUM') or os.environ.get('AWQM_TEST_CHROMIUM')
    with sync_playwright() as pw,pw.chromium.launch(**({'executable_path':path} if path else {})) as browser:verify(browser,args.output)
