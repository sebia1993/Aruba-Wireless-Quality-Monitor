import unittest

from awqm.ap_stability import APIdleDuration


class APIdleDurationTests(unittest.TestCase):
    mac = "00:11:22:33:44:55"
    scope = ("synthetic-ap", "192.0.2.10", ((0, "5 GHz"),))
    zero = {mac: (scope, 0)}

    def test_threshold_only_on_fresh_observed_sample_without_wall_clock_extrapolation(self):
        tracker = APIdleDuration()
        for t in range(0, 86_400, 300):
            tracker.record(self.zero, t)
        self.assertEqual(tracker.publication(86_400), ())
        tracker.record(self.zero, 86_400)
        self.assertEqual(tracker.publication(86_400), (("synthetic-ap", 86_400),))
        self.assertEqual(tracker.publication(86_761), ())

    def test_failed_missing_positive_changed_scope_or_gap_breaks_continuity(self):
        interventions = (
            lambda w: w.reset(),
            lambda w: w.record({}, 86_100),
            lambda w: w.record({self.mac: (self.scope, 1)}, 86_100),
            lambda w: w.record({self.mac: (("synthetic-ap", "192.0.2.11", self.scope[2]), 0)}, 86_100),
            lambda w: None,  # 600 second observation gap
        )
        for change in interventions:
            with self.subTest(change=change):
                tracker = APIdleDuration()
                for t in range(0, 86_100, 300):
                    tracker.record(self.zero, t)
                change(tracker)
                tracker.record(self.zero, 86_400)
                self.assertEqual(tracker.publication(86_400), ())

    def test_intermediate_source_contradiction_removes_only_that_ap(self):
        tracker = APIdleDuration()
        second = "00:11:22:33:44:66"
        second_scope = ("other-ap", "192.0.2.12", self.scope[2])
        both = {**self.zero, second: (second_scope, 0)}
        for t in range(0, 86_401, 300):
            tracker.record(both, t)
        tracker.retain_confirmable({second: (second_scope, 0)})
        self.assertEqual(tracker.publication(86_401), (("other-ap", 86_400),))
        tracker.record(both, 86_700)
        self.assertEqual(tracker.publication(86_700), (("other-ap", 86_700),))

    def test_reset_discards_evidence_and_old_samples_cannot_reappear(self):
        tracker = APIdleDuration()
        for t in range(0, 86_401, 300):
            tracker.record(self.zero, t)
        tracker.reset()
        tracker.record(self.zero, 86_100)
        tracker.record(self.zero, float("nan"))
        self.assertEqual(tracker.publication(86_400), ())
        tracker.record(self.zero, 86_700)
        self.assertEqual(tracker.publication(86_700), ())

    def test_ambiguous_or_mac_shaped_display_name_is_not_exposed(self):
        tracker = APIdleDuration()
        a = ("00-11-22-33-44-55", *self.scope[1:])
        rows = {self.mac: (self.scope, 0),
                "00:11:22:33:44:66": (self.scope, 1),
                "00:11:22:33:44:77": (a, 0)}
        for t in range(0, 86_401, 300):
            tracker.record(rows, t)
        self.assertEqual(tracker.publication(86_400), ())
