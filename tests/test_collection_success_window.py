"""Count locally evidenced attempts, without data from skipped collection."""
import unittest

from awqm.collection_success import CollectionSuccessWindow


class CollectionSuccessWindowTests(unittest.TestCase):
    def test_terminal_attempts_only_and_exact_monotonic_expiry(self):
        window = CollectionSuccessWindow()
        self.assertIsNone(window.snapshot(1))
        for status in ("cpu_protection", "budget_deferred", "not_run", "withheld"):
            window.record(10, status)
        self.assertIsNone(window.snapshot(10))
        window.record(10, "parsed")
        window.record(12, "partial")
        window.record(13, "transport_error")
        self.assertEqual(window.snapshot(15), {"successes": 1, "attempts": 3, "window_seconds": 3600})
        self.assertEqual(window.snapshot(3610), {"successes": 0, "attempts": 2, "window_seconds": 3600})
        self.assertIsNone(window.snapshot(3613))

    def test_saturation_withholds_incomplete_percentage_until_it_ages_out(self):
        window = CollectionSuccessWindow(capacity=2)
        for at in (1, 2, 3):
            window.record(at, "success")
        self.assertIsNone(window.snapshot(3500))
        self.assertEqual(window.snapshot(3601), {"successes": 2, "attempts": 2, "window_seconds": 3600})


class CollectionTimelineTests(unittest.TestCase):
    def test_twenty_bins_preserve_boundaries_gaps_and_worst_observation(self):
        window = CollectionSuccessWindow()
        for at, status, delayed in (
            (100, "success", False),   # Outside (100, 3700].
            (280, "parsed", False),   # Right boundary of oldest bin.
            (281, "success", True),   # Left edge of next bin.
            (3520, "partial", False), # Right boundary of penultimate bin.
            (3521, "success", True),
            (3600, "transport_error", False),
            (3700, "success", False),
        ):
            window.record(at, status, delayed=delayed)
        bins = window.timeline(3700)
        self.assertEqual(len(bins), 20)
        self.assertEqual(bins[:2], ["success", "delayed"])
        self.assertEqual(bins[2:18], ["unknown"] * 16)
        self.assertEqual(bins[-2:], ["failed", "failed"])
        self.assertEqual(window.snapshot(3700), {"successes": 4, "attempts": 6, "window_seconds": 3600})

    def test_skips_maintenance_off_and_nonterminal_results(self):
        window = CollectionSuccessWindow()
        window.record(20, "transport_error", planned_maintenance=True, delayed=True)
        for status in ("cpu_protection", "budget_deferred", "not_run", "withheld"):
            window.record(30, status, delayed=True)
        self.assertIsNone(window.timeline(100))

    def test_saturation_and_backwards_clock_never_claim_complete_bins(self):
        window = CollectionSuccessWindow(capacity=2)
        for stamp in (1, 2, 3):
            window.record(stamp, "parsed")
        self.assertIsNone(window.timeline(2))
        self.assertIsNone(window.timeline(3600))
        self.assertEqual(window.timeline(3601), ["success"] + ["unknown"] * 19)
        self.assertIsNone(window.timeline(3603))
        self.assertIsNone(window.timeline(float("nan")))

    def test_measured_delay_requires_two_successes_above_existing_threshold(self):
        from awqm.collection_success import CommandDelayTracker

        for status in ("parsed", "success"):
            tracker = CommandDelayTracker()
            def sampled(ms):
                return tracker.record("test", {"status": status, "diagnostics": {"elapsed_ms": ms}})
            for _ in range(5):
                self.assertFalse(sampled(100))
            self.assertFalse(sampled(5100))
            self.assertTrue(sampled(5200))
            self.assertFalse(tracker.record("test", {"status": "transport_error"}))
            self.assertFalse(sampled(5400))
