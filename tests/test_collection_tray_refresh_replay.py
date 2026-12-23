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
    def __init__(self, offset, epoch=EPOCH):
        self.elapsed = float(offset)
        self.epoch = epoch

    def monotonic(self):
        return 100.0 + self.elapsed

    def time(self):
        return self.epoch + self.elapsed


def collect_fixture(index, offset, *, fault_at=None, slow_at=None, epoch=EPOCH):
    clock = Clock(offset, epoch)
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
            radio_seconds = 12.25 if len(round_starts)==slow_at else 2.25
            clock.elapsed += .25 if name == CPU else radio_seconds if name == RADIO else 1.0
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

    def test_real_late_radio_round_gets_one_delay_and_one_fresh_recovery(self):
        from awqm.desktop_panels import CollectionDelayEvents

        with patch.object(device_monitor, "TRAY_PROGRESS_BUDGET", 10, create=True):
            trace, wire, _, clock = collect_fixture(1, 0, slow_at=4)
        self.assertIn((180.25, RADIO), wire)
        event = CollectionDelayEvents()
        projection = DeviceMonitor(lambda: None, interval=60)
        seen = []
        snap = None
        with patch.object(device_monitor, "time", clock):
            for elapsed in (180.25, 189.75, 190.25, 191.25, 193.25, 194.25):
                clock.elapsed = elapsed
                _, state = [item for item in trace if item[0] <= elapsed][-1]
                projection._states["WLC-1"] = state
                row = projection.tray_state(("WLC-1",))["devices"][0]
                row["collection_generation"] = 1  # stable synthetic session
                snap = LocalTraySnapshot(registered_count=1, monitored_ids=("WLC-1",), devices=(row,))
                seen.extend(event.update(snap, mono=clock.monotonic(), now=clock.time()))
        radio_events = [(entry.kind, entry.command) for entry in seen if entry.command==RADIO]
        self.assertEqual(radio_events,[("delay",RADIO),("recovered",RADIO)])
        self.assertEqual(len(seen),2,"finished CPU must not inherit the active Radio delay")
        self.assertEqual(event.update(snap, mono=clock.monotonic()+1, now=clock.time()+1), ())

    def test_no_recovery_from_old_result_or_stopped_or_changed_session(self):
        from awqm.desktop_panels import CollectionDelayEvents

        seen = CollectionDelayEvents()
        cpu = {"command": CPU, "scheduled_at":100, "last_success_at":40,
               "last_attempt_at":39,"status":"parsed","display_state":"delayed"}
        def snap(source, *, generation=1, running=True):
            return LocalTraySnapshot(monitored_ids=("WLC-1",),devices=(
                {"id":"WLC-1","running":running,"collection_generation":generation,"sources":(source,)},))
        self.assertEqual([ev.kind for ev in seen.update(snap(cpu), mono=10, now=105)],["delay"])
        old = {**cpu,"display_state":"ok","last_attempt_at":99,
               "last_success_at":105,"success_in_run":True}
        self.assertFalse(seen.update(snap(old), mono=11, now=106))
        valid = {**old, "last_attempt_at":100,"last_success_at":106}
        self.assertFalse(seen.update(snap(valid, running=False), mono=12, now=107))
        self.assertFalse(seen.update(snap(valid, generation=2), mono=13, now=108))
        self.assertEqual([ev.kind for ev in seen.update(snap(cpu,generation=2),mono=14,now=109)],["delay"])
        self.assertFalse(seen.update(snap(valid,generation=3),mono=15,now=110))

    def test_round_view_exposes_only_planned_commands_and_safe_elapsed(self):
        trace, _, _, clock = collect_fixture(1,0)
        clock.elapsed=181.25
        _, state=[entry for entry in trace if entry[0]<=clock.elapsed][-1]
        projection=DeviceMonitor(lambda: None, interval=60)
        projection._states["WLC-1"]=state
        with patch.object(device_monitor,"time",clock):
            summary=projection.tray_state(("WLC-1",))["devices"][0]["current_round"]
        self.assertEqual((summary["complete"],summary["planned"],summary["current_command"]), (1,2,RADIO))
        self.assertEqual(summary["elapsed_seconds"],1)
        self.assertEqual([r["state"] for r in summary["commands"]],["parsed","collecting"])
        self.assertEqual([r["command"] for r in summary["commands"]],[CPU,RADIO])
        self.assertEqual(summary["commands"][0]["elapsed_seconds"],.25)
        self.assertNotIn("fixture",repr(summary))
        self.assertNotIn("192.0.2.",repr(summary))

    def test_after_hours_keeps_collection_at_120_seconds(self):
        epoch=int(datetime(2026,12,21,20,tzinfo=KST).timestamp())
        _, off_wire, starts, _=collect_fixture(1,0,epoch=epoch)
        self.assertEqual(starts,[n*120 for n in range(ROUNDS)])
        self.assertEqual([at for at,command in off_wire if command==CPU],starts)
        self.assertTrue(all(cmd in (*device_monitor.PERIODS,device_monitor.MEMORY)
                            for _,cmd in off_wire))

    def test_normal_four_wlc_rounds_do_not_emit_refresh_delay(self):
        count = 4
        offsets = stagger_offsets(count, min(_START_STAGGER_WINDOW_SECONDS, count * _START_STAGGER_STEP_SECONDS))
        states = [collect_fixture(i, offset) for i, offset in enumerate(offsets, 1)]
        # Original exact fixture at v1.0.61 produced 188 parsed responses.
        # The presentation must not add an attempt or transport connection.
        self.assertEqual(sum(len(wire) for _,wire,_,_ in states),188)
        for offset, (_, wire, starts, _) in zip(offsets, states):
            self.assertEqual(starts, [offset + n * 60 for n in range(ROUNDS)])
            self.assertTrue(wire)
        ids = tuple(f"WLC-{i}" for i in range(1, count + 1))
        timelines = [([at for at, _ in trace], trace) for trace, _, _, _ in states]
        projection = DeviceMonitor(lambda: None, interval=60)
        clock = Clock(0)
        panels = object.__new__(DesktopPanels)
        panels.controls, panels.last_sample = {}, None
        panels.last_backup_sample = None
        panels.last_manual_backup_samples = ()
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
