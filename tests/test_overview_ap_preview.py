"""Physical AP preview is derived from the existing locked publication."""
import tempfile
import unittest

from awqm.diagnostic_view import DiagnosticView
from awqm.model import Radio
from awqm.operations_overview import summarize
from awqm.storage import Store


class OverviewApPreviewTests(unittest.TestCase):
    def setUp(self):
        root = tempfile.TemporaryDirectory()
        self.addCleanup(root.cleanup)
        self.store = Store(root.name, mode="diagnostic")
        self.addCleanup(self.store.close)
        self.now = 1000
        self.view = DiagnosticView(self.store, lambda: self.now)

    def publish(self, specs):
        rows = []
        for i, (physical, name, controller, band, at) in enumerate(specs):
            radio_id = f"fixture-radio-{i}" if physical is None else f"{physical}:{i}"
            rows.append(Radio(radio_id, physical or "unconfirmed", name, controller, band, 44, at,
                              25, 2, -97, 0, source="aos8-cli-unvalidated"))
        self.store.save_batch(rows)
        self.view.publish({}, [(r.radio_id, r.observed_at) for r in rows if r.observed_at == 1000])

    def read(self, **filters):
        return summarize(self.view, filters, source="desktop")["ap_preview"]

    def test_distinct_confirmed_ap_and_filter_scope(self):
        first, second = "fixture:02:00:00:00:00:01", "fixture:02:00:00:00:00:02"
        self.publish([(first, "SAME", "w1", "5GHz", 1000),
                      (first, "SAME", "w1", "2.4GHz", 1000),
                      (second, "SAME", "w2", "5GHz", 1000),
                      (None, "NOT-IDENTIFIED", "w2", "5GHz", 1000)])
        rows = self.read()["rows"]
        self.assertEqual({r["id"] for r in rows}, {self.view.token("obs-ap\0"+p) for p in (first, second)})
        self.assertEqual({r["controller"]: r["observed_radios"] for r in rows}, {"w1":2, "w2":1})
        self.assertEqual(self.read(controller="w1", band="5GHz")["rows"][0]["observed_radios"], 1)
        self.assertNotIn(first, str(self.read()))
        self.assertTrue(all("status" not in r and "clients" not in r for r in rows))

    def test_conflicting_owner_never_appears_after_filtering(self):
        first = "fixture:02:00:00:00:00:01"
        self.publish([(first, "FIRST", "w1", "5GHz", 1000),
                      (first, "SECOND", "w2", "2.4GHz", 1000)])
        self.assertEqual(self.read(controller="w1", band="5GHz", q="FIRST")["rows"], [])
        self.assertEqual(self.read()["rows"], [])

    def test_prior_owner_cannot_count_as_a_second_current_source(self):
        first = "fixture:02:00:00:00:00:01"
        self.publish([(first, "CURRENT", "w1", "5GHz", 1000),
                      (first, "PRIOR", "w2", "2.4GHz", 990)])
        self.assertEqual([r["ap_name"] for r in self.read()["rows"]], ["CURRENT"])
        self.assertEqual(self.read(controller="w2")["rows"], [])
        self.assertEqual(self.read(freshness="stale_or_unconfirmed")["rows"], [])
        self.view.publish({"paused": True}, [])
        self.assertEqual(self.read(), {"observed_total": None, "rows": []})

    def test_old_publication_and_limit(self):
        self.publish([(f"fixture:02:00:00:00:00:{i:02x}", f"AP-{i:02d}", "w1", "5GHz", 1000)
                      for i in range(1, 16)])
        preview = self.read()
        self.assertEqual((preview["observed_total"], len(preview["rows"])), (15, 12))
        self.assertEqual([r["ap_name"] for r in preview["rows"]], [f"AP-{i:02d}" for i in range(1, 13)])
        self.now = 2000
        self.assertEqual(self.read(), {"observed_total": None, "rows": []})
