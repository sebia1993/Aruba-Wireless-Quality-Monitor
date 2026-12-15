from contextlib import closing
from dataclasses import replace
import sqlite3
import unittest

from awqm.rf_history import RawHistory
from awqm.rf_metrics import rankings
from awqm.rf_rollup import Rollups, compute_group_client_peak, exact_p95, metric_frequencies
from test_rf_cluster_analysis import row


class RollupTests(unittest.TestCase):
    def test_business_rank_keeps_only_weekday_09_inclusive_18_exclusive(self):
        from datetime import datetime

        def ts(date_time):
            return int(datetime.fromisoformat(f"2026-12-{date_time}+09:00").timestamp())

        def sample(date_time, value):
            return row("utilization",value,ts(date_time))

        points = [sample("11T07:59:59",99), sample("11T08:00:00",10),
                  sample("11T08:01:00",20), sample("11T16:59:59",80),
                  sample("11T17:00:00",100), sample("12T10:00:00",94),
                  sample("13T10:00:00",95), sample("14T08:00:00",50)]
        start, end = ts("11T07:00:00"), ts("14T09:00:00")
        with closing(sqlite3.connect(":memory:")) as db, db:
            raw = RawHistory(db)
            roll = Rollups(raw)
            raw.save(points,membership_at=lambda *_:"A")
            def rank(**kw):
                return roll.rank(group="A",band="5GHz",start=start,end=end,
                                 business_hours=True,include_meta=True,**kw)
            observed = rank(max_step=0)
            metric = observed["utilization"][0]
            self.assertEqual(metric["utilization"]["count"],4)
            self.assertEqual(metric["utilization"]["mean"],40)
            self.assertEqual(metric["utilization"]["p95"],80)
            self.assertEqual(metric["utilization"]["peak"]["at"],ts("11T16:59:59"))
            self.assertEqual(metric["observed_seconds"],60)
            for t in ("11T07:00:00","11T08:00:00","11T16:00:00","11T17:00:00",
                      "12T10:00:00","13T10:00:00","14T08:00:00"):
                roll.build(group="A",band="5GHz",bucket=ts(t),step=3600,watermark=end)
            self.assertEqual(rank(max_step=86400)["utilization"],observed["utilization"])
            weekend=roll.rank(group="A",band="5GHz",start=ts("12T00:00:00"),
                              end=ts("14T00:00:00"),business_hours=True)
            self.assertEqual(weekend["utilization"],[])

    def test_group_peak_uses_exact_same_historical_members_at_each_event(self):
        def members(at):
            return {"a","b"} if at<110 else {"a","c"}
        values = [[80,"a",36,3,1],[85,"b",36,4,1],
                  [105,"a",36,90,1],[112,"c",36,80,1],
                  [155,"a",36,1,1],[160,"c",36,2,1]]
        out=compute_group_client_peak(values,expected_members=2,members_at=members)
        self.assertEqual(out["status"],"complete")
        self.assertEqual((out["max"],out["at"],out["observed_members"]),(7,80,2))

    def _query(self,store,start,end):
        results=[]
        for step in (0,300,3600):
            rows=list(store.read(group="A",band="5GHz",start=start,end=end,max_step=step))
            results.append(rankings(rows,group="A",start=start,end=end))
        self.assertEqual(results[0],results[1])
        self.assertEqual(results[0],results[2])
        return results[0]

    def test_exact_percentile_counterexample(self):
        for b_high,answer in ((0,10),(1,90)):
            with self.subTest(b_high=b_high), closing(sqlite3.connect(":memory:")) as db, db:
                raw=RawHistory(db)
                roll=Rollups(raw)
                fr=[row("utilization",v,t) for t,v in enumerate([10]*18+[90]*2)]
                sr=[row("utilization",v,300+t) for t,v in enumerate([10]*(20-b_high)+[90]*b_high)]
                self.assertEqual((exact_p95(metric_frequencies(fr)),exact_p95(metric_frequencies(sr))),(90,10))
                raw.save(fr+sr,membership_at=lambda *_:"A")
                for at,step in ((0,300),(300,300),(0,3600)):
                    self.assertTrue(roll.build(group="A",band="5GHz",bucket=at,step=step,watermark=3600))
                self.assertEqual(self._query(roll,0,3600)["utilization"][0]["utilization"]["p95"],answer)
                self._query(roll,5,350)

    def test_late_observation_invalidates_and_rebuilds_both_levels(self):
        with closing(sqlite3.connect(":memory:")) as db, db:
            raw=RawHistory(db)
            roll=Rollups(raw)
            args=dict(group="A",band="5GHz",bucket=0,watermark=3600)
            first=row("utilization",80,250)
            second=row("utilization",88,310)
            raw.save([first],membership_at=lambda *_:"A")
            for step in (300,3600):
                roll.build(**args,step=step)
            raw.save([second],membership_at=lambda *_:"A")
            self.assertEqual(db.execute("SELECT step FROM rf_rollup_v1").fetchall(),[(300,)])
            self.assertEqual(self._query(roll,0,3600)["utilization"][0]["congested_seconds"],60)
            self.assertTrue(roll.build(**args,step=3600))
            self.assertEqual(self._query(roll,0,3600)["utilization"][0]["congested_seconds"],60)

    def test_conflict_invalidates_stored_winner_and_remains_withheld(self):
        with closing(sqlite3.connect(":memory:")) as db, db:
            raw=RawHistory(db)
            roll=Rollups(raw)
            first=row("utilization",80,250)
            raw.save([first],membership_at=lambda *_:"A")
            roll.build(group="A",band="5GHz",bucket=0,step=300,watermark=3600)
            raw.save([replace(first,group="B",controller="B2",key="other")],membership_at=lambda *_:"B")
            self.assertFalse(self._query(roll,0,3600)["utilization"])

    def test_partial_future_and_wrong_resolution_refused(self):
        with closing(sqlite3.connect(":memory:")) as db, db:
            roll=Rollups(RawHistory(db))
            for at,step,watermark in ((0,300,299),(5,300,305),(0,60,3600)):
                with self.assertRaises(ValueError):
                    roll.build(group="A",band="5GHz",bucket=at,step=step,watermark=watermark)

    def test_partial_boundaries_and_channel_detour(self):
        data=[row("utilization",90,0),row("utilization",85,60),
              row("utilization",90,90,channel=48),row("utilization",90,120,channel=44),
              row("utilization",80,180,channel=44)]
        result=rankings(data,group="A",band="5GHz",channel=44,start=30,end=150)
        v=result["utilization"][0]
        self.assertEqual(v["utilization"]["count"],2)
        self.assertEqual((v["congested_seconds"],v["observed_seconds"]),(60,60))
