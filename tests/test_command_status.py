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

    def test_bounded_progress_does_not_relabel_an_unrelated_or_old_result(self):
        from awqm.command_status import CommandProgress

        radio = {"command": dm.RADIO, "status": "parsed", "success_in_run": True,
                 "last_success_at": 940, "last_attempt_at": 939,
                 "scheduled_at": 1000, "period_seconds": 60}
        cpu = {**radio, "command": dm.CPU}
        # Frozen round/command deadlines based on the schedule, not display reads.
        executing = CommandProgress(1000, 500, 500, 510, True)
        waiting = CommandProgress(1000, 500, 500, 510, False)
        def view(row, *, sample=502, now=1002, stopped=False, proof=executing):
            return command_summary(
                [row], now, progress={dm.RADIO: proof}, sampled_mono=sample, stopped=stopped
            )[0][0]["display_state"]

        self.assertEqual(view(radio), "collecting")
        self.assertEqual(view(radio, proof=waiting), "waiting_in_round")
        self.assertEqual(view(radio, sample=510.25, now=1010.25), "delayed")
        self.assertEqual(view(radio, proof=CommandProgress(999, 500, 500, 510, True)), "delayed")
        self.assertEqual(view(radio, proof=CommandProgress(1000, 501, 500, 510, True)), "delayed")
        self.assertEqual(view(radio, sample=499), "delayed")
        self.assertEqual(view(cpu), "delayed")
        self.assertEqual(view(radio, stopped=True), "delayed")
        self.assertEqual(view({**radio, "stale": True}), "delayed")
        self.assertEqual(view({**radio, "clock_regressed": True}), "clock")
        self.assertEqual(view({**radio, "status": "timeout"}), "failed")
        self.assertEqual(view({**radio, "status": "parse_error"}), "failed")
        self.assertEqual(view({**radio, "status": "cpu_protection"}), "held")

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
                   radio=None, start=1000, policy=None, history=None, cpu_seconds=0, budget=90):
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
                if command == dm.CPU:
                    clock.now += cpu_seconds
                    if cpu is not None:
                        return cpu
                if command == dm.RADIO and radio is not None:
                    return radio
                return super().run(command, **kwargs)

        def read(*a, **kw):
            return collect_readings(*a, clock=clock.monotonic, wall=clock.time, budget=budget, **kw)

        monitor = dm.DeviceMonitor(role_policy=role, memory_policy=lambda _: memory)
        self.addCleanup(monitor.close)
        monitor._states[profile.id] = {"running": True}
        if policy:
            monitor.configure_collection_policy(policy)
        with patch.object(dm, "time", clock), patch.object(dm, "collect_readings", read):
            monitor._poll(profile, Session(1), Stop(), False, history)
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

    def test_kst_quiet_transition_updates_display_and_staggered_assignments_without_polling(self):
        start = int(datetime(2026, 12, 16, 16, 59, tzinfo=KST).timestamp())
        history = dm._ObservationHistory()
        reports, calls = self.run_rounds(2, start=start, policy=CollectionPolicy(), history=history)
        self.assertEqual([t - start for t, _ in reports], [0, 60])
        self.assertEqual(calls, [(0, cmd) for cmd in (dm.CPU, dm.RADIO, dm.MEMORY, dm.ACTIVE, dm.INVENTORY)])
        self.assertEqual(reports[0][1]["next_poll_at"], start + 60)
        state = reports[1][1]
        self.assertEqual(state["next_poll_at"], start + 120)
        deadlines = {dm.CPU: 120, dm.RADIO: 120, dm.ACTIVE: 240, dm.INVENTORY: 1200,
                     dm.ASSOCIATION: 120, dm.BSS: 240, dm.MEMORY: 360}
        for src in state["sources"]:
            cmd = src["command"]
            with self.subTest(command=cmd):
                self.assertEqual(src["period_seconds"], 2 * dm.local_period_seconds(cmd, 60))
                self.assertEqual((src["scheduled_at"], src["next_due_at"], history.display_due[cmd]),
                                 (start + deadlines[cmd],) * 3)
        _, counts = command_summary(state["sources"], start + 119)
        self.assertEqual((counts["ok"], counts["scheduled"], counts["delayed"]), (5, 2, 0))
        _, counts = command_summary(state["sources"], start + 121)
        self.assertEqual(counts["delayed"], 3)  # missed CPU, Radio and first association

    def test_kst_quiet_transition_retains_long_periods_across_subsequent_rounds(self):
        for step in (60, 90, 120, 180):
            policy = CollectionPolicy(holidays=("2026-12-17",), offhours_interval=step)
            for day in (16, 17):
                with self.subTest(day=day, step=step):
                    start = int(datetime(2026, 12, day, 16, 59, tzinfo=KST).timestamp())
                    offsets = list(range(0, 11 * step, step))
                    if day == 16 and step > 60:
                        offsets.insert(1, 60)  # Policy changes here, without a CLI round.
                    reports, calls = self.run_rounds(len(offsets), start=start, policy=policy)
                    self.assertEqual([t - start for t, _ in reports], offsets)
                    for name, first, period in ((dm.CPU, 0, 1), (dm.RADIO, 0, 1), (dm.ACTIVE, 0, 2),
                                                (dm.MEMORY, 0, 3), (dm.INVENTORY, 0, 10),
                                                (dm.ASSOCIATION, 1, 5), (dm.BSS, 2, 5)):
                        self.assertEqual([offsets[i] for i, cmd in calls if cmd == name],
                                         [n * step for n in range(first, 11, period)], name)
                    for i, (now, state) in enumerate(reports):
                        self.assertLessEqual(sum(cmd in dm._HEAVY_COMMANDS for n, cmd in calls if n == i), 1)
                        self.assertEqual(command_summary(state["sources"], state["next_poll_at"] - 1)[1]["delayed"], 0)
                        if now >= start + 2 * step:
                            self.assertEqual(_evaluate_device(state, now=now, interval=60, pending=False)[0], "ok")

    def test_custom_quiet_cadence_does_not_admit_an_early_refresh(self):
        at = datetime(2026, 12, 16, 17, 0, tzinfo=KST).timestamp()
        for seconds in (60, 90, 120, 180):
            with self.subTest(seconds=seconds), patch.object(dm.time, "time", return_value=at):
                monitor = dm.DeviceMonitor(collection_policy=CollectionPolicy(offhours_interval=seconds))
                self.addCleanup(monitor.close)
                slot = dm._Slot()
                slot.session = object()
                mode = monitor._manual_refresh_state_locked(slot, {"running": True})["state"]
                self.assertEqual(mode, "quiet_schedule" if seconds > 60 else "ready")

    def test_quiet_schedule_uses_poll_slots_for_pre_cpu_eligibility_and_heavy_collisions(self):
        for minute, cpu_seconds in ((59, .2), (58, 0), (57, .2)):
            start = int(datetime(2026, 12, 16, 16, minute, tzinfo=KST).timestamp())
            reports, calls = self.run_rounds(24, start=start, policy=CollectionPolicy(), cpu_seconds=cpu_seconds)
            quiet = (60 - minute) * 60
            # The scheduler checks eligibility before the CPU command. Even
            # 200 ms can put a Radio's minimum interval between regular rounds.
            with self.subTest(minute=minute):
                self.assertEqual([i for i, cmd in calls if cmd == dm.CPU],
                                 [i for i in range(len(reports)) if i != 60 - minute])
                if minute == 59:
                    self.assertEqual([i for i, cmd in calls if cmd == dm.RADIO][:3], [0, 3, 5])
                late = []
                for i, (now, state) in enumerate(reports):
                    if now < start + quiet:
                        continue
                    poll = state["next_poll_at"]
                    rows, _ = command_summary(state["sources"], poll - .01)
                    late.extend((i, row["command"], row["scheduled_at"]-start, poll-start)
                                for row in rows if row["display_state"] == "delayed")
                    self.assertLessEqual(sum(cmd in dm._HEAVY_COMMANDS for n, cmd in calls if n == i), 1)
                self.assertEqual(late, [])
                for i, (now, state) in enumerate(reports[:-1]):
                    if now < start + quiet:
                        continue
                    # A missed assigned slot must still be reported immediately.
                    due = state["next_poll_at"]
                    rows, _ = command_summary(state["sources"], due + .01)
                    self.assertEqual({r["command"] for r in rows if r["display_state"] == "delayed"},
                                     {cmd for n, cmd in calls if n == i+1})

    def test_kst_quiet_transition_leaves_holds_failures_and_missed_deadlines_pinned(self):
        start = int(datetime(2026, 12, 16, 16, 59, tzinfo=KST).timestamp())
        for options, name, result, due in (
            ({"cpu": "user 70%, system 10%, idle 20%"}, dm.RADIO, "held", start),
            ({"cpu_seconds": 3, "budget": 3}, dm.RADIO, "held", start),
            ({"radio": "invalid"}, dm.RADIO, "failed", start),
            ({"history": dm._ObservationHistory(display_due={dm.ASSOCIATION: start-1})},
             dm.ASSOCIATION, "delayed", start-1),
        ):
            with self.subTest(case=next(iter(options))):
                reports, _ = self.run_rounds(2, start=start, policy=CollectionPolicy(), **options)
                source = next(s for s in reports[-1][1]["sources"] if s["command"] == name)
                self.assertEqual((source["scheduled_at"], source["display_state"]), (due, result))
                self.assertGreater(source["next_due_at"], due)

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
