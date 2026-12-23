"""One transaction for modern and legacy RF; no production writer capability."""
from contextlib import closing
import sqlite3
from unittest import TestCase

import test_manual_history_modern_evidence as fixtures
from awqm.manual_history_plan import PlanRejected
from awqm.manual_history_evidence import _closed_file
from awqm.storage import AGG_SCHEMA,day_start
from awqm.manual_history_atomic import _ShardDay


class MixedAtomicTests(TestCase):
    def setUp(self):
        fixtures.ModernEvidenceTests.setUp(self)
        self.legacy=self.live/"radio_1h_202611.db"
        with closing(sqlite3.connect(self.legacy)) as db,db:
            db.execute(AGG_SCHEMA)
            db.executemany("INSERT INTO radio_aggregate VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                [(day_start(day),"fixture","e","5",36,"source",1,1,0,0,0,0,0,0,0,None,None,None,0)
                    for day in ("20261111","20261112")])
        self.modern=self.read()
        self.stamp=_closed_file(self.legacy)
        self.legacy_rows=(_ShardDay("20261111","hourly",self.legacy.name,day_start("20261111"),1),)
        self.before=(self.file.read_bytes(),self.legacy.read_bytes())

    read=fixtures.ModernEvidenceTests.read

    def execute(self,active=lambda:True,protect=lambda:True,trace=None):
        from awqm.manual_history_mixed_atomic import delete_mixed_modern_legacy
        with closing(sqlite3.connect(self.file.as_uri()+"?mode=rw",uri=True)) as db:
            if trace:db.set_trace_callback(trace)
            return delete_mixed_modern_legacy(db,self.live,self.modern,
                legacy_stamps=((self.legacy.name,self.stamp),),legacy_rows=self.legacy_rows,
                active=active,protect=protect)

    def test_one_transaction_and_retained_days(self):
        trace=[]
        self.assertEqual(self.execute(trace=trace.append),"completed")
        self.assertEqual(sum(x.startswith("BEGIN") for x in trace),1)
        self.assertEqual(sum(x.startswith("COMMIT") for x in trace),1)
        with closing(sqlite3.connect(self.legacy)) as db:
            self.assertEqual(db.execute("SELECT bucket FROM radio_aggregate").fetchall(),
                [(day_start("20261112"),)])
        from awqm.manual_history_modern_evidence import _PARTITIONS
        with closing(sqlite3.connect(self.file)) as db:
            for table,column in _PARTITIONS:
                self.assertEqual(db.execute(f"SELECT count(*) FROM {table} WHERE {column}<?",
                    (day_start("20261112"),)).fetchone(),(0,))
                self.assertGreater(db.execute(f"SELECT count(*) FROM {table}").fetchone()[0],0)

    def test_revoke_during_legacy_delete_rolls_back_modern_too(self):
        current=True
        statements=[]
        def trace(sql):
            nonlocal current
            statements.append(sql)
            if sql.startswith("DELETE FROM rf1.radio_aggregate"):current=False
        with self.assertRaises((PlanRejected,sqlite3.Error)):
            self.execute(active=lambda:current,trace=trace)
        self.assertTrue(any(sql.startswith("DELETE FROM main.rf_hourly_v2") for sql in statements))
        self.assertTrue(any(sql.startswith("DELETE FROM rf1.radio_aggregate") for sql in statements))
        self.assertEqual((self.file.read_bytes(),self.legacy.read_bytes()),self.before)

    def test_protected_and_changed_count_never_delete(self):
        self.assertEqual(self.execute(protect=lambda:False),"protected")
        self.assertEqual((self.file.read_bytes(),self.legacy.read_bytes()),self.before)
        self.legacy_rows=(_ShardDay("20261111","hourly",self.legacy.name,day_start("20261111"),2),)
        with self.assertRaises(PlanRejected):self.execute()
        self.assertEqual((self.file.read_bytes(),self.legacy.read_bytes()),self.before)

    def test_wrong_file_or_foreign_schema_is_never_a_writer(self):
        with closing(sqlite3.connect(self.legacy)) as db,db:
            db.execute("CREATE TRIGGER fixture AFTER DELETE ON radio_aggregate BEGIN DELETE FROM radio_aggregate; END")
        changed=(self.file.read_bytes(),self.legacy.read_bytes())
        self.stamp=_closed_file(self.legacy)
        with self.assertRaises(PlanRejected):self.execute()
        self.assertEqual((self.file.read_bytes(),self.legacy.read_bytes()),changed)

    def test_wal_participant_rejected_before_mutation(self):
        with closing(sqlite3.connect(self.legacy)) as db:
            self.assertEqual(db.execute("PRAGMA journal_mode=WAL").fetchone(),("wal",))
        changed=(self.file.read_bytes(),self.legacy.read_bytes())
        self.stamp=_closed_file(self.legacy)
        with self.assertRaises(PlanRejected):self.execute()
        self.assertEqual((self.file.read_bytes(),self.legacy.read_bytes()),changed)
