"""Synthetic journals test the decision logic only. They are not soak evidence."""
from copy import deepcopy
import unittest

from tools.short_soak_acceptance import evaluate


class ShortSoakTests(unittest.TestCase):
    def setUp(self):
        self.plan = dict(sha="a"*40, seconds_requested=14400, interval=60, browser_contexts=2)
        self.rows = []
        for i, phase in enumerate(["initial cache", "warmed cache"] + ["steady"]*240):
            session = dict(errors={}, oldest_seconds=0, outstanding=0, live_dom=500, nodes=1000,
                           jsEventListeners=120, intervals=2, timeouts=0, heap_bytes=1000000)
            self.rows.append(dict(phase=phase, at=1000+i*60, age_oldest=5, radios=4000,
                                  sessions=[session, dict(session)], queue=dict(pending_writes=0, pending_api=0,
                                  waiting_for_capacity=0, pending_sessions=0), synthetic_wire=dict(commands=8+i*4),
                                  collector=dict(peak=dict(poll=2, cli=1), started=dict(poll=i+1, cli=4*i+4),
                                                 poll_limit=4, actual_device_commands=0)))
        db = dict(quick_check="ok", pending=0, radios=4000, oldest=15000, newest=15400)
        self.raw = dict(self.plan, dirty=False, synthetic=True, smoke_only=True, elapsed_seconds=14403,
                        physical_aps=2000, radios=4000, field_verified=False, database_before=dict(db),
                        cycles=240, continuity=True, growth_within_bounds=True, max_sample_gap=65,
                        poll_interval_seconds=60, disk_guard_stop_and_recovery=True, database_at_shutdown=db,
                        restart=dict(db,oldest=15401,newest=15403), cold=self.rows[0], warm=self.rows[1],
                        last=self.rows[-1], operations={k:dict(actions=484, actual_device_commands=0)
                        for k in ("observe","search","diagnose")})
        self.raw["pass"] = False

    def accepted(self, **kwargs):
        return evaluate(self.plan, self.raw, self.rows, **kwargs)["short_soak_accepted"]

    def test_short_is_independent_and_keeps_original_day_result(self):
        previous = deepcopy(self.raw)
        self.assertTrue(self.accepted(exit_code=0, same_source=True))
        self.assertEqual(self.raw, previous)
        self.assertFalse(self.accepted(exit_code=1, same_source=True))
        self.assertFalse(self.accepted(exit_code=0, same_source=False))

    def test_fail_closed_on_changed_settings_missing_samples_and_discontinuity(self):
        for key, value in (("sha", "b"*40), ("seconds_requested", 120), ("dirty", True),
                           ("cycles", 239), ("elapsed_seconds", 14399), ("continuity", False),
                           ("growth_within_bounds", False), ("disk_guard_stop_and_recovery", False)):
            with self.subTest(key=key):
                original, self.raw[key] = self.raw[key], value
                self.assertFalse(self.accepted(exit_code=0, same_source=True))
                self.raw[key] = original
        self.rows.pop(10)
        self.assertFalse(self.accepted(exit_code=0, same_source=True))

    def test_recheck_raw_counts_and_resource_limits(self):
        for field, value in (("errors", {"api":1}), ("oldest_seconds", 11),
                             ("jsEventListeners", 141), ("live_dom", 601), ("nodes", 1251),
                             ("timeouts", 4), ("intervals", 3), ("heap_bytes", 1000001+5*2**20)):
            with self.subTest(field=field):
                session = self.rows[-1]["sessions"][1]
                previous, session[field] = session[field], value
                self.assertFalse(self.accepted(exit_code=0, same_source=True))
                session[field] = previous
        self.rows[10]["collector"]["actual_device_commands"] = 1
        self.assertFalse(self.accepted(exit_code=0, same_source=True))

    def test_reject_clock_gaps_stalled_counters_queue_overflow_and_initial_db_failure(self):
        for field in ("compressed", "stalled", "reset", "gap", "queue", "database"):
            with self.subTest(field=field):
                raw, rows = deepcopy((self.raw, self.rows))
                if field == "compressed":
                    for i, row in enumerate(rows):
                        row["at"] = 1000+i
                if field == "stalled":
                    for row in rows[2:-1]:
                        row["collector"] = rows[1]["collector"]
                if field == "reset":
                    rows[20]["collector"]["started"]["cli"] = 0
                if field == "gap":
                    rows[20]["at"] += 29
                if field == "queue":
                    rows[20]["queue"]["waiting_for_capacity"] = 10000
                if field == "database":
                    raw["database_before"]["pending"] = 30
                result = evaluate(self.plan, raw, rows, exit_code=0, same_source=True)
                self.assertFalse(result["short_soak_accepted"])
