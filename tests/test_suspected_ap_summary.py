import unittest

from awqm.radio_attention import suspected_ap_summary


class SuspectedAPSummaryTests(unittest.TestCase):
    def test_deduplicates_verified_physical_identity_not_names(self):
        def entry(key, rid, reasons=()):
            return key, {"id": rid, "ap_name": "same", "observed_at": rid,
                         "triggers": list(reasons)}
        result = suspected_ap_summary([
            entry("a", 1, ["noise"]), entry("a", 2, ["channel"]),
            entry("b", 3), entry(None, 4),
        ], total=4, page=1, limit=1)
        self.assertEqual(result["total"], 2)
        self.assertTrue(result["has_next"])
        self.assertEqual([x["id"] for x in result["items"][0]["radios"]], [1, 2])
        self.assertEqual(result["unidentified_radios"], 1)

    def test_unknown_is_not_zero(self):
        self.assertIsNone(suspected_ap_summary([], total=None, page=1, limit=5)["total"])
        self.assertEqual(suspected_ap_summary([], total=0, page=1, limit=5)["total"], 0)
