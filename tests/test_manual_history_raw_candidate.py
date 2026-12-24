"""Disposable real WAL raw candidate; native Windows route stays disabled."""
from contextlib import closing
import sqlite3
from unittest import TestCase,skipUnless
from unittest.mock import patch
import os

from awqm import manual_history_raw_candidate as raw
from awqm.manual_history_plan import PlanRejected
import test_manual_history_raw_review as fixtures


@skipUnless(os.name=="posix","disposable candidate, not a Windows qualification")
class RawCandidate(TestCase):
    def setUp(self):
        self.fixture=fixtures.RawBackupReview()
        self.fixture.setUp()
        self.addCleanup(self.fixture.doCleanups)
        self.state=self.fixture.root
        self.root=self.fixture.data
        self.backup=self.fixture.backup
        self.day=self.fixture.days
        self.before={p.name:p.read_bytes() for p in self.backup.iterdir()}
        self.phase=raw.DisposableRawPhaseStore(self.state)
        self.allowed=True

    def intent(self,approved=True):
        fixture=self.fixture
        p=fixture.planner.preview(self.day,("raw",),owner=fixture.owner,quiescent=fixture.idle)
        return raw.make_raw_candidate_intent(fixture.planner,p.receipt,self.day,
            state=self.state,backup=self.backup,owner=fixture.owner,quiescent=fixture.idle,
            approved=approved,operation="1"*32)

    def run_candidate(self,intent,**changes):
        return raw.run_disposable_raw_candidate(self.root,self.backup,intent,self.phase,held=self.held,
                                                wall_clock=lambda:self.fixture.now,**changes)

    def held(self,_):
        return self.allowed

    def state_rows(self):
        rows=[]
        with closing(sqlite3.connect(self.root/"core.db")) as core:
            for day in self.day:
                retired=core.execute("SELECT retired FROM aggregate_manifest WHERE day=?",(day,)).fetchone()[0]
                with closing(sqlite3.connect(self.root/f"radio_{day}.db")) as shard:
                    n=shard.execute("SELECT COUNT(*) FROM radio_raw").fetchone()[0]
                rows.append((n,retired))
        return rows

    def test_explicit_wal_conversion_one_atomic_commit_and_mode_restore(self):
        with self.assertRaises(PlanRejected):
            self.intent(False)
        raw.require_raw_candidate_startup_clear(self.state)
        intent=self.intent()
        self.assertEqual(intent.original_modes,("wal","wal","wal"))
        self.assertEqual(self.run_candidate(intent),
                         {"state":"completed","deleted_rows":2,"actual_reclaimed_bytes":None})
        self.assertEqual(self.state_rows(),[(0,1),(0,1)])
        self.assertEqual(tuple(raw._storage_mode(p) for p in raw._member_paths(self.root,intent)),intent.original_modes)
        self.assertEqual({p.name:p.read_bytes() for p in self.backup.iterdir()},self.before)
        raw.require_raw_candidate_startup_clear(self.state)

    def test_revocation_during_second_delete_rolls_back_and_requires_new_approval(self):
        intent=self.intent()
        calls=[]
        def trace(sql):
            if sql.startswith("DELETE"):
                calls.append(sql)
                if len(calls)==2:
                    self.allowed=False
        with self.assertRaises((PlanRejected,sqlite3.Error)):
            self.run_candidate(intent,trace=trace)
        self.assertEqual(len(calls),2)
        self.assertEqual(self.state_rows(),[(1,0),(1,0)])
        with self.assertRaises(PlanRejected):
            raw.require_raw_candidate_startup_clear(self.state)
        with self.assertRaises(PlanRejected):
            raw.recover_disposable_raw_candidate(self.root,self.backup,intent,self.phase,held=self.held)
        self.allowed=True
        raw.recover_disposable_raw_candidate(self.root,self.backup,intent,self.phase,held=self.held)
        raw.require_raw_candidate_startup_clear(self.state)
        self.assertEqual(self.state_rows(),[(1,0),(1,0)])
        self.assertEqual({p.name:p.read_bytes() for p in self.backup.iterdir()},self.before)

    def test_interruption_after_commit_before_durable_terminal_only_restores_modes(self):
        intent=self.intent()
        with patch.object(raw,"inspect_raw_terminal_candidate",side_effect=PlanRejected("synthetic crash")):
            with self.assertRaises(PlanRejected):
                self.run_candidate(intent)
        self.assertEqual(self.phase.read(),(intent,"delete_mode_verified"))
        self.assertEqual(self.state_rows(),[(0,1),(0,1)])
        with self.assertRaises(PlanRejected):
            raw.require_raw_candidate_startup_clear(self.state)
        raw.recover_disposable_raw_candidate(self.root,self.backup,intent,self.phase,held=self.held)
        self.assertEqual(self.state_rows(),[(0,1),(0,1)])
        self.assertEqual(tuple(raw._storage_mode(p) for p in raw._member_paths(self.root,intent)),intent.original_modes)
        raw.require_raw_candidate_startup_clear(self.state)

    def test_restored_modes_are_not_terminal_data_proof_after_interruption(self):
        intent=self.intent()
        with patch.object(self.phase,"finish",side_effect=PlanRejected("synthetic interruption")):
            with self.assertRaises(PlanRejected):
                self.run_candidate(intent)
        self.assertEqual(self.phase.read(),(intent,"modes_restored"))
        self.assertEqual(self.state_rows(),[(0,1),(0,1)])
        # Change one manifest after the durable mode-restored record.
        # The exact DB identity and original WAL mode still match.
        with closing(sqlite3.connect(self.root/"core.db")) as db, db:
            db.execute("UPDATE aggregate_manifest SET retired=0 WHERE day=?",(self.day[0],))
        with self.assertRaises(PlanRejected):
            raw.recover_disposable_raw_candidate(self.root,self.backup,intent,self.phase,held=self.held)
        with self.assertRaises(PlanRejected):
            raw.require_raw_candidate_startup_clear(self.state)
        self.assertEqual({p.name:p.read_bytes() for p in self.backup.iterdir()},self.before)

    def test_recovered_all_before_cannot_replace_durable_committed_outcome(self):
        intent=self.intent()
        with patch.object(self.phase,"finish",side_effect=PlanRejected("synthetic interruption")):
            with self.assertRaises(PlanRejected):
                self.run_candidate(intent)
        # Both shards become valid all-before again, but that contradicts
        # the protected committed record. No archive/clear may occur.
        for day in self.day:
            leaf=f"radio_{day}.db"
            with closing(sqlite3.connect(self.backup/leaf)) as db:
                rows=db.execute("SELECT radio_id,observed_at,payload FROM radio_raw").fetchall()
            with closing(sqlite3.connect(self.root/leaf)) as db, db:
                db.executemany("INSERT INTO radio_raw(radio_id,observed_at,payload) VALUES(?,?,?)",rows)
        with closing(sqlite3.connect(self.root/"core.db")) as db, db:
            db.executemany("UPDATE aggregate_manifest SET retired=0 WHERE day=?",[(day,) for day in self.day])
        self.assertEqual(raw._read_terminal_without_writing(self.root,intent,lambda:True),"rolled_back")
        self.assertEqual(self.phase.terminal_outcome(intent),"committed")
        with self.assertRaises(PlanRejected):
            raw.recover_disposable_raw_candidate(self.root,self.backup,intent,self.phase,held=self.held)
        with self.assertRaises(PlanRejected):
            raw.require_raw_candidate_startup_clear(self.state)

    def test_actual_process_loss_during_delete_leaves_fence_and_backup(self):
        if not hasattr(os,"fork"):
            self.skipTest("requires a disposable real process exit")
        intent=self.intent()
        pid=os.fork()
        if pid==0:
            try:
                deletes=[]
                def trace(sql):
                    if sql.startswith("DELETE"):
                        deletes.append(sql)
                        if len(deletes)==2:
                            os._exit(73)  # first shard + first core receipt are uncommitted
                self.run_candidate(intent,trace=trace)
            except BaseException:
                os._exit(74)
            os._exit(75)
        _,status=os.waitpid(pid,0)
        self.assertEqual(os.waitstatus_to_exitcode(status),73)
        self.assertEqual(self.phase.read(),(intent,"delete_mode_verified"))
        with self.assertRaises(PlanRejected):
            raw.require_raw_candidate_startup_clear(self.state)
        self.assertEqual({p.name:p.read_bytes() for p in self.backup.iterdir()},self.before)
        if list(self.root.glob("*-journal")):
            # This unqualified candidate must not silently recover hot journals.
            with self.assertRaises(PlanRejected):
                raw.recover_disposable_raw_candidate(self.root,self.backup,intent,self.phase,held=self.held)
            with self.assertRaises(PlanRejected):
                raw.require_raw_candidate_startup_clear(self.state)
        else:
            raw.recover_disposable_raw_candidate(self.root,self.backup,intent,self.phase,held=self.held)
            self.assertEqual(self.state_rows(),[(1,0),(1,0)])
