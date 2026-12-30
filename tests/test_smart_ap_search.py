import tempfile
import unittest

from awqm.diagnostic_view import DiagnosticView
from awqm.model import Radio
from awqm.observations_view import summarize_aps
from awqm.search_filters import ap_name_matcher
from awqm.storage import Store


class SmartAPSearchTests(unittest.TestCase):
    def test_only_ap_name_gets_safe_dash_or_initial_matching(self):
        self.assertTrue(ap_name_matcher("3fap02")("3F–AP-02"))
        self.assertTrue(ap_name_matcher("ㄷㅎㅇㅅ")("대한-연수"))
        self.assertTrue(ap_name_matcher("ᄃᄒᄋᄉ")("대한 연수"))
        self.assertFalse(ap_name_matcher("ㄷㅎㅇㅅ")("대한 AP 연수"))
        self.assertFalse(ap_name_matcher("ㅎㅏ")("하나"))
        self.assertFalse(ap_name_matcher("---")("any"))
        self.assertFalse(ap_name_matcher("a.*b")("axxxb"))
        self.assertFalse(ap_name_matcher("ch44")("ch-44"))

    def test_scope_and_pagination_remain_authoritative(self):
        store = Store(self.enterContext(tempfile.TemporaryDirectory()), mode="diagnostic")
        view = DiagnosticView(store, lambda: 2000)
        records = []
        for i, (name, wlc, band, channel) in enumerate((
            ("3F-AP-02", "WLC-1", "5GHz", 44),
            ("3F-AP-02", "WLC-2", "2.4GHz", 1),
            ("대한-연수", "WLC-1", "5GHz", 36),
            ("다른 AP", "WLC-1", "5GHz", 48),
        )):
            physical = f"lab:02:00:00:00:00:{i:02x}"
            records.append(Radio(physical+":0", physical, name, wlc, band, channel, 2000,
                                 30, 2, -98, 3, source="aos8-cli-unvalidated"))
        store.save_batch(records)
        view.publish({}, [(r.radio_id, r.observed_at) for r in records])
        for term, expected in (("3fap02","3F-AP-02"),("ㄷㅎㅇㅅ","대한-연수"),("ch44","3F-AP-02")):
            options=dict(controller="WLC-1", band="5GHz", size=1)
            self.assertEqual([r["ap_name"] for r in view.page(term, **options)["rows"]], [expected])
            self.assertEqual([r["ap_name"] for r in summarize_aps(view, source="service", query=term, **options)["rows"]], [expected])
        self.assertEqual(view.page("wlc1")["total"], 0)
        self.assertEqual(view.page("3fap02", controller="WLC-1", band="2.4GHz")["total"], 0)
        # Repeated names can belong to different physical APs. Never reuse a
        # name hit for a MAC, a controller restriction or a location match.
        for query, expected in (
            ("3f-AP0", ["WLC-1", "WLC-2"]),
            ("3F–AP–02", ["WLC-1", "WLC-2"]),
            ("02:00:00:00:00:01", ["WLC-2"]),
            ("3F-AP,02:00:00:00:00:01", ["WLC-2"]),
            ("WLC-2", ["WLC-2"]),
            ("2.4GHz", ["WLC-2"]),
            ("annex", ["WLC-2"]),
        ):
            with self.subTest(query=query):
                data = view.page(query, sort="severity", operator_summary=True,
                                 location_lookup=lambda physical: "Annex" if physical == records[1].ap_id else "")
                self.assertCountEqual([row["controller"] for row in data["rows"]], expected)
                self.assertEqual(data["operator_summary"]["matched"], len(expected))
