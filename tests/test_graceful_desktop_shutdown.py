"""Shutdown grace must not duplicate cleanup or claim an unconfirmed drain."""
from threading import Event
from time import monotonic
import unittest

from awqm.desktop_app import Dashboard, _ShutdownCoordinator
from awqm.device_monitor import DeviceMonitor
from test_collection_owner import Guard, profile, until
from tools.fixtures.fixture_session import FixtureSession


class GracefulDesktopShutdownTests(unittest.TestCase):
    def test_end_session_timeout_returns_without_retry_or_false_completion(self):
        release, entered, notified = Event(), Event(), Event()
        attempts = []
        class SlowDashboard:
            def close(self):
                attempts.append(True)
                entered.set()
                release.wait(2.0)
        coord = _ShutdownCoordinator(SlowDashboard(), join_timeout=.03)
        worker = coord.start_async(on_complete=notified.set)
        try:
            self.assertTrue(entered.wait(1))
            now = monotonic()
            self.assertFalse(coord.complete_end_session())
            self.assertFalse(coord.complete_end_session())
            self.assertLess(monotonic() - now, .75)
            self.assertFalse(coord.completed)
            self.assertFalse(notified.is_set())
            self.assertEqual(attempts, [True])
        finally:
            release.set()
            worker.join(2)
        self.assertTrue(notified.is_set())
        self.assertTrue(coord.completed)
        self.assertTrue(coord.complete_end_session())

    def test_shutdown_error_never_reports_success(self):
        class FailedDashboard:
            def close(self):
                raise OSError("synthetic flush failure")
        coord = _ShutdownCoordinator(FailedDashboard(), join_timeout=1)
        self.assertFalse(coord.complete_end_session())
        self.assertFalse(coord.completed)
        self.assertTrue(coord.failed)
        self.assertTrue(coord.wait(timeout=.1))

    def test_dashboard_context_does_not_repeat_unfinished_close(self):
        entered, release = Event(), Event()
        dashboard = Dashboard()
        def cleanup():
            entered.set()
            release.wait(2)
        dashboard.resources.callback(cleanup)
        coord = _ShutdownCoordinator(dashboard, join_timeout=.02)
        worker = coord.start_async()
        try:
            self.assertTrue(entered.wait(1))
            now = monotonic()
            dashboard.__exit__(None, None, None)
            self.assertLess(monotonic() - now, .75)
            self.assertFalse(coord.completed)
        finally:
            release.set()
            worker.join(2)

    def test_failed_isolated_close_preserves_reference_and_machine_guard(self):
        guard=Guard()
        fail=[True]
        class RetryableClose(FixtureSession):
            def close(self):
                if fail[0]:
                    raise OSError("fixture")
                super().close()
        wire=RetryableClose(1)
        monitor=DeviceMonitor(lambda *args,**kwargs:wire,owner_factory=guard.lease)
        try:
            monitor.start(profile(1),"fixture",once=True)
            until(lambda: monitor.ownership_state()=="close_unconfirmed")
            self.assertIs(monitor.close(), False)
            self.assertTrue(guard.lock.locked())
            self.assertIs(monitor._isolated_slots["WLC-1"]["session"],wire)
        finally:
            fail[0]=False
            self.assertIs(monitor.close(),True)
        self.assertFalse(guard.lock.locked())

    def test_database_flush_precedes_confirmed_owner_release(self):
        guard = Guard()
        flush_entered, release_flush = Event(), Event()
        class Writer:
            def close_writer(self):
                flush_entered.set()
                release_flush.wait(2)
        monitor=DeviceMonitor(lambda *args,**kwargs:None, owner_factory=guard.lease, diagnostics=Writer())
        with monitor._lock:
            monitor._owner=guard.lease()
            monitor._owner.__enter__()
        dashboard=Dashboard()
        dashboard.resources.callback(monitor.close)
        coord=_ShutdownCoordinator(dashboard,join_timeout=.04)
        worker=coord.start_async()
        try:
            self.assertTrue(flush_entered.wait(1))
            self.assertFalse(coord.complete_end_session())
            self.assertTrue(guard.lock.locked())
        finally:
            release_flush.set()
            worker.join(2)
        self.assertTrue(coord.completed)
        self.assertFalse(guard.lock.locked())
