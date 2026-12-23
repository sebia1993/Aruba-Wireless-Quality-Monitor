"""Reviewed outcomes survive; automatic RF correlation does not survive a reset."""
from contextlib import closing
import json
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import unittest

from awqm import data_reset_history
from awqm.common_incidents import CommonIncidents
from awqm.incidents import ReviewConflict
from awqm.quality_ledger import QualityLedger
from awqm.storage import Store
from awqm.uninstall_scope import ScopeUnsafe
from test_incidents import feed


class RFCoreHistory(unittest.TestCase):
    def setUp(self):
        tmp=TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root=Path(tmp.name)
        with closing(Store(self.root,recover=False)) as store:
            ledger=QualityLedger(store)
            CommonIncidents(store)
            self.old=feed(store,ledger,1000)["incident_id"]
            r=ledger.incidents.detail(self.old)["revision"]
            ledger.incidents.review(self.old,r,"old-request","owner","supported","radio_evidence","RF04")
        self.db=sqlite3.connect(self.root/"core.db")
        self.addCleanup(self.db.close)
        self.db.execute("PRAGMA foreign_keys=ON")
        self.db.execute("INSERT INTO rf_common_incidents VALUES('fixture-parent',1000,990,1010,'{}')")
        self.db.execute("INSERT INTO rf_common_incident_children VALUES(?,'fixture-parent',?)",(self.old,r))
        self.db.commit()

    def partition(self):
        reset=getattr(data_reset_history,"clear_core_rf_history",None)
        self.assertTrue(callable(reset),"RF incident reset must separate accepted manual reviews")
        reset(self.db)

    def test_review_archived_but_automatic_records_and_correlations_are_gone(self):
        db=self.db
        db.execute("BEGIN IMMEDIATE")
        self.partition()
        self.partition()
        [(kind,request,scope,action,actor,note,details)]=db.execute("""SELECT kind,request_id,scope,
            action,actor,note,details FROM reset_retained_actions""")
        self.assertEqual((kind,request,scope,action,actor,note),
                         ("rf","owner:old-request","w1","supported","owner","radio_evidence"))
        self.assertEqual(json.loads(details),{"incident_id":self.old,"evidence_rev":1,"candidate":"RF04"})
        for table in ("rf_incident_reviews","rf_incident_events","rf_incidents",
                      "rf_common_incident_children","rf_common_incidents"):
            self.assertEqual(db.execute(f"SELECT COUNT(*) FROM {table}").fetchone(),(0,),table)
        self.assertEqual(db.execute("SELECT COUNT(*) FROM radio_quality_latest").fetchone(),(1,))
        db.rollback()
        self.assertTrue(db.execute("SELECT 1 FROM rf_incident_reviews").fetchone())

    def test_parent_schema_partial_or_unsafe_trigger_is_refused_without_writing(self):
        db=self.db
        db.execute("BEGIN IMMEDIATE")
        db.execute("DROP TABLE rf_common_incident_children")
        with self.assertRaises(ScopeUnsafe):
            self.partition()
        self.assertTrue(db.execute("SELECT 1 FROM rf_incidents").fetchone())
        db.rollback()
        db.execute("CREATE TRIGGER fixture AFTER DELETE ON rf_incidents BEGIN DELETE FROM latest; END")
        db.execute("BEGIN IMMEDIATE")
        with self.assertRaises(ScopeUnsafe):
            self.partition()
        self.assertTrue(db.execute("SELECT 1 FROM rf_incident_reviews").fetchone())

    def test_archived_request_may_not_review_a_new_incident_for_the_same_actor(self):
        self.db.execute("BEGIN IMMEDIATE")
        self.partition()
        data_reset_history.clear_core_radio_history(self.db)
        self.db.commit()
        with closing(Store(self.root,recover=False)) as store:
            ledger=QualityLedger(store)
            ident=feed(store,ledger,2000)["incident_id"]
            self.assertNotEqual(ident,self.old)
            rev=ledger.incidents.detail(ident)["revision"]
            with self.assertRaises(ReviewConflict):
                ledger.incidents.review(ident,rev,"old-request","owner","supported","radio_evidence","RF04")
            self.assertTrue(ledger.incidents.review(
                ident,rev,"old-request","other","supported","radio_evidence","RF04")["recorded"])

    def test_same_transaction_retains_both_hang_and_rf_manual_records(self):
        from awqm.hang_store import HangStore
        from test_hang_store import AP, sample
        with closing(Store(self.root,recover=False)) as store:
            hang=HangStore(store,clock=lambda:1150)
            hang.record_observation(sample(at=1120))
            hang.operator_action(dict(request_id="old-request",action_type="REPORT",ap_key=AP,
                                      symptom_type="DATA_STALL",action_utc=1100,note="fixture memo"),
                                 actor="owner")
        db=self.db
        db.execute("BEGIN IMMEDIATE")
        data_reset_history.clear_core_hang_history(db)
        self.partition()
        self.assertEqual(db.execute("SELECT kind,note FROM reset_retained_actions ORDER BY kind").fetchall(),
                         [("hang","fixture memo"),("rf","radio_evidence")])
        self.assertFalse(db.execute("SELECT 1 FROM hang_events UNION ALL SELECT 1 FROM rf_incident_events").fetchone())
