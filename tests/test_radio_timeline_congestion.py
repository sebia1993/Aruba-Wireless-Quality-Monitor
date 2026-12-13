import json
from tempfile import TemporaryDirectory
import unittest

from awqm.incidents import Incidents
from awqm.storage import Store
from test_operator_event_timeline import AP, NOW, WLC


class RadioTimelineCongestionTests(unittest.TestCase):
    def test_one_persisted_threshold_transition_bound_to_exact_radio(self):
        with TemporaryDirectory() as root, Store(root,mode="diagnostic") as store:
            incidents=Incidents(store)
            ident="e"*32
            radio=AP+":0"
            at=NOW-20
            evidence=dict(observed_at=at,complete=True,utilization=78,band="5GHz",risk_status="PERSISTENT")
            with incidents.transaction() as c:
                c.execute("INSERT INTO rf_incidents VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (ident,radio,"fixture","FixtureAP",WLC,"5GHz",at,at+5,at,None,"PERSISTENT",2,"{}"))
                c.execute("INSERT INTO rf_incident_events VALUES(?,?,?,?,?)",
                    (ident,1,at,"PERSISTENT",json.dumps(evidence)))
                c.execute("INSERT INTO rf_incident_events VALUES(?,?,?,?,?)",
                    (ident,2,at+5,"PERSISTENT",json.dumps({**evidence,"observed_at":at+5})))
            def read(radio=radio,slot=WLC,band="5GHz",start=at-1,end=NOW):
                return incidents.timeline_congestion_time(ident,radio,slot,band,start=start,end=end)
            self.assertEqual(read(),at)
            self.assertIsNone(read(radio=AP+":1"))
            self.assertIsNone(read(slot="WLC-2"))
            self.assertIsNone(read(band="2.4GHz"))
            self.assertIsNone(read(end=at))
            with incidents.transaction() as c:
                c.execute("UPDATE rf_incident_events SET evidence=? WHERE incident_id=? AND revision=1",
                          (json.dumps({**evidence,"utilization":50}),ident))
            self.assertIsNone(read())
