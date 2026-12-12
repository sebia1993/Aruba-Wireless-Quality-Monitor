from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.parse import urlsplit
import unittest

from awqm.hang_store import HangStore
from awqm.hang_web import read
from awqm.storage import Store
from test_hang_store import sample
from test_hang_web import PublishedView


class LeadClassificationTests(unittest.TestCase):
    def test_actual_receipt_and_same_symptom_are_required(self):
        with TemporaryDirectory() as folder, Store(Path(folder),recover=False) as store:
            now = [1000]
            ledger = HangStore(store,clock=lambda:now[0])
            view = PublishedView(store)
            counts = {}
            fixtures = [
                ("BEFORE_REPORT",990,1020,"DATA_STALL",20),
                ("SAME_TIME",990,1000,"DATA_STALL",0),
                ("AFTER_REPORT",990,980,"DATA_STALL",-20),
                ("TIME_INCONSISTENT",1050,1020,"DATA_STALL",None),
                ("SYMPTOM_UNMATCHED",990,1020,"CONNECTION_FAILURE",None),
                ("REPORT_TIME_UNKNOWN",990,None,"DATA_STALL",None),
                ("NO_REPORT",990,None,None,None),
                ("REPORT_ONLY",None,980,"DATA_STALL",None),
            ]
            for i,(expected,observed,receipt,symptom,delta) in enumerate(fixtures):
                ap = f"lab:02:00:00:00:01:{i:02x}"
                now[0] = 1000
                if observed is not None:
                    ident = ledger.record_observation(sample(at=observed,ap_key=ap))
                if symptom:
                    now[0] = 1100
                    result = ledger.operator_action(dict(request_id=str(i),ap_key=ap,action_type="REPORT",
                            action_utc=receipt,symptom_type=symptom),actor="fixture")
                    ident = result["incident_id"]
                status,item = read(urlsplit("/api/hang/detail?id="+ident),view,lambda *_:None)
                self.assertEqual(status,200)
                self.assertEqual((item["lead_class"],item["lead_seconds"]),(expected,delta))
                counts[expected] = 1
            self.assertEqual(read(urlsplit("/api/hang/summary"),view,lambda *_:None)[1]["lead_counts"],counts)
