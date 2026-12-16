import tempfile
import unittest

from awqm.diagnostic_view import DiagnosticView
from awqm.model import Radio
from awqm.observations_view import summarize_aps
from awqm.storage import Store


class FilteredAPStatisticsTests(unittest.TestCase):
    def setUp(self):
        self.now = 2000
        store = Store(self.enterContext(tempfile.TemporaryDirectory()), mode="diagnostic")
        self.view = DiagnosticView(store, lambda: self.now)
        rows = []
        specs = [(1, "5GHz", "W1", 0, 2, 0), (1, "2.4GHz", "W1", 20, 3, 2),
                 (2, "5GHz", "W1", 60, 8, 7), (3, "5GHz", "W1", None, 4, None),
                 (4, "5GHz", "W2", 100, 20, 100)]
        for i, (ap, band, wlc, utilization, interference, clients) in enumerate(specs):
            physical = f"lab:02:00:00:00:00:{ap:02x}"
            rows.append(Radio(f"{physical}:{i}", physical, f"LAB-AP-{ap}", wlc, band, 44,
                              self.now, utilization, interference, -96, clients, source="aos8-cli-unvalidated"))
        store.save_batch(rows)
        self.view.publish({}, [(r.radio_id, r.observed_at) for r in rows])

    def read(self, **options):
        return summarize_aps(self.view, source="service", operator_summary=True, size=1, **options)

    def test_exact_filter_statistics_are_not_current_page_or_false_zero(self):
        d = self.read(controller="W1", band="5GHz")
        self.assertEqual(d["total"], 3)
        self.assertEqual(len(d["rows"]), 1)
        stats = d["filtered_statistics"]
        self.assertEqual(stats["matched"], 3)
        self.assertEqual(stats["metrics"]["utilization"], {"count": 2, "sum": 60, "average": 30, "max": 60})
        self.assertEqual(stats["metrics"]["clients"], {"count": 2, "sum": 7, "average": 3.5, "max": 7})
        self.assertEqual(self.read(controller="W1", band="5GHz", page=2)["filtered_statistics"], stats)
        self.assertEqual(d["rows"][0]["statistics_sample"]["clients"], 0)
        self.assertEqual(self.read(query="not there")["filtered_statistics"]["metrics"]["clients"]["sum"],None)

    def test_maintenance_and_stale_are_excluded_from_valid_denominator(self):
        row = self.read(controller="W1", band="5GHz", page=2)["rows"][0]
        d = self.read(controller="W1", band="5GHz", maintenance=row["maintenance_id"])
        self.assertEqual(d["filtered_statistics"]["metrics"]["clients"]["max"], 0)
        self.now += 21
        d = self.read(controller="W1", band="5GHz")
        self.assertEqual(d["filtered_statistics"]["metrics"]["clients"]["count"], 0)
        self.assertIsNone(d["filtered_statistics"]["metrics"]["clients"]["sum"])

    def test_pin_filter_precedes_paging_preserves_statistics_and_never_widens(self):
        from types import SimpleNamespace
        interests = SimpleNamespace(ap_fingerprint=lambda identity: identity)
        all_pins = [self.read(interests=interests, page=i)["rows"][0]["interest_group_id"] for i in range(1, 5)]
        opts = dict(interests=interests, pins_only=True)
        pins = [all_pins[3], all_pins[1]]
        filtered = self.read(pins=pins, **opts)
        self.assertEqual(filtered["total"], 2)
        self.assertEqual(filtered["rows"][0]["interest_group_id"], pins[0])
        self.assertEqual(filtered["filtered_statistics"]["matched"], 2)
        self.assertEqual(self.read(pins=pins, page=2, **opts)["rows"][0]["interest_group_id"], pins[1])
        self.assertEqual(self.read(pins=pins, controller="W1", **opts)["total"], 1)
        self.assertEqual(self.read(pins=[], **opts)["total"], 0)
        self.assertEqual(self.read(pins=["f"*32], **opts)["total"], 0)
        self.assertEqual(self.read(pins=pins, pins_only=True)["total"], 0)
        self.assertNotIn("unidentified", filtered)
        self.assertNotIn("down_inventory", filtered)
        with self.assertRaises(ValueError):
            self.read(pins=pins, quick="long_down", **opts)
        with self.assertRaises(ValueError):
            self.read(pins=[pins[0]]*2, **opts)
