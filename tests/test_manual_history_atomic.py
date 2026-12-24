"""Exact single-month operator approval with actual temp SQLite transaction."""
from contextlib import closing,contextmanager
from pathlib import Path
import sqlite3
import sys
from tempfile import TemporaryDirectory
from unittest import TestCase,skipUnless

from awqm.manual_history_plan import ManualHistoryPlanner, PlanRejected
from awqm.manual_history_execution import DayProtection
from awqm.manual_history_atomic import execute_atomic_aggregate_selection
from awqm.storage import AGG_SCHEMA,day_start


class AtomicSelectionTest(TestCase):
    def setUp(self):
        self.root=Path(self.enterContext(TemporaryDirectory())).resolve()
        self.path=self.root/"radio_1h_202611.db"
        with closing(sqlite3.connect(self.path)) as db:
            db.execute(AGG_SCHEMA)
            db.executemany("INSERT INTO radio_aggregate VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                [(day_start("202611"+str(d)),"r","epoch","5",36,"test",1,1,0,0,0,0,0,0,0,None,None,None,0)
                 for d in (11,12,14)])
            db.commit()
        self.plan=ManualHistoryPlanner(self.root,wall_clock=lambda:day_start("20261120"))
        self.owner=lambda:"fixture"
        self.opened=0
        self.idle=lambda:True
        self.approved=DayProtection(True,True,True,True,True)
        self.days=("20261111","20261114")
        self.selected=self.plan.preview(self.days,("hourly",),owner=self.owner,quiescent=self.idle)

    @contextmanager
    def guard(self,root,identity,*,file_name):
        self.assertEqual((root,identity,file_name),(self.root,"fixture",self.path.name))
        class Lease:
            def active(inner):return self.idle()
            @contextmanager
            def connect(inner,root,name,*,day):
                self.opened+=1
                with closing(sqlite3.connect((root/name).as_uri()+"?mode=rw",uri=True,timeout=0)) as db:
                    yield db
        yield Lease()

    def run_selected(self, protection=None):
        return execute_atomic_aggregate_selection(self.plan,self.selected.receipt,self.days,("hourly",),
            owner=self.owner,quiescent=self.idle,approved=True,guard=self.guard,
            protection=protection or (lambda *a,**kw:self.approved))

    def rows(self):
        with closing(sqlite3.connect(self.path)) as db:
            return [row[0] for row in db.execute("SELECT bucket FROM radio_aggregate ORDER BY bucket")]

    def test_exact_nonconsecutive_days_one_commit_and_no_replay(self):
        result=self.run_selected()
        self.assertEqual([(r.day,r.status,r.deleted_rows) for r in result],
            [("20261111","completed",1),("20261114","completed",1)])
        self.assertEqual(self.rows(),[day_start("20261112")])
        self.assertEqual(self.opened,1)
        with self.assertRaises(PlanRejected):
            self.run_selected()

    def test_missing_evidence_for_one_day_never_opens_writer(self):
        def protect(_,day,*a,**kw):
            return self.approved if day=="20261111" else DayProtection(True,True,False,True,True)
        result=self.run_selected(protect)
        self.assertEqual([r.status for r in result],["protected","protected"])
        self.assertEqual(self.opened,0)
        self.assertEqual(len(self.rows()),3)

    def test_evidence_revocation_under_transaction_leaves_every_day(self):
        def protect(_,day,*a,**kw):
            return self.approved if self.opened==0 or day=="20261111" else None
        result=self.run_selected(protect)
        self.assertEqual([r.status for r in result],["protected","protected"])
        self.assertEqual(len(self.rows()),3)
        self.assertEqual(self.opened,1)


    def test_revocation_after_first_delete_rolls_back_entire_transaction(self):
        live=[True]

        @contextmanager
        def revoke_on_delete(root,identity,*,file_name):
            with self.guard(root,identity,file_name=file_name) as fixture:
                class Revocable:
                    active=fixture.active
                    @contextmanager
                    def connect(self,*args,**kwargs):
                        with fixture.connect(*args,**kwargs) as db:
                            def observe(sql):
                                if sql.startswith("DELETE"):live[0]=False
                            db.set_trace_callback(observe)
                            yield db
                yield Revocable()

        result=execute_atomic_aggregate_selection(self.plan,self.selected.receipt,self.days,("hourly",),
            owner=self.owner,quiescent=lambda:live[0],approved=True,guard=revoke_on_delete,
            protection=lambda *args,**kwargs:self.approved)
        self.assertEqual([r.status for r in result],["failed","failed"])
        self.assertEqual(self.rows(),[day_start("202611"+str(d)) for d in (11,12,14)])

    @skipUnless(sys.platform=="win32","requires native fixed-NTFS SQLite writer")
    def test_actual_native_handle_lease_can_commit_synthetic_atomic_selection(self):
        import win32api
        import win32file
        import win32con
        from awqm.windows_manual_history_lease import _native_session
        if (win32file.GetDriveType(self.root.anchor)!=win32con.DRIVE_FIXED
                or win32api.GetVolumeInformation(self.root.anchor)[4]!="NTFS"):
            self.skipTest("fixed NTFS fixture required")
        def guard(root,identity,*,file_name):
            return _native_session(root,(file_name,),lambda:True,acl_owner=None)
        result=execute_atomic_aggregate_selection(self.plan,self.selected.receipt,self.days,("hourly",),
            owner=self.owner,quiescent=self.idle,approved=True,guard=guard,
            protection=lambda *args,**kwargs:self.approved)
        self.assertEqual([r.status for r in result],["completed","completed"])
        self.assertEqual(self.rows(),[day_start("20261112")])
