"""H3/T06: classify comparable evidence, not traffic totals or missing rows."""
from dataclasses import replace
import unittest

from awqm import hang_impact_matrix as matrix


class ImpactMatrixTest(unittest.TestCase):
    def cell(self, radio, band, ssid, state, *clients, context="round-a"):
        return matrix.ImpactCell(radio, band, ssid, state, frozenset(clients), context)

    def test_radio_scope_requires_a_normal_comparison_and_unique_clients(self):
        a=self.cell("radio-1","5GHz","Office","suspected","fixture-a","fixture-b")
        b=self.cell("radio-1","5GHz","Guest","suspected","fixture-b","fixture-c")
        normal=self.cell("radio-2","2.4GHz","Office","normal")
        unknown=self.cell("radio-2","2.4GHz","Guest","unmeasured")
        result=matrix.summarize_impact((a,b,normal,unknown),context="round-a")
        self.assertEqual(result, {"pattern":"radio_multiple_ssids","affected_clients":3,
                                  "suspected_cells":2,"normal_cells":1,"unknown_cells":1})
        self.assertNotIn("fixture-a",str(result))
        self.assertIsNone(matrix.summarize_impact((a,b,unknown),context="round-a")["affected_clients"])

    def test_ssid_across_bands_with_comparison_and_conflicting_duplicates(self):
        a=self.cell("r1","5GHz","Office","suspected","fixture-a")
        b=self.cell("r2","2.4GHz","Office","suspected","fixture-b")
        control=self.cell("r1","5GHz","Guest","normal")
        second=self.cell("r2","2.4GHz","Guest","normal")
        self.assertEqual(matrix.summarize_impact((a,b,control,second),context="round-a")["pattern"],
                         "ssid_multiple_bands")
        self.assertEqual(matrix.summarize_impact((a,replace(a,state="normal",clients=frozenset()),
            b,control,second),context="round-a")["pattern"],"insufficient")
        self.assertIsNone(matrix.summarize_impact((a,b,second,replace(control,context="old")),
                                                context="round-a")["affected_clients"])

    def test_shared_service_suppression_and_unmeasured_clients_are_not_zero(self):
        a=self.cell("r1","5GHz","Office","suspected","fixture-a")
        b=replace(a,ssid="Guest",clients=None)
        c=self.cell("r2","2.4GHz","Office","normal")
        result=matrix.summarize_impact((a,b,c),context="round-a")
        self.assertEqual(result["pattern"],"radio_multiple_ssids")
        self.assertIsNone(result["affected_clients"])
        shared=matrix.summarize_impact((a,b,c),context="round-a",shared_service=True)
        self.assertEqual(shared["pattern"],"shared_service")
        self.assertIsNone(shared["affected_clients"])
