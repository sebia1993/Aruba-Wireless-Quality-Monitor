"""The default Overview poll must not run RFStore's ranked history read."""
from urllib.parse import urlsplit
from unittest.mock import patch

from awqm.operations_overview import summarize
from awqm.operations_queries import read_query
import test_overview_ap_preview as fixtures
import unittest


class OverviewRfDisclosureTests(unittest.TestCase):
    def test_compact_read_never_enters_rf_history_projection(self):
        fixture = fixtures.OverviewApPreviewTests()
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        fixture.publish([])
        empty = {"groups": [], "unconfirmed_controllers": []}
        with patch("awqm.rf_service.list_rf_groups", return_value=empty) as rank:
            def read(q):
                return read_query(urlsplit("/api/operations/overview" + q), fixture.view, None,
                                  overview=lambda view, filters: summarize(view, filters, source="desktop"))
            status, compact = read("?rf_summary=omit")
            self.assertEqual(status, 200)
            self.assertIsNone(compact["rf_clusters"])
            rank.assert_not_called()
            status, full = read("?rf_band=2.4GHz")
            self.assertEqual(status, 200)
            self.assertEqual(full["rf_clusters"], empty)
            rank.assert_called_once()
            self.assertEqual(rank.call_args.kwargs["band"], "2.4GHz")
            with self.assertRaises(ValueError):
                read("?rf_summary=unknown")
