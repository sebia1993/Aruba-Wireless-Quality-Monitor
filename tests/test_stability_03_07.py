"""Actual disposable Desktop HTTP/monitor/Store; Service production auth gate."""
import time
from threading import Event
from unittest import TestCase
from unittest.mock import patch
from tests import test_startup_recovery as base
from tests.test_device_monitor import Session
from awqm.worker import BACKOFF
import paramiko

class HealthySession(Session):
    def run(self,name,**kwargs):
        # In a real CLI unsupported optional commands return a complete
        # error, rather than the generic fixture's KeyError/transport close.
        if name not in self.responses:
            self.calls.append(name)
            return "% Invalid input"
        return super().run(name,**kwargs)

class StartupAuthStability(TestCase):
    setUp=base.StartupRecoveryTests.setUp
    _read=base.StartupRecoveryTests._read
    _old_row=base.StartupRecoveryTests._old_row
    _assert_preserved=base.StartupRecoveryTests._assert_preserved
    _api=base.StartupRecoveryTests._api
    _begin=base.StartupRecoveryTests._begin
    _status=base.StartupRecoveryTests._status

    def _current_radios(self):
        import sqlite3
        from contextlib import closing
        with closing(sqlite3.connect(self.core.as_uri()+"?mode=ro",uri=True)) as db:
            return db.execute("SELECT COUNT(*) FROM latest WHERE radio_id <> 'old:0'").fetchone()[0]

    def test_post_auth_cli_failure_counts_auth_not_first_commit(self):
        from awqm.device_profiles import open_session
        from unittest.mock import Mock
        from awqm.ssh_shell import ShellSession
        transport=Mock();attempts=[]
        def connect(profile,password,*,stopped):
            attempts.append(profile.id)
            return open_session(profile,password,stopped=stopped)
        self.monitor._factory=connect
        with patch('awqm.device_profiles._DeviceSSH',return_value=transport),patch.object(ShellSession,'open',side_effect=RuntimeError('synthetic shell refused')):
            self.assertEqual(self._begin()[0],200)
            base.until(lambda:self._status()['phase']=='blocked',timeout=5)
            receipt=self._status();state=self.monitor.state(self.profile.id)
            self.assertEqual(receipt['first_results'],0)
            self.assertEqual(attempts,[self.profile.id])
            self.assertIn('CLI 열기 실패',state['cli']);transport.connect.assert_called_once()
            self.assertEqual(receipt['authenticated'],1,receipt)
            self.assertEqual(receipt['targets'][0]['reason'],'failed')
            self.assertIsNone(receipt['targets'][0]['first_at'])
            self.assertEqual(self._current_radios(),0)
            transport.connect.assert_called_once()
            self._assert_preserved()

    def test_single_first_unreachable_then_real_reconnect_receipt_vs_live(self):
        attempts=[]
        def connect(profile,password,*,stopped):
            attempts.append(time.monotonic())
            if len(attempts)==1:raise ConnectionRefusedError()
            session=HealthySession();session.host_key_fingerprint=self.profile.fingerprint;return session
        self.monitor._factory=connect
        self.assertEqual(self._begin()[0],200)
        base.until(lambda:self._status()['phase']=='blocked',timeout=5)
        receipt=self._status();state=self.monitor.state(self.profile.id)
        self.assertEqual((receipt['authenticated'],receipt['first_results']),(0,0))
        self.assertEqual(receipt['targets'][0]['reason'],'unreachable')
        self.assertIsNotNone(state['retry_at']);self.assertGreater(state['retry_at']-time.time(),BACKOFF[0]-3)
        tray=self.monitor.tray_metadata((self.profile.id,))[0]
        self.assertEqual(tray['retry_at'],state['retry_at'])
        self.assertIsNone(receipt['targets'][0]['first_at'])
        self.assertEqual(self._current_radios(),0)
        base.until(lambda:self.monitor.startup_state(self.profile.id)['_startup_first_at'] is not None,timeout=BACKOFF[0]+12)
        live=self.monitor.state(self.profile.id);after=self._status()
        self.assertEqual(len(attempts),2);self.assertGreaterEqual(attempts[1]-attempts[0],BACKOFF[0]-.1)
        self.assertEqual(after['id'],receipt['id']);self.assertEqual(after['phase'],'blocked')
        self.assertEqual(after['first_results'],0)
        self.assertIsNotNone(live['observed_at']);self.assertFalse(live['stale'])
        tray=self.monitor.tray_metadata((self.profile.id,))[0]
        self.assertEqual(tray['observed_at'],live['observed_at']);self.assertFalse(tray['stale'])
        self.assertIsNotNone(self.monitor.startup_state(self.profile.id)['_startup_first_at'])
        self.assertEqual(self._current_radios(),2)
        print('startup initial vs live',{'request':receipt['id'],'initial':receipt['phase'],'reason':receipt['targets'][0]['reason'],
            'reconnect_seconds':round(attempts[1]-attempts[0],3),'live_first':self.monitor.startup_state(self.profile.id)['_startup_first_at']},flush=True)
        self._assert_preserved()

    def test_multiple_last_fails_partial_receipt_then_live_recovers(self):
        self.profiles.configure_shared('reader','fixture-password',False,[f'192.0.2.{i}' for i in range(1,4)])
        attempts=[]
        def connect(profile,password,*,stopped):
            attempts.append((profile.id,time.monotonic()))
            if profile.id=='WLC-3' and sum(x[0]=='WLC-3' for x in attempts)==1:
                raise ConnectionRefusedError()
            session=HealthySession(int(profile.id[-1]));session.host_key_fingerprint=self.profile.fingerprint;return session
        self.monitor._factory=connect
        self.assertEqual(self._begin()[0],200)
        base.until(lambda:self._status()['phase']=='blocked',timeout=8)
        initial=self._status()
        self.assertEqual(initial['authenticated'],2);self.assertEqual(initial['first_results'],2)
        print('fixture peer state',[(id,self.monitor.state(id)['cli'],self.monitor.state(id)['status'],self.monitor.state(id).get('retry_at')) for id in ('WLC-1','WLC-2','WLC-3')],flush=True)
        self.assertEqual([row['state'] for row in initial['targets']],['complete','complete','failed'])
        self.assertEqual(initial['targets'][2]['reason'],'unreachable')
        self.assertEqual(self._current_radios(),4)
        base.until(lambda:self.monitor.startup_state('WLC-3')['_startup_first_at'] is not None,timeout=BACKOFF[0]+12)
        again=self._status();self.assertEqual(again['id'],initial['id']);self.assertEqual(again['first_results'],2)
        last=[x[1] for x in attempts if x[0]=='WLC-3']
        self.assertEqual(len(last),2);self.assertGreaterEqual(last[1]-last[0],BACKOFF[0]-.1)
        self.assertEqual(self._current_radios(),6)
        print('startup partial vs live',{'request':initial['id'],'initial_first':2,'live_first':self.monitor.startup_state('WLC-3')['_startup_first_at'],'reconnect_seconds':round(last[1]-last[0],3)},flush=True)

    def test_first_failure_other_targets_pending_no_old_first_result(self):
        self.profiles.configure_shared('reader','fixture-password',False,[f'192.0.2.{i}' for i in range(1,4)])
        entered=Event();release=Event();attempts=[]
        def connect(profile,password,*,stopped):
            attempts.append(profile.id)
            if profile.id=='WLC-1':raise ConnectionRefusedError()
            if profile.id=='WLC-2':
                entered.set();release.wait(8)
            s=HealthySession(int(profile.id[-1]));s.host_key_fingerprint=self.profile.fingerprint;return s
        self.monitor._factory=connect
        try:
            self.assertEqual(self._begin()[0],200);self.assertTrue(entered.wait(5))
            base.until(lambda:self._status()['targets'][0].get('reason')=='unreachable')
            r=self._status()
            self.assertEqual([x['state'] for x in r['targets']],['failed','authenticating','waiting'])
            self.assertEqual(r['first_results'],0);self.assertEqual(attempts,['WLC-1','WLC-2'])
            self.assertNotEqual(r['phase'],'blocked')
            release.set();base.until(lambda:self._status()['phase']=='blocked',timeout=8)
            final=self._status();self.assertEqual(final['id'],r['id']);self.assertEqual(final['first_results'],2)
            print('pending cohort',{'request':r['id'],'states':[x['state'] for x in r['targets']],'final_first':2},flush=True)
        finally:release.set()


class SharedAuthDesktopAndService(TestCase):
    def test_desktop_real_monitor_definite_denial_vs_no_aaa_decision(self):
        from awqm.device_monitor import DeviceMonitor
        from tests.test_device_monitor import profile
        for message,expected in (('Authentication failed.','auth_failed'),('Authentication timeout.','unreachable'),
                                 ('Authentication failed: transport shut down or saw EOF','unreachable')):
            with self.subTest(message=message):
                calls=[]
                def factory(p,pw,*,stopped):
                    calls.append(p.id)
                    if p.id=='WLC-1':raise paramiko.AuthenticationException(message)
                    return Session(2)
                from awqm.startup_recovery import Attempt
                monitor=DeviceMonitor(factory,interval=600)
                try:
                    startup=Attempt()
                    first=monitor.start(profile(1),'fixture',once=True,startup=startup).result(3)
                    second=monitor.start(profile(2),'fixture',once=True,startup=startup).result(3)
                    failed=monitor.startup_state("WLC-1")
                    self.assertFalse(failed["_startup_authenticated"])
                    self.assertIsNone(failed["_startup_first_at"])
                    self.assertEqual(first,expected)
                    if expected=='auth_failed':
                        self.assertEqual(second,'auth_blocked');self.assertEqual(calls,['WLC-1'])
                    else:
                        self.assertEqual(second,'success');self.assertEqual(calls,['WLC-1','WLC-2'])
                    print('desktop auth',{'case':message,'first':first,'second':second,'new_attempts':len(calls)},flush=True)
                finally:monitor.close()

    def test_desktop_denial_does_not_close_existing_session_or_admit_new_auth(self):
        from awqm.device_monitor import DeviceMonitor
        from tests.test_device_monitor import profile
        attempts=[];healthy=HealthySession(2)
        def factory(p,pw,*,stopped):
            attempts.append(p.id)
            if p.id=="WLC-1":raise paramiko.AuthenticationException("Authentication failed.")
            return healthy
        monitor=DeviceMonitor(factory,interval=600)
        try:
            self.assertEqual(monitor.start(profile(2),"fixture").result(3),"success")
            self.assertEqual(monitor.start(profile(1),"fixture",once=True).result(3),"auth_failed")
            self.assertTrue(monitor.state("WLC-2")["running"]);self.assertFalse(healthy.closed)
            monitor.stop("WLC-2")
            base.until(lambda:not monitor.state("WLC-2")["running"])
            # New request under the same held account must not enter factory.
            self.assertEqual(monitor.start(profile(2),"fixture",once=True).result(3),"auth_blocked")
            self.assertEqual(attempts,["WLC-2","WLC-1"])
        finally:monitor.close()

    def test_service_real_gate_existing_session_and_shared_hold(self):
        from awqm.service_runtime import ConnectionGate,SharedCredentialRejected
        from pathlib import Path
        from types import SimpleNamespace
        for message in ('Authentication failed.','Authentication timeout.',
                        'Authentication failed: transport shut down or saw EOF'):
            with self.subTest(message=message):
                calls=[];closed=[]
                class Transport:
                    def __init__(self,host,known):self.host=host
                    def connect(self,user,pw):
                        calls.append(self.host)
                        if self.host=='192.0.2.1':raise paramiko.AuthenticationException(message)
                    def close(self):closed.append(self.host)
                gate=ConnectionGate(Path('unused-fixture'),load_secret=lambda target:'fixture',transport_factory=Transport,shell_factory=lambda t:t)
                target=lambda i:SimpleNamespace(username='fixture',ip=f'192.0.2.{i}')
                prior=gate.connect(target(2))
                with self.assertRaises(SharedCredentialRejected):gate.connect(target(1))
                with self.assertRaises(SharedCredentialRejected):gate.connect(target(2))
                self.assertEqual(calls,['192.0.2.2','192.0.2.1'])
                self.assertEqual(closed,['192.0.2.1'])
                self.assertEqual(prior.host,'192.0.2.2')
                print('service auth',{'case':message,'new_attempts_after_hold':0,'prior_closed':False},flush=True)

    def test_service_postauth_shell_failure_no_command_or_current_result(self):
        from awqm.service_runtime import ConnectionGate
        from awqm.worker import ControllerWorker
        from pathlib import Path
        from types import SimpleNamespace
        attempts=[];closed=[];shells=[]
        class Transport:
            def __init__(self,host,known):self.host=host
            def connect(self,user,pw):attempts.append(self.host)
            def close(self):closed.append(self.host)
        class Shell(HealthySession):
            def __init__(self,transport):
                super().__init__(int(transport.host[-1]));self.transport=transport;shells.append(self)
            def open(self):
                if self.transport.host.endswith('.1'):raise RuntimeError('synthetic shell unavailable')
                super().open()
            def close(self):super().close();self.transport.close()
        gate=ConnectionGate(Path('unused-fixture'),load_secret=lambda target:'fixture',transport_factory=Transport,shell_factory=Shell)
        target=lambda i:SimpleNamespace(username='fixture',ip=f'192.0.2.{i}')
        failed=ControllerWorker('WLC-1',lambda:gate.connect(target(1)),clock=lambda:1000,wall=lambda:1000)
        normal=ControllerWorker('WLC-2',lambda:gate.connect(target(2)),clock=lambda:1000,wall=lambda:1000)
        try:
            result=failed.tick()
            self.assertEqual(failed.generation,0);self.assertFalse(failed.latest);self.assertFalse(shells[0].calls)
            self.assertEqual(closed,['192.0.2.1']);self.assertEqual(failed.next_connect,1000+BACKOFF[0])
            self.assertFalse(gate.rejected)
            normal.tick()
            self.assertEqual(normal.generation,1)
            self.assertTrue(shells[1].calls)
            self.assertEqual(attempts,['192.0.2.1','192.0.2.2'])
            self.assertTrue(normal.latest)
            print('service shell failure',{'authenticated_transport':1,'failed_generation':failed.generation,
              'failed_command_count':len(shells[0].calls),'normal_generation':normal.generation},flush=True)
        finally:failed._close();normal._close()
