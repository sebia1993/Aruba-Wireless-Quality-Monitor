"""Deterministic staggering with synthetic profiles and no real SSH."""
from contextlib import nullcontext
from concurrent.futures import Future
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from unittest.mock import Mock, patch
import unittest
import time

from awqm import device_monitor, device_web
from awqm.device_monitor import DeviceMonitor
from awqm.device_profiles import DeviceProfile, Profiles
from awqm.device_web import DeviceWeb
from tools.fixtures.fixture_session import FixtureSession


class DesktopStartStaggerTests(unittest.TestCase):
    def test_registered_order_produces_offsets_without_fanning_out_before_auth(self):
        profiles_in_order = [DeviceProfile(f"WLC-{i}", f"192.0.2.{i}", "fixture")
                             for i in (1, 2, 3, 4)]
        starts = []
        futures = [Future() for _ in profiles_in_order]
        def start(profile, password, **options):
            starts.append((profile.id, options))
            return futures[len(starts)-1]
        with TemporaryDirectory() as root:
            profiles = Profiles(Path(root))
            profiles.configure_shared("fixture", "fixture", False, [p.host for p in profiles_in_order])
            with patch.object(device_web, "Thread"):
                devices = DeviceWeb(profiles)
                try:
                    with patch.object(devices.monitor, "start", side_effect=start):
                        with patch.object(device_web.time, "monotonic", return_value=500):
                            devices.dispatch({"action":"start_all"})
                        self.assertEqual(len(starts), 1)
                        futures[0].set_result("success")
                        batch = devices.batch
                        def only_done(pending, **opts):
                            ready = [f for f in pending if f.done()]
                            if not ready:
                                for f in pending:
                                    f.set_result("success")
                                ready = list(pending)
                            return ready, []
                        with patch.object(device_web, "wait_futures", side_effect=only_done), \
                                patch.object(device_web.time,"monotonic",return_value=525):
                            devices._finish_sequence(batch)
                        expected = [(f"WLC-{i}", 500 if i==1 else 525 + (i-1)*.5) for i in range(1,5)]
                        self.assertEqual([(id, opts.get("start_not_before")) for id, opts in starts], expected)
                finally:
                    devices.close()

    def test_stop_while_waiting_for_first_collection_sends_no_poll(self):
        profile = DeviceProfile("WLC-1", "192.0.2.1", "fixture")
        fixture = FixtureSession(1)
        fixture.run = Mock(wraps=fixture.run)
        closed=Event()
        close=fixture.close
        def close_fixture():
            close()
            closed.set()
        fixture.close = Mock(side_effect=close_fixture)
        factory = Mock(return_value=fixture)
        monitor = DeviceMonitor(factory, owner_factory=nullcontext)
        try:
            waiting=Event()
            publish=monitor._publish
            def watch(*a,**k):
                publish(*a,**k)
                if k.get("status")=="순차 수집 대기":
                    waiting.set()
            with patch.object(monitor, "_publish", side_effect=watch):
                future = monitor.start(profile, "fixture", start_not_before=time.monotonic()+10)
                self.assertEqual(future.result(timeout=2), "success")
                self.assertTrue(waiting.wait(2))
                monitor.stop(profile.id)
                self.assertTrue(closed.wait(2))
            factory.assert_called_once()
            fixture.close.assert_called_once()
            self.assertEqual([call.args[0] for call in fixture.run.call_args_list], ["show hostname"])
        finally:
            monitor.close()

    def test_one_shot_ignores_batch_delay(self):
        profile = DeviceProfile("WLC-1", "192.0.2.1", "fixture")
        factory = Mock(side_effect=lambda *a, **k: FixtureSession(1))
        monitor = DeviceMonitor(factory, owner_factory=nullcontext)
        try:
            future = monitor.start(profile, "fixture", probe=True, start_not_before=time.monotonic()+10)
            self.assertEqual(future.result(timeout=2), "success")
            factory.assert_called_once()
        finally:
            monitor.close()
