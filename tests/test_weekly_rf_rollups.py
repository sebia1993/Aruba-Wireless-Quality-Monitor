import json
import sqlite3
import unittest
from contextlib import closing
from unittest.mock import patch
import zlib

from awqm.rf_history import RawHistory
from awqm.rf_rollup import Rollups
from test_rf_cluster_analysis import row


class WeeklyRfRollups(unittest.TestCase):
    def setUp(self):
        self.db=self.enterContext(closing(sqlite3.connect(":memory:")))
        self.raw=RawHistory(self.db)
        self.roll=Rollups(self.raw)

    def build(self, rows, start=3600):
        self.raw.save(rows, membership_at=lambda *_: "A")
        self.assertTrue(self.roll.build(group="A",band="5GHz",bucket=start,step=3600,watermark=start+3600))

    def read(self, scope=None, **kw):
        return self.roll.closed_hour_coverage(group="A",band="5GHz",start=3600,end=14400,
                                              admitted_hours=scope or {3600:{"gen-a"}},**kw)

    def test_read_uses_only_closed_hour_summary_and_exact_generation(self):
        self.build([row("utilization",v,3600+t,controller=controller,radio=radio)
                    for radio,controller,offset,pair in (
                        ("r-a","gen-a",0,(75,80)),("r-b","gen-b",0,(10,15)),
                    ) for t,v in zip((offset,offset+60),pair)])
        self.raw.save([row("utilization",99,7230,controller="gen-a",radio="raw-only")],membership_at=lambda *_:"A")
        seen=[]
        self.db.set_trace_callback(seen.append)
        self.assertEqual(self.read({3600:{"gen-a"},7200:{"gen-a"}}),[(3600,60,60)])
        self.assertEqual(self.read({3600:{"gen-b"}}),[(3600,60,0)])
        self.assertEqual(self.read({3600:{"not-member"}}),[(3600,0,0)])
        self.assertFalse(any("rf_raw_v1" in q for q in seen))

    def test_rebuilt_hour_not_inferred_from_late_raw(self):
        self.build([row("utilization",90,3620,controller="gen-a",radio="r-a"),
                    row("utilization",90,3680,controller="gen-a",radio="r-a")])
        self.assertEqual(self.read(),[(3600,60,60)])
        self.raw.save([row("utilization",55,3740,controller="gen-a",radio="r-a")],membership_at=lambda *_:"A")
        self.assertEqual(self.read(),[])

    def test_corrupt_oversized_and_bad_intervals_withheld(self):
        self.build([row("utilization",90,3620,controller="gen-a",radio="r-a"),
                    row("utilization",90,3680,controller="gen-a",radio="r-a")])
        with patch("awqm.rf_rollup._WEEKLY_BUCKET_BYTES",8):
            self.assertEqual(self.read(),[(3600,None,None)])
        invalid = {"v":1,"start":3600,"end":7200,"radios":{"r-a":{"s":[["gen-a",44,{},None,60,[[75,120]]]]}}}
        for blob in (zlib.compress(json.dumps(invalid).encode()), b"not a summary"):
            self.db.execute("UPDATE rf_rollup_summary_v1 SET summary=?",(blob,))
            self.assertEqual(self.read(),[(3600,None,None)])

    def test_window_bounds_and_global_budget(self):
        self.build([row("utilization",95,3620,controller="gen-a",radio="r-a"),
                    row("utilization",85,3680,controller="gen-a",radio="r-a")])
        seen=[]
        self.db.set_trace_callback(seen.append)
        with patch("awqm.rf_rollup._WEEKLY_TOTAL_BYTES",1):
            self.assertEqual(self.read(),[(3600,None,None)])
        self.assertFalse(any("SELECT summary FROM" in sql for sql in seen))
        with self.assertRaises(ValueError):
            self.read({3601:{"gen-a"}})
        with self.assertRaises(ValueError):
            self.roll.closed_hour_coverage(group="A",band="5GHz",start=3600,end=3600*170,
                                           admitted_hours={3600:{"gen-a"}})
