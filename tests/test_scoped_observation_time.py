"""A newer sample from another band never dates a scoped AP measurement."""
import unittest
from awqm.observations_view import _ap_operator_reading


class ScopedObservationTimeTest(unittest.TestCase):
    def test_requires_complete_valid_scope_not_newest_cross_band_sample(self):
        one = {"band": "5GHz", "display_fresh": True, "observed_at": 100}
        two = {**one, "observed_at": 90}
        newer = {"band": "2.4GHz", "display_fresh": True, "observed_at": 107}
        ap = {"_radios": [one, two, newer]}
        self.assertEqual(_ap_operator_reading(ap, "5GHz")["oldest_observed_at"], 90)
        self.assertEqual(_ap_operator_reading(ap, "2.4GHz")["oldest_observed_at"], 107)
        self.assertIsNone(_ap_operator_reading(ap, "6GHz")["oldest_observed_at"])
        two["observed_at"] = None
        self.assertIsNone(_ap_operator_reading(ap, "5GHz")["oldest_observed_at"])
        two["observed_at"] = True
        self.assertIsNone(_ap_operator_reading(ap, "5GHz")["oldest_observed_at"])
