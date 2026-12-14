from datetime import datetime, timezone
from unittest import TestCase

from awqm.daily_collection import DailyCollection


START = int(datetime(2026, 12, 13, 14, 59, 57, tzinfo=timezone.utc).timestamp())
CPU, AP = "show cpuload", "show ap radio-summary"


class DailyCollectionTests(TestCase):
    def test_count_and_average_denominators_are_distinct(self):
        rollup = DailyCollection([CPU, AP])
        for cmd, status, elapsed in (
            (CPU, "success", 100), (CPU, "parsed", 300), (AP, "success", 0),
            (AP, "transport_error", 8900), (AP, "parsed", None), (AP, "permission_denied", 50),
        ):
            self.assertTrue(rollup.record(START, cmd, status, elapsed))
        for cmd, status, elapsed in (
            ("unrecognized", "success", 123), (CPU, "withheld", 2000),
            (CPU, "budget_deferred", 2000), (CPU, "cpu_protection", 1800),
        ):
            self.assertFalse(rollup.record(START, cmd, status, elapsed))
        result = rollup.snapshot(START)
        self.assertEqual((result["attempts"], result["timed"], result["average_ms"]), (6, 3, 133.3))
        self.assertEqual(result["commands"], [
            {"command": CPU, "attempts": 2, "timed": 2, "average_ms": 200.0},
            {"command": AP, "attempts": 4, "timed": 1, "average_ms": 0.0},
        ])
        result["commands"][0]["timed"] = -1
        self.assertEqual(rollup.snapshot(START)["commands"][0]["timed"], 2)

    def test_rolls_at_kst_midnight_without_claiming_prior_uptime(self):
        rollup = DailyCollection([CPU])
        self.assertIsNone(rollup.snapshot(START))
        self.assertTrue(rollup.record(START, CPU, "success", 100))
        self.assertEqual(rollup.snapshot(START + 2)["first_at"], START)
        self.assertIsNone(rollup.snapshot(START + 3))
        self.assertTrue(rollup.record(START + 3, CPU, "parse_error", 100))
        self.assertFalse(rollup.record(START, CPU, "success", 100))
        self.assertIsNone(rollup.snapshot(START + 2))
        day = rollup.snapshot(START + 3)
        self.assertEqual((day["attempts"], day["timed"], day["day_start_at"]), (1, 0, START + 3))
        self.assertIsNone(day["average_ms"])

    def test_seven_kst_days_keep_unknown_zero_and_success_timing_separate(self):
        day=START+3
        rollup=DailyCollection([CPU,AP])
        self.assertTrue(rollup.record(day-7*86400+9,CPU,"success",44))
        self.assertTrue(rollup.record(day-86400,CPU,"transport_error",8000))
        for status,elapsed in (("success",0),("parsed",300),("parsed",None),("parse_error",200)):
            self.assertTrue(rollup.record(day+5,AP,status,elapsed))
        self.assertFalse(rollup.record(day+6,CPU,"withheld",100))
        trend=rollup.weekly_snapshot(day+6)
        self.assertEqual(len(trend["days"]),7)
        self.assertEqual([row["day_start_at"] for row in trend["days"]],list(range(day-6*86400,day+1,86400)))
        self.assertIsNone(trend["days"][0]["attempts"])
        self.assertIsNone(trend["days"][0]["success_percent"])
        failed=trend["days"][-2]
        self.assertEqual((failed["attempts"],failed["success"],failed["success_percent"]),(1,0,0))
        self.assertIsNone(failed["average_ms"])
        today=trend["days"][-1]
        self.assertEqual((today["attempts"],today["success"],today["timed"],today["average_ms"]),(4,3,2,150))
        self.assertEqual(today["success_percent"],75)
        self.assertEqual(today["first_at"],day+5)
        self.assertIsNone(rollup.weekly_snapshot(day+4))
        self.assertTrue(rollup.record(day+8*86400,CPU,"success",180))
        self.assertEqual(sum(row["attempts"] is not None for row in rollup.weekly_snapshot(day+8*86400)["days"]),1)

    def test_strict_inputs_and_constant_command_cardinality(self):
        for invalid in ([], [CPU, CPU], ["   "], ["show x\n" + "a"*145]):
            with self.assertRaises(ValueError):
                DailyCollection(invalid)
        rollup = DailyCollection([CPU])
        self.assertFalse(rollup.record(True, CPU, "success", 10))
        self.assertFalse(rollup.record(START, {}, "success", 10))
        self.assertFalse(rollup.record(START, CPU, {}, 10))
        for elapsed in (True, -1, 1.5, float("inf"), "990", 600001):
            self.assertTrue(rollup.record(START, CPU, "success", elapsed))
        self.assertEqual(rollup.snapshot(START)["attempts"], 6)
        self.assertIsNone(rollup.snapshot(START)["average_ms"])
