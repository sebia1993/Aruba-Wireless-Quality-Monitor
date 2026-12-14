import tempfile
import unittest
from unittest.mock import patch

from awqm.diagnostic_view import DiagnosticView
from awqm.rf_history import RawHistory
from awqm.rf_rollup import Rollups
from awqm.rf_store import RFStore
from awqm.storage import Store, day_start
from test_rf_cluster_analysis import row

DAY = day_start("20261211")
HOUR = DAY+9*3600
NOW = day_start("20261213")+60


class WeeklyRfStoreTests(unittest.TestCase):
    def setUp(self):
        root=self.enterContext(tempfile.TemporaryDirectory())
        self.store=Store(root)
        self.addCleanup(self.store.close)
        self.rf=RFStore(self.store)
        self.rf.initialize()
        with self.store._db(self.rf.path) as db:
            db.executemany("INSERT INTO rf_group_v1 VALUES(?,?,?)",[("A","Group A",NOW),("B","Group B",NOW)])
            db.executemany("INSERT INTO rf_generations_v1 VALUES(?,?,?)",[
                ("WLC-1","proof-1","gen-a"),("WLC-2","proof-2","gen-b"),("WLC-3","proof-3","gen-c"),
                ("WLC-4","proof-4","gen-d"),("WLC-5","proof-5","gen-e"),
            ])
            db.executemany("INSERT INTO rf_membership_v1 VALUES(?,?,?,?)",[
                ("gen-a","A",HOUR-3600,None),("gen-b","A",HOUR+1,None),
                ("retired-old","A",0,None),("gen-c","A",HOUR-3600,None),
                ("gen-d","B",HOUR-3600,None),("gen-e","A",HOUR-3600,None),
            ])
            db.executemany("INSERT INTO rf_retired_generations_v1 VALUES(?,?,?)",
                           [("retired-old","WLC-1",HOUR),("gen-e","WLC-5",HOUR)])
            raw=RawHistory(db,initialize=False)
            roll=Rollups(raw,initialize=False)
            for at in (HOUR,HOUR+3600):
                for generation, value in (("gen-a",30),("gen-b",90),("gen-c",99),("gen-e",100),("retired-old",100)):
                    raw.save([row("utilization",value,at+t,controller=generation,radio=generation)
                              for t in (30,90)],membership_at=lambda *_:"A")
                roll.build(group="A",band="5GHz",bucket=at,step=3600,watermark=NOW)

    def test_scope_and_whole_hour_admission_on_real_summaries(self):
        scope=self.rf.weekly_rf_scope("A",("WLC-1","WLC-2","WLC-4","WLC-5"))
        self.assertEqual(scope,(("gen-a",HOUR-3600),("gen-b",HOUR+1)))
        value=self.rf.weekly_rf_heatmap(group="A",band="5GHz",now=NOW,
                                       registered_slots=("WLC-1","WLC-2","WLC-4","WLC-5"),
                                       issued_scope=scope)
        morning, later=value["days"][4]["hours"][9:11]
        self.assertEqual((morning["observed_radio_seconds"],morning["congested_percent"]),(60,0.0))
        self.assertEqual((later["observed_radio_seconds"],later["congested_percent"]),(120,50.0))
        self.assertFalse(any(value in str(morning) for value in ("gen-a","WLC-1")))

    def test_off_scope_and_revoked_owner_never_used(self):
        with self.assertRaisesRegex(ValueError,"RF group unavailable"):
            self.rf.weekly_rf_scope("A",("WLC-4","WLC-5"))
        scope=self.rf.weekly_rf_scope("A",("WLC-1","WLC-2"))
        with self.store._db(self.rf.path) as writer:
            writer.execute("UPDATE rf_membership_v1 SET end_at=? WHERE controller='gen-a'",(NOW,))
        with self.assertRaisesRegex(ValueError,"scope changed"):
            self.rf.weekly_rf_heatmap(group="A",band="5GHz",now=NOW,
                                      registered_slots=("WLC-1","WLC-2"),issued_scope=scope)

    def test_membership_change_during_read_rechecked_after_snapshot(self):
        original=Rollups.closed_hour_coverage
        scope=self.rf.weekly_rf_scope("A",("WLC-1","WLC-2"))

        def revoke(roll, **kwargs):
            result=original(roll,**kwargs)
            with self.store._db(self.rf.path) as writer:
                writer.execute("UPDATE rf_membership_v1 SET end_at=? WHERE controller='gen-a'",(NOW,))
            return result
        with patch.object(Rollups,"closed_hour_coverage",new=revoke):
            with self.assertRaisesRegex(ValueError,"scope changed"):
                self.rf.weekly_rf_heatmap(group="A",band="5GHz",now=NOW,
                                          registered_slots=("WLC-1","WLC-2"),issued_scope=scope)


    def test_view_cache_is_scoped_and_revocation_is_seen_on_cache_hit(self):
        view=DiagnosticView(self.store, lambda: NOW)
        options={"group":"A","band":"5GHz","registered_slots":("WLC-1","WLC-2"),"grant":"service:fixture-session"}
        original=RFStore.weekly_rf_heatmap
        with patch.object(RFStore,"weekly_rf_heatmap",autospec=True,side_effect=original) as read:
            first=view.weekly_rf(**options)
            self.assertEqual(first["coverage"]["observed_hours"],2)
            first["coverage"]["observed_hours"]=100
            self.assertEqual(view.weekly_rf(**options)["coverage"]["observed_hours"],2)
            self.assertEqual(read.call_count,1)
            view.weekly_rf(**(options|{"grant":"service:other-session"}))
            view.weekly_rf(**(options|{"business_hours":True}))
            self.assertEqual(read.call_count,3)
            with self.store._db(self.rf.path) as writer:
                writer.execute("UPDATE rf_membership_v1 SET end_at=? WHERE controller='gen-a'",(NOW,))
            latest=view.weekly_rf(**options)
            self.assertEqual(latest["coverage"]["observed_hours"],1)
            self.assertEqual(read.call_count,4)
            view.reset_operator_daily_peaks()
            view.weekly_rf(**options)
            self.assertEqual(read.call_count,5)


class WeeklyRfCompareStore(unittest.TestCase):
    def setUp(self):
        WeeklyRfStoreTests.setUp(self)
        self.curr=day_start("20261214")
        self.prev=self.curr-7*86400
        self.now=self.curr+2*3600+15
        with self.store._db(self.rf.path) as db:
            db.execute("UPDATE rf_membership_v1 SET start_at=? WHERE controller='gen-a'",(self.prev-3600,))
            db.execute("UPDATE rf_membership_v1 SET start_at=? WHERE controller='gen-b'",(self.curr-3600,))
            raw=RawHistory(db,initialize=False)
            roll=Rollups(raw,initialize=False)
            for week_at in (self.curr,self.prev):
                for hour in (0,1):
                    at=week_at+hour*3600
                    for gen,val in (("gen-a", 90 if week_at==self.prev or hour else 20),("gen-b",99)):
                        raw.save([row("utilization",val,at+t,controller=gen,radio=gen)
                                  for t in (30,90)],membership_at=lambda *_:"A")
                    roll.build(group="A",band="5GHz",bucket=at,step=3600,watermark=self.now)

    def compare(self, **kw):
        slots=("WLC-1","WLC-2")
        scope=self.rf.weekly_rf_scope("A",slots)
        return self.rf.weekly_rf_comparison(group="A",band="5GHz",now=self.now,
                                            registered_slots=slots,issued_scope=scope,**kw)

    def test_exact_same_certified_scope_in_both_weeks(self):
        comparison=self.compare()
        self.assertEqual((comparison["status"],comparison["change_percent"]),("compared",-50.0))
        self.assertEqual(comparison["coverage"]["matched_hours"],2)
        self.assertEqual(comparison["current"]["observed_radio_seconds"],120)
        self.assertEqual(comparison["previous"]["observed_radio_seconds"],120)
        self.assertEqual(comparison["current"]["congested_radio_seconds"],60)
        self.assertNotIn("gen-",str(comparison))

    def test_one_budget_covers_two_reads_and_no_ineligible_reads(self):
        budgets=[]
        original=Rollups.closed_hour_coverage

        def track(roll, **kwargs):
            budgets.append(kwargs["read_budget"])
            return original(roll,**kwargs)
        with patch.object(Rollups,"closed_hour_coverage",new=track):
            self.assertEqual(self.compare(business_hours=True)["status"],"no_eligible_hours")
            self.assertFalse(budgets)
            self.compare()
        self.assertEqual(len(budgets),2)
        self.assertIs(budgets[0],budgets[1])

    def test_comparison_cache_distinguishes_mode_and_closed_hour(self):
        clock=[self.now]
        view=DiagnosticView(self.store,lambda:clock[0])
        opts={"group":"A","band":"5GHz","registered_slots":("WLC-1","WLC-2"),"grant":"service:fixture-session"}
        original=RFStore.weekly_rf_comparison
        with patch.object(RFStore,"weekly_rf_comparison",autospec=True,side_effect=original) as reader:
            self.assertEqual(view.weekly_rf(**opts,comparison=True)["change_percent"],-50)
            self.assertEqual(view.weekly_rf(**opts,comparison=True)["change_percent"],-50)
            self.assertIn("days",view.weekly_rf(**opts))
            self.assertEqual(reader.call_count,1)
            clock[0]+=3600
            self.assertEqual(view.weekly_rf(**opts,comparison=True)["status"],"partial_coverage")
            self.assertEqual(reader.call_count,2)


class RepeatRfStoreTests(unittest.TestCase):
    def setUp(self):
        WeeklyRfStoreTests.setUp(self)
        self.ap="lab:02:00:00:00:aa:01"
        self.other="lab:02:00:00:00:aa:02"
        self.site_hours=(HOUR,HOUR+3600)
        with self.store._db(self.rf.path) as db:
            db.execute("DELETE FROM rf_raw_v1 WHERE group_id='A'")
            raw=RawHistory(db,initialize=False)
            roll=Rollups(raw,initialize=False)
            for at in self.site_hours:
                data=[]
                for ap,slot,value in ((self.ap,0,85),(self.ap,1,90),(self.other,0,95)):
                    rid=f"{ap}:{slot}"
                    data.extend(row("utilization",value,at+t,controller="gen-a",radio=rid) for t in (12,72))
                    db.execute("INSERT OR REPLACE INTO rf_radio_catalog_v1 VALUES(?,?,?,?,?,?,?)",
                               ("A",rid,ap,"Fixture AP",slot,"gen-a",at+72))
                # Registered elsewhere, or not admitted in the selected group.
                data.extend(row("utilization",99,at+t,controller="gen-d",radio="foreign") for t in (15,75))
                raw.save(data,membership_at=lambda *_:"A")
                roll.build(group="A",band="5GHz",bucket=at,step=3600,watermark=NOW)

    def read(self):
        slots=("WLC-1","WLC-4")
        scope=self.rf.weekly_rf_scope("A",slots)
        return self.rf.weekly_rf_recurrent_aps(group="A",band="5GHz",now=NOW,registered_slots=slots,issued_scope=scope)

    def test_same_name_distinct_physical_aps_and_bounded_hours(self):
        out=self.read()
        self.assertEqual(out["coverage"]["observed_hours"],2)
        self.assertEqual(out["candidate_count"],2)
        self.assertEqual([r["congested_hours"] for r in out["rows"]],[2,2])
        self.assertEqual([r["congested_radio_seconds"] for r in out["rows"]],[240,120])
        self.assertNotIn(self.ap,str(out))
        self.assertNotIn("gen-a",str(out))

    def test_invalid_attribution_is_withheld_not_clean(self):
        with self.store._db(self.rf.path) as db:
            db.execute("UPDATE rf_radio_catalog_v1 SET ap_id=? WHERE radio=?",
                       (self.other,self.ap+":0"))
        out=self.read()
        self.assertEqual((out["coverage"]["observed_hours"],out["coverage"]["withheld_hours"]),(0,2))
        self.assertEqual(out["rows"],[])

    def test_catalog_cap_does_not_return_a_biased_top_five(self):
        with patch("awqm.rf_store._REPEAT_RF_CATALOG_LIMIT",2):
            out=self.read()
        self.assertEqual((out["status"],out["candidate_count"],out["rows"]),("capacity",None,[]))

    def test_recurrent_cache_does_not_share_heatmap_access(self):
        view=DiagnosticView(self.store,lambda:NOW)
        options={"group":"A","band":"5GHz","registered_slots":("WLC-1","WLC-4"),"grant":"service:fixture-session"}
        original=RFStore.weekly_rf_recurrent_aps
        with patch.object(RFStore,"weekly_rf_recurrent_aps",autospec=True,side_effect=original) as read:
            self.assertIn("days",view.weekly_rf(**options))
            first=view.weekly_rf(**options,recurrent=True)
            self.assertEqual(first["candidate_count"],2)
            first["rows"].clear()
            self.assertEqual(len(view.weekly_rf(**options,recurrent=True)["rows"]),2)
            self.assertEqual(read.call_count,1)
            with self.assertRaises(ValueError):
                view.weekly_rf(**options,recurrent=True,comparison=True)
