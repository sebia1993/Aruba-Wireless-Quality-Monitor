"""Ten-target startup receipt, using controlled synthetic authentication events."""
from concurrent.futures import Future
from pathlib import Path
import time
from tempfile import TemporaryDirectory
from unittest import TestCase
from urllib.parse import urlsplit
from tests.test_desktop_start_503_hardening import _post_devices
from tests.test_startup_recovery import until
from tools.desktop_http_fixture import Monitor,server

class CohortMonitor(Monitor):
    _max_concurrent_logins=1
    def __init__(self,profiles):
        super().__init__(profiles);self.futures={}
    def start(self,profile,password,*,probe=False,preflight=False,startup=None):
        self.requests.append((profile.id,probe))
        future=Future();self.futures[profile.id]=future
        self.states[profile.id]={'profile':profile,'running':True,'connection':'연결 중','status':'연결 중',
            '_startup_id':startup.id,'_startup_authenticated':False,'_startup_first_at':None,'observed_at':12345,'stale':True}
        return future
    def resolve(self,id,*,ok=True,first=False):
        self.states[id].update(running=ok,connection='SSH 인증 성공' if ok else '인증 실패',
            status='조회 중' if ok else '인증 실패',_startup_authenticated=ok,_startup_first_at=int(time.time()) if first else None,
            current_command=None if first or not ok else 'show cpuload')
        self.futures[id].set_result('success' if ok else 'auth_failed')

def exercise_cohort(assertion, on_progress=None, on_complete=None):
    with TemporaryDirectory() as tmp,server(Path(tmp)/'desktop',monitor_factory=CohortMonitor) as (url,key,web):
        web.profiles.configure_shared('fixture','fixture-only-password',False,[f'192.0.2.{i}' for i in range(1,11)])
        profiles=web.profiles.list()
        for p in profiles[-2:]:web.profiles.set_device_role(p,'mm')
        web.monitor.states['WLC-1']={'observed_at':12345,'stale':True,'running':False}
        def api(action,**fields):return _post_devices(urlsplit(url).port,key,{'action':action,**fields})
        def status():return api('startup_status')[1]['startup']
        assertion.assertEqual(api('startup_begin',header_revision=web.observation_scope_revision)[0],200)
        until(lambda:'WLC-1' in web.monitor.futures)
        assertion.assertEqual(status()['first_results'],0)
        for i in range(1,9):
            id=f'WLC-{i}';until(lambda id=id:id in web.monitor.futures)
            web.monitor.resolve(id,first=i<=6)
        until(lambda:'WLC-9' in web.monitor.futures and status()['authenticated']==8)
        receipt=status();assertion.assertEqual(receipt['first_results'],6)
        assertion.assertEqual(len(receipt['targets']),10)
        assertion.assertEqual([row['role'] for row in receipt['targets']].count('mm'),2)
        assertion.assertEqual(receipt['targets'][8]['state'],'authenticating');assertion.assertEqual(receipt['targets'][9]['state'],'waiting')
        if on_progress:on_progress(url,key,web)
        if on_complete is not None:
            for i in (7,8):web.monitor.states[f'WLC-{i}']['_startup_first_at']=int(time.time())
            web.monitor.resolve('WLC-9',first=True)
            until(lambda:'WLC-10' in web.monitor.futures);web.monitor.resolve('WLC-10',first=True)
            until(lambda:status()['phase']=='complete')
            assertion.assertEqual(status()['first_results'],10);on_complete(url,key,web);return
        web.monitor.resolve('WLC-9',ok=False)
        # Two already authenticated devices return first real synthetic result.
        for i in (7,8): web.monitor.states[f'WLC-{i}']['_startup_first_at']=int(time.time())
        until(lambda:status()['phase']=='blocked')
        receipt=status();assertion.assertEqual(receipt['authenticated'],8);assertion.assertEqual(receipt['first_results'],8)
        assertion.assertEqual(receipt['targets'][8]['reason'],'auth_failed');assertion.assertEqual(receipt['targets'][9]['state'],'held')
        assertion.assertEqual(len(web.monitor.requests),9);assertion.assertNotIn('WLC-10',web.monitor.futures)
        assertion.assertNotIn('fixture-only-password',str(receipt))

class StartupCohortTests(TestCase):
    def test_ten_targets_authentication_and_result_are_distinct_current_events(self):exercise_cohort(self)
    def test_individual_pause_does_not_cancel_other_target_cohort(self):
        with TemporaryDirectory() as tmp,server(Path(tmp)/'desktop',monitor_factory=CohortMonitor) as (url,key,web):
            web.profiles.configure_shared('fixture','fixture-only-password',False,[f'192.0.2.{i}' for i in range(1,4)])
            def api(action,**fields):return _post_devices(urlsplit(url).port,key,{'action':action,**fields})
            self.assertEqual(api('startup_begin',header_revision=web.observation_scope_revision)[0],200)
            until(lambda:'WLC-1' in web.monitor.futures);web.monitor.resolve('WLC-1',first=True)
            until(lambda:'WLC-2' in web.monitor.futures)
            self.assertEqual(api('pause_wlc',id='WLC-3')[0],200)
            web.monitor.resolve('WLC-2',first=True)
            until(lambda:api('startup_status')[1]['startup']['phase']=='blocked')
            rows=api('startup_status')[1]['startup']['targets'];self.assertEqual(rows[2]['reason'],'user_stopped')
            self.assertTrue(web.monitor.state('WLC-1')['running']);self.assertTrue(web.monitor.state('WLC-2')['running'])
            self.assertEqual(len(web.monitor.requests),2);self.assertNotIn('WLC-3',web.monitor.futures)
    def test_account_edit_retires_receipt_without_late_old_batch(self):
        with TemporaryDirectory() as tmp,server(Path(tmp)/'desktop',monitor_factory=CohortMonitor) as (url,key,web):
            hosts=[f'192.0.2.{i}' for i in range(1,4)]
            web.profiles.configure_shared('fixture','fixture-only-password',False,hosts)
            def api(action,**fields):return _post_devices(urlsplit(url).port,key,{'action':action,**fields})
            self.assertEqual(api('startup_begin',header_revision=web.observation_scope_revision)[0],200)
            until(lambda:'WLC-1' in web.monitor.futures);old=api('startup_status')[1]['startup']['id']
            self.assertEqual(api('configure',username='fixture',password='replacement-fixture-only',remember=False,hosts=hosts)[0],200)
            web.monitor.resolve('WLC-1',ok=False)
            until(lambda:api('startup_status')[1]['startup'].get('id')!=old)
            self.assertEqual(len(web.monitor.requests),1)


class StartupPendingRegistrationTests(TestCase):
    def test_all_pending_registration_is_not_started_or_counted(self):
        with TemporaryDirectory() as tmp,server(Path(tmp)/'desktop') as (url,key,web):
            web.profiles.stage_first_device_batch('192.0.2.1','fixture','fixture-only-password',False)
            def api(action,**fields):return _post_devices(urlsplit(url).port,key,{'action':action,**fields})
            self.assertEqual(api('startup_begin',header_revision=web.observation_scope_revision)[0],200)
            until(lambda:api('startup_status')[1]['startup']['phase']=='unchanged')
            result=api('startup_status')[1]['startup']
            self.assertEqual(result['reason'],'registration_review_pending')
            self.assertEqual(result['targets'],[])
            self.assertEqual(result['first_results'],0)
            self.assertFalse(web.monitor.requests)
            self.assertEqual(web.profiles.device_batch_reviews()['WLC-1']['state'],'not_attempted')
