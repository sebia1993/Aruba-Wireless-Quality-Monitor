import unittest
from concurrent.futures import Future
from threading import Event
from tempfile import TemporaryDirectory

from awqm.device_profiles import Profiles
from awqm.device_web import DeviceWeb


class Monitor:
    def __init__(self):
        self.states = {}

    def start(self, profile, password, *, probe=False):
        self.states[profile.id] = {"profile": profile, "status":"연결 성공", "running":not probe}
        done = Future()
        done.set_result("success")
        return done

    def reset_login_block(self):
        pass

    def state(self, id):
        return self.states.get(id, {})

    def stop(self, id):
        if id in self.states:
            self.states[id].update(status="중지됨", running=False)

    def forget(self, id):
        self.states.pop(id, None)

    def close(self):
        pass


class DesktopAlertsTests(unittest.TestCase):
    def test_opt_in_deduplication_and_explicit_stop(self):
        with TemporaryDirectory() as root:
            profiles = Profiles(root)
            monitor = Monitor()
            web = DeviceWeb(profiles, monitor)
            data = {"action":"configure","hosts":["192.0.2.5"],"username":"test",
                    "password":"fixture","remember":False}
            self.assertFalse(web.alerts_enabled)
            web.dispatch(data)
            def run_sequence(action):
                web.dispatch({"action":action})
                for _ in range(100):
                    with web.lock:
                        if web.batch is None:
                            return
                    Event().wait(.01)
                self.fail("Test login sequence did not finish")
            run_sequence("test_all")
            run_sequence("start_all")
            monitor.states["WLC-1"].update(status="SSH 연결 실패", running=False)
            self.assertEqual(web.poll_alerts(), [])
            web.dispatch({"action":"alerts","enabled":True})
            self.assertTrue(Profiles(root).alerts_enabled())
            self.assertEqual(web.poll_alerts()[0]["status"], "SSH 연결 실패")
            self.assertEqual(web.poll_alerts(), [])
            monitor.states["WLC-1"].update(status="조회 중", running=True)
            self.assertEqual(web.poll_alerts(), [])
            monitor.states["WLC-1"].update(status="조회 완료", stale=True)
            self.assertEqual(web.poll_alerts()[0]["status"], "관측 갱신 지연")
            web.dispatch({"action":"stop","id":"WLC-1"})
            monitor.states["WLC-1"].update(status="인증 실패")
            self.assertEqual(web.poll_alerts(), [])
            run_sequence("test_all")
            monitor.states["WLC-1"].update(status="인증 실패",running=False)
            self.assertEqual(web.poll_alerts(), [])
            read = web.dispatch({"action":"read","id":"WLC-1","table":"AP","page":0})
            self.assertEqual(len(read["alerts"]),2)
            self.assertNotIn("fixture",str(read))
            with self.assertRaises(ValueError):
                web.dispatch({"action":"alerts","enabled":1})
            web.dispatch({"action":"alerts","enabled":False})
            self.assertFalse(Profiles(root).alerts_enabled())
            web.close()

    def test_tray_snapshot_classifies_targets_without_sqlite_ssh_or_blocking(self):
        import sqlite3
        import threading
        import time
        from unittest.mock import patch
        from awqm.device_monitor import DeviceMonitor
        from tools.fixtures.fixture_session import FixtureSession

        wlc1_gate = Event()
        wlc2_gate = Event()
        once_gate = Event()
        once_entered = Event()
        connect_calls = []

        class GatedSession(FixtureSession):
            def __init__(self, index, gate=None, entered=None):
                super().__init__(index)
                self._gate = gate
                self._entered = entered

            def run(self, name, **kwargs):
                if self._entered is not None and name == "show cpuload":
                    self._entered.set()
                if self._gate is not None and name == "show cpuload":
                    self._gate.wait(3)
                return super().run(name, **kwargs)

        def factory(profile, password, *, stopped):
            connect_calls.append(profile.id)
            if profile.id == "WLC-1":
                wlc1_gate.wait(3)
                return GatedSession(1)
            if profile.id == "WLC-2":
                wlc2_gate.wait(3)
                return GatedSession(2)
            return GatedSession(3, gate=once_gate, entered=once_entered)

        with TemporaryDirectory() as root:
            profiles = Profiles(root)
            monitor = DeviceMonitor(session_factory=factory, interval=60)
            web = DeviceWeb(profiles, monitor)
            self.addCleanup(web.close)
            web.dispatch({
                "action": "configure",
                "hosts": ["192.0.2.1", "192.0.2.2", "192.0.2.3"],
                "username": "readonly",
                "password": "very-secret-password",
                "remember": False,
            })

            def available_snapshot():
                # Collection callbacks can briefly own either lock. The public
                # nonblocking API intentionally reports unavailable during that
                # interval, so wait for an available sample before inspecting it.
                deadline = time.monotonic() + 2
                wake = Event()
                while True:
                    value = web.tray_snapshot(blocking=False)
                    if value.available:
                        return value
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        self.fail("Tray snapshot did not become available")
                    wake.wait(min(0.01, remaining))

            # Repeated tray_snapshot calls must perform zero SQLite/profile/SSH/credential reads.
            with patch.object(sqlite3, "connect", side_effect=AssertionError("SQLite accessed")), \
                    patch.object(profiles, "list", side_effect=AssertionError("profiles.list called")), \
                    patch.object(profiles, "shared_credentials", side_effect=AssertionError("credentials called")):
                idle_snap = web.tray_snapshot(blocking=False)
                self.assertTrue(idle_snap.available)
                self.assertEqual(idle_snap.registered_count, 3)
                self.assertEqual(idle_snap.monitored_ids, ())
                self.assertEqual(idle_snap.pending_monitor_ids, ())
                self.assertIsNone(idle_snap.oneshot_activity)
                self.assertEqual(idle_snap.ownership, "idle")
                self.assertEqual(connect_calls, [])

            # Connection probe classifies as oneshot_activity='probe', NOT continuous monitored.
            web.dispatch({"action": "test_one", "id": "WLC-1"})
            probe_snap = available_snapshot()
            self.assertEqual(probe_snap.oneshot_activity, "probe")
            self.assertEqual(probe_snap.monitored_ids, ())
            wlc1_gate.set()
            for _ in range(200):
                snap = web.tray_snapshot()
                if snap.oneshot_activity is None and snap.ownership == "idle":
                    break
                Event().wait(0.01)
            self.assertIsNone(web.tray_snapshot().oneshot_activity)
            self.assertEqual(web.tray_snapshot().monitored_ids, ())

            # One-shot diagnostic remains classified as 'observe_once' even after login batch completes while _poll runs.
            web.capture_request({"action": "start", "id": "WLC-3", "view": "a" * 64, "detail": None, "target": None})
            self.assertTrue(once_entered.wait(3))
            # Wait until login batch clears while _poll is still blocked on once_gate.
            for _ in range(100):
                with web.lock:
                    if web.batch is None:
                        break
                Event().wait(0.01)
            once_snap = available_snapshot()
            self.assertEqual(once_snap.oneshot_activity, "observe_once")
            self.assertEqual(once_snap.monitored_ids, ())
            once_gate.set()
            for _ in range(200):
                if web.tray_snapshot().oneshot_activity is None and web.tray_snapshot().ownership == "idle":
                    break
                Event().wait(0.01)
            self.assertIsNone(web.tray_snapshot().oneshot_activity)

            # Continuous monitoring batch: WLC-1 started, WLC-2 & WLC-3 pending in batch.
            wlc1_gate.clear()
            wlc2_gate.clear()
            web.dispatch({"action": "start_all"})
            batch_snap = available_snapshot()
            self.assertEqual(batch_snap.monitored_ids, ("WLC-1",))
            self.assertEqual(batch_snap.pending_monitor_ids, ("WLC-2", "WLC-3"))
            self.assertIsNone(batch_snap.oneshot_activity)
            self.assertNotIn("very-secret-password", str(batch_snap))

            # Manual stop excludes stopped device from continuous target set; remove updates registered_count.
            web.dispatch({"action": "stop", "id": "WLC-2"})
            after_stop = available_snapshot()
            self.assertEqual(after_stop.pending_monitor_ids, ("WLC-3",))
            self.assertEqual(after_stop.registered_count, 3)

            web.dispatch({"action": "remove", "id": "WLC-2"})
            after_remove = available_snapshot()
            self.assertEqual(after_remove.registered_count, 2)

            # Non-blocking lock contention on DeviceWeb.lock returns available=False.
            held = Event()
            release = Event()

            def hold_web():
                with web.lock:
                    held.set()
                    release.wait(2)

            t = threading.Thread(target=hold_web, daemon=True)
            t.start()
            try:
                self.assertTrue(held.wait(2))
                busy = web.tray_snapshot(blocking=False)
                self.assertFalse(busy.available)
            finally:
                release.set()
                t.join(timeout=2)

            wlc1_gate.set()
            wlc2_gate.set()
