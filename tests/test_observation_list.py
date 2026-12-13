import base64
import unittest

from awqm.observation_list import ap_search_terms, matches_ap, observed_page


class ObservationListTests(unittest.TestCase):
    def test_initial_consonants_and_hyphenless_names_in_single_and_pasted_search(self):
        for text in ("ㄱㅇㅎ", "ᄀᄋᄒ", "ㄱㅇㅎ,NO-SUCH-AP", "강의홀동관,another"):
            with self.subTest(query=text):
                terms, macs = ap_search_terms(text)
                self.assertTrue(matches_ap(terms, macs, ["강의홀-동관"], None))
                self.assertFalse(matches_ap(terms, macs, ["강당-동관"], None))
        terms, macs = ap_search_terms("LaBaP002,ㄱㅇㅎ,LAB-AP-002")
        self.assertTrue(matches_ap(terms, macs, ["LAB-AP-002"], None))
        self.assertFalse(matches_ap(terms, macs, ["LAB-AP-0020"], None))
        self.assertFalse(matches_ap(terms, macs, ["wrong"], None, ["강의홀-동관"]))
        terms, macs = ap_search_terms("-")
        self.assertFalse(matches_ap(terms, macs, ["everyname"], None))

    def test_exact_paste_and_wired_mac_variants(self):
        for mac in ("021122334455", "02:11:22:33:44:55", "02-11-22-33-44-55", "0211.2233.4455"):
            terms, macs = ap_search_terms("AP-01," + mac)
            self.assertTrue(matches_ap(terms, macs, ["ap-01"], None))
            self.assertTrue(matches_ap(terms, macs, ["other"], "node:02:11:22:33:44:55"))
            self.assertFalse(matches_ap(terms, macs, ["AP-011"], None))
        for malformed in ("x" * 129, ",".join(["name"] * 21), "name" + chr(1)):
            with self.assertRaises(ValueError):
                ap_search_terms(malformed)

    def test_stable_page_admits_only_still_matching_current_rows(self):
        ids = [f"{i:032x}" for i in range(7)]
        held = base64.urlsafe_b64encode(bytes.fromhex("".join(ids[3:6]))).decode().rstrip("=")
        # Item 5 leaves the filter. Items 3 and 4 crossed normal page boundaries.
        current = [ids[4], ids[0], ids[6], ids[2], ids[1], ids[3]]
        selected, changed = observed_page(current, current, 2, 3, held)
        self.assertTrue(changed)
        self.assertEqual([current[i] for i in selected], [ids[3], ids[4], ids[2]])
        self.assertEqual(observed_page(current, current, 2, 3), ([3, 4, 5], False))
        for invalid in ("#invalid", "a", held + held):
            with self.assertRaises(ValueError):
                observed_page(current, current, 2, 3, invalid)
