"""Actual synthetic browser startup scenes; never connects to operating devices."""
import argparse
from contextlib import closing
import os,sqlite3,unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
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
            expect(panel).to_contain_text('정기 수집 준비 완료')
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



def verify_space_warning(browser):
    test=StartupRecoveryTests();test.setUp()
    page=browser.new_page()
    try:
        with patch.object(test.monitor.diagnostics, "_usage", return_value=SimpleNamespace(total=100*10**9,free=15*10**9)):
            page.goto(f"http://127.0.0.1:{test.port}/#settings={test.token}")
            panel=page.locator("#startup-recovery-panel")
            warning=panel.locator(":scope > .operator-collection-alert")
            expect(warning).to_be_visible()
            expect(warning).to_contain_text("여유 공간")
            # The details may stay closed. The warning must remain in sight.
            expect(panel.get_by_text("정기 수집 준비 완료",exact=True)).to_be_hidden()
            assert not test.logins
    finally:
        page.close()
        test.doCleanups()


def verify_space_recheck(browser, output):
    test=StartupRecoveryTests();test.setUp()
    page=browser.new_page(viewport={"width":1366,"height":920})
    try:
        space=SimpleNamespace(total=10**12,free=5*10**9)
        test.monitor.diagnostics._usage=lambda _:space
        page.goto(f"http://127.0.0.1:{test.port}/#settings={test.token}")
        panel=page.locator("#startup-recovery-panel")
        recheck=panel.get_by_role("button",name="저장 상태 다시 확인")
        start=page.locator("#start-selected")
        expect(panel).to_contain_text("5 GB 이하로 수집을 시작할 수 없습니다")
        expect(panel).to_contain_text("5 GB를 초과하도록")
        expect(panel).not_to_contain_text("10 GB를 초과하도록")
        expect(panel).not_to_contain_text("로컬 수집 가능")
        expect(start).to_be_disabled()
        expect(page.locator("#overview-start-count")).not_to_contain_text("시작 가능")
        if output:page.screenshot(path=output/"storage-hold.png")
        space.free=space.total+1
        recheck.click()
        expect(panel).to_contain_text("저장 경로나 여유 공간을 확인할 수 없습니다")
        expect(start).to_be_disabled()
        space.free=40*10**9
        recheck.click()
        expect(panel).to_contain_text("정기 수집 준비 완료")
        expect(start).to_be_enabled()
        # A tab left open must pick up a change without a manual recheck.
        space.free=4*10**9
        expect(panel).to_contain_text("여유 공간 4.0 GB",timeout=12000)
        expect(start).to_be_disabled()
        if output:page.screenshot(path=output/"space-updated.png")
        space.free=40*10**9
        recheck.click()
        expect(panel).to_contain_text("여유 공간 40.0 GB")
        expect(start).to_be_enabled()
        # Make the drop deterministic even with periodic measurements.
        # No login occurs and refresh must preserve the retry selection.
        diag=test.monitor.diagnostics
        original=diag.open_writer
        def drop(profile):
            space.free=5*10**9
            return original(profile)
        with patch.object(diag,"open_writer",side_effect=drop):
            start.click()
            expect(panel).to_contain_text("시작 시 저장 공간 부족",timeout=10000)
        expect(panel).to_contain_text("여유 공간 5.0 GB")
        expect(panel).not_to_contain_text("40.0 GB")
        if output:page.screenshot(path=output/"space-blocked.png")
        expect(panel).to_contain_text("5 GB를 초과하도록")
        expect(panel).not_to_contain_text("10 GB를 초과하도록")
        assert "disk_protection" not in panel.inner_text()
        expect(start).to_be_disabled()
        space.free=7*10**9
        recheck.click()
        expect(panel).to_contain_text("여유 공간 7.0 GB")
        expect(panel).to_contain_text("수집을 다시 시작할 때 저장소 쓰기 상태를 확인합니다")
        if output:page.screenshot(path=output/"space-cold-retry.png")
        panel.get_by_role("button",name="선택한 장비 다시 확인").click()
        retry=page.locator("#selected-recovery")
        expect(retry.locator("li")).to_have_count(1)
        expect(retry.locator("li")).to_contain_text(test.profile.host)
        assert not test.logins
        retry.get_by_role("button",name="1대 수집 다시 시작").click()
        expect(panel).to_contain_text("첫 수집 완료 1/1대",timeout=10000)
        assert len(test.logins)==1
        test._assert_preserved()
    finally:
        page.close()
        test.doCleanups()


def verify_stopped_writer(browser,output):
    from awqm.storage import ObservationDiskProtection
    test=StartupRecoveryTests();test.setUp()
    page=browser.new_page(viewport={"width":1366,"height":920})
    try:
        diag=test.monitor.diagnostics
        space=SimpleNamespace(total=10**12,free=40*10**9)
        diag._usage=lambda _:space
        diag.open_writer(test.profile)
        space.free=4*10**9
        with test.assertRaises(ObservationDiskProtection):
            diag.check_ready()
        diag.close_writer()
        space.free=7*10**9
        page.goto(f"http://127.0.0.1:{test.port}/#settings={test.token}")
        panel=page.locator("#startup-recovery-panel")
        recheck=panel.get_by_role("button",name="저장 상태 다시 확인")
        start=page.locator("#start-selected")
        expect(panel).to_contain_text("10 GB를 초과하도록")
        expect(start).to_be_disabled()
        if output:page.screenshot(path=output/"space-protected.png")
        space.free=10*10**9
        recheck.click()
        expect(panel).to_contain_text("여유 공간 10.0 GB")
        expect(panel).to_contain_text("수집 보호 중지 상태입니다")
        expect(start).to_be_disabled()
        space.free=10*10**9+1
        recheck.click()
        expect(panel).to_contain_text("10 GB 초과")
        expect(start).to_be_enabled()
        assert diag.disk_protection_latched() and not test.logins
        test._assert_preserved()
    finally:
        page.close()
        test.doCleanups()


def verify_unknown_service(browser):
    from contextlib import contextmanager
    from awqm.collection_owner import CollectionBusy
    test=StartupRecoveryTests();test.setUp()
    @contextmanager
    def unknown_owner():
        raise CollectionBusy(reason='service_unknown')
        yield
    test.monitor._owner_factory=unknown_owner
    page=browser.new_page()
    try:
        page.goto(f'http://127.0.0.1:{test.port}/#settings={test.token}')
        panel=page.locator('#startup-recovery-panel')
        expect(panel).to_contain_text('정기 수집 준비 확인 필요')
        expect(panel).to_contain_text('로컬 수집 확인 필요')
        expect(panel).not_to_contain_text('Windows 서비스')
        page.locator('#header-collection-action').click()
        page.locator('#start-selected').click()
        expect(panel).to_contain_text('정기 수집 시작 보류')
        expect(panel).to_contain_text('service_unknown')
        assert not test.logins
        test._assert_preserved()
    finally:
        page.close()
        test.doCleanups()
    print('Startup local readiness browser PASS: unknown legacy owner not ready, actual start blocked, zero SSH')


def verify_polling_cadence(browser):
    # Two authenticated tabs share the same backend request. Keep the real
    # idle request budget and prove passive discovery without changing the
    # existing active/cancel semantics or issuing extra device logins.
    import time
    test=StartupRecoveryTests();test.setUp()
    pages=[browser.new_page(),browser.new_page()]
    seen=[[],[]]
    try:
        for page,records in zip(pages,seen):
            def observe(req,records=records):
                if req.method=='POST' and req.url.endswith('/api/desktop/devices') and req.post_data_json=={'action':'startup_status'}:
                    records.append(time.monotonic())
            page.on('request',observe)
            page.goto(f'http://127.0.0.1:{test.port}/#settings={test.token}')
            expect(page.locator('#startup-recovery-panel')).to_contain_text('정기 수집 준비 완료')
        first,other=pages
        panel=other.locator('#startup-recovery-panel')
        # Warm, identical 4.3s real-time windows: at most three idle reads,
        # but at least one (passive cross-tab discovery remains enabled).
        count=len(seen[1]);other.wait_for_timeout(4300)
        idle=len(seen[1])-count
        assert 1<=idle<=3,('idle startup polling',idle)
        with closing(sqlite3.connect(test.core)) as writer:
            writer.execute('BEGIN IMMEDIATE')
            started=time.monotonic()
            first.locator('#header-collection-action').click()
            first.locator('#start-selected').click()
            expect(panel).to_contain_text('자동 복구 중',timeout=5000)
            assert time.monotonic()-started<5
            count=len(seen[1])
            # During the actual held retry, read-only status advances rapidly.
            other.wait_for_timeout(1450)
            active=len(seen[1])-count
            assert active>=1,('active startup polling',active)
            panel.get_by_role('button',name='자동 복구 취소').click()
            expect(panel).to_contain_text('정기 수집 시작 취소')
            expect(first.locator('#startup-recovery-panel')).to_contain_text('정기 수집 시작 취소')
            assert not test.logins
            writer.rollback()
        count=len(seen[1]);other.wait_for_timeout(4300)
        terminal=len(seen[1])-count
        assert 1<=terminal<=3,('terminal startup polling',terminal)
        other.locator('#noc-mode').click();expect(panel).to_be_hidden()
        count=len(seen[1]);other.wait_for_timeout(2300)
        assert len(seen[1])==count
        other.keyboard.press('Escape');expect(panel).to_be_visible()
        assert not test.logins
        test._assert_preserved()
        print(f'Startup polling browser PASS: idle {idle}/4.3s, active {active}/1.45s, terminal {terminal}/4.3s, NOC zero, cross-tab cancel, SSH zero')
    finally:
        for page in pages:page.close()
        test.doCleanups()


def verify(browser,output=None):
    verify_startup_capability(browser)
    verify_space_warning(browser)
    verify_space_recheck(browser,output)
    verify_stopped_writer(browser,output)
    verify_unknown_service(browser)
    verify_polling_cadence(browser)
    test=StartupRecoveryTests();test.setUp()
    def capture(page,name):
        if output:page.screenshot(path=output/(name+'.png'))
    try:
        space=SimpleNamespace(total=10**12,free=40*10**9)
        test.monitor.diagnostics._usage=lambda _:space
        page=browser.new_page(viewport={'width':1366,'height':920});errors=[]
        page.on('pageerror',lambda error:errors.append(type(error).__name__))
        page.goto(f'http://127.0.0.1:{test.port}/#settings={test.token}')
        panel=page.locator('#startup-recovery-panel');start=page.locator('#header-collection-action')
        expect(panel).to_contain_text('정기 수집 준비 완료');assert not test.logins;capture(page,'ready')
        expect(panel.locator("details[data-startup-details=ready] > summary")).to_be_visible()
        expect(panel.get_by_text("정기 수집 준비 완료",exact=True)).to_be_hidden()
        panel.locator("details[data-startup-details=ready] > summary").click()
        expect(panel.get_by_text("정기 수집 준비 완료",exact=True)).to_be_visible()
        assert not test.logins
        with closing(sqlite3.connect(test.core)) as writer:
            writer.execute('BEGIN IMMEDIATE');start.click()
            page.locator('#start-selected').click()
            expect(panel).to_contain_text('DB 검사 중');capture(page,'db')
            expect(panel).to_contain_text('자동 복구 중');capture(page,'auto')
            expect(panel).to_contain_text('정기 수집 시작 보류',timeout=10000)
            expect(panel).to_contain_text('storage_locked');expect(panel).to_contain_text('2/2');capture(page,'fail')
            assert not test.logins;writer.rollback()
        panel.get_by_role('button',name='선택한 장비 다시 확인').click()
        retry=page.locator('#selected-recovery')
        expect(retry.locator('li')).to_have_count(1)
        expect(retry.locator('li')).to_contain_text(test.profile.host)
        # A capacity change while a retry dialog is open invalidates its preview.
        confirm=retry.get_by_role('button',name='1대 수집 다시 시작')
        expect(confirm).to_be_enabled()
        receipt=test._status()
        space.free=4*10**9
        expect(panel).to_contain_text('여유 공간 4.0 GB',timeout=12000)
        expect(confirm).to_be_disabled()
        expect(retry).to_contain_text('저장소 상태가 바뀌어')
        retry.get_by_role('button',name='취소').click()
        expect(panel.get_by_role('button',name='선택한 장비 다시 확인')).to_have_count(0)
        expect(panel.get_by_role('button',name='다시 시작할 대상 확인')).to_have_count(0)
        assert 'storage_locked' not in panel.inner_text()
        capture(page,'space-after-lock')
        space.free=40*10**9
        expect(panel).to_contain_text('여유 공간 40.0 GB',timeout=12000)
        expect(panel).to_contain_text('마지막 시작 시 진단 DB 잠금')
        current=test._status()
        for key in ('id','reason','retry','targets','events'):
            assert current[key]==receipt[key], key
        capture(page,'space-after-lock-restored')
        panel.get_by_role('button',name='선택한 장비 다시 확인').click()
        expect(retry.locator('li')).to_have_count(1)
        expect(retry.locator('li')).to_contain_text(test.profile.host)
        assert not test.logins
        confirm.click()
        expect(panel).to_contain_text('첫 수집 완료 1/1대',timeout=10000)
        assert len(test.logins)==1;test._assert_preserved();capture(page,'actual-lock-result')
        page.set_viewport_size({'width':390,'height':750})
        expect(panel).to_be_visible();assert panel.evaluate('n=>n.scrollWidth<=n.clientWidth+1')
        capture(page,'narrow')
        # Normal host controls remain active and the receipt is retired on stop.
        expect(start).to_have_text('일시정지');start.click()
        page.locator('#header-stop-all-confirm').click();expect(start).to_have_text('수집 대상 선택')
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
            expect(panel.get_by_text('장비별 수집 결과')).to_be_hidden()
            panel.locator("details[data-startup-details=complete] > summary").click()
            expect(panel.get_by_text('장비별 수집 결과')).to_be_visible();expect(page.locator('#header-collection-action')).to_have_text('일시정지')
            capture(page,'ok')
        finally:page.close()
    exercise_cohort(unittest.TestCase(),on_complete=complete)
    print('Startup recovery browser PASS: preflight, held DB, automatic retries, blocked/recovery, actual first result, 8/10 and 6/10, narrow viewport, NOC hide, stop; no real SSH')

if __name__=='__main__':
    parser=argparse.ArgumentParser();parser.add_argument('--output',type=Path);args=parser.parse_args()
    if args.output:args.output.mkdir(parents=True,exist_ok=True)
    path=os.environ.get('AWQM_VALIDATION_CHROMIUM') or os.environ.get('AWQM_TEST_CHROMIUM')
    with sync_playwright() as pw,pw.chromium.launch(**({'executable_path':path} if path else {})) as browser:verify(browser,args.output)
