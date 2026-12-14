"""Explicit analytical reads are bounded, detached, and isolated by scope."""
import unittest
from threading import Event, Thread

from awqm.long_history_cache import HistoryAnalysisBusy, LongHistoryCache, comparison_window


class LongHistoryCacheTests(unittest.TestCase):
    def setUp(self):
        self.now = 100.0
        self.cache = LongHistoryCache(clock=lambda:self.now, max_entries=2, max_bytes=128)
        self.calls = []

    def load(self, key):
        self.calls.append(key)
        return {"rows":[len(self.calls)]}

    def read(self, key):
        return self.cache.read(key, lambda:self.load(key))

    def test_ttl_and_key_and_copies(self):
        a=("radio-delta","role-operator","opaque-one",1234)
        b=("radio-delta","role-admin","opaque-one",1234)
        first=self.read(a)
        first["rows"][0]=999
        self.now=399.999
        self.assertEqual(self.read(a),{"rows":[1]})
        self.assertEqual(self.read(b),{"rows":[2]})
        self.now=400
        self.assertEqual(self.read(a),{"rows":[3]})
        self.assertEqual(len(self.calls),3)

    def test_eviction_and_size_limit_do_not_retain_unbounded_results(self):
        self.read(("a",))
        self.read(("b",))
        self.read(("a",))
        self.read(("c",))
        self.read(("b",))
        self.assertEqual(self.calls,[("a",),("b",),("c",),("b",)])
        bad={"rows":["x"*170]}
        with self.assertRaises(ValueError):
            self.cache.read(("oversized",),lambda:bad)
        self.assertEqual(self.read(("oversized",))["rows"],[5])

    def test_no_wait_for_duplicate_or_other_misses_clear_discards_results(self):
        started, finish=Event(),Event()
        results=[]
        self.read(("hot",))
        def work():
            started.set()
            if not finish.wait(3):
                raise RuntimeError("test loader did not finish")
            return {"rows":[99]}
        def run():
            try:
                self.cache.read(("cold",),work)
            except Exception as exc:
                results.append(exc)
        t=Thread(target=run)
        t.start()
        try:
            self.assertTrue(started.wait(2))
            self.assertEqual(self.read(("hot",)),{"rows":[1]})
            for key in (("cold",),("other-miss",)):
                with self.assertRaises(HistoryAnalysisBusy):
                    self.read(key)
            self.cache.clear()
        finally:
            finish.set()
            t.join(3)
        self.assertFalse(t.is_alive())
        self.assertEqual(len(results),1)
        self.assertIsInstance(results[0],HistoryAnalysisBusy)
        self.assertEqual(self.read(("cold",))["rows"],[2])

    def test_error_not_cached_monotonic_rollback_expires(self):
        key=("a",)
        self.assertEqual(self.read(key)["rows"],[1])
        self.now-=1
        self.assertEqual(self.read(key)["rows"],[2])
        with self.assertRaises(ValueError):
            self.cache.read(("failed",),lambda:{"x":float("nan")})
        self.assertEqual(self.read(("failed",))["rows"],[3])


class ComparisonWindowTests(unittest.TestCase):
    def test_daily_and_previous_weekday_use_fixed_kst(self):
        monday=1797178800  # 2026-12-14 01:20 KST
        day=86400
        for when, ordinary, weekday in (
            (monday,monday-day,monday-3*day),
            (monday+day,monday,monday),
            (monday-2*day,monday-3*day,monday-3*day),
            (monday-day,monday-2*day,monday-3*day),
        ):
            self.assertEqual(comparison_window(when,previous_weekday=False),(ordinary-900,ordinary,ordinary+901))
            self.assertEqual(comparison_window(when,previous_weekday=True),(weekday-900,weekday,weekday+901))
        for bad in (True,0,-1,"1797178800",10**12):
            with self.assertRaises(ValueError):
                comparison_window(bad,previous_weekday=True)
