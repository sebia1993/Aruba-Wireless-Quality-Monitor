from dataclasses import replace
from tempfile import TemporaryDirectory
from unittest import TestCase
from urllib.parse import urlsplit

from awqm.diagnostic_view import DiagnosticView
from awqm.model import Radio
from awqm.operations_queries import ap_asof_response
from awqm.storage import Store

NOW=1797228000
AP="lab:02:00:00:00:ab:01"
OTHER="lab:02:00:00:00:ab:02"
WLC="WLC-1"
PEER="WLC-2"


class OperatorAPAsOfTests(TestCase):
    def test_at_or_before_only_exact_physical_and_wlc_and_missing(self):
        with TemporaryDirectory() as temp, Store(temp,mode="diagnostic") as store:
            radio=Radio(AP+":0",AP,"DuplicateAP",WLC,"5GHz",44,NOW,98,33,-90,
                        source="aos8-cli-unvalidated")
            band=replace(radio,radio_id=AP+":1",band="2.4GHz",channel=6)
            other=replace(radio,radio_id=OTHER+":0",ap_id=OTHER)
            for r in (replace(radio,observed_at=NOW-190,utilization=42),
                      replace(radio,observed_at=NOW-181,controller=PEER,utilization=77),
                      replace(radio,observed_at=NOW-170,utilization=58),
                      replace(other,observed_at=NOW-185,utilization=99),
                      radio,band,other):
                store.save(r)
            view=DiagnosticView(store,lambda:NOW,selected_controllers=(WLC,PEER))
            view.publish({},[(row.radio_id,NOW) for row in (radio,band,other)])
            token=view.token("obs-ap\0"+AP)
            def get(at,*,slots=(WLC,PEER),controller=""):
                url="/api/observations/ap-as-of?id="+token+"&at="+str(at)
                return ap_asof_response(urlsplit(url+("&controller="+controller if controller else "")),view,slots)
            status,result=get(NOW-180)
            self.assertEqual(status,200)
            self.assertEqual(result["status"],"partial")
            self.assertEqual((result["at"],result["expected_radios"],len(result["rows"])),(NOW-180,2,1))
            self.assertEqual((result["rows"][0]["observed_at"],result["rows"][0]["utilization"]),(NOW-190,42))
            self.assertNotIn(AP,str(result))
            self.assertNotIn(OTHER,str(result))
            self.assertEqual(get(NOW)[1]["status"],"observed")
            self.assertIsNone(get(NOW)[1]["ap_operational_state"])
            self.assertEqual(get(NOW-1000)[1]["status"],"unmeasured")
            self.assertEqual(get(NOW-8*86400)[1]["status"],"outside_retention")
            view.pending_writes_blocked=True
            self.assertEqual(get(NOW-180)[1]["status"],"withheld")
            view.pending_writes_blocked=False
            self.assertEqual(get(NOW-180,controller=PEER)[0],404)
            self.assertEqual(get(NOW-180,slots=(PEER,))[0],404)
            with self.assertRaises(ValueError):
                get(NOW+1)
