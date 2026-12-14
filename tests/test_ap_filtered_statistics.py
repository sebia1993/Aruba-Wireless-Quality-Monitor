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
