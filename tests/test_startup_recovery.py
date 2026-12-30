"""Actual loopback startup recovery uses a disposable DB and scripted SSH."""
import sqlite3,time,unittest
from contextlib import closing
from tests import test_desktop_start_preservation as fixture
from tests.test_desktop_start_503_hardening import _post_devices
def until(predicate,timeout=10):
    deadline=time.monotonic()+timeout
    while not predicate():
        if time.monotonic()>=deadline:raise AssertionError('startup did not reach expected state')
        time.sleep(.03)

class StartupRecoveryTests(unittest.TestCase):
    def setUp(self):
        fixture.DesktopStartPreservationTests.setUp(self)
    _read=fixture.DesktopStartPreservationTests._read
    _old_row=fixture.DesktopStartPreservationTests._old_row
    _assert_preserved=fixture.DesktopStartPreservationTests._assert_preserved
    def _api(self,action,**fields):
        return _post_devices(self.port,self.token,{'action':action,**fields})
    def _begin(self):
        return self._api('startup_begin',header_revision=self._read()['observation_scope_revision'])
    def _status(self):
        status,value=self._api('startup_status');self.assertEqual(status,200);return value['startup']
    def test_local_readiness_and_unknown_legacy_owner_fail_closed(self):
        from contextlib import contextmanager
        from awqm.collection_owner import CollectionBusy
        self._status();until(lambda:self._status()['phase']=='ready')
        self.assertNotIn('service',self._status()['preflight'])
        self.assertEqual(self.logins,[])
        @contextmanager
        def unknown():
            raise CollectionBusy(reason='service_unknown')
            yield
        self.monitor._owner_factory=unknown
        self.assertEqual(self._api('startup_recheck')[0],200)
        until(lambda:self._status()['phase']=='ready')
        self.assertNotIn('service',self._status()['preflight'])
        self.assertEqual(self._status()['preflight']['local'],'service_unknown')
        self.assertEqual(self._begin()[0],200)
        until(lambda:self._status()['phase']=='blocked')
        self.assertEqual(self._status()['reason'],'service_unknown')
        self.assertEqual(self._status()['retry'],0)
        self.assertFalse(self.logins);self._assert_preserved()

    def test_ready_remeasures_space_without_connecting(self):
        from types import SimpleNamespace
        space=SimpleNamespace(total=10**12,free=40*10**9)
        self.monitor.diagnostics._usage=lambda _:space
        until(lambda:self._status()['phase']=='ready')
        self.assertEqual(self._status()['preflight']['free_bytes'],space.free)
        space.free=4*10**9
        until(lambda:self._status()['preflight'].get('free_bytes')==space.free,timeout=6)
        state=self._status()['preflight']
        self.assertEqual(state['disk'],'critical')
        self.assertFalse(state['protected'])
        self.assertFalse(self.logins)
        self._assert_preserved()

    def test_space_falls_after_preflight_uses_blocking_measurement(self):
        from types import SimpleNamespace
        from unittest.mock import patch
        diag=self.monitor.diagnostics
        space=SimpleNamespace(total=10**12,free=40*10**9)
        diag._usage=lambda _:space
        original=diag.open_writer
        def run(profile):
            space.free=4*10**9
            return original(profile)
        with patch.object(diag,'open_writer',side_effect=run):
            self.assertEqual(self._begin()[0],200)
            until(lambda:self._status()['phase']=='blocked')
        status=self._status()
        self.assertEqual(status['reason'],'disk_protection')
        self.assertEqual(status['preflight']['free_bytes'],4*10**9)
        self.assertEqual(status['preflight']['disk'],'critical')
        self.assertFalse(status['preflight']['protected'])
        self.assertFalse(diag.disk_protection_latched())
        space.free=7*10**9
        self.assertEqual(self._api('startup_recheck')[0],200)
        until(lambda:self._status()['preflight'].get('free_bytes')==space.free)
        self.assertEqual(self._status()['preflight']['disk'],'limited')
        self.assertEqual(self._status()['id'],status['id'])
        self.assertFalse(self.logins)
        self._assert_preserved()

    def test_collection_hold_recheck_preserves_receipt_and_requires_write(self):
        from types import SimpleNamespace
        from awqm.storage import ObservationDiskProtection
        space=SimpleNamespace(total=10**12,free=40*10**9)
        diag=self.monitor.diagnostics
        diag._usage=lambda _:space
        diag.open_writer(self.profile)
        space.free=5*10**9
        with self.assertRaises(ObservationDiskProtection):
            diag.check_ready()
        diag.close_writer()
        self.assertTrue(diag.disk_protection_latched())
        self.assertEqual(self._begin()[0],200)
        until(lambda:self._status()['phase']=='blocked')
        original=self._status()
        self.assertEqual(original['reason'],'disk_protection')
        for free, level in ((10*10**9,'critical'),(10*10**9+1,'warning')):
            space.free=free
            self.assertEqual(self._api('startup_recheck')[0],200)
            until(lambda:self._status()['preflight'].get('free_bytes')==free)
            status=self._status()
            self.assertEqual(status['id'],original['id'])
            self.assertEqual(status['preflight']['disk'],level)
            self.assertTrue(status['preflight']['write_pending'])
            self.assertFalse(self.logins)
        self._assert_preserved()
        self.assertEqual(self._begin()[0],200)
        until(lambda:self._status()['phase']=='complete')
        self.assertEqual(self.logins,[self.profile])

    def test_blocked_storage_refreshes_space_only_and_preserves_retry(self):
        from types import SimpleNamespace
        from unittest.mock import patch
        from awqm.local_diagnostics import DesktopStorageUnavailable
        diag=self.monitor.diagnostics
        space=SimpleNamespace(total=10**12,free=40*10**9)
        diag._usage=lambda _:space
        with patch('awqm.startup_recovery.SPACE_REFRESH_SECONDS',.1), patch.object(
                diag,'open_writer',side_effect=DesktopStorageUnavailable('storage_locked','fixture')) as writer:
            self.assertEqual(self._begin()[0],200)
            until(lambda:self._status()['phase']=='blocked')
            original=self._status()
            self.assertEqual(original['reason'],'storage_locked')
            for free,level in ((4*10**9,'critical'),(7*10**9,'limited'),(40*10**9,'normal')):
                space.free=free
                until(lambda:self._status()['preflight'].get('free_bytes')==free,timeout=3)
                status=self._status()
                self.assertEqual(status['preflight']['disk'],level)
                self.assertFalse(status['preflight']['protected'])
                for key in ('id','targets','reason','phase','events','retry'):
                    self.assertEqual(status[key],original[key])
            writer.assert_called_once()
        self.assertFalse(self.logins)
        self._assert_preserved()

    def test_unmeasurable_collection_volume_cannot_start(self):
        from types import SimpleNamespace
        self.monitor.diagnostics._usage=lambda _:SimpleNamespace(total=1,free=12*10**9)
        self.assertEqual(self._begin()[0],200)
        until(lambda:self._status()['phase']=='blocked')
        result=self._status()
        self.assertEqual(result['preflight']['disk'],'unknown')
        self.assertIsNone(result['preflight']['free_bytes'])
        self.assertEqual(result['reason'],'storage_io_error')
        self.assertFalse(self.logins)
        self._assert_preserved()

    def test_existing_collection_excludes_pending_registration(self):
        # C's explicit registration confirmation is not implicit header-start
        # authority. Only the one admitted existing device is a startup target.
        intent=self.profiles.registration_preview_input("192.0.2.2")
        added=self.profiles.commit_registration_review(intent,[("not_attempted",None)],authorized=lambda:True)
        self.assertEqual(added[0]["id"],"WLC-2")
        self.assertEqual(self._begin()[0],200)
        until(lambda:self._status()['phase']=='complete')
        receipt=self._status()
        self.assertEqual([row['id'] for row in receipt['targets']],['WLC-1'])
        self.assertEqual(receipt['first_results'],1)
        self.assertEqual([p.id for p in self.logins],['WLC-1'])
        self.assertEqual(self.profiles.device_batch_reviews()['WLC-2']['state'],'not_attempted')

    def test_progress_cancel_locked_storage_no_late_ssh(self):
        with closing(sqlite3.connect(self.core)) as writer:
            writer.execute('BEGIN IMMEDIATE'); started=time.monotonic()
            status,result=self._begin()
            self.assertEqual(status,200,result)
            self.assertLess(time.monotonic()-started,2)
            until(lambda:self._status()['phase'] in ('database','recovering'))
            self.assertEqual(self.logins,[])
            request=self._status()['id']
            self.assertEqual(self._api('startup_cancel',request_id=request)[0],200)
            writer.rollback()
        until(lambda:self._status()['phase']=='cancelled')
        self.assertFalse(self.logins);self._assert_preserved()
    def test_temporary_lock_auto_recovers_once_and_counts_first(self):
        with closing(sqlite3.connect(self.core)) as writer:
            writer.execute('BEGIN IMMEDIATE')
            self.assertEqual(self._begin()[0],200)
            until(lambda:self._status()['phase']=='recovering', timeout=10)
            self.assertEqual(self.logins,[]);writer.rollback()
        until(lambda:self._status()['phase']=='complete',timeout=15)
        result=self._status();self.assertEqual(result['authenticated'],1);self.assertEqual(result['first_results'],1)
        self.assertEqual(len(self.logins),1);self._assert_preserved()

    def test_retry_status_remains_visible_while_database_retry_runs(self):
        from threading import Event
        from unittest.mock import patch
        from awqm import local_diagnostics
        original=local_diagnostics._LocalStore
        second_entered=Event();release=Event();calls=[]
        def gated(*args,**kwargs):
            calls.append(time.monotonic())
            if len(calls)==2:
                second_entered.set()
                if not release.wait(10):raise AssertionError('retry gate not released')
            return original(*args,**kwargs)
        with patch.object(local_diagnostics,'_LocalStore',gated):
            with closing(sqlite3.connect(self.core)) as writer:
                writer.execute('BEGIN IMMEDIATE')
                try:
                    self.assertEqual(self._begin()[0],200)
                    self.assertTrue(second_entered.wait(10))
                    receipt=self._status()
                    self.assertEqual(receipt['retry'],1)
                    self.assertEqual(receipt['phase'],'recovering')
                    self.assertEqual(receipt['reason'],'storage_locked')
                    self.assertFalse(self.logins)
                finally:
                    writer.rollback();release.set()
            until(lambda:self._status()['phase']=='complete',timeout=15)
        self.assertEqual(len(calls),2)
        self.assertEqual(len(self.logins),1)
        self._assert_preserved()

    def test_cancel_during_actual_database_retry_drains_without_login(self):
        from threading import Event
        from unittest.mock import patch
        from awqm import local_diagnostics
        original=local_diagnostics._LocalStore
        second_entered=Event();release=Event();calls=[]
        def gated(*args,**kwargs):
            calls.append(time.monotonic())
            if len(calls)==2:
                second_entered.set()
                if not release.wait(10):raise AssertionError('retry gate not released')
            return original(*args,**kwargs)
        with patch.object(local_diagnostics,'_LocalStore',gated):
            with closing(sqlite3.connect(self.core)) as writer:
                writer.execute('BEGIN IMMEDIATE')
                try:
                    self.assertEqual(self._begin()[0],200)
                    self.assertTrue(second_entered.wait(10))
                    receipt=self._status()
                    self.assertEqual(receipt['phase'],'recovering')
                    self.assertEqual(self._api('startup_cancel',request_id=receipt['id'])[0],200)
                finally:
                    writer.rollback();release.set()
            until(lambda:self._status()['phase']=='cancelled')
            until(lambda:self.monitor.ownership_state()=='idle')
        self.assertEqual(len(calls),2)
        self.assertFalse(self.logins)
        self._assert_preserved()

    def test_persistent_lock_bounded_and_manual_restart_preserved(self):
        with closing(sqlite3.connect(self.core)) as writer:
            writer.execute('BEGIN IMMEDIATE'); started=time.monotonic()
            status,result=self._begin();self.assertEqual(status,200)
            # Concurrent tabs share exactly one request, no delayed duplicate.
            revision=self._status()['id']
            status,again=self._api('startup_begin',header_revision=0)
            self.assertEqual(status,200);self.assertEqual(again['startup']['id'],revision)
            until(lambda:self._status()['phase']=='blocked',timeout=10)
            blocked=self._status();self.assertEqual(blocked['reason'],'storage_locked');self.assertEqual(blocked['retry'],2)
            self.assertLess(time.monotonic()-started,10);self.assertEqual(self.logins,[])
            self.assertEqual(self._old_row(self.core,'latest'),self.previous_latest)
            writer.rollback()
        self.assertEqual(self._begin()[0],200)
        until(lambda:self._status()['phase']=='complete',timeout=10)
        self.assertEqual(self._status()['first_results'],1);self.assertEqual(len(self.logins),1);self._assert_preserved()
    def test_preflight_no_login_and_corrupt_database_no_automatic_retry(self):
        self._status();until(lambda:self._status()['phase']=='ready')
        self.assertEqual(self.logins,[])
        self.core.write_bytes(b'synthetic invalid database file')
        before=self.core.read_bytes();self.assertEqual(self._begin()[0],200)
        until(lambda:self._status()['phase']=='blocked')
        receipt=self._status();self.assertEqual(receipt['reason'],'database_integrity_failed');self.assertEqual(receipt['retry'],0)
        self.assertEqual(self.core.read_bytes(),before);self.assertEqual(self.logins,[])
    def test_owner_conflict_preflight_and_start_fail_closed(self):
        from awqm.collection_owner import CollectionBusy
        from contextlib import contextmanager
        @contextmanager
        def owned():
            raise CollectionBusy(reason='owner_active')
            yield
        self.monitor._owner_factory=owned
        self._status();until(lambda:self._status()['phase']=='ready')
        self.assertEqual(self._status()['preflight']['local'],'owner_active')
        self.assertEqual(self._begin()[0],200);until(lambda:self._status()['phase']=='blocked')
        self.assertEqual(self._status()['reason'],'owner_active');self.assertEqual(self.logins,[])
        self.assertEqual(self._api('startup_recheck')[0],200);self.assertEqual(self.logins,[])

    def test_cancel_held_auth_response_sends_no_followup_calls(self):
        from threading import Event
        from tests.test_device_monitor import Session
        entered,release=Event(),Event();attempts=[];session=Session()
        def connect(profile,password,*,stopped):
            attempts.append(stopped);entered.set();release.wait(5);return session
        self.monitor._factory=connect
        try:
            self.assertEqual(self._begin()[0],200);self.assertTrue(entered.wait(5))
            request=self._status()['id'];self.assertEqual(self._api('startup_cancel',request_id=request)[0],200)
            self.assertTrue(attempts[0].is_set());release.set()
            until(lambda:self._status()['phase']=='cancelled')
            until(lambda:self.monitor.ownership_state()=='idle')
            self.assertEqual(len(attempts),1);self.assertEqual(session.calls,[])
        finally:release.set()
    def test_integrity_timeout_is_not_corruption_or_retry(self):
        from awqm.storage import DatabaseCheckTimeout
        from unittest.mock import patch
        before=self.core.read_bytes()
        with patch('awqm.storage._quick_check',side_effect=DatabaseCheckTimeout('private fixture path')):
            self.assertEqual(self._begin()[0],200);until(lambda:self._status()['phase']=='blocked')
        result=self._status();self.assertEqual(result['reason'],'storage_check_timeout');self.assertEqual(result['retry'],0)
        self.assertNotIn('private fixture path',str(result));self.assertEqual(self.core.read_bytes(),before);self.assertEqual(self.logins,[])
    def test_stop_all_retires_terminal_receipt_and_new_start_has_new_request(self):
        self.assertEqual(self._begin()[0],200);until(lambda:self._status()['phase']=='complete')
        old=self._status()['id'];self.assertEqual(self._api('stop_all')[0],200)
        until(lambda:self.monitor.ownership_state()=='idle')
        self.assertNotEqual(self._status().get('id'),old)
        self.assertEqual(self._begin()[0],200);until(lambda:self._status()['phase']=='complete')
        self.assertNotEqual(self._status()['id'],old);self.assertEqual(self._status()['first_results'],1)
    def test_cancel_after_writer_open_before_admission_closes_without_failed_cleanup(self):
        from threading import Event
        from unittest.mock import patch
        opened,release=Event(),Event();original=self.monitor.diagnostics.open_writer
        def hold(profile):
            original(profile);opened.set();release.wait(5)
        try:
            with patch.object(self.monitor.diagnostics,'open_writer',side_effect=hold):
                self.assertEqual(self._begin()[0],200);self.assertTrue(opened.wait(5))
                request=self._status()['id'];self.assertEqual(self._api('startup_cancel',request_id=request)[0],200)
                release.set();until(lambda:self._status()['phase']=='cancelled')
            self.assertEqual(self.monitor.ownership_state(),'idle');self.assertFalse(self.monitor._storage_close_failed)
            self.assertEqual(self.logins,[]);self.assertEqual(self._begin()[0],200)
            until(lambda:self._status()['phase']=='complete');self.assertEqual(len(self.logins),1);self._assert_preserved()
        finally:release.set()
    def test_cancel_actual_sqlite_quickcheck_progress_preserves_original(self):
        from threading import Event
        from unittest.mock import patch
        with closing(sqlite3.connect(self.core)) as db,db:
            db.execute('CREATE TABLE bulk_scan AS WITH RECURSIVE n(i) AS (VALUES(1) UNION ALL SELECT i+1 FROM n WHERE i<50000) SELECT i FROM n')
        before=self.core.read_bytes();entered,release=Event(),Event();original=sqlite3.connect
        class InspectConnection(sqlite3.Connection):
            def set_progress_handler(self,callback,n):
                if callback is not None and '_quick_check' in getattr(callback,'__qualname__',''):
                    def inspected():
                        if not entered.is_set():entered.set();release.wait(5)
                        return callback()
                    return super().set_progress_handler(inspected,n)
                return super().set_progress_handler(callback,n)
        def connect(database,*args,**kwargs):
            if isinstance(database,str) and 'mode=ro' in database and 'core.db' in database:kwargs['factory']=InspectConnection
            return original(database,*args,**kwargs)
        try:
            with patch('sqlite3.connect',side_effect=connect):
                self.assertEqual(self._begin()[0],200);self.assertTrue(entered.wait(5))
                self.assertEqual(self._status()['phase'],'database')
                self.assertEqual(self._api('startup_cancel',request_id=self._status()['id'])[0],200);release.set()
                until(lambda:self._status()['phase']=='cancelled')
            self.assertEqual(self.logins,[]);self.assertEqual(self.core.read_bytes(),before)
            self.assertFalse(self.monitor._storage_close_failed)
        finally:release.set()
    def test_low_space_and_service_unknown_have_no_ssh_or_automatic_retry(self):
        from types import SimpleNamespace
        from contextlib import contextmanager
        from awqm.collection_owner import CollectionBusy
        from unittest.mock import patch
        before=self._old_row(self.raw,'radio_raw')
        with patch.object(self.monitor.diagnostics,'_usage',return_value=SimpleNamespace(total=100*10**9,free=10**9)):
            self.assertEqual(self._begin()[0],200);until(lambda:self._status()['phase']=='blocked')
            self.assertEqual(self._status()['reason'],'disk_protection');self.assertEqual(self._status()['retry'],0)
        @contextmanager
        def unknown():
            raise CollectionBusy(reason='service_unknown')
            yield
        self.monitor._owner_factory=unknown
        self.assertEqual(self._begin()[0],200);until(lambda:self._status()['phase']=='blocked')
        self.assertEqual(self._status()['reason'],'service_unknown');self.assertEqual(self.logins,[])
        self.assertEqual(self._old_row(self.raw,'radio_raw'),before)
    def test_cancel_while_first_actual_command_is_held(self):
        from threading import Event
        from tests.test_device_monitor import Session
        from awqm.device_monitor import CPU
        entered,release=Event(),Event();sessions=[];signals=[]
        class HeldSession(Session):
            def run(self,name,**kwargs):
                if name==CPU:entered.set();release.wait(5)
                return super().run(name,**kwargs)
        def connect(profile,password,*,stopped):
            session=HeldSession();session.host_key_fingerprint=profile.fingerprint;sessions.append(session);signals.append(stopped);return session
        self.monitor._factory=connect
        try:
            self.assertEqual(self._begin()[0],200);self.assertTrue(entered.wait(5))
            request=self._status()['id'];self.assertEqual(self._api('startup_cancel',request_id=request)[0],200)
            self.assertTrue(signals[0].is_set());release.set()
            until(lambda:self._status()['phase']=='cancelled');self.assertEqual(len(sessions),1)
            self.assertEqual(self._status()['first_results'],0)
            self.assertFalse(self.monitor.state(self.profile.id).get('running'))
        finally:release.set()
    def test_invalid_current_first_round_reports_unconfirmed_not_old_result(self):
        from tests.test_device_monitor import Session
        from awqm.device_monitor import _initial
        class InvalidSession(Session):
            def run(self,name,**kwargs):
                if name=='show hostname':return super().run(name,**kwargs)
                self.calls.append(name);return 'synthetic output incomplete; no parseable command record'
        with self.monitor._lock:
            self.monitor._states[self.profile.id]=dict(_initial(self.profile),observed_at=1234,stale=True)
        sessions=[]
        def connect(profile,password,*,stopped):
            s=InvalidSession();s.host_key_fingerprint=profile.fingerprint;sessions.append(s);return s
        self.monitor._factory=connect
        self.assertEqual(self._begin()[0],200)
        until(lambda:self._status()['phase']=='waiting_result',timeout=4)
        result=self._status();self.assertEqual(result['authenticated'],1);self.assertEqual(result['first_results'],0)
        self.assertEqual(result['targets'][0]['reason'],'first_result_unconfirmed')
        self.assertTrue(self.monitor.state(self.profile.id)['running']);self.assertEqual(len(sessions),1)
        self._assert_preserved()
    def test_no_usable_first_round_can_accept_later_ordinary_current_result(self):
        from threading import Event
        from tests.test_device_monitor import Session
        valid=Event();sessions=[]
        class ChangingSession(Session):
            def run(self,name,**kwargs):
                if name=='show hostname' or valid.is_set():return super().run(name,**kwargs)
                self.calls.append(name);return 'synthetic output incomplete; no parseable command record'
        def connect(profile,password,*,stopped):
            s=ChangingSession();s.host_key_fingerprint=profile.fingerprint;sessions.append(s);return s
        self.monitor._factory=connect
        # Controlled synthetic cadence, no product interval/extra command changes.
        self.monitor._interval=.25
        self.assertEqual(self._begin()[0],200)
        until(lambda:self._status()['phase']=='waiting_result',timeout=4)
        old=self._status()['id'];self.assertEqual(self._status()['first_results'],0)
        # A prior slot's delayed receipt cannot satisfy this request even if it
        # carries a valid timestamp. Current parser evidence still has to arrive.
        from threading import Event as StopEvent
        self.monitor._publish(self.profile.id,StopEvent(),_startup_marker_token='old-request',_startup_round_result='accepted',_startup_first_at=int(time.time()))
        self.assertIsNone(self.monitor.startup_state(self.profile.id)['_startup_first_at'])
        valid.set()
        until(lambda:self._status()['phase']=='complete',timeout=8)
        result=self._status();self.assertEqual(result['id'],old);self.assertEqual(result['first_results'],1)
        self.assertEqual(len(sessions),1)
