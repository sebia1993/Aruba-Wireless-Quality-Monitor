"""REQ-02/05A/07. Exercise real scheduling against synthetic sessions and wall clocks."""
from datetime import datetime
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

from awqm import device_monitor as dm
from awqm.collection_policy import CollectionPolicy, KST
from awqm.command_status import command_summary
from awqm.device_profiles import DeviceProfile
from awqm.diagnostic import collect_readings
from awqm.diagnostic_view import DiagnosticView
from awqm.operations_overview import summarize
from awqm.storage import Store
from awqm.tray_status import _evaluate_device
from test_desktop_wlc_memory import MEM
from test_worker import setup
from tools.fixtures.fixture_session import FixtureSession


class DisplayStatusTests(unittest.TestCase):
    def test_prior_execution_and_rolling_next_due_are_not_a_new_success_or_extension(self):
        row = {"status": "not_run", "last_success_at": 900, "last_attempt_at": 900,
               "period_seconds": 60, "scheduled_at": 1060, "next_due_at": 5000}
        for now, state, stale in ((1059, "scheduled", False), (1061, "delayed", False), (1121, "delayed", True)):
            items, counts = command_summary([row], now)
            self.assertEqual((counts[state], counts["ok"], counts["failed"]), (1, 0, 0))
            self.assertEqual(items[0]["stale"], stale)
        self.assertEqual(command_summary([{**row, "scheduled_at": None}], 1059)[1]["unknown"], 1)
        self.assertEqual(command_summary([{**row, "attempted_in_run": True}], 1059)[1]["unknown"], 1)

    def test_distinct_failure_hold_delay_and_mixed_disabled(self):
        sources = [{"status": s} for s in ("transport_error", "parse_error", "unsupported",
                                          "permission_denied", "partial", "cpu_protection",
                                          "budget_deferred", "disabled")]
        sources.extend(({"status": "not_run", "scheduled_at": 1050},
                        {"status": "not_run", "blocked_by_transport": True, "scheduled_at": 1050}))
        _, counts = command_summary(sources, 1000, stopped=True)
        self.assertEqual((counts["active"], counts["failed"], counts["held"], counts["scheduled"]), (9, 5, 3, 1))
        self.assertTrue(counts["stopped"])

    def test_clock_regression_and_future_do_not_count(self):
        row = {"status": "parsed", "last_success_at": 1001, "success_in_run": True}
        self.assertEqual(command_summary([row], 1000)[1]["clock"], 1)
        self.assertEqual(command_summary([{**row, "clock_regressed": True}], 1005)[1]["clock"], 1)

    def test_memory_ttl_independent_of_cpu_and_current_period(self):
        with tempfile.TemporaryDirectory() as root, Store(Path(root), mode="diagnostic") as store:
            view = DiagnosticView(store, lambda: 1000, key=b"command-summary")
            view.publish({"expected_controllers": 1, "coherent_controllers": 1, "mapped_radios": 0}, ())
            for interval in (60, 120, 300):
                item = {"command": dm.MEMORY, "status": "parsed", "success_in_run": True,
                        "last_success_at": 630, "period_seconds": 360, "next_due_at": 1200}
                status = {"id": "w", "cpu": 23, "cpu_observed_at": 999, "cpu_interval_seconds": interval,
                          "desktop_memory": {"status": "parsed", "observed_at": 630, "data": {"percent": 11}},
                          "sources": [item]}
                output = summarize(view, {}, source="desktop", registered_controllers=["w"], controller_status=[status])
                card = output["controllers"][0]
                resource = card["resource_collection"]
                self.assertEqual((resource["cpu_status"], resource["memory_status"]), ("observed", "stale"))
                self.assertEqual((resource["memory_period_seconds"], resource["memory_next_due_at"]), (360, 1200))
                self.assertEqual(card["command_summary"]["delayed"], 1)


class DesktopCommandTests(unittest.TestCase):
    def run_rounds(self, rounds=1, *, role=None, memory=True, cpu=None, memory_reply=MEM,
                   radio=None, start=1000, policy=None):
        profile = DeviceProfile("WLC-1", "192.0.2.1", "fixture")
        clock = Mock()
        clock.now = start
        clock.monotonic = lambda: clock.now
        clock.time = lambda: clock.now
        reports, calls = [], []
        class Stop:
            def is_set(self):
                return len(reports) >= rounds
            def wait(self, seconds):
                state = monitor.tray_state((profile.id,))["devices"][0]
                reports.append((clock.now, state))
                clock.now += seconds
                return self.is_set()
        class Session(FixtureSession):
            def run(self, command, **kwargs):
                calls.append((len(reports), command))
                if command == dm.MEMORY:
                    return memory_reply
                if command == dm.CPU and cpu is not None:
                    return cpu
                if command == dm.RADIO and radio is not None:
                    return radio
                return super().run(command, **kwargs)

        def read(*a, **kw):
            return collect_readings(*a, clock=clock.monotonic, wall=clock.time, **kw)

        monitor = dm.DeviceMonitor(role_policy=role, memory_policy=lambda _: memory)
        self.addCleanup(monitor.close)
        monitor._states[profile.id] = {"running": True}
        if policy:
            monitor.configure_collection_policy(policy)
        with patch.object(dm, "time", clock), patch.object(dm, "collect_readings", read):
            monitor._poll(profile, Session(1), Stop(), False)
        return reports, calls

    def test_three_real_sequential_rounds_and_active_denominator(self):
        for memory in (True, False):
            reports, calls = self.run_rounds(3, memory=memory)
            for index, (now, state) in enumerate(reports):
                c = state["command_summary"]
                self.assertEqual((c["ok"], c["active"], c["scheduled"], c["failed"]),
                                 (4 + memory + index, 6 + memory, 2 - index, 0))
                self.assertEqual(sum(cmd in dm._HEAVY_COMMANDS for i, cmd in calls if i == index), 1)
                verdict = _evaluate_device(state, now=now, interval=60, pending=False)[0]
                self.assertEqual(verdict, "starting" if index < 2 else "ok")
            self.assertEqual(sum(cmd == dm.MEMORY for _, cmd in calls), int(memory))

    def test_resource_only_does_not_conflate_failed_role_with_mm(self):
        for role, enabled, value, expected, verdict in (
            (lambda _: "mm", True, MEM, "정상 관측", "ok"),
            (lambda _: "mm", False, MEM, "정상 관측", "ok"),
            (lambda _: "mm", True, "invalid", "부분 관측", "warning"),
            (Mock(side_effect=RuntimeError("synthetic")), True, MEM, "역할 미확인", "warning"),
        ):
            reports, calls = self.run_rounds(role=role, memory=enabled, memory_reply=value)
            now, state = reports[0]
            self.assertEqual([cmd for _, cmd in calls], [dm.CPU] + ([dm.MEMORY] if enabled else []))
            self.assertIn(expected, state["observation"])
            self.assertEqual(state["command_summary"]["active"], 1 + enabled)
            self.assertEqual(_evaluate_device(state, now=now, interval=60, pending=False)[0], verdict)

    def test_cpu_protection_and_failure_in_first_round(self):
        reports, calls = self.run_rounds(cpu="user 70%, system 10%, idle 20%")
        self.assertEqual(calls, [(0, dm.CPU)])
        self.assertEqual(reports[0][1]["command_summary"]["held"], 6)
        reports, _ = self.run_rounds(radio="Permission denied")
        counts = reports[0][1]["command_summary"]
        self.assertEqual((counts["failed"], counts["active"], counts["scheduled"]), (1, 7, 2))

    def test_kst_periods_and_holiday_do_not_scale_service_cpu_protection(self):
        for date, hour, factor in ((16, 7, 2), (16, 8, 1), (16, 16, 1), (16, 17, 2), (17, 10, 2)):
            start = int(datetime(2026, 12, date, hour, tzinfo=KST).timestamp())
            policy = CollectionPolicy(holidays=("2026-12-17",))
            reports, _ = self.run_rounds(start=start, policy=policy)
            sources = {s["command"]: s for s in reports[0][1]["sources"]}
            self.assertEqual(sources[dm.CPU]["period_seconds"], 60 * factor)
            self.assertEqual(sources[dm.MEMORY]["period_seconds"], 180 * factor)
            clock, session, worker = setup()
            clock.t = start
            worker.schedule.update_policy(policy, start)
            worker.tick()
            self.assertEqual(session.calls, [dm.CPU])
            service = {s["command"]: s for s in worker.collection_sources}
            self.assertEqual(service[dm.CPU]["period_seconds"], 30)
            self.assertEqual(service[dm.RADIO]["period_seconds"], 60 * factor)

    def test_service_denied_is_not_disabled_or_a_new_run_success(self):
        clock, session, worker = setup()
        worker.tick()
        session.responses[dm.RADIO] = "Permission denied"
        clock.t += 1
        worker.tick()
        _, counts = command_summary(worker.collection_sources, clock.t)
        self.assertEqual((counts["active"], counts["failed"], counts["ok"]), (5, 1, 1))
        self.assertEqual(session.calls, [dm.CPU, dm.RADIO])
        worker.generation += 1
        prior = tuple(worker._command_sources_locked(clock.t, clock.t))
        self.assertFalse(next(item for item in prior if item["command"] == dm.CPU)["success_in_run"])
        self.assertEqual(command_summary(prior, clock.t)[1]["ok"], 0)
