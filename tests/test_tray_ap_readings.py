import unittest

from awqm.observations_view import _ap_operator_reading


def radio(id, band, channel, clients, util, interference, **overrides):
    return dict(id=id, band=band, channel=channel, clients=clients,
                utilization=util, interference=interference,
                display_fresh=True, observation_status="observed",
                observed_at=100, controller="lab", **overrides)


class TrayAPReadings(unittest.TestCase):
    def test_filtered_radio_pairs_keep_ap_total(self):
        rows = [radio("b", "5GHz", 149, 20, 10, 30),
                radio("a", "5GHz", 36, 5, 80, 2),
                radio("c", "2.4GHz", 6, 0, 0, None)]
        ap = {"_radios": rows, "controller": "lab", "identity_verified": True}
        reading = _ap_operator_reading(ap, "5GHz")
        self.assertEqual(reading["total_clients"], 25)
        self.assertEqual(reading["concurrent_clients"], 20)
        self.assertEqual([(r["channel"], r["utilization"], r["interference"])
                          for r in reading["band_readings"]], [(36, 80, 2), (149, 10, 30)])
        reading = _ap_operator_reading(ap, "", radio_channel=6)
        self.assertEqual(reading["total_clients"], 25)
        self.assertEqual(reading["band_readings"][0]["utilization"], 0)
        self.assertIsNone(reading["band_readings"][0]["interference"])

    def test_partial_and_owner_or_round_conflict_are_not_totals(self):
        rows = [radio("a", "2.4GHz", 6, 20, 0, 0), radio("b", "5GHz", 36, None, 0, 0)]
        ap = {"_radios": rows, "controller": "lab", "identity_verified": True}
        result = _ap_operator_reading(ap, "")
        self.assertIsNone(result["total_clients"])
        self.assertEqual(result["partial_clients"], 20)
        rows[1].update(clients=5, observed_at=99)
        self.assertEqual(_ap_operator_reading(ap, "")["client_total"]["state"], "withheld")
        rows[1].update(clients=5, observed_at=100, controller="other")
        self.assertEqual(_ap_operator_reading(ap, "")["client_total"]["state"], "withheld")

    def test_unidentified_radio_does_not_create_a_total_or_an_unkeyed_line(self):
        known = radio("a", "5GHz", 36, 5, 21, 2)
        for invalid in (None, "", ["unhashable"]):
            with self.subTest(invalid=invalid):
                unknown = radio(invalid, "2.4GHz", 6, 20, 50, 3)
                result = _ap_operator_reading(
                    {"_radios": [known, unknown], "controller": "lab", "identity_verified": True}, ""
                )
                self.assertEqual([r["id"] for r in result["band_readings"]], ["a"])
                self.assertIsNone(result["total_clients"])
                self.assertEqual(result["client_total"]["reason"], "unconfirmed_radio_identity")

    def test_same_total_retains_different_scoped_peak_radio_evidence(self):
        ap = {"controller": "lab", "identity_verified": True}
        for low, high in ((30, 35), (5, 60)):
            ap["_radios"] = [radio("a", "2.4GHz", 6, low, 20, 1),
                             radio("b", "5GHz", 36, high, 33, 2)]
            whole = _ap_operator_reading(ap, "")
            self.assertEqual(whole["total_clients"], 65)
            self.assertEqual(whole["client_reference"]["clients"], high)
            self.assertEqual(whole["client_peak_radio"], {"band": "5GHz", "channel": 36})
            narrow = _ap_operator_reading(ap, "2.4GHz")
            self.assertEqual(narrow["total_clients"], 65)
            self.assertEqual(narrow["client_reference"]["clients"], low)
            self.assertEqual(narrow["client_peak_radio"], {"band": "2.4GHz", "channel": 6})
