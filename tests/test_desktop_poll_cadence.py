"""Deterministic round-start cadence and bounded quiet time after wire replies."""
from datetime import datetime
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from awqm import device_monitor
from awqm.collection_policy import CollectionPolicy, KST
from awqm.device_monitor import CPU, MEMORY, DeviceMonitor
from awqm.device_profiles import DeviceProfile
from awqm.diagnostic import collect_readings
from awqm.local_diagnostics import SUPPLEMENTAL_ROUND_BUDGET, _BorrowedShell
from tools.fixtures.fixture_session import FixtureSession


class Clock:
    def __init__(self, wall_at_start=1100):
        self.now = 100.0
        self.wall_offset = wall_at_start - self.now
    def monotonic(self):
        return self.now
    def time(self):
        return self.now+self.wall_offset


class DesktopCadenceTests(unittest.TestCase):
    def trial(self, rounds, *, interval=60, update_on_publish=False, cancelled=False,
              policy=None, wall_at_start=1100):
        clock = Clock(wall_at_start)
        class Stop:
            done = False
            def is_set(self):
                return self.done
            def wait(self, seconds):
                waits.append(seconds)
                if cancelled or (len(timeline) if policy is not None else len(waits)) == len(rounds):
                    self.done = True
                else:
                    clock.now += seconds
                return self.done
        stopped = Stop()
        timeline, waits, published = [], [], []
        class Shell(FixtureSession):
            def run(self, name, **kwargs):
                reading = timeline[-1]
                reading.setdefault("commands", []).append(name)
                reading.setdefault("wire", []).append((name, clock.time()))
                clock.now += 1 if name in device_monitor.PERIODS or name==MEMORY else reading["optional_duration"]
                reading["last_reply"] = clock.now
                return self.responses.get(name,"fixture")
        shell = Shell(1)
        class Diagnostic:
            def check_ready(self):
                pass
            def accept(self, *args, **kwargs):
                block = rounds[min(len(published), len(rounds)-1)]
                clock.now += block.get("before",0)
                if "set_interval" in block:
                    monitor.configure_interval(block["set_interval"])
                ended = None
                if block.get("optional"):
                    borrowed = _BorrowedShell(shell)
                    borrowed.deadline = kwargs["started"]+SUPPLEMENTAL_ROUND_BUDGET
                    borrowed.stopped = stopped
                    for _ in range(block["optional"]):
                        borrowed.run("show version")
                    ended = borrowed.last_reply_at
                clock.now += block.get("after",0)
                return False,ended
        monitor = DeviceMonitor(lambda *a,**kw:shell,interval=interval,diagnostics=Diagnostic())
        if policy is not None:
            monitor.configure_collection_policy(policy)
        def record(_, __, **fields):
            if "sources" not in fields:
                return
            published.append(dict(at=clock.time(),next=fields["next_poll_at"],sources=fields["sources"]))
            if update_on_publish and len(published)==1:
                monitor.configure_interval(60)
        def read(*args, **kwargs):
            timeline.append(dict(start=clock.now,optional_duration=rounds[min(len(published), len(rounds)-1)].get("duration",1)))
            return collect_readings(*args,clock=clock.monotonic,wall=lambda:int(clock.time()),**kwargs)
        def table(*args, **kwargs):
            # Existing compatibility projection completes before durable persistence.
            clock.now += .5
            return compute_tables(*args,**kwargs)
        compute_tables = device_monitor._tables
        with (patch.object(device_monitor,"time",clock),patch("awqm.local_diagnostics.time",clock),
              patch.object(device_monitor,"collect_readings",read),patch.object(device_monitor,"_tables",table),
              patch.object(monitor,"_publish",record)):
            monitor._poll(DeviceProfile("WLC-1","192.0.2.1","fixture"),shell,stopped,False)
        return timeline,waits,published

    def test_store_time_consumes_idle_gap_and_next_due_matches_actual_dispatch(self):
        rounds,waits,published = self.trial([{"after":6},{"after":6}])
        self.assertEqual(rounds[1]["start"]-rounds[0]["start"],60)
        self.assertEqual(waits[0],48.5)
        self.assertEqual([[c for c in r["commands"] if c in device_monitor._HEAVY_COMMANDS] for r in rounds],
                         [[device_monitor.INVENTORY],[device_monitor.ASSOCIATION]])
        self.assertEqual(published[0]["next"],1000+rounds[1]["start"])
        cpu = next(s for s in published[0]["sources"] if s["command"]==CPU)
        self.assertEqual(cpu["next_due_at"],published[0]["next"])

    def test_normal_supplemental_replies_keep_round_start_cadence(self):
        rounds,waits,published = self.trial([{"before":3,"optional":2,"duration":7,"after":10},{}])
        self.assertEqual(rounds[1]["start"]-rounds[0]["start"],60)
        self.assertEqual(waits[0],27.5)
        self.assertEqual(published[0]["next"],1000+rounds[1]["start"])

    def test_late_final_wire_reply_keeps_fifteen_seconds_of_quiet(self):
        # A slow transport can return later than its requested deadline. Never
        # approximate the device's completion using the predicted timeout.
        rounds,waits,published = self.trial([{"optional":1,"duration":65,"after":4},{}])
        self.assertEqual(waits[0],11)
        self.assertEqual(rounds[1]["start"]-rounds[0]["last_reply"],15)
        self.assertEqual(published[0]["next"],1000+rounds[1]["start"])

    def test_persistence_overrun_dispatches_once_and_then_schedules_from_new_read(self):
        rounds,waits,published = self.trial([{"after":130},{},{}])
        self.assertEqual(waits[:2],[0,55.5])
        self.assertEqual(published[0]["next"],published[0]["at"])
        self.assertEqual(rounds[2]["start"]-rounds[1]["start"],60)

    def test_interval_change_during_persistence_and_cancel_during_wait(self):
        rounds,waits,published = self.trial([{"after":20,"set_interval":120},{},{}],update_on_publish=True)
        self.assertEqual(waits[:2],[94.5,55.5])
        self.assertEqual(rounds[1]["start"],published[0]["next"]-1000)
        rounds,waits,_ = self.trial([{"after":2},{}],cancelled=True)
        self.assertEqual(len(rounds),1)
        self.assertEqual(waits,[52.5])

    def test_short_injected_interval_does_not_inherit_production_cooldown(self):
        rounds, waits, published = self.trial([{}, {}], interval=.25)
        self.assertEqual(len(rounds), 2)
        self.assertAlmostEqual(waits[0], .25)
        self.assertAlmostEqual(published[0]["next"], 1000 + rounds[1]["start"])


    def test_saved_custom_kst_policy_due_times_match_fixture_wire_dispatch(self):
        # Distinguish the next announced due time (including a quiet-hours
        # revision) from actual invocation recorded at the mock shell boundary.
        policy = CollectionPolicy(business_interval=300, offhours_interval=600,
                                  holidays=("2026-12-17",))
        for day, hour, gaps in (
            (16, 7, (600, 300)),  # Pending off-hours round, then business.
            (16, 16, (600, 600)), # Quiet-hours boundary delays projected 300 s.
            (17, 7, (600, 600)),  # Registered Thursday holiday.
            (19, 7, (600, 600)),  # Saturday.
        ):
            with self.subTest(day=day, hour=hour):
                stamp = int(datetime(2026,12,day,hour,59,tzinfo=KST).timestamp())
                rounds, _, displayed = self.trial([{}, {}, {}], policy=policy, wall_at_start=stamp)
                actual = [next(at for cmd, at in r["wire"] if cmd == CPU) for r in rounds]
                self.assertEqual(actual, [stamp, stamp+gaps[0], stamp+sum(gaps)])
                projections = [state["next"] for state in displayed if state["next"] is not None]
                for previous, following in zip(actual, actual[1:]):
                    candidates = [state for state in displayed if previous <= state["at"] < following
                                  and state["next"] is not None]
                    self.assertEqual(candidates[-1]["next"], following)
                    self.assertEqual(next(src for src in candidates[-1]["sources"]
                                          if src["command"] == CPU)["next_due_at"], following)
                self.assertEqual(len(rounds), 3)
                if hour == 16:
                    self.assertEqual(projections[:2], [stamp+300, stamp+600])
