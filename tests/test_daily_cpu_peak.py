import unittest

from awqm.daily_cpu_peak import DailyCPUPeak, cpu_headroom_pp, project_daily_cpu


# UTC Dec 10 15:00 -> KST Dec 11 00:00
MIDNIGHT = 1796914800


class DailyCPUPeakTests(unittest.TestCase):
    def setUp(self):
        self.peak = DailyCPUPeak()

    def test_tracks_first_high_point_and_carries_sample_scope_not_midnight(self):
        self.assertIsNone(self.peak.snapshot(MIDNIGHT + 10))
        for elapsed, value in ((10, 0), (70, 72), (130, 72), (190, 61)):
            self.assertTrue(self.peak.record(value, MIDNIGHT+elapsed, MIDNIGHT+elapsed))
        self.assertEqual(self.peak.snapshot(MIDNIGHT+191), {
            "peak_percent": 72, "peak_at": MIDNIGHT+70,
            "first_observed_at": MIDNIGHT+10, "latest_observed_at": MIDNIGHT+190,
        })

    def test_kst_boundary_drops_prior_day_even_without_new_sample(self):
        self.assertTrue(self.peak.record(91, MIDNIGHT-1, MIDNIGHT-1))
        self.assertEqual(self.peak.snapshot(MIDNIGHT-1)["peak_percent"], 91)
        self.assertIsNone(self.peak.snapshot(MIDNIGHT))
        self.assertFalse(self.peak.record(96, MIDNIGHT-1, MIDNIGHT))
        self.assertTrue(self.peak.record(0, MIDNIGHT, MIDNIGHT))
        self.assertEqual(self.peak.snapshot(MIDNIGHT)["peak_percent"], 0)

    def test_bad_reading_does_not_erase_peak_or_admit_future_observations(self):
        self.assertTrue(self.peak.record(52.5, MIDNIGHT+15, MIDNIGHT+15))
        for invalid in (None, True, "80", float("nan"), float("inf"), -1, 101):
            self.assertFalse(self.peak.record(invalid, MIDNIGHT+16, MIDNIGHT+16))
        self.assertFalse(self.peak.record(81, MIDNIGHT+17, MIDNIGHT+16))
        self.assertFalse(self.peak.record(80, MIDNIGHT+15, MIDNIGHT+16))
        self.assertEqual(self.peak.snapshot(MIDNIGHT+16)["peak_percent"], 52.5)
        self.assertIsNone(self.peak.snapshot(MIDNIGHT+14))
        self.assertFalse(self.peak.record(99, MIDNIGHT+12, MIDNIGHT+12))
        self.assertIsNone(self.peak.snapshot(MIDNIGHT+12))

    def test_scope_is_instance_local_and_projection_is_detached(self):
        self.peak.record(90, MIDNIGHT+10, MIDNIGHT+10)
        other = DailyCPUPeak()
        other.record(32, MIDNIGHT+11, MIDNIGHT+11)
        snapshot = self.peak.snapshot(MIDNIGHT+15)
        snapshot["peak_percent"] = 999
        self.assertEqual(self.peak.snapshot(MIDNIGHT+15)["peak_percent"], 90)
        self.assertEqual(other.snapshot(MIDNIGHT+15)["peak_percent"], 32)

    def test_headroom_is_relative_to_fresh_current_value_not_peak(self):
        t = MIDNIGHT+10
        for value, delta in ((0, 70), (69.25, 0.75), (70, 0), (71.25, -1.25)):
            self.assertEqual(cpu_headroom_pp(value, t, t+90, max_age=90), delta)
        for value, stamp in ((85, t+91), (68, t-1), (None, t), (True, t), (50, None)):
            self.assertIsNone(cpu_headroom_pp(value, stamp, t+90, max_age=90))

    def test_headroom_does_not_treat_0_as_missing_or_round_true_boundary_to_zero(self):
        t = MIDNIGHT+10
        self.assertEqual(cpu_headroom_pp(69.99, t, t, max_age=90), 0.01)
        self.assertEqual(cpu_headroom_pp(70.01, t, t, max_age=90), -0.01)

    def test_projection_separates_daily_peak_from_current_and_strips_private_fields(self):
        t = MIDNIGHT+11
        peak = {"peak_at": t, "peak_percent": 78, "first_observed_at": t-10,
                "latest_observed_at": t+1, "private_key": "fixture"}
        expected = {"peak_at": t, "peak_percent": 78, "first_observed_at": t-10,
                    "latest_observed_at": t+1, "headroom_pp": 70, "current_at": t+1}
        self.assertEqual(project_daily_cpu(peak, (0, t+1), t+2, max_age=90), expected)
        for current in (None, (55, t), (55, t+2)):
            self.assertEqual(project_daily_cpu(peak, current, t+2, max_age=90),
                             {**expected, "headroom_pp": None, "current_at": None})
        self.assertIsNone(project_daily_cpu(peak, (0, t+1), MIDNIGHT+86400, max_age=90))
        self.assertIsNone(project_daily_cpu({**peak, "peak_at": t+4}, (0, t+1), t+2, max_age=90))



if __name__ == "__main__":
    unittest.main()
