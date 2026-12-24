"""Execution tests on real synthetic SQLite, no application/runtime paths."""
from contextlib import closing, contextmanager
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
from unittest import TestCase
from awqm.manual_history_plan import ManualHistoryPlanner, PlanRejected
from awqm.manual_history_execution import execute_approved_aggregate_days, DayProtection
from awqm.storage import AGG_SCHEMA, day_start


class ManualHistoryExecutionTest(TestCase):
    def setUp(self):
        root = self.root = Path(self.enterContext(TemporaryDirectory()))
        self.path = root / "radio_1h_202611.db"
        with closing(sqlite3.connect(self.path)) as db:
            db.execute(AGG_SCHEMA)
            db.executemany(
                "INSERT INTO radio_aggregate VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                [(day_start("202611"+str(day)), "radio", "epoch", "5", 36, "fixture",
                  1, 1, 0, 1.0, 1.0, 1.0, 1.0, 1.0, 1.0, None, None, None, 0)
                 for day in (11,12,14,15)])
            db.commit()
        (root/"notes.txt").write_bytes(b"manual note")
        self.owner = lambda:"fixture-owner"
        self.idle = lambda: True
        self.protected = set()
        self.failed = set()
        self.planner = ManualHistoryPlanner(root, wall_clock=lambda:day_start("20261125"))
        self.plan = self.planner.preview(("20261114","20261111"), ("hourly",),
                                         owner=self.owner, quiescent=self.idle)

    @contextmanager
    def guard(self, root, owner, *, file_names):
        self.assertEqual(root, self.root)
        self.assertEqual(owner, self.owner())
        self.assertEqual(file_names, ("radio_1h_202611.db",))
        yield self.idle

    @contextmanager
    def connection(self, root, name, *, day):
        if day in self.failed:
            raise sqlite3.OperationalError("fixture failure")
        self.assertEqual(root, self.root)
        self.assertEqual(root/name, self.path)
        with closing(sqlite3.connect((root/name).as_uri()+"?mode=rw",uri=True,timeout=0)) as db:
            yield db

    def protection(self, plan, day, kind, *, rows):
        self.assertEqual(plan, self.plan)
        return DayProtection(not day in self.protected,True,True,True,True)

    def execute(self, **kw):
        return execute_approved_aggregate_days(self.planner, self.plan.receipt, self.plan.days,
            self.plan.kinds, owner=self.owner, quiescent=self.idle, guard=self.guard,
            connect=self.connection, protection=self.protection, **kw)

    def remaining(self):
        with closing(sqlite3.connect(self.path)) as db:
            return tuple(row[0] for row in db.execute("SELECT bucket FROM radio_aggregate ORDER BY bucket"))

    def test_nonconsecutive_day_commit_preserves_unselected_and_manual_data(self):
        result = self.execute(approved=True)
        self.assertEqual([(row.day,row.status,row.deleted_rows) for row in result],
                         [("20261111","completed",1), ("20261114","completed",1)])
        self.assertEqual(self.remaining(),tuple(day_start(d) for d in ("20261112","20261115")))
        self.assertEqual((self.root/"notes.txt").read_bytes(),b"manual note")
        with self.assertRaises(PlanRejected):
            self.execute(approved=True)

    def test_protected_day_partial_failure_and_cancel_are_not_automatically_retried(self):
        self.protected.add("20261111")
        self.failed.add("20261114")
        result = self.execute(approved=True)
        self.assertEqual([(x.status,x.deleted_rows) for x in result],[("protected",0),("failed",0)])
        self.assertEqual(len(self.remaining()),4)
        with self.assertRaises(PlanRejected):
            self.execute(approved=True)
        self.plan = self.planner.preview(self.plan.days,self.plan.kinds,owner=self.owner,quiescent=self.idle)
        with self.assertRaises(PlanRejected):
            self.execute(approved=False)
        self.assertEqual(len(self.remaining()),4)

    def test_unreviewed_trigger_cannot_cascade_into_nontarget_records(self):
        with closing(sqlite3.connect(self.path)) as db:
            db.execute("""CREATE TRIGGER unrelated AFTER DELETE ON radio_aggregate
                BEGIN DELETE FROM radio_aggregate; END""")
            db.commit()
        self.plan = self.planner.preview(self.plan.days,self.plan.kinds,owner=self.owner,quiescent=self.idle)
        result = self.execute(approved=True)
        self.assertEqual([item.status for item in result],["failed","blocked_prior_failure"])
        self.assertEqual(len(self.remaining()),4)

    def test_unverified_backup_does_not_authorize_selected_rows(self):
        self.protection = lambda *args,**kwargs: DayProtection(True,True,True,False,True)
        result = self.execute(approved=True)
        self.assertEqual([item.status for item in result],["protected","protected"])
        self.assertEqual(len(self.remaining()),4)
