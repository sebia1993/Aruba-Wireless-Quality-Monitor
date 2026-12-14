"""Synthetic inventory continuity for the AP Down display."""
import unittest

from awqm.ap_stability import APDownDuration
from test_ap_inventory_changes import A, B, evidence


def ap(mac, status="Down", model="AP-535"):
    return {"mac": mac, "status": status, "model": model}


class APDownDurationTests(unittest.TestCase):
    def test_elapsed_counts_only_measured_span_and_is_controller_local(self):
        first, second = APDownDuration(), APDownDuration()
        first.accept([ap(A, "Down 8d"), ap(B, "Up")], evidence(2), 60)
        first.accept([ap(A), ap(B)], evidence(2), 360)
        first.accept([ap(A), ap(B)], evidence(2), 660)
        second.accept([ap(A)], evidence(1), 660)
        self.assertEqual(first.snapshot(900), {A: 600, B: 300})
        self.assertEqual(second.snapshot(900), {A: 0})
        self.assertIsNone(first.snapshot(659))
        self.assertIsNone(first.snapshot(2461))

    def test_incomplete_ambiguous_absent_unknown_and_recovered_break_run(self):
        cases = (
            ([], evidence(0)), ([ap(A)], evidence(2)), ([ap(A), ap(A)], evidence(2)),
            ([ap(A, "Unreachable")], evidence(1)), ([ap(A, "Up")], evidence(1)),
            ([ap(A, model="AP-505")], evidence(1)), ([ap(A, "Downlink")], evidence(1)),
        )
        for rows, proof in cases:
            with self.subTest(rows=rows, proof=proof):
                t = APDownDuration()
                t.accept([ap(A)], evidence(1), 10)
                t.accept(rows, proof, 310)
                self.assertNotIn(A, t.snapshot(310) or {})
                t.accept([ap(A)], evidence(1), 610)
                self.assertEqual(t.snapshot(610), {A: 0})

    def test_failure_reset_and_large_gap_ignore_replay(self):
        t = APDownDuration()
        t.accept([ap(A)], evidence(1), 0)
        t.accept([ap(A)], evidence(1), 600)
        t.accept([ap(A, "Up")], evidence(1), 599)
        self.assertEqual(t.snapshot(601), {A: 600})
        t.reset()
        t.accept([ap(A)], evidence(1), 599)
        self.assertIsNone(t.snapshot(602))
        t.accept([ap(A)], evidence(1), 900)
        t.accept([ap(A)], evidence(1), 2701)
        self.assertEqual(t.snapshot(2701), {A: 0})

    def test_publication_uses_only_unique_safe_names_from_the_current_sample(self):
        t = APDownDuration()
        t.accept([dict(ap(A), name="AP-A"), dict(ap(B), name="AP-B")], evidence(2), 60)
        t.accept([dict(ap(A), name="AP-A"), dict(ap(B), name="AP-B")], evidence(2), 660)
        self.assertEqual(t.display_publication(700), ((("AP-A",600), ("AP-B",600)), 2460))
        self.assertIsNone(t.display_publication(2461))
        t.accept([dict(ap(A), name="same"), dict(ap(B), name="same")], evidence(2), 1260)
        self.assertIsNone(t.display_publication(1260))
        t.accept([dict(ap(A), name=A)], evidence(1), 1860)
        self.assertIsNone(t.display_publication(1860))
        t.reset()
        self.assertIsNone(t.display_publication(1861))

    def test_day_scale_duration_only_after_full_consecutive_samples(self):
        t = APDownDuration()
        for i in range(24 * 6 + 1):
            t.accept([ap(A)], evidence(1), i * 600)
        self.assertEqual(t.snapshot(86400), {A: 86400})
