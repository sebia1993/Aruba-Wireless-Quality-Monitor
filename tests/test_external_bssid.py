"""Synthetic, AP-scoped monitor observations. No equipment or local RF data required."""
import unittest

from awqm.external_bssid import rank_external_candidates
from awqm.monitor_ap_list import monitor_ap_list
from test_monitor_ap_list import AP, ROW, fixture


def observe(number, radio="5GHz/36/20MHz/HE", kind="interfering", ticks="0/0", snr=22):
    columns = ROW.split()
    columns[0] = f"02:00:00:00:00:{number:02x}"
    columns[2], columns[4], columns[7], columns[11] = radio, kind, ticks, str(snr)
    return columns


def rank(*observations, **options):
    rows = monitor_ap_list(fixture([" ".join(row) for row in observations]), AP)["rows"]
    return rank_external_candidates(rows, **({"band": "5 GHz", "channel": 36, "width": 20} | options))


class ExternalBssidTests(unittest.TestCase):
    def test_current_then_uncertain_and_same_primary_before_overlap(self):
        result = rank(observe(1, snr=15), observe(2, "5GHz/44E/80MHz/HE", snr=40),
                      observe(3, kind="suspected-rogue", ticks="2/11", snr=60),
                      observe(4, kind="neighbor", snr=29), observe(5, "5GHz/48/20MHz/HE", snr=70))
        hits = result["candidates"]
        self.assertEqual([h["bssid"][-2:] for h in hits], ["04", "01", "02", "03"])
        self.assertEqual(hits[2]["relationship"], "overlapping")
        self.assertEqual(hits[2]["overlap_mhz"], 20)
        self.assertEqual((hits[-1]["idle_ticks"], hits[-1]["freshness"]), (11, "last_seen_uncertain"))
        self.assertFalse(result["interference_cause_verified"])
        self.assertEqual(result["summary"]["disjoint"], 1)

    def test_exclusions_do_not_rely_on_essid_or_snr(self):
        alias = observe(1)
        alias[0] += "(*)"
        result = rank(alias, observe(2, kind="valid"), observe(3), observe(4, kind="unknown"),
                      observe(5, snr=0), observe(6, kind="neighbor"), observe(7, kind="valid-sta"),
                      managed_bssids=["0200.0000.0003"])
        self.assertEqual([h["bssid"][-2:] for h in result["candidates"]], ["06"])
        self.assertEqual([result["summary"][key] for key in ("managed", "non_transmitted",
                                                             "unknown_class", "no_current_snr")],
                         [3, 1, 1, 1])

    def test_band_and_24ghz_nominal_overlap(self):
        result = rank(observe(1, "6GHz/1/20MHz/HE"), observe(2, "2.4GHz/3/20MHz/HE"),
                      observe(3, "2.4GHz/6/20MHz/HE"), band="dot11g", channel=1)
        self.assertEqual(result["summary"]["off_band"], 1)
        self.assertEqual(result["summary"]["disjoint"], 1)
        self.assertEqual(result["candidates"][0]["overlap_mhz"], 10)
        rows = [observe(4, "2.4GHz/1/20MHz/HE"), observe(5, "2.4GHz/11/20MHz/HE")]
        plus = rank(*rows, band="2.4g", channel=6, width=40, secondary="+")
        minus = rank(*rows, band="2g", channel=6, width="40MHz", secondary=2)
        unknown = rank(*rows, band="2.4", channel=6, width=40)
        self.assertEqual([h["channel"] for h in plus["candidates"]], [11])
        self.assertEqual([h["channel"] for h in minus["candidates"]], [1])
        self.assertEqual(unknown["summary"]["unknown_geometry"], 2)

    def test_6ghz_channelization_and_5ghz_grid_break(self):
        six = rank(observe(1, "6GHz/13/20MHz/HE"), observe(2, "6GHz/17/20MHz/HE"),
                   observe(3, "2.4GHz/1/20MHz/HE"), band="6g", channel="1E", width=80)
        self.assertEqual([h["channel"] for h in six["candidates"]], [13])
        self.assertEqual(six["summary"]["disjoint"], 1)
        self.assertEqual(six["summary"]["off_band"], 1)
        five = rank(observe(1, "5GHz/144/20MHz/HE"), observe(2, "5GHz/161/20MHz/HE"),
                    channel="149E", width=None)
        self.assertEqual([h["channel"] for h in five["candidates"]], [161])

    def test_documented_6ghz_primary_survives_conflicting_extension(self):
        # AOS 8 CLI Reference, show ap monitor ap-list, 8.9+ example.
        row = observe(1, "6GHz/37+/40MHz/HE")
        primary = rank(row, band="6GHz", channel=37)
        self.assertEqual(primary["candidate_count"], 1)
        self.assertEqual(primary["candidates"][0]["relationship"], "same_primary")
        self.assertIsNone(primary["candidates"][0]["overlap_mhz"])
        for channel in (33, 41):
            nearby = rank(row, band="6GHz", channel=channel)
            self.assertEqual(nearby["candidate_count"], 0)
            self.assertEqual(nearby["summary"]["unknown_geometry"], 1)
        bogus = rank(observe(1, "5GHz/36-/40MHz/HE"))
        self.assertEqual(bogus["summary"]["invalid"], 1)

    def test_unreported_width_does_not_invent_a_complete_block(self):
        result = rank(observe(1), observe(2, "5GHz/44E/80MHz/HE"),
                      observe(3, "5GHz/44/20MHz/HE"), width=None)
        self.assertEqual(result["summary"]["unknown_geometry"], 1)
        self.assertEqual([h["overlap_mhz"] for h in result["candidates"]], [None, None])
        invalid = rank(observe(1), band="6g", channel=3)
        self.assertFalse(invalid["target_valid"])
        self.assertEqual(invalid["candidate_count"], 0)

    def test_impossible_bandwidth_never_makes_a_same_primary_candidate(self):
        result = rank(observe(1, "2.4GHz/1E/80MHz/HE"), observe(2, "6GHz/2/40MHz/HE"),
                      band="2g", channel=1)
        self.assertEqual(result["candidate_count"], 0)
        self.assertEqual(result["summary"]["invalid"], 2)
        mismatched = rank(observe(1), channel="36E", width=40)
        self.assertFalse(mismatched["target_valid"])
        self.assertEqual(mismatched["candidates"], [])
        self.assertFalse(rank(observe(1), channel=36, width=40, secondary="-")["target_valid"])
        self.assertFalse(rank(observe(1), band="6g", channel=233, width=80)["target_valid"])

    def test_noncomparable_rows_and_bounded_deterministic_order(self):
        rows = monitor_ap_list(fixture([" ".join(observe(i)) for i in range(40)]), AP)["rows"]
        rows[0]["ut_it_raw"] = "unavailable"
        rows[1]["radio_raw"] = "5GHz/38/20MHz/HE"
        result = rank_external_candidates(reversed(rows), band="dot11a", channel=36)
        self.assertEqual(result["candidate_count"], 39)
        self.assertEqual(result["summary"]["invalid"], 1)
        self.assertEqual(result["summary"]["last_seen_uncertain"], 1)
        self.assertEqual(len(result["candidates"]), result["limit"])
        self.assertEqual(result["candidates"][0]["bssid"][-2:], "02")
        self.assertEqual(result["candidates"][-1]["bssid"][-2:], "1a")
