import unittest

from awqm.ap_loss_impact import APPreLossCounts, LossImpact

A = "02:00:00:00:00:01"
B = "02:00:00:00:00:02"
C = "02:00:00:00:00:03"
SCOPE = ("WLC-1", "verified epoch")


class APPreLossCountsTests(unittest.TestCase):
    def setUp(self):
        self.history = APPreLossCounts()

    def test_exact_group_uses_one_coherent_pre_loss_batch_and_distinct_victims(self):
        self.assertTrue(self.history.record({A: 20, B: 0, C: 27}, 200, SCOPE))
        self.assertEqual(self.history.estimate((A, B, C, A), 260, SCOPE),
                         LossImpact(47, 3, 3, 200, 260))
        self.assertEqual(self.history.estimate((B,), 260, SCOPE),
                         LossImpact(0, 1, 1, 200, 260))

    def test_single_batch_does_not_blend_partial_rollover_or_publish_partial_total(self):
        self.history.record({A: 20, B: 21}, 200, SCOPE)
        self.history.record({A: 30, C: 0}, 500, SCOPE)
        self.assertEqual(self.history.estimate((A, B), 600, SCOPE),
                         LossImpact(None, 1, 2, 500, 600))
        self.assertEqual(self.history.estimate((B,), 600, SCOPE),
                         LossImpact(None, 0, 1, None, 600))

    def test_never_uses_same_time_post_event_stale_or_other_wlc_epoch(self):
        self.history.record({A: 20}, 100, SCOPE)
        for event, scope in ((100, SCOPE), (99, SCOPE), (701, SCOPE),
                             (130, ("WLC-2", SCOPE[1])), (130, (SCOPE[0], "next epoch"))):
            with self.subTest(event=event, scope=scope):
                self.assertEqual(self.history.estimate((A,), event, scope),
                                 LossImpact(None, 0, 1, None, event))
        self.assertEqual(self.history.estimate((A,), 700, SCOPE), LossImpact(20, 1, 1, 100, 700))

    def test_frozen_inventory_baseline_never_changes_after_new_association(self):
        self.history.record({A: 20, B: 0}, 100, SCOPE)
        self.assertIsNone(self.history.freeze(100, SCOPE))
        self.assertIsNone(self.history.freeze(701, SCOPE))
        self.assertIsNone(self.history.freeze(120, ("different WLC",)))
        capture = self.history.freeze(120, SCOPE)
        self.history.record({A: 99, C: 30}, 130, SCOPE)
        self.assertEqual(capture.estimate((A, B)), LossImpact(20, 2, 2, 100, 120))
        self.assertEqual(capture.estimate((A, C)), LossImpact(None, 1, 2, 100, 120))
        self.assertIsNone(capture.estimate(("not a wired identity",)))

    def test_invalid_or_replayed_batch_cannot_supply_counts(self):
        self.history.record({A: 20}, 100, SCOPE)
        self.assertFalse(self.history.record({A: 4000}, 99, SCOPE))
        self.assertEqual(self.history.estimate((A,), 130, SCOPE).clients, 20)
        self.assertFalse(self.history.record({A: 999}, 100, SCOPE))
        self.assertEqual(self.history.estimate((A,), 130, SCOPE).clients, 20)
        self.assertFalse(self.history.record({A: 40_000, B: 40_000}, 140, SCOPE))
        self.assertIsNone(self.history.estimate((A,), 160, SCOPE).clients)
        for value in (None, True, -1, 50001, 17.5):
            self.assertFalse(self.history.record({A: value}, 181, SCOPE))
        self.assertIsNone(self.history.estimate(("not a wired identity",), 600, SCOPE))

    def test_source_mapping_is_detached_reset_keeps_replay_barrier(self):
        counts = {A: 2}
        self.history.record(counts, 100, SCOPE)
        counts[A] = 600
        self.assertEqual(self.history.estimate((A,), 120, SCOPE).clients, 2)
        self.history.reset()
        self.assertFalse(self.history.record(counts, 99, SCOPE))
        self.assertIsNone(self.history.estimate((A,), 120, SCOPE).clients)
        self.assertTrue(self.history.record(counts, 132, SCOPE))
        self.assertEqual(self.history.estimate((A,), 150, SCOPE).clients, 600)


if __name__ == "__main__":
    unittest.main()
