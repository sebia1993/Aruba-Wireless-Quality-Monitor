"""Exercise desktop polling, SQLite Radio history and overview publication together."""
from collections import Counter
from contextlib import closing
from datetime import datetime
import json
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
from threading import Event
import unittest
from unittest.mock import patch

from awqm import device_monitor, local_diagnostics
from awqm.collection_policy import CollectionPolicy, KST
from awqm.device_monitor import ACTIVE, ASSOCIATION, CPU, INVENTORY, PERIODS, RADIO, DeviceMonitor
from awqm.device_profiles import DeviceProfile
from awqm.diagnostic import COMMANDS, collect_readings
from awqm.operations_overview import summarize
from tools.fixtures.fixture_session import FixtureSession


class _Desktop(local_diagnostics.LocalDiagnostics):
    def _refresh(self, stop):
        # The virtual clock drives the heartbeat instead of a real-time thread.
        pass

    def accept(self, *args, **kwargs):
        # Only the normal desktop commands are available on this fixture.
        kwargs["supplemental"] = False
        return super().accept(*args, **kwargs)


class DesktopSummaryCadenceTests(unittest.TestCase):
    def open_desktop(self, profiles):
        root = Path(self.enterContext(TemporaryDirectory())) / "desktop" / "data"
        desktop = _Desktop(root, profiles=lambda: profiles)
        desktop.open_writer(profiles[0])
        self.addCleanup(desktop.close_writer)
        # Don't let wall-clock retention touch the synthetic observation date.
        self.enterContext(patch.object(desktop._runtime.maintenance, "tick", return_value=None))
        return desktop

    def exercise(self, hour, interval, response_seconds, *, policy=None, origin=0, minute=0):
        start = int(datetime(2026, 12, 16, hour, minute, tzinfo=KST).timestamp())
        profile = DeviceProfile("WLC-1", "192.0.2.1", "fixture")
        desktop = self.open_desktop([profile])
        view = desktop.view()
        engine = desktop._runtime.engine
        worker = engine.workers[profile.id]
        cpu_times, association_times = [], []
        expected_raw = Counter()
        missing_radios, missing_clients = [], []

        def check_summary():
            data = summarize(view, {}, source="desktop", registered_controllers=(profile.id,))
            kpis = data["kpis"]
            self.assertTrue(data["available"])
            offset = int(clock.now)
            if (kpis["aps"], kpis["radios"]) != (1, 2):
                missing_radios.append((offset, kpis["aps"], kpis["radios"]))
            if len(association_times) == 1 and response_seconds == 0:
                self.assertEqual(data["client_count"]["controllers"][0]["scheduled_interval"], 5 * interval)
            if association_times:
                if kpis["clients"] != 8 or data["client_count"]["mode"] != "full":
                    missing_clients.append((offset, kpis["clients"], data["client_count"]["mode"]))
            else:
                self.assertIsNone(kpis["clients"])

        class Clock:
            now = 0

            def monotonic(self):
                return self.now + origin

            def time(self):
                return start + self.now

            def is_set(self):
                # Cover a full 10-round inventory cycle and its next actual poll.
                return self.now >= 13 * interval

            def wait(self, seconds):
                check_summary()
                target = self.now + seconds
                # One heartbeat near the end of each interval detects premature
                # expiry without running a database maintenance loop every 5 s.
                self.now = target - 5
                desktop._pulse({})
                check_summary()
                self.now = target
                return self.is_set()

        class Shell(FixtureSession):
            def run(self, name, **kwargs):
                clock.now += response_seconds
                return super().run(name, **kwargs)

        def read(*args, **kwargs):
            values, stamps, outcomes = collect_readings(
                *args, clock=clock.monotonic, wall=clock.time, **kwargs)
            self.assertTrue(all(row["status"] == "parsed" for row in outcomes), outcomes)
            cpu_times.append(stamps[CPU] - start)
            if ASSOCIATION in stamps:
                association_times.append(stamps[ASSOCIATION] - start)
            if RADIO in stamps:
                # Command start times may place the next poll one round later.
                # Match the actual successful observations, never a guessed grid.
                self.assertEqual(len(values[RADIO]), 2)
                for row in values[RADIO]:
                    expected_raw[stamps[RADIO] - start, row["band"], row["utilization"]] += 1
            return values, stamps, outcomes

        clock, shell = Clock(), Shell(1)
        monitor = DeviceMonitor(lambda *args, **kwargs: shell, diagnostics=desktop,
                                collection_policy=policy or CollectionPolicy())
        self.addCleanup(monitor.close)
        monitor._states[profile.id] = {}
        engine.wall = worker.wall = worker.schedule.wall = view.clock = clock.time
        engine.clock = worker.clock = clock.monotonic
        with (patch.object(device_monitor, "time", clock),
              patch.object(local_diagnostics, "time", clock),
              patch.object(device_monitor, "collect_readings", read)):
            monitor._poll(profile, shell, clock, once=False)

        self.assertEqual(cpu_times, [n * interval for n in range(13)])
        self.assertGreaterEqual(len(association_times), 2)
        self.assertEqual(association_times[0], interval)
        self.assertGreaterEqual(len(expected_raw), 14)
        self.assertIsNone(engine.error)
        self.assertEqual(engine.store.pending_count(), 0)
        saved = Counter()
        for path in desktop.root.glob("radio_????????.db"):
            with closing(sqlite3.connect(path)) as db:
                for stamp, payload in db.execute("SELECT observed_at, payload FROM radio_raw"):
                    row = json.loads(payload)
                    saved[stamp - start, row["band"], row["utilization"]] += 1
        with self.subTest(check="raw history"):
            self.assertEqual(saved, expected_raw,
                             f"missing {expected_raw - saved}, unexpected {saved - expected_raw}")
        with self.subTest(check="AP and Radio counts"):
            self.assertEqual(missing_radios, [])
        with self.subTest(check="unique active clients"):
            self.assertEqual(missing_clients, [])

    def test_business_hours(self):
        self.exercise(hour=10, interval=60, response_seconds=0.2)

    def test_rounding_at_a_monotonic_clock_boundary_does_not_add_an_extra_poll(self):
        # Crossing 2**16 seconds can turn a four-slot difference into 4.000000000000012.
        policy = CollectionPolicy(business_interval=600, offhours_interval=1200)
        self.exercise(hour=10, interval=600, response_seconds=0, policy=policy, origin=63736.1)

    def test_off_hours(self):
        self.exercise(hour=20, interval=120, response_seconds=0.2)

    def test_last_business_poll_is_reassigned_when_next_poll_crosses_1700(self):
        self.exercise(hour=16, minute=59, interval=120, response_seconds=0.2)

    def test_off_hours_without_wire_delay(self):
        self.exercise(hour=20, interval=120, response_seconds=0)

    def test_disconnect_excludes_a_recent_success_from_the_current_totals(self):
        profiles = [DeviceProfile(f"WLC-{n}", f"192.0.2.{n}", "fixture") for n in (1, 2)]
        sessions = [FixtureSession(n) for n in (1, 2)]
        desktop = self.open_desktop(profiles)
        engine = desktop._runtime.engine
        now = int(datetime(2026, 12, 16, 20, tzinfo=KST).timestamp())

        def wall():
            return now

        def summary():
            data = summarize(desktop.view(), {}, source="desktop",
                             registered_controllers=tuple(p.id for p in profiles))
            k = data["kpis"]
            cc = data["client_count"]
            return k["aps"], k["radios"], k["clients"], cc["mode"], cc["partial"]["active_clients"]

        engine.wall = desktop.view().clock = wall
        for worker in engine.workers.values():
            worker.wall = wall
        for profile, session in zip(profiles, sessions):
            now += 30
            values, stamps, outcomes = collect_readings(session, wall=wall)
            schedule = {cmd: {"interval": 120 * periods, "next_due_at": now + 120 * periods}
                        for cmd, periods in PERIODS.items()}
            desktop.accept(profile.id, session, values, stamps, outcomes, [], None, None,
                           started=engine.clock(), stopped=Event(), schedule=schedule)

        self.assertEqual(summary(), (2, 4, 16, "full", None))
        desktop.disconnect(profiles[0].id, sessions[0])
        self.assertEqual(summary(), (1, 2, None, "partial", 8))
        desktop.disconnect(profiles[1].id, sessions[1])
        self.assertEqual(summary(), (None, None, None, "stale_last_full", None))

    def test_history_only_read_is_not_rebound_to_a_later_inventory(self):
        profile = DeviceProfile("WLC-1", "192.0.2.1", "fixture")
        desktop = self.open_desktop([profile])
        engine = desktop._runtime.engine
        worker = engine.workers[profile.id]
        session = FixtureSession(1)
        start = int(datetime(2026, 12, 16, 20, tzinfo=KST).timestamp())
        now = start
        engine.wall = worker.wall = desktop.view().clock = lambda: now
        schedule = {}

        def accept(offset, *commands):
            nonlocal now
            now = start + offset
            values, stamps, outcomes = collect_readings(
                session, wall=worker.wall, commands=tuple(c for c in COMMANDS if c[0] in (CPU, *commands)))
            if offset and INVENTORY in values:
                values[INVENTORY][0]["mac"] = "02:00:00:00:00:99"
            for cmd in stamps:
                seconds = 120 * PERIODS[cmd]
                schedule[cmd] = dict(interval=seconds, scheduled_at=now + seconds, next_due_at=now + seconds)
            desktop.accept(profile.id, session, values, stamps, outcomes, [], None, None,
                           started=engine.clock(), stopped=Event(), schedule=schedule)
            return summarize(desktop.view(), {}, source="desktop", registered_controllers=(profile.id,))

        def counts():
            with closing(sqlite3.connect(next(desktop.root.glob("radio_????????.db")))) as db:
                return [(stamp - start, count) for stamp, count in db.execute(
                    "SELECT observed_at, count(*) FROM radio_raw GROUP BY observed_at ORDER BY observed_at")]

        accept(0, ACTIVE, INVENTORY, RADIO)
        self.assertEqual(accept(240, RADIO)["coherent_controllers"], 0)
        self.assertEqual(counts(), [(0, 2), (240, 2)])
        changed = accept(260, ACTIVE, INVENTORY)
        self.assertEqual(counts(), [(0, 2), (240, 2)])
        self.assertEqual(changed["coherent_controllers"], 0)
        self.assertEqual(accept(360, RADIO)["coherent_controllers"], 1)
        self.assertEqual(counts(), [(0, 2), (240, 2), (360, 2)])

    def test_assigned_slot_keeps_counts_but_does_not_extend_strict_analysis(self):
        profile = DeviceProfile("WLC-1", "192.0.2.1", "fixture")
        desktop = self.open_desktop([profile])
        engine = desktop._runtime.engine
        worker = engine.workers[profile.id]
        view = desktop.view()
        session = FixtureSession(1)
        at = int(datetime(2026, 12, 16, 20, tzinfo=KST).timestamp())
        now = at
        engine.wall = worker.wall = view.clock = lambda: now
        values, stamps, outcomes = collect_readings(session, wall=worker.wall)
        schedule = {cmd: {"interval": 120 * n, "scheduled_at": at + 120 * n,
                          "next_due_at": at + 120 * n} for cmd, n in PERIODS.items()}
        desktop.accept(profile.id, session, values, stamps, outcomes, [], None, None,
                       started=engine.clock(), stopped=Event(), schedule=schedule)

        def read(**filters):
            desktop._pulse({})
            return summarize(view, filters, source="desktop", registered_controllers=("WLC-1", "WLC-2"))

        now = at + 100
        partial = read()
        self.assertEqual(partial["service_coverage"], {
            "observed": 1, "expected": 2, "status": "partial",
            "last_observed_at": at, "next_due_at": at + 120,
        })
        self.assertEqual(partial["kpis"]["radios"], 2)
        self.assertEqual(partial["coherent_controllers"], 0)
        self.assertFalse(view.page()["rows"][0]["strict_fresh"])
        self.assertIsNone(worker.snapshot())
        self.assertEqual(read(controller="WLC-1")["service_coverage"]["status"], "current")
        missing = read(controller="WLC-2")
        self.assertIsNone(missing["kpis"]["radios"])
        self.assertEqual(missing["service_coverage"]["status"], "waiting")
        self.assertIsNone(missing["service_coverage"]["last_observed_at"])
        now = at + 151
        self.assertIsNone(read()["kpis"]["radios"])
        self.assertEqual(read()["service_coverage"]["status"], "delayed")
        desktop.accept(profile.id, session, {}, {}, [{"command": RADIO, "status": "parse_error"}],
                       [], None, None, started=engine.clock(), stopped=Event(), schedule=schedule)
        failed = read()
        self.assertIsNone(failed["kpis"]["radios"])
        self.assertEqual(failed["service_coverage"]["status"], "failed")

        # A rolling retry time must never extend the old AP identity deadline.
        now = at + 271
        values, stamps, outcomes = collect_readings(
            session, wall=worker.wall, commands=tuple(c for c in COMMANDS if c[0] in (CPU, RADIO)))
        schedule[ACTIVE]["next_due_at"] = now + 240
        schedule[RADIO].update(scheduled_at=now + 120, next_due_at=now + 120)
        desktop.accept(profile.id, session, values, stamps, outcomes, [], None, None,
                       started=engine.clock(), stopped=Event(), schedule=schedule)
        self.assertEqual(engine.last_db_commit_at[profile.id], at)
        self.assertIsNone(read()["kpis"]["radios"])
