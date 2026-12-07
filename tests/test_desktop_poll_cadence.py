"""Deterministic scheduling from actual read completion, independent of local persistence."""
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from awqm import device_monitor
from awqm.device_monitor import CPU, MEMORY, DeviceMonitor
from awqm.device_profiles import DeviceProfile
from awqm.diagnostic import collect_readings
from awqm.local_diagnostics import _BorrowedShell
from tools.fixtures.fixture_session import FixtureSession


class Clock:
    def __init__(self):
        self.now = 100.0
    def monotonic(self):
        return self.now
    def time(self):
        return self.now+1000


class DesktopCadenceTests(unittest.TestCase):
    def trial(self, rounds, *, update_on_publish=False, cancelled=False):
        clock = Clock()
        class Stop:
            done = False
            def is_set(self):
                return self.done
            def wait(self, seconds):
                waits.append(seconds)
                if cancelled or len(waits) == len(rounds):
                    self.done = True
                else:
                    clock.now += seconds
                return self.done
        stopped = Stop()
        timeline, waits, published = [], [], []
        class Shell(FixtureSession):
            def run(self, name, **kwargs):
                reading = timeline[-1]
                clock.now += 1 if name in device_monitor.PERIODS or name==MEMORY else reading["optional_duration"]
                reading["last_reply"] = clock.now
                return self.responses.get(name,"fixture")
        shell = Shell(1)
        class Diagnostic:
            def check_ready(self):
                pass
            def accept(self, *args, **kwargs):
                block = rounds[len(published)]
                clock.now += block.get("before",0)
                if "set_interval" in block:
                    monitor.configure_interval(block["set_interval"])
                ended = None
                if block.get("optional"):
                    borrowed = _BorrowedShell(shell)
                    borrowed.deadline = kwargs["started"]+30
                    borrowed.stopped = stopped
                    for _ in range(block["optional"]):
                        borrowed.run("show version")
                    ended = borrowed.last_reply_at
                clock.now += block.get("after",0)
                return False,ended
        monitor = DeviceMonitor(lambda *a,**kw:shell,interval=60,diagnostics=Diagnostic())
        def record(_, __, **fields):
            if "sources" not in fields:
                return
            published.append(dict(at=clock.time(),next=fields["next_poll_at"],sources=fields["sources"]))
            if update_on_publish and len(published)==1:
                monitor.configure_interval(60)
        def read(*args, **kwargs):
            timeline.append(dict(start=clock.now,optional_duration=rounds[len(published)].get("duration",1)))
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
        self.assertEqual(rounds[1]["start"]-rounds[0]["last_reply"],60.5)
        self.assertEqual(waits[0],54)
        self.assertEqual(published[0]["next"],1000+rounds[1]["start"])
        cpu = next(s for s in published[0]["sources"] if s["command"]==CPU)
        self.assertEqual(cpu["next_due_at"],published[0]["next"])

    def test_last_of_multiple_supplemental_responses_starts_full_rest(self):
        rounds,waits,published = self.trial([{"before":3,"optional":2,"duration":7,"after":10},{}])
        self.assertEqual(rounds[1]["start"]-rounds[0]["last_reply"],60)
        self.assertEqual(waits[0],50)
        self.assertEqual(published[0]["next"],1000+rounds[1]["start"])

    def test_delayed_final_wire_read_still_receives_a_full_interval_after_return(self):
        # A slow transport can return later than its requested deadline. Never
        # approximate the device's completion using the predicted timeout.
        rounds,waits,published = self.trial([{"optional":1,"duration":42,"after":4},{}])
        self.assertEqual(waits[0],56)
        self.assertEqual(rounds[1]["start"]-rounds[0]["last_reply"],60)
        self.assertEqual(published[0]["next"],1000+rounds[1]["start"])

    def test_persistence_overrun_dispatches_once_and_then_schedules_from_new_read(self):
        rounds,waits,published = self.trial([{"after":130},{},{}])
        self.assertEqual(waits[:2],[0,60])
        self.assertEqual(published[0]["next"],published[0]["at"])
        self.assertEqual(rounds[2]["start"]-rounds[1]["last_reply"],60.5)

    def test_interval_change_during_persistence_and_cancel_during_wait(self):
        rounds,waits,published = self.trial([{"after":20,"set_interval":120},{},{}],update_on_publish=True)
        self.assertEqual(waits[:2],[100,60])
        self.assertEqual(rounds[1]["start"],published[0]["next"]-1000)
        rounds,waits,_ = self.trial([{"after":2},{}],cancelled=True)
        self.assertEqual(len(rounds),1)
        self.assertEqual(waits,[58])
