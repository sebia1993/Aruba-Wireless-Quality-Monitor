import unittest

from awqm.observations_view import _ap_operator_reading
from awqm.radio_attention import evaluate_radio_observation_attention


def radio(band, util, interference, noise, *, fresh=True):
    row = dict(band=band, channel=36 if band == "5GHz" else 6,
               utilization=util, interference=interference, noise=noise,
               display_fresh=fresh, observed_at=100)
    row["observation_attention"] = evaluate_radio_observation_attention(row, eligible=fresh)
    return row


def grade(*rows, band=""):
    return _ap_operator_reading({"_radios": rows}, band)["rf_grade"]


class ApOperatorRfGradeTests(unittest.TestCase):
    def test_band_filter_and_existing_threshold_limits(self):
        a = radio("5GHz", 49, 9, -90)
        b = radio("2.4GHz", 75, 9, -80)
        self.assertEqual(grade(a, b, band="5GHz")["status"], "normal_reference")
        self.assertEqual(grade(a, b)["status"], "danger")
        self.assertEqual(grade(a, b)["reasons"], ["사용률 75% (>=75%)", "NF -80dBm (>-90dBm)"])

    def test_distinguish_absent_from_incomplete_measurements(self):
        missing = radio("5GHz", None, None, None)
        partial = radio("2.4GHz", 20, None, None)
        risk = radio("5GHz", None, 90, None)
        self.assertFalse(grade(missing)["has_metrics"])
        self.assertTrue(grade(missing, partial)["has_metrics"])
        self.assertFalse(grade(missing, partial)["complete"])
        self.assertEqual(grade(missing, risk)["status"], "danger")
        self.assertTrue(grade(risk)["has_metrics"])
        self.assertFalse(grade(risk)["complete"])

    def test_no_healthy_badge_for_stale_or_missing_metrics(self):
        valid = radio("5GHz", 40, 0, -100)
        stale = radio("5GHz", 90, 70, -60, fresh=False)
        partial = radio("5GHz", 40, 0, None)
        for inputs in ((valid, stale), (valid, partial), (stale,), ()):
            result = grade(*inputs)
            self.assertEqual(result["status"], "unknown")
            self.assertEqual(result["reasons"], [])
            self.assertFalse(result["complete"])
        self.assertEqual(grade(valid)["status"], "normal_reference")

    def test_confirmed_threshold_wins_with_partial_and_no_stale_triggers(self):
        a = radio("5GHz", 50, None, -100)
        b = radio("5GHz", 68, None, -100)
        c = radio("5GHz", 100, 100, -20, fresh=False)
        result = grade(a, b, c)
        self.assertEqual(result["status"], "watch")
        self.assertEqual(result["reasons"], ["사용률 68% (>=50%)"])
        self.assertFalse(result["complete"])
