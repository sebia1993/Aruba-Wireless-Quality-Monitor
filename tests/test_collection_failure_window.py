import unittest

from awqm.collection_success import CollectionFailureWindow


class FailureWindowTests(unittest.TestCase):
    def test_top_three_of_actual_failures_and_no_slow_success(self):
        w = CollectionFailureWindow()
        self.assertIsNone(w.snapshot(0))
        for i, item in enumerate((
            ("parsed", "CLI_DELAY_EARLY_WARNING"), ("budget_deferred", None),
            ("cpu_protection", None), ("withheld", None), ("transport_error", "ShellPromptTimeout"),
            ("transport_error", "TimeoutError"), ("parse_error", None), ("partial", None),
            ("transport_error", "SocketException"), ("permission_denied", None),
            ("unsupported", None), ("transport_error", "ShellPromptTimeout"),
        )):
            w.record(i, *item)
        observed = w.snapshot(12)
        self.assertEqual(observed["observed_since_seconds"], 12)
        self.assertEqual(observed["total"], 8)
        self.assertEqual(observed["top"], [
            {"category": "timeout", "count": 3}, {"category": "parse", "count": 2},
            {"category": "transport", "count": 1},
        ])
        self.assertNotIn("SocketException", str(observed))

    def test_exact_expiry_first_attempt_and_future(self):
        w = CollectionFailureWindow()
        w.record(10, "parse_error")
        w.record(20, "transport_error")
        w.record(19, "parse_error")
        self.assertIsNone(w.snapshot(19))
        actual = w.snapshot(86410)
        self.assertEqual(actual["observed_since_seconds"], 86400)
        self.assertEqual(actual["top"], [{"category": "transport", "count": 1}])
        self.assertIsNone(w.snapshot(86420))  # no in-window attempt is not a verified zero
        w.record(86420, "success")
        self.assertEqual(w.snapshot(86420)["total"], 0)

    def test_capacity_exposes_no_truncated_top(self):
        w = CollectionFailureWindow(capacity=2)
        for i in range(3):
            w.record(i, "parse_error")
        self.assertIsNone(w.snapshot(3))
        self.assertEqual(w.snapshot(86400)["total"], 2)

    def test_non_attempt_does_not_open_window(self):
        w = CollectionFailureWindow()
        for stamp, state in ((0, "not_run"), (1, "budget_deferred"), (2, "cpu_protection"), (3, "withheld"),
                             (4, "canceled"), (5, "disabled"), (-1, "success"), (float("inf"), "parsed")):
            w.record(stamp, state)
        self.assertIsNone(w.snapshot(10))
