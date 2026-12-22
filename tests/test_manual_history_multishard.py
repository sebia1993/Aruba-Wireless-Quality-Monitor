"""Actual synthetic RF shards, one approval, and one SQLite transaction."""
from contextlib import closing,contextmanager
from pathlib import Path
import sqlite3
import sys
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase,skipUnless

from awqm.maintenance import verified_backup
from awqm.manual_history_atomic import execute_atomic_aggregate_shards
from awqm.manual_history_multishard_protection import build_aggregate_selection_protection
from awqm.manual_history_plan import ManualHistoryPlanner,PlanRejected
from awqm.quality_ledger import QualityLedger
from awqm.storage import AGG_SCHEMA,Store,day_start


class AggregateShardSelection(TestCase):
    def setUp(self):
        self.state=Path(self.enterContext(TemporaryDirectory())).resolve()
        self.data=self.state/"data"
        self.backup=self.state/"backup"/"fixture-point"
        self.days=("20261031","20261101")
        self.other={"202610":"20261030","202611":"20261102"}
        self.kinds=("five_minute","hourly")
        self.names=tuple(sorted(f"radio_{tag}_{day[:6]}.db" for tag in ("1h","5m") for day in self.days))
        self.now=day_start("20261222")
        self.live=True
        self.opened=0
        self.commands=[]
        self.pause=False
        with Store(self.data,mode="diagnostic") as store:
            QualityLedger(store)
            for name in self.names:
                days=tuple(day for day in self.days if day[:6] in name)
                with closing(sqlite3.connect(self.data/name)) as db:
                    db.execute(AGG_SCHEMA)
                    db.execute("CREATE INDEX idx_aggregate_radio_time ON radio_aggregate(radio_id,bucket)")
                    db.executemany("INSERT INTO radio_aggregate VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                        [(day_start(day),"fixture","e","5",36,"source",1,1,0,0,0,0,0,0,0,None,None,None,0)
                         for day in (*days,self.other[days[0][:6]])])
                    db.commit()
            with store._db(self.data/"core.db") as db:
                db.executemany("INSERT INTO aggregate_manifest VALUES (?,1,1,1,1)",[(d,) for d in self.days])
            verified_backup(store,self.backup,include_aggregates=True,
                            usage=lambda _:SimpleNamespace(total=10**12,free=10**11))
        for path in self.data.glob("*.db"):
            with closing(sqlite3.connect(path)) as db:
                db.execute("PRAGMA journal_mode=DELETE").fetchone()
        self.owner=lambda:"fixture"
        self.idle=lambda:self.live
        self.planner=ManualHistoryPlanner(self.data,wall_clock=lambda:self.now)
        self.plan=self.planner.preview(self.days,self.kinds,owner=self.owner,quiescent=self.idle)
        self.proof=build_aggregate_selection_protection(self.state,self.backup,self.plan,
                owner=self.owner,quiescent=self.idle,wall_clock=lambda:self.now)
        self.original=self.read_all()
        self.saved_bytes={p.name:p.read_bytes() for p in self.backup.iterdir()}

    def read_all(self):
        rows={}
        for name in self.names:
            with closing(sqlite3.connect(self.data/name)) as db:
                rows[name]=tuple(x[0] for x in db.execute("SELECT bucket FROM radio_aggregate ORDER BY bucket"))
        return rows

    @contextmanager
    def guard(self,root,identity,*,file_names):
        self.assertEqual((root,identity,file_names),(self.data,"fixture",self.names))
        class Lease:
            active=staticmethod(self.idle)
            @contextmanager
            def connect(inner,root,name,*,day):
                self.opened+=1
                with closing(sqlite3.connect((root/name).as_uri()+"?mode=rw",uri=True,timeout=0)) as db:
                    def trace(sql):
                        if sql.startswith(("ATTACH","BEGIN","DELETE","COMMIT","ROLLBACK")):
                            self.commands.append(sql.split()[0])
                        if self.pause and sql.startswith("DELETE") and self.commands.count("DELETE")==2:
                            self.live=False
                    db.set_trace_callback(trace)
                    yield db
        yield Lease()

    def execute(self,guard=None):
        return execute_atomic_aggregate_shards(self.planner,self.plan.receipt,self.days,self.kinds,
            owner=self.owner,quiescent=self.idle,approved=True,guard=self.guard if guard is None else guard,
            protection=self.proof.check)

    def test_four_cross_month_shards_commit_once_preserve_unselected_and_backup(self):
        result=self.execute()
        self.assertEqual([(r.day,r.kind,r.status,r.deleted_rows) for r in result],
                         [(day,kind,"completed",1) for day in self.days for kind in self.kinds])
        self.assertEqual(self.opened,1)
        self.assertEqual(self.commands.count("ATTACH"),3)
        self.assertEqual(self.commands.count("BEGIN"),1)
        self.assertEqual(self.commands.count("COMMIT"),1)
        self.assertEqual(self.read_all(),{n:(day_start(self.other[n[-9:-3]]),) for n in self.names})
        self.assertEqual({p.name:p.read_bytes() for p in self.backup.iterdir()},self.saved_bytes)
        with self.assertRaises(PlanRejected):
            self.execute()

    def test_revocation_entering_second_delete_rolls_back_first_shard_too(self):
        self.pause=True
        result=self.execute()
        self.assertEqual([r.status for r in result],["failed"]*4)
        self.assertEqual(self.commands.count("DELETE"),2)
        self.assertEqual(self.commands.count("ROLLBACK"),1)
        self.assertEqual(self.commands.count("COMMIT"),0)
        self.assertEqual(self.read_all(),self.original)

    def test_actual_pending_journal_refuses_all_then_consumes_approval(self):
        with closing(sqlite3.connect(self.data/self.names[-1])) as db:
            db.execute("BEGIN IMMEDIATE")
            db.execute("DELETE FROM radio_aggregate")
            self.assertTrue((self.data/(self.names[-1]+"-journal")).is_file())
            with self.assertRaises(PlanRejected):
                self.execute()
            db.rollback()
        self.assertEqual(self.read_all(),self.original)
        self.assertEqual(self.opened,0)
        with self.assertRaises(PlanRejected):
            self.execute()

    def test_writer_lock_on_last_shard_denies_the_whole_writeset(self):
        with closing(sqlite3.connect(self.data/self.names[-1])) as other:
            other.execute("BEGIN IMMEDIATE")
            self.assertEqual([r.status for r in self.execute()],["failed"]*4)
            other.rollback()
        self.assertEqual(self.commands.count("DELETE"),0)
        self.assertEqual(self.read_all(),self.original)

    def test_one_tampered_saved_shard_blocks_all_before_writer(self):
        (self.backup/self.names[-1]).write_bytes(b"synthetic damaged shard")
        self.assertEqual([r.status for r in self.execute()],["protected"]*4)
        self.assertEqual(self.opened,0)
        self.assertEqual(self.read_all(),self.original)

    @skipUnless(sys.platform=="win32","requires actual fixed NTFS SQLite super-journal")
    def test_native_fixed_ntfs_pins_all_selected_shards(self):
        import win32api
        import win32con
        import win32file
        from awqm.windows_manual_history_lease import _native_session
        if (win32file.GetDriveType(self.data.anchor)!=win32con.DRIVE_FIXED
                or win32api.GetVolumeInformation(self.data.anchor)[4]!="NTFS"):
            self.skipTest("requires fixed NTFS fixture")
        def guard(root,identity,*,file_names):
            self.assertEqual(file_names,self.names)
            return _native_session(root,file_names,self.idle,acl_owner=None)
        self.assertEqual([r.status for r in self.execute(guard)],["completed"]*4)
