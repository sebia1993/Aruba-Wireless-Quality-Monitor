"""Per-WLC opt-in timeout behavior with no real controller connection."""
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from unittest.mock import patch
import unittest

from awqm import device_monitor
from awqm.device_monitor import CPU, RADIO, DeviceMonitor
from awqm.device_profiles import DeviceProfile, Profiles
from awqm.device_web import DeviceWeb
from awqm.diagnostic import collect_readings
from tools.fixtures.fixture_session import FixtureSession


class SlowLinkTests(unittest.TestCase):
    def test_setting_is_strict_durable_and_never_inherited_by_readded_device(self):
        with TemporaryDirectory() as root:
            profiles = Profiles(Path(root))
            ips = ["192.0.2.1", "192.0.2.2"]
            profiles.configure_shared("fixture", "fixture", False, ips)
            first, second = profiles.list()
            self.assertFalse(profiles.wan_slow_link(first))
            with self.assertRaises(ValueError):
                profiles.set_wan_slow_link(first, "true")
            self.assertFalse(profiles.wan_slow_link(first))
            profiles.set_wan_slow_link(first, True)
            profiles = Profiles(Path(root))
            self.assertTrue(profiles.wan_slow_link(first))
            self.assertFalse(profiles.wan_slow_link(second))
            profiles.configure_shared("fixture", "fixture", False, ips[::-1])
            self.assertEqual(profiles.wan_slow_hosts(), {first.host})
            profiles.configure_shared("fixture", "fixture", False, [second.host])
            profiles.configure_shared("fixture", "fixture", False, ips)
            self.assertEqual(profiles.wan_slow_hosts(), set())
            current = next(p for p in profiles.list() if p.host == first.host)
            profiles.set_wan_slow_link(current, True)
            profiles.remove(current.id)
            self.assertFalse(profiles.wan_slow_link(current))
            with self.assertRaises(ValueError):
                profiles.set_wan_slow_link(current, True)

    def test_wire_deadlines_keep_shared_round_and_cpu_gate(self):
        for slow, raw_cpu, cpu_elapsed, next_timeout in (
            (False, None, 0, 30), (True, None, 0, 45),
            (True, None, 83, 7), (True, "user 60%, system 10%, idle 30%", 0, None),
            (True, "unrecognized metrics", 0, None),
        ):
            with self.subTest(slow=slow, raw_cpu=raw_cpu, elapsed=cpu_elapsed):
                now = 0
                seen = []
                class Wire(FixtureSession):
                    def run(self, cmd, **opts):
                        nonlocal now
                        seen.append((cmd, opts["timeout"], opts["idle_timeout"]))
                        if cmd == CPU:
                            now += cpu_elapsed
                            if raw_cpu is not None:
                                return raw_cpu
                        return super().run(cmd, **opts)
                # No raw/live data: only the fixture clock and documented deadlines.
                collect_readings(Wire(1), clock=lambda: now, wan_slow_link=slow)
                self.assertEqual(seen[0], (CPU, 15 if slow else 10, 22.5 if slow else 15))
                if next_timeout is None:
                    self.assertEqual(len(seen), 1)
                else:
                    self.assertEqual(seen[1], (RADIO, next_timeout, min(90 - cpu_elapsed, 22.5 if slow else 15)))

    def test_failed_policy_read_preserves_normal_deadlines(self):
        seen = []
        profile = DeviceProfile("WLC-1", "192.0.2.1", "fixture")
        class Wire(FixtureSession):
            def run(self, cmd, **opts):
                seen.append(opts["timeout"])
                return super().run(cmd, **opts)
        def unavailable(_):
            raise RuntimeError("synthetic settings read failure")
        for provider, expected in ((unavailable, 10), (lambda _: "true", 10), (lambda _: True, 15)):
            monitor = DeviceMonitor(lambda *a: None, wan_policy=provider)
            monitor._states[profile.id] = {}
            try:
                with patch.object(device_monitor.time, "monotonic", return_value=100):
                    monitor._poll(profile, Wire(1), Event(), True)
                self.assertEqual(seen[0], expected)
                seen.clear()
            finally:
                monitor.close()

    def test_local_settings_route_reads_and_mutates_only_selected_controller(self):
        with TemporaryDirectory() as root:
            profiles = Profiles(Path(root))
            profiles.configure_shared("fixture", "fixture", False, ["192.0.2.1", "192.0.2.2"])
            first, second = profiles.list()
            device = DeviceWeb(profiles)
            try:
                api = device.operations
                self.assertEqual(api.dispatch({"source": f"/api/controller-link?id={first.id}"}),
                                 (200, {"wan_slow_link": False}))
                fields = {"id": first.id, "enabled": "on"}
                self.assertEqual(api.dispatch({"source": "/api/controller-link/configure", "fields": fields}),
                                 (200, {"ok": True}))
                self.assertTrue(device.monitor._wan_policy(first))
                self.assertFalse(device.monitor._wan_policy(second))
                self.assertEqual(api.dispatch({"source": f"/api/controller-link?id={first.id}"}),
                                 (200, {"wan_slow_link": True}))
                with self.assertRaises(ValueError):
                    api.dispatch({"source": "/api/controller-link/configure",
                                "fields": {**fields, "enabled": "1"}})
            finally:
                device.close()
