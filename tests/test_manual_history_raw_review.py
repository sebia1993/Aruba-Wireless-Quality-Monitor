"""Actual Store WAL, raw-inclusive backup and immutable raw approval proof."""
from contextlib import closing
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase

from awqm.maintenance import verified_backup
from awqm.manual_history_plan import ManualHistoryPlanner,PlanRejected
from awqm.manual_history_raw_review import review_raw_date_backup
from awqm.quality_ledger import QualityLedger
from awqm.storage import Store,day_start
from test_retention import sample


class RawBackupReview(TestCase):
    def setUp(self):
        self.root=Path(self.enterContext(TemporaryDirectory())).resolve()
        self.data=self.root/"data"
        self.backup=self.root/"backup"/"fixture-raw"
        self.now=day_start("20261222")
        self.days=("20261031","20261101")
        self.idle=lambda:True
        self.owner=lambda:"fixture"
        with Store(self.data,mode="diagnostic") as store:
            QualityLedger(store)
            for day in (*self.days,"20261102"):
                store.save(sample(day_start(day)+3600))
            for day in self.days:
                store.aggregate_day(day,day_start("20261103"))
            verified_backup(store,self.backup,include_aggregates=True,include_raw=True,
                usage=lambda _:SimpleNamespace(total=10**12,free=10**11))
        self.planner=ManualHistoryPlanner(self.data,wall_clock=lambda:self.now)

    def proof(self,kinds=("raw",)):
        p=self.planner.preview(self.days,kinds,owner=self.owner,quiescent=self.idle)
        return review_raw_date_backup(self.root,self.backup,p,owner=self.owner,quiescent=self.idle,
                                      wall_clock=lambda:self.now)

    def snapshot(self):
        return {p.relative_to(self.root):p.read_bytes() for p in self.root.rglob("*") if p.is_file()}

    def test_real_cross_month_store_backup_matches_but_normal_wal_never_enters_writer(self):
        before=self.snapshot()
        self.assertEqual(self.proof().public(),{
            "raw_rows_by_day":(("20261031",1),("20261101",1)),"verified_backup":True,
            "actual_reclaimed_bytes":None,"execution_available":False,
            "execution_hold":"atomic_raw_retirement_unqualified","wal_atomicity_blocked":True})
        self.assertEqual(self.snapshot(),before)

    def test_raw_tamper_or_mixed_approval_is_not_partial(self):
        with self.assertRaises(PlanRejected):
            self.proof(("raw","hourly"))
        copied=self.backup/"radio_20261101.db"
        copied.write_bytes(b"changed synthetic raw copy")
        before=self.snapshot()
        with self.assertRaises(PlanRejected):
            self.proof()
        self.assertEqual(self.snapshot(),before)

    def test_protected_operator_record_blocks_entire_selection(self):
        with closing(sqlite3.connect(self.data/"ap-focus.db")) as db:
            db.executescript("CREATE TABLE episode(fixture); CREATE TABLE note(fixture); "
                             "CREATE TABLE ap_location(fixture); INSERT INTO note VALUES ('retained fixture')")
            db.commit()
        before=self.snapshot()
        with self.assertRaises(PlanRejected):
            self.proof()
        self.assertEqual(self.snapshot(),before)

    def test_known_lookup_index_is_accepted_but_not_a_same_named_replacement(self):
        from awqm.manual_history_execution import _schema
        monthly=self.data/"radio_5m_202610.db"
        with closing(sqlite3.connect(monthly)) as db:
            _schema(db)
            db.execute("DROP INDEX idx_aggregate_radio_time")
            db.execute("CREATE INDEX idx_aggregate_radio_time ON radio_aggregate(bucket,radio_id)")
            with self.assertRaises(PlanRejected):
                _schema(db)
