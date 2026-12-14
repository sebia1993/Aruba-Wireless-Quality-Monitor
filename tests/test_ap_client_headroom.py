"""AP headroom is a scoped Radio warning reference, never hardware capacity."""
import tempfile
import unittest

from awqm.diagnostic_view import DiagnosticView
from awqm.model import Radio
from awqm.observations_view import summarize_aps
from awqm.storage import Store


class APClientHeadroomTests(unittest.TestCase):
    def seed(self, rows):
        self.store = Store(self.enterContext(tempfile.TemporaryDirectory()), mode="diagnostic")
        self.view = DiagnosticView(self.store, lambda: 2000)
        key = "site:02:00:00:00:00:01"
        radios = [
            Radio(f"{key}:{i}", key, "LAB-PHYSICAL-AP", wlc, band, channel, stamp, 30, 4, -96,
                  clients, source="aos8-cli-unvalidated")
            for i, (wlc, band, channel, clients, stamp, _) in enumerate(rows)
        ]
        self.store.save_batch(radios)
        self.view.publish({}, [(r.radio_id, r.observed_at) for r,s in zip(radios,rows) if s[-1]])

    def row(self, **params):
        return summarize_aps(self.view, source="service", **params)["rows"][0]

    def test_full_same_scope_uses_radio_max_not_sum_and_zero_is_measured(self):
        self.seed([("W1","5GHz",36,24,2000,True),("W1","2.4GHz",1,0,2000,True)])
        self.assertEqual(self.row()["operator_reading"]["client_reference"], {"clients":24,"observed_at":2000})
        self.assertEqual(self.row(band="2.4GHz")["operator_reading"]["client_reference"], {"clients":0,"observed_at":2000})
        self.assertNotIn("client_reference", self.row(maintenance=self.row()["maintenance_id"])["operator_reading"])

    def test_stale_unreported_or_mixed_controller_cannot_exaggerate_headroom(self):
        self.seed([("W1","5GHz",36,24,2000,True),("W1","2.4GHz",1,None,2000,True)])
        self.assertNotIn("client_reference",self.row()["operator_reading"])
        self.assertIn("client_reference",self.row(band="5GHz")["operator_reading"])
        self.seed([("W1","5GHz",36,24,2000,True),("W2","2.4GHz",1,12,1998,True)])
        self.assertNotIn("client_reference",self.row()["operator_reading"])
        self.assertIn("client_reference",self.row(controller="W1")["operator_reading"])
        self.seed([("W1","5GHz",36,24,2000,True),("W1","2.4GHz",1,12,1998,True)])
        self.assertNotIn("client_reference",self.row()["operator_reading"])
        self.seed([("W1","5GHz",36,24,2000,True),("W1","2.4GHz",1,12,1950,False)])
        self.assertNotIn("client_reference",self.row()["operator_reading"])
        self.view.publish({}, (), available=False)
        self.assertTrue(all("client_reference" not in row["operator_reading"] for row in
                            summarize_aps(self.view, source="service")["rows"]))
