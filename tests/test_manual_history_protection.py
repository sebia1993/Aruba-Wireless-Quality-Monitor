"""Synthetic exact saved-point proof and cross-ledger holds for date deletion."""
from contextlib import closing,contextmanager
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase

from awqm.maintenance import verified_backup
from awqm.manual_history_atomic import execute_atomic_aggregate_selection
from awqm.manual_history_plan import ManualHistoryPlanner, PlanRejected
from awqm.manual_history_protection import build_history_protection
from awqm.quality_ledger import QualityLedger
from awqm.storage import AGG_SCHEMA,Store,day_start


class BoundProtectionTest(TestCase):
    def setUp(self):
        self.state=Path(self.enterContext(TemporaryDirectory())).resolve()
        self.live=self.state/"data"
        self.backup=self.state/"backup"/"fixture-point"
        self.now=day_start("20261222")
        self.name="radio_1h_202611.db"
        self.days=("20261111","20261114")
        with Store(self.live,mode="diagnostic") as store:
            QualityLedger(store)
            with closing(sqlite3.connect(self.live/self.name)) as db:
                db.execute(AGG_SCHEMA)
                db.executemany("INSERT INTO radio_aggregate VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    [(day_start("202611"+str(d)),"r","e","5",36,"s",1,1,0,0,0,0,0,0,0,None,None,None,0)
                     for d in (11,12,14)])
                db.commit()
            with store._db(self.live/"core.db") as db:
                db.executemany("INSERT INTO aggregate_manifest VALUES (?,1,1,1,1)",[(d,) for d in self.days])
            verified_backup(store,self.backup,include_aggregates=True,
                            usage=lambda _:SimpleNamespace(total=10**12,free=10**11))
        for path in self.live.glob("*.db"):
            with closing(sqlite3.connect(path)) as db:
                db.execute("PRAGMA journal_mode=DELETE").fetchone()
        self.planner=ManualHistoryPlanner(self.live,wall_clock=lambda:self.now)
        self.owner=lambda:"fixture"
        self.idle=lambda:True
        self.plan=self.planner.preview(self.days,("hourly",),owner=self.owner,quiescent=self.idle)

    def prove(self):
        return build_history_protection(self.state,self.backup,self.plan,
               owner=self.owner,quiescent=self.idle,wall_clock=lambda:self.now)

    def test_genuine_saved_point_and_no_incident_allows_atomic_synthetic_selection(self):
        proof=self.prove()
        self.assertEqual(proof.public(),{"days":2,"kind":"hourly","verified_backup":True})
        @contextmanager
        def synthetic_guard(root,identity,*,file_name):
            self.assertEqual((root,identity,file_name),(self.live,"fixture",self.name))
            class Lease:
                active=staticmethod(self.idle)
                @contextmanager
                def connect(inner,root,name,*,day):
                    with closing(sqlite3.connect(root/name,timeout=0)) as db:
                        yield db
            yield Lease()
        report=execute_atomic_aggregate_selection(self.planner,self.plan.receipt,self.days,("hourly",),
            owner=self.owner,quiescent=self.idle,approved=True,guard=synthetic_guard,protection=proof.check)
        self.assertEqual([r.status for r in report],["completed","completed"])
        with closing(sqlite3.connect(self.live/self.name)) as db:
            self.assertEqual(db.execute("SELECT bucket FROM radio_aggregate").fetchall(),
                             [(day_start("20261112"),)])

    def test_unknown_and_manual_ledgers_block_without_reading_values(self):
        unrelated=self.live/"unknown.db"
        unrelated.touch()
        with self.assertRaises(PlanRejected):
            self.prove()
        unrelated.unlink()
        with closing(sqlite3.connect(self.live/"core.db")) as db:
            db.execute("CREATE TABLE hang_operator_actions (fixture INTEGER)")
            db.execute("INSERT INTO hang_operator_actions VALUES(1)")
            db.commit()
        with self.assertRaises(PlanRejected):
            self.prove()

    def test_same_backup_name_with_changed_bytes_and_stale_plan_are_denied(self):
        proof=self.prove()
        self.assertIsNotNone(proof.check(self.plan,self.days[0],"hourly",rows=1))
        self.assertIsNone(proof.check(self.plan,self.days[0],"hourly",rows=2))
        copied=self.backup/self.name
        with copied.open("ab") as f:
            f.write(b"synthetic change")
        self.assertIsNone(proof.check(self.plan,self.days[0],"hourly",rows=1))


    def test_valid_snapshot_manifest_change_and_new_dependency_revoke_prior_proof(self):
        import json
        proof=self.prove()
        manifest=self.backup/"manifest.json"
        original=manifest.read_bytes()
        obj=json.loads(original)
        obj["created_at"]="2026-01-01T00:00:00.000000+00:00"
        manifest.write_text(json.dumps(obj))
        self.assertIsNone(proof.check(self.plan,self.days[0],"hourly",rows=1))
        manifest.write_bytes(original)
        proof=self.prove()
        with closing(sqlite3.connect(self.live/"ap-focus.db")) as db:
            for table in ("episode","note","ap_location"):
                db.execute(f"CREATE TABLE {table} (fixture)")
            db.execute("INSERT INTO note VALUES ('manual fixture')")
            db.commit()
        self.assertIsNone(proof.check(self.plan,self.days[0],"hourly",rows=1))

    def test_native_wrapper_orders_native_writer_and_proof_leases_then_commits(self):
        from unittest.mock import patch
        from awqm.windows_manual_history_proof import execute_protected_windows_aggregate
        events=[]
        proof=self.prove()

        class Writer:
            def active(self):
                return "native entered" in events and "native left" not in events
            @contextmanager
            def connect(inner,root,name,*,day):
                self.assertEqual(events,["native entered","proof entered"])
                events.append("open SQLite")
                with closing(sqlite3.connect(root/name,timeout=0)) as db:
                    yield db
                events.append("close SQLite")
        @contextmanager
        def native(state,root,sid,**kwargs):
            self.assertEqual((state,root,sid),(self.state,self.live,"S-1-5-21-1"))
            self.assertTrue(kwargs["authorized"]())
            events.append("native entered")
            yield Writer()
            events.append("native left")
        @contextmanager
        def pins(current,sid,*,allowed):
            self.assertIs(proof,current)
            self.assertTrue(allowed())
            events.append("proof entered")
            yield lambda:allowed()
            events.append("proof left")
        with (patch("awqm.windows_manual_history_lease.windows_desktop_aggregate_lease",side_effect=native),
              patch("awqm.windows_manual_history_proof.pin_reviewed_windows_history_proof",side_effect=pins)):
            report=execute_protected_windows_aggregate(self.planner,self.plan.receipt,self.days,("hourly",),
                proof=proof,expected_sid="S-1-5-21-1",owner=self.owner,quiescent=self.idle,approved=True)
        self.assertEqual([r.status for r in report],["completed","completed"])
        self.assertEqual(events,["native entered","proof entered","open SQLite","close SQLite",
                                 "proof left","native left"])
