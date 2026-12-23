"""Cross-grid requires a fresh same-WLC, band and channel observation."""
from datetime import datetime
import unittest

from awqm.ap_ssid_radio_grid import ssid_radio_grid


class Grid(unittest.TestCase):
    def setUp(self):
        self.radios = [
            {"id":"r-low","controller":"WLC-1","band":"2.4GHz","channel":6,
             "display_fresh":True,"freshness":"observed","observed_at":1000},
            {"id":"r-high","controller":"WLC-1","band":"5GHz","channel":44,
             "display_fresh":True,"freshness":"observed","observed_at":1000},
        ]
        self.base = dict(controller="WLC-1",ssid="Office",band="5GHz",channel="44",
                         bssid="02:00:00:00:00:01",bss_at=datetime.fromtimestamp(1000).strftime("%Y-%m-%d %H:%M:%S"),bss_clients=0)
        self.bsses = [self.base,dict(self.base,bssid="02:00:00:00:00:02",
                                  band="2.4GHz",channel="6",bss_clients=2),
                       dict(self.base,ssid="Guest",bssid="02:00:00:00:00:03",bss_clients=4)]
        self.slots = {"WLC-1":{"running":True,"sources":[
            {"status":"parsed","last_success_at":1000,"command":"show ap bss-table"}]}}

    def grid(self, *, current=True, source="desktop"):
        return ssid_radio_grid(self.radios,self.bsses,self.slots,owner="WLC-1",
                               source=source,current=current,now=1020)

    def test_both_bands_and_missing_intersection_never_mean_normal(self):
        got = self.grid()
        self.assertEqual([x["id"] for x in got["radios"]],["r-low","r-high"])
        rows = {r["ssid"]:r["cells"] for r in got["rows"]}
        self.assertEqual([c["connections"] for c in rows["Office"]],[2,0])
        self.assertEqual([c["status"] for c in rows["Office"]],["observed","observed"])
        self.assertEqual([c["status"] for c in rows["Guest"]],["unmeasured","observed"])
        self.assertNotIn("02:00:",repr(got))
        self.assertNotIn("healthy",repr(got))
        self.assertEqual(got["impact"], {"status":"unconfirmed","reason":"measurement_only",
                                         "observed_cells":3,"unmeasured_cells":1,
                                         "normal_controls":None,"affected_clients":None})

    def test_duplicates_conflicts_and_unmeasured_counts_are_not_summed(self):
        self.bsses.extend([self.base,dict(self.base,bssid="02:00:00:00:00:04",bss_clients=2)])
        before=self.grid()["rows"][-1]["cells"][1]
        self.assertEqual(before,{"status":"observed","bss_count":2,"connections":None})
        self.bsses.append(dict(self.base,bss_clients=3))
        self.assertEqual(self.grid()["rows"][-1]["cells"][1]["status"],"unmeasured")
        self.radios.append(dict(self.radios[1],id="r-high-ambiguous"))
        self.assertEqual(self.grid()["rows"][-1]["cells"][1]["status"],"unmeasured")

    def test_service_and_stale_or_wrong_owner_are_fail_closed(self):
        self.assertIsNone(self.grid(source="service"))
        self.assertIsNone(self.grid(current=False))
        self.slots["WLC-1"]["sources"][0]["last_success_at"] = 700
        self.assertIsNone(self.grid())
        self.slots["WLC-1"]["sources"][0]["last_success_at"] = 1000
        self.bsses = [dict(self.base,controller="WLC-2")]
        self.assertIsNone(self.grid())

    def test_new_success_does_not_certify_an_old_bss_row_within_the_fresh_window(self):
        self.bsses[0] = dict(self.base, bss_at=datetime.fromtimestamp(999).strftime("%Y-%m-%d %H:%M:%S"))
        cells = {r["ssid"]:r["cells"] for r in self.grid()["rows"]}
        self.assertEqual(cells["Office"][1]["status"],"unmeasured")
        self.assertEqual(cells["Office"][0]["connections"],2)
        self.assertEqual(cells["Guest"][1]["connections"],4)

    def test_unknown_connection_count_does_not_become_zero_for_observed_bssid(self):
        self.bsses[0] = dict(self.base, bss_clients=None)
        cells = {r["ssid"]:r["cells"] for r in self.grid()["rows"]}
        self.assertEqual(cells["Office"][1],{"status":"observed","bss_count":1,"connections":None})
