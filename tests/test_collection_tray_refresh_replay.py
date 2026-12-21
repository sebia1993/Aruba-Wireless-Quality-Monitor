"""Reproduce refresh false alarms through the real local poll and tray paths."""
from bisect import bisect_right
from datetime import datetime
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from awqm import device_monitor
from awqm.collection_policy import CollectionPolicy, KST
from awqm.desktop_panels import DesktopPanels
from awqm.device_monitor import CPU, RADIO, DeviceMonitor
from awqm.device_profiles import DeviceProfile
from awqm.device_web import _START_STAGGER_STEP_SECONDS, _START_STAGGER_WINDOW_SECONDS
from awqm.diagnostic import collect_readings
from awqm.scheduler import stagger_offsets
from awqm.tray_status import LocalTraySnapshot, TrayInput, derive_tray_presentation
from tools.fixtures.fixture_session import FixtureSession

EPOCH = int(datetime(2026, 12, 21, 10, tzinfo=KST).timestamp())
ROUNDS = 14


class Clock:
    def __init__(self, offset):
        self.elapsed = float(offset)

    def monotonic(self):
        return 100.0 + self.elapsed

    def time(self):
        return EPOCH + self.elapsed


def collect_fixture(index, offset):
    clock = Clock(offset)
    profile = DeviceProfile(f"WLC-{index}", f"192.0.2.{index}", "fixture")
    trace, wire, round_starts = [], [], []

    class Stop:
        def is_set(self):
            return len(round_starts) >= ROUNDS and self.done

        done = False

        def wait(self, seconds):
            if len(round_starts) >= ROUNDS:
                self.done = True
            else:
                clock.elapsed += seconds
            return self.done

    class Shell(FixtureSession):
        def run(self, name, **kwargs):
            wire.append((clock.elapsed, name))
            clock.elapsed += .25 if name == CPU else 2.25 if name == RADIO else 1.0
            return super().run(name, **kwargs)

    def no_dial(*args, **kwargs):
        raise AssertionError("replay must only use the injected synthetic shell")

    monitor = DeviceMonitor(no_dial, interval=60)
    monitor.configure_collection_policy(CollectionPolicy())
    monitor._states[profile.id] = dict(running=True, collection_role="wlc")
    real_publish = monitor._publish

    def record(*args, **fields):
        real_publish(*args, **fields)
        trace.append((clock.elapsed, dict(monitor._states[profile.id])))

    def read(*args, **kwargs):
        round_starts.append(clock.elapsed)
        results = collect_readings(*args, clock=clock.monotonic, wall=clock.time, **kwargs)
        assert all(item["status"] == "parsed" for item in results[2]), results[2]
        return results

    with (patch.object(device_monitor, "time", clock),
          patch.object(device_monitor, "collect_readings", read),
          patch.object(monitor, "_publish", record)):
        monitor._poll(profile, Shell(index), Stop(), False)
    return trace, wire, round_starts


class RefreshReplayTests(unittest.TestCase):
    def test_normal_four_wlc_rounds_do_not_emit_refresh_delay(self):
        count = 4
        offsets = stagger_offsets(count, min(_START_STAGGER_WINDOW_SECONDS, count * _START_STAGGER_STEP_SECONDS))
        states = [collect_fixture(i, offset) for i, offset in enumerate(offsets, 1)]
        for offset, (_, wire, starts) in zip(offsets, states):
            self.assertEqual(starts, [offset + n * 60 for n in range(ROUNDS)])
            self.assertTrue(wire)
        ids = tuple(f"WLC-{i}" for i in range(1, count + 1))
        timelines = [([at for at, _ in trace], trace) for trace, _, _ in states]
        projection = DeviceMonitor(lambda: None, interval=60)
        clock = Clock(0)
        panels = object.__new__(DesktopPanels)
        panels.controls, panels.last_sample = {}, None
        recorded, rounds = [], []
        panels.record = recorded.append
        with (patch.object(device_monitor, "time", clock),
              patch.dict("sys.modules", win32gui=SimpleNamespace())):
            for lap in range(3, ROUNDS):
                warned = []
                for step in range(10):
                    clock.elapsed = lap * 60 + step + .25
                    for name, (timestamps, trace) in zip(ids, timelines):
                        idx = bisect_right(timestamps, clock.elapsed) - 1
                        projection._states[name] = trace[idx][1]
                    snap = LocalTraySnapshot(
                        interval=60, registered_count=count, monitored_ids=ids,
                        devices=tuple(projection.tray_state(ids)["devices"]),
                    )
                    result = derive_tray_presentation(TrayInput(local=snap, now=clock.time()))
                    old_count = len(recorded)
                    panels.update(result, snap)
                    if result.reason_code == "command_stale" and len(recorded) != old_count:
                        warned.append((step, result.healthy_count))
                    if step == 9:
                        self.assertEqual(result.reason_code, "healthy")
                rounds.append(warned)
        # This assertion is intentionally red on the unmodified v1.0.61 product.
        self.assertEqual(
            sum(map(len, rounds)), 0,
            f"false tray warnings by round (second, healthy count): {rounds}; "
            f"parsed fixture calls: {sum(len(wire) for _, wire, _ in states)}",
        )


if __name__ == "__main__":
    unittest.main()
