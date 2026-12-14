"""Capacity advice uses repeated verified AP-total peaks, not a model rating."""
from datetime import datetime
import unittest

from awqm.ap_client_surge import APClientSurgeHistory


DAY=86400
NOW=int(datetime.fromisoformat("2026-12-14T00:00:00+09:00").timestamp())
MAC="02:00:00:00:00:01"
PEER="02:00:00:00:00:02"
AP="Lab-AP-1"
SCOPE=((AP,"192.0.2.1",((0,"5GHz"),)),"AP-535")


class CapacityTests(unittest.TestCase):
    def setUp(self):
        self.history=APClientSurgeHistory()

    def put(self,days,n,*,sec=0,scope=SCOPE):
        at=days*DAY+sec
        self.history.record({MAC:(scope,n)},8*DAY+at,observed_at=NOW+at)

    def test_repeated_days_current_day_excluded_and_measured_zero(self):
        self.put(-8,1000)
        self.put(-3,0)
        self.put(-2,61)
        self.put(-2,12,sec=60)
        self.put(-1,60)
        self.put(0,999)
        result=self.history.capacity_candidates({MAC:AP,PEER:"Lab-AP-2"},NOW+1,60)
        self.assertEqual((result["covered"],result["considered"],result["candidate_count"]),(1,2,1))
        self.assertEqual(result["rows"],[{"name":AP,"model":"AP-535","measured_days":3,
                                         "high_days":2,"peak":61}])
        self.assertNotIn(MAC,str(result))
        self.assertEqual(self.history.capacity_candidates({MAC:AP},NOW+1,61)["candidate_count"],0)
        self.assertIsNone(self.history.capacity_candidates({MAC:AP},NOW+601,60))

    def test_changed_scope_or_unknown_model_withholds(self):
        for d,n in ((-3,0),(-2,70),(-1,80),(0,99)):
            self.put(d,n)
        self.assertEqual(self.history.capacity_candidates({MAC:"different"},NOW+1,60)["covered"],0)
        for i,model in enumerate(("AP-505","unknown",None)):
            self.put(0,5,sec=60+i,scope=(SCOPE[0],model))
            self.assertEqual(self.history.capacity_candidates({MAC:AP},NOW+80,60)["covered"],0)
        self.put(0,9,sec=120,scope=(SCOPE[0],"635"))
        self.assertEqual(self.history.capacity_candidates({MAC:AP},NOW+121,60)["covered"],0)

    def test_wips_model_excluded_even_under_valid_different_spellings(self):
        for spelling in ("505","AP-505","AP 505","AP505"):
            with self.subTest(spelling=spelling):
                self.history=APClientSurgeHistory()
                for d in (-3,-2,-1,0):
                    self.put(d,75,scope=(SCOPE[0],spelling))
                self.assertEqual(self.history.capacity_candidates({MAC:AP},NOW+1,60)["covered"],0)

    def test_restore_only_same_run_and_explicit_limits(self):
        self.put(-3,10);self.put(-2,60);self.put(-1,90);self.put(0,5)
        for threshold in (True,0,1001):
            self.assertIsNone(self.history.capacity_candidates({MAC:AP},NOW+1,threshold))
        self.history.reset()
        self.assertIsNone(self.history.capacity_candidates({MAC:AP},NOW+2,60))
        self.history.clear_weekday_clients()
        self.put(0,3,sec=30)
        self.assertEqual(self.history.capacity_candidates({MAC:AP},NOW+31,60)["covered"],0)


class CapacityViewTests(unittest.TestCase):
    def test_scoped_model_history_does_not_leak_opaque_or_raw_identifiers(self):
        from tempfile import TemporaryDirectory
        from urllib.parse import urlsplit
        from awqm.diagnostic_view import DiagnosticView
        from awqm.model import Radio
        from awqm.operations_queries import ap_capacity_response
        from awqm.storage import Store
        with TemporaryDirectory() as temp, Store(temp,mode="diagnostic") as store:
            records=[Radio("lab:"+mac+":0","lab:"+mac,name,wlc,"5GHz",44,NOW,20,12,-90,
                           source="aos8-cli-unvalidated")
                     for mac,name,wlc in ((MAC,AP,"WLC-A"),(PEER,"Peer-AP","WLC-B"))]
            for radio in records:
                store.save(radio)
            view=DiagnosticView(store,lambda:NOW,selected_controllers=("WLC-A","WLC-B"))
            view.publish({},[(r.radio_id,NOW) for r in records])
            seen=[]
            def lookup(slot,allowed,threshold):
                seen.append((slot,allowed,threshold))
                return {"candidate_count":1}
            q="/api/observations/ap-capacity-candidates?wlc=WLC-A&threshold="
            def request(threshold="60",slots=("WLC-A","WLC-B")):
                return ap_capacity_response(urlsplit(q+threshold),view,slots=slots,lookup=lookup)
            self.assertEqual(request(),(200,{"wlc":"WLC-A","capacity":{"candidate_count":1}}))
            self.assertEqual(seen,[("WLC-A",{MAC:AP},60)])
            self.assertEqual(request(slots=("WLC-B",))[0],404)
            for invalid in ("0","1001","60.0","60&mac=00"):
                with self.assertRaises(ValueError):
                    request(invalid)
            view.pending_writes_blocked=True
            self.assertIsNone(request()[1]["capacity"])
