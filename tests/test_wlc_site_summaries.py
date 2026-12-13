"""The collapsed heading does not invent values outside its exact WLC scope."""
from unittest import TestCase
from unittest.mock import Mock

from awqm.operations_overview import _wlc_site_summaries


class SiteSummaryTests(TestCase):
    def setUp(self):
        self.all = {"WLC-1", "WLC-2", "WLC-3"}
        self.roster = {"본관":{"WLC-1", "WLC-2"}, "별관":{"WLC-3"}}
        self.inventory = Mock()
        self.inventory.read.side_effect = lambda slots, now: ({"total":4} if slots == {"WLC-1", "WLC-2"}
                                                             else {"total":0} if slots == {"WLC-3"} else None)
        self.risk_rows = {"WLC-1":(2,2,1), "WLC-2":(1,1,0), "WLC-3":(2,2,0)}
        self.states = {s:{"strict_fresh":True,"connected":True,"observation_status":"observed",
                          "identified_radios": n,"unidentified_radios":0}
                       for s,(n,checked,risk) in self.risk_rows.items()}
        self.clients = {"mode":"full","full":{"expected_controllers":3,"coverage":3,"active_clients":7}}

    def read(self, **params):
        return {r["name"]:r for r in _wlc_site_summaries(
            self.roster, self.all, params.get("scope",self.all), inventory=self.inventory,
            now=1000, eligible=params.get("available",True), muted=params.get("muted",set()),
            clients=params.get("clients",self.clients), controller=params.get("controller",""),
            states=self.states, risk_rows=self.risk_rows)}

    def test_does_not_sum_other_sites_and_keeps_measured_zero(self):
        out = self.read()
        self.assertEqual(out["본관"], {"name":"본관","slots":["WLC-1","WLC-2"],"wlc":2,
                                     "ap":4,"clients":None,"warnings":1})
        self.assertEqual(out["별관"], {"name":"별관","slots":["WLC-3"],"wlc":1,
                                     "ap":0,"clients":None,"warnings":0})

    def test_wlc_scope_never_labels_partial_group_as_total(self):
        out = self.read(scope={"WLC-1"}, controller="WLC-1")
        self.assertEqual(out["본관"]["wlc"],2)
        self.assertIsNone(out["본관"]["ap"])
        self.assertIsNone(out["별관"]["warnings"])
        self.inventory.read.assert_not_called()

    def test_only_verified_exact_client_population_and_incomplete_warning_missing(self):
        self.risk_rows["WLC-3"]=(2,1,0)
        out = self.read(scope={"WLC-3"},controller="WLC-3",clients={"scope":{
            "reason":"single_controller_observed","controller":"WLC-3","active_clients":0}})
        self.assertEqual(out["별관"]["clients"],0)
        self.assertIsNone(out["별관"]["warnings"])
        self.roster={"본관":self.all}
        self.assertEqual(self.read()["본관"]["clients"],7)
        self.assertIsNone(self.read(muted={"WLC-2"})["본관"]["clients"])
        self.assertIsNone(self.read(available=False)["본관"]["clients"])

    def test_actual_overview_reuses_deduplicated_inventory(self):
        from tempfile import TemporaryDirectory
        from awqm.diagnostic_view import DiagnosticView
        from awqm.operations_overview import summarize
        from awqm.storage import Store
        from test_overview_inventory import OverviewInventoryTests as Fixture

        with TemporaryDirectory() as root:
            view = DiagnosticView(Store(root, mode="diagnostic"), lambda: 111, key=b"site-test")
            view.publish({"expected_controllers":3,"coherent_controllers":3,"mapped_radios":0}, ())
            kwargs={"source":"desktop", "registered_controllers": sorted(self.all),
                    "controller_status":[{"id":slot,"group_name":site}
                                         for site,slots in self.roster.items() for slot in slots]}
            view.overview_inventory.refresh({
                "WLC-1":Fixture.worker([Fixture.row(1,"Up"),Fixture.row(2,"Up")]),
                "WLC-2":Fixture.worker([Fixture.row(1,"Up"),Fixture.row(3,"Up")]),
                "WLC-3":Fixture.worker([]),
            }, 111)

            def summaries(filters):
                return {r["name"]:r for r in summarize(view,filters,**kwargs)["wlc_site_summaries"]}

            out = summaries({})
            self.assertEqual(out["본관"]["ap"],3)
            self.assertEqual(out["별관"]["ap"],0)
            self.assertIsNone(out["본관"]["warnings"])  # No attested Radio coverage.
            self.assertIsNone(summaries({"controller":"WLC-1"})["본관"]["ap"])
            self.assertIsNone(summaries({"q":"fixture"})["별관"]["ap"])
