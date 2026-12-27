"""Exercise personal monitor drain and reject old handoff requests from stale tabs."""
from contextlib import contextmanager
from tempfile import TemporaryDirectory
from threading import Event, Lock
from time import monotonic, sleep
import unittest

from awqm.collection_owner import CollectionBusy
from awqm.device_monitor import DeviceMonitor
from awqm.device_profiles import Profiles
from awqm.device_web import DeviceWeb
from tools.fixtures.fixture_session import FixtureSession


def until(check):
    deadline = monotonic() + 5
    while not check():
        if monotonic() >= deadline:
            raise AssertionError("fixture did not drain")
        sleep(.01)


def configure(count):
    return {"action":"configure", "hosts":[f"192.0.2.{n}" for n in range(1, count + 1)],
            "username":"fixture", "password":"fixture-only", "remember":False}


class DesktopOnlyCollectionTests(unittest.TestCase):
    def test_removed_actions_are_rejected_without_starting_or_reconfiguring(self):
        with TemporaryDirectory() as root:
            logins = []
            web = DeviceWeb(Profiles(root), DeviceMonitor(lambda *a, **kw: logins.append(True)))
            self.addCleanup(web.close)
            web.dispatch(configure(1))
            original = web.profiles.list()
            for action in ("service_setup", "prepare_handoff", "enable_local", "service_dashboard"):
                for extra in ({}, {"url": "https://outside.invalid/"}, {"force": True}):
                    with self.subTest(action=action,extra=extra), self.assertRaises(ValueError):
                        web.dispatch({"action": action, **extra})
            self.assertEqual(web.profiles.list(), original)
            self.assertFalse(logins)
            self.assertEqual(web.monitor.ownership_state(), "idle")

    def test_multi_slot_drain_blocks_stale_tabs_and_no_automatic_login(self):
        with TemporaryDirectory() as root:
            lock = Lock()
            closing = Event()
            release = Event()
            calls = []
            @contextmanager
            def lease():
                if not lock.acquire(blocking=False):
                    raise CollectionBusy(reason="owner_active")
                try:
                    yield
                finally:
                    lock.release()

            class SlowClose(FixtureSession):
                def close(self):
                    closing.set()
                    release.wait(5)
                    super().close()

            def factory(profile, password, *, stopped):
                calls.append(profile.id)
                return SlowClose(int(profile.id[-1]))

            monitor = DeviceMonitor(factory, owner_factory=lease, interval=600)
            web = DeviceWeb(Profiles(root), monitor)
            try:
                web.dispatch(configure(2))
                release.set()
                web.dispatch({"action":"test_all"})
                until(lambda: web.batch is None and monitor.ownership_state() == "idle")
                calls.clear()
                closing.clear()
                release.clear()
                web.dispatch({"action":"start_all"})
                until(lambda: len(calls) == 2)
                # Old bookmarks must not interrupt either live desktop collector.
                with self.assertRaises(ValueError):
                    web.dispatch({"action":"prepare_handoff"})
                self.assertEqual(monitor.ownership_state(), "active")
                self.assertFalse(closing.is_set())
                self.assertTrue(web.dispatch({"action":"stop_all"})["stopped"])
                self.assertTrue(closing.wait(2))
                self.assertEqual(monitor.ownership_state(), "draining")
                with self.assertRaises(CollectionBusy):
                    with lease():
                        self.fail("a second collector acquired the desktop writer")
                self.assertFalse(web.monitored)
                self.assertEqual(web.poll_alerts(), [])
                self.assertTrue(lock.locked())
                release.set()
                until(lambda: monitor.ownership_state() == "idle")
                self.assertFalse(lock.locked())
                snapshot = web.dispatch({"action":"read","id":"WLC-1","table":"AP","page":0})
                self.assertFalse(snapshot["slots"][0]["running"])
                self.assertEqual(snapshot["local_ownership"], "idle")
                self.assertEqual(len(calls), 2)
                with lease():
                    with self.assertRaises(CollectionBusy):
                        web.dispatch({"action":"test_one", "id":"WLC-1", "selection_token":web._selection_guard()})
                self.assertEqual(len(calls), 2)
            finally:
                release.set()
                web.close()
                until(lambda: monitor.ownership_state() == "idle")

    def test_close_failure_never_enables_local(self):
        with TemporaryDirectory() as root:
            class FailedClose(FixtureSession):
                def close(self):
                    raise OSError("fixture")
            monitor = DeviceMonitor(lambda *a, **k: FailedClose(1))
            web = DeviceWeb(Profiles(root), monitor)
            try:
                web.dispatch(configure(1))
                web.dispatch({"action":"test_all"})
                until(lambda: monitor.ownership_state() == "close_unconfirmed")
                for action in ("prepare_handoff", "enable_local", "service_dashboard"):
                    with self.assertRaises(ValueError):
                        web.dispatch({"action":action})
                    self.assertEqual(monitor.ownership_state(), "close_unconfirmed")
            finally:
                web.close()
