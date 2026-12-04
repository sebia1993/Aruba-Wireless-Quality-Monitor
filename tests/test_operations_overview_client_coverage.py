"""Association coverage governs whether the continuous-branch overview can show a total."""
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from awqm.diagnostic_view import DiagnosticView
from awqm.operations_overview import summarize
from awqm.storage import Store


class OverviewClientCoverageTests(unittest.TestCase):
    def test_partial_and_expired_totals_are_not_reported_as_zero(self):
        with TemporaryDirectory() as root:
            clock = [2000]
            view = DiagnosticView(Store(Path(root), mode="diagnostic"), lambda: clock[0], key=b"fixture")
            for covered, observed_total, expected_total in (
                (4, 16, 16), (3, 0, None), (0, 0, None), (4, 0, 0),
            ):
                with self.subTest(covered=covered, observed_total=observed_total):
                    view.publish({"coherent_controllers": 4, "expected_controllers": 4,
                                  "association_coverage": covered, "active_clients": observed_total})
                    overview = summarize(view, {}, source="fixture")
                    self.assertIs(overview["available"], True)
                    self.assertEqual((overview["association_coverage"], overview["expected_controllers"]),
                                     (covered, 4))
                    self.assertEqual(overview["kpis"]["clients"], expected_total)
                    if covered == 4 and observed_total == 0:
                        self.assertIs(type(overview["kpis"]["clients"]), int)
                        filtered = summarize(view, {"controller": "WLC-1"}, source="fixture")
                        self.assertIsNone(filtered["kpis"]["clients"])
            clock[0] += 21
            expired = summarize(view, {}, source="fixture")
            self.assertIs(expired["available"], False)
            self.assertIsNone(expired["association_coverage"])
            self.assertIsNone(expired["kpis"]["clients"])
