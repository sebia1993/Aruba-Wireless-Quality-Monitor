"""Synthetic single-file modern RF atomic execution; not a production route."""
from contextlib import closing
import sqlite3
from unittest import TestCase

from test_manual_history_modern_evidence import ModernEvidenceTests
from awqm.manual_history_plan import PlanRejected
from awqm.storage import day_start


class ModernAtomicTests(TestCase):
    setUp=ModernEvidenceTests.setUp
    read=ModernEvidenceTests.read
    def execute(self, proof, active=lambda: True, protect=lambda: True):
        from awqm.manual_history_modern_atomic import _delete_modern_selected
        with closing(sqlite3.connect(self.file)) as db:
            return _delete_modern_selected(db,self.live,proof,active=active,protect=protect)

    def test_exact_dates_all_tables_unselected_day_and_backup_preserved(self):
        from awqm.manual_history_modern_evidence import _PARTITIONS
        proof=self.read()
        original=(self.backup/self.file.name).read_bytes()
        self.assertEqual(self.execute(proof),"completed")
        with closing(sqlite3.connect(self.file)) as db:
            for table,column in _PARTITIONS:
                self.assertEqual(db.execute(f"SELECT count(*) FROM {table} WHERE {column}<?",
                                            (day_start("20261112"),)).fetchone(),(0,))
                self.assertGreater(db.execute(f"SELECT count(*) FROM {table}").fetchone()[0],0)
        self.assertEqual((self.backup/self.file.name).read_bytes(),original)

    def test_unapproved_or_changed_proof_no_mutation(self):
        original=self.file.read_bytes()
        proof=self.read()
        self.assertEqual(self.execute(proof,protect=lambda:False),"protected")
        self.assertEqual(self.file.read_bytes(),original)
        with closing(sqlite3.connect(self.file)) as db,db:
            db.execute("UPDATE rf_hourly_v2 SET util_sum=99 WHERE day_start=?",(day_start("20261111"),))
        changed=self.file.read_bytes()
        with self.assertRaises(PlanRejected):self.execute(proof)
        self.assertEqual(self.file.read_bytes(),changed)

    def test_lost_authority_mid_delete_rolls_back(self):
        original=self.file.read_bytes()
        proof=self.read()
        checks=0
        statements=[]
        def approved():
            nonlocal checks
            checks+=1
            return checks<5
        from awqm.manual_history_modern_atomic import _delete_modern_selected
        with closing(sqlite3.connect(self.file)) as db:
            db.set_trace_callback(statements.append)
            with self.assertRaises(PlanRejected):
                _delete_modern_selected(db,self.live,proof,active=approved,protect=lambda:True)
        self.assertTrue(any("DELETE FROM rf_hourly_v2" in sql for sql in statements))
        self.assertEqual(self.file.read_bytes(),original)
