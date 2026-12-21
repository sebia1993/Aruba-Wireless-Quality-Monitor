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


def collect_fixture(index, offset, *, fault_at=None):
    clock = Clock(offset)
    profile = DeviceProfile(f"WLC-{index}", f"192.0.2.{index}", "fixture")
    trace, wire, round_starts = [], [], []

    class Stop:
        # Replay queries the same virtual timeline after all four independent
        # poll traces have been generated; preserve when the stop occurred.
        finished_at = float("inf")

        def is_set(self):
            return clock.elapsed >= self.finished_at

        def wait(self, seconds):
            if len(round_starts) >= ROUNDS:
                self.finished_at = clock.elapsed
            else:
                clock.elapsed += seconds
            return self.is_set()

    class Shell(FixtureSession):
        def run(self, name, **kwargs):
            wire.append((clock.elapsed, name))
            clock.elapsed += .25 if name == CPU else 2.25 if name == RADIO else 1.0
            if name == RADIO and fault_at is not None and len(round_starts) == fault_at:
                return "invalid synthetic radio table"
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
        if fault_at is None:
            assert all(item["status"] == "parsed" for item in results[2]), results[2]
        return results

    with (patch.object(device_monitor, "time", clock),
          patch.object(device_monitor, "collect_readings", read),
          patch.object(monitor, "_publish", record)):
        monitor._poll(profile, Shell(index), Stop(), False)
    return trace, wire, round_starts, clock


class RefreshReplayTests(unittest.TestCase):
    def test_parse_failure_is_visible_while_later_command_is_running(self):
        trace, _, _, clock = collect_fixture(1, 0, fault_at=5)
        clock.elapsed = 242.75
        _, state = [row for row in trace if row[0] <= clock.elapsed][-1]
        self.assertNotIn(state.get("current_command"), (None, RADIO))
        projection = DeviceMonitor(lambda: None, interval=60)
        projection._states["WLC-1"] = state
        with patch.object(device_monitor, "time", clock):
            views = projection.tray_state(("WLC-1",))["devices"][0]["sources"]
        source = next(item for item in views if item["command"] == RADIO)
        self.assertEqual((source["status"], source["display_state"]), ("parse_error", "failed"))

    def test_normal_four_wlc_rounds_do_not_emit_refresh_delay(self):
        count = 4
        offsets = stagger_offsets(count, min(_START_STAGGER_WINDOW_SECONDS, count * _START_STAGGER_STEP_SECONDS))
        states = [collect_fixture(i, offset) for i, offset in enumerate(offsets, 1)]
        for offset, (_, wire, starts, _) in zip(offsets, states):
            self.assertEqual(starts, [offset + n * 60 for n in range(ROUNDS)])
            self.assertTrue(wire)
        ids = tuple(f"WLC-{i}" for i in range(1, count + 1))
        timelines = [([at for at, _ in trace], trace) for trace, _, _, _ in states]
        projection = DeviceMonitor(lambda: None, interval=60)
        clock = Clock(0)
        panels = object.__new__(DesktopPanels)
        panels.controls, panels.last_sample = {}, None
        recorded, rounds, attention = [], [], []
        panels.record = recorded.append
        with (patch.object(device_monitor, "time", clock),
              patch.dict("sys.modules", win32gui=SimpleNamespace())):
            for lap in range(3, ROUNDS):
                warned = []
                for step in range(10):
                    clock.elapsed = lap * 60 + step + .25
                    for _, _, _, fixture_clock in states:
                        fixture_clock.elapsed = clock.elapsed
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
                    if result.phase in ("WARNING", "ERROR"):
                        attention.append((lap, step, result.reason_code))
                    if step == 9:
                        self.assertEqual(result.reason_code, "healthy")
                rounds.append(warned)
        # This assertion is intentionally red on the unmodified v1.0.61 product.
        self.assertEqual(
            sum(map(len, rounds)), 0,
            f"false tray warnings by round (second, healthy count): {rounds}; "
            f"parsed fixture calls: {sum(len(wire) for _, wire, _, _ in states)}",
        )
        self.assertEqual(attention, [], "ordinary collection must use a neutral tray presentation")
        self.assertEqual(len(recorded), ROUNDS - 3, "one aggregate finish entry per measured round")


if __name__ == "__main__":
    unittest.main()
