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


def seed_disjoint_history(data,now):
    """Actual newer/parallel stores in a disposable profile, outside selection."""
    from awqm.hourly_rf_store import HourlyRFStore
    from awqm.association_history import AssociationHistory
    hourly=HourlyRFStore(data,clock=lambda:now)
    hourly.ingest_samples([dict(site="fixture",physical_ap_id="fixture:02:00:00:00:00:01",
        radio_id="r0",band="5GHz",observed_at=now-3600,ap_name="fixture",
        owner_wlc_id="WLC-1",utilization=20,interference=2,noise=-96,clients=3)])
    hourly.close()
    with Store(data,mode="diagnostic") as store:
        AssociationHistory(store,"fixture",b"x"*32,{})
    with closing(sqlite3.connect(data/"association.db")) as db,db:
        db.execute("INSERT INTO association_segments VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                   ("fixture",now-3600,now-3500,"opaque","fixture","opaque","5GHz",
                    "opaque","opaque","opaque","opaque",None,None,"unknown","observed"))
    for name in ("hourly-rf-v2.db","association.db"):
        with closing(sqlite3.connect(data/name)) as db:
            db.execute("PRAGMA journal_mode=DELETE").fetchone()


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

    def test_legacy_aggregate_explicit_foreign_owner_is_denied(self):
        import json
        from awqm.storage_locations import desktop_backup_binding
        manifest=self.backup/"manifest.json"
        original=json.loads(manifest.read_text())
        self.assertIsNotNone(self.prove())  # legacy unbound, same-root evidence remains admissible
        for mark in ("desktop-v1:"+"f"*64,"desktop-v1:"+"0"*64):
            manifest.write_text(json.dumps({**original,"desktop_binding":mark}))
            with self.assertRaises(PlanRejected):self.prove()
        manifest.write_text(json.dumps({**original,"desktop_binding":desktop_backup_binding(self.state)}))
        self.assertIsNotNone(self.prove())

    def test_retired_empty_raw_is_bound_and_cannot_change_after_approval(self):
        from awqm.storage import RAW_SCHEMA
        raw=self.live/f"radio_{self.days[0]}.db"
        with closing(sqlite3.connect(raw)) as db:
            db.execute(RAW_SCHEMA);db.commit()
        self.plan=self.planner.preview(self.days,("hourly",),owner=self.owner,quiescent=self.idle)
        proof=self.prove()
        self.assertIn(raw.name,dict(proof.binding[1][1]))
        self.assertIsNotNone(proof.check(self.plan,self.days[0],"hourly",rows=1))
        with closing(sqlite3.connect(raw)) as db:
            db.execute("INSERT INTO radio_raw VALUES(?,?,?)",("fixture",day_start(self.days[0]),"{}"));db.commit()
        self.assertIsNone(proof.check(self.plan,self.days[0],"hourly",rows=1))
        with self.assertRaises(PlanRejected):self.prove()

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

    def test_independent_location_interest_and_maintenance_state_remain_byte_exact(self):
        from awqm.ap_focus_history import APFocusHistory
        from awqm.user_interests import UserInterests
        location=APFocusHistory(self.live/"ap-focus.db",lambda:self.now)
        location.set_location("a"*64,"Synthetic building")
        UserInterests(self.live/"interests.db",clock=lambda:self.now)
        with closing(sqlite3.connect(self.live/"interests.db")) as db,db:
            db.execute("INSERT INTO physical_ap_interests VALUES (?,?,?)",
                       ("fixture-user","a"*64,self.now))
            db.execute("INSERT INTO physical_ap_aliases VALUES (?,?,?)",
                       ("fixture-user","a"*64,"Synthetic AP"))
        (self.live/"maintenance.json").write_text('{"status":"idle","last_attempt":123}',encoding="utf-8")
        paths=[self.live/name for name in ("ap-focus.db","interests.db","maintenance.json")]
        before={p:p.read_bytes() for p in paths}
        proof=self.prove()
        self.assertIsNotNone(proof.check(self.plan,self.days[0],"hourly",rows=1))
        self.assertEqual({p:p.read_bytes() for p in paths},before)
        # A different independent metadata receipt is not interchangeable.
        location.set_location("a"*64,"Changed synthetic building")
        self.assertIsNone(proof.check(self.plan,self.days[0],"hourly",rows=1))
        proof=self.prove()
        (self.live/"maintenance.json").write_text('{"status":NaN}',encoding="utf-8")
        self.assertIsNone(proof.check(self.plan,self.days[0],"hourly",rows=1))
        with self.assertRaises(PlanRejected):
            self.prove()

    def test_independent_metadata_does_not_allow_unknown_schema_or_operator_episode(self):
        from awqm.ap_focus_history import APFocusHistory
        from awqm.user_interests import UserInterests
        focus=APFocusHistory(self.live/"ap-focus.db",lambda:self.now)
        focus.set_location("a"*64,"Fixture")
        self.prove()
        focus.track("a"*64,"fixture","Fixture","5GHz")
        with self.assertRaises(PlanRejected):
            self.prove()
        # A separate disposable profile's proof cannot admit an arbitrary
        # unfamiliar SQLite table even if its filename is recognized.
        (self.live/"ap-focus.db").unlink()
        UserInterests(self.live/"interests.db",clock=lambda:self.now)
        with closing(sqlite3.connect(self.live/"interests.db")) as db,db:
            db.execute("CREATE TABLE foreign_dependency (payload TEXT)")
        with self.assertRaises(PlanRejected):
            self.prove()

    def test_initialized_but_unused_control_ledger_is_retained_and_bound(self):
        from awqm.control_ledger import ControlLedger
        ControlLedger(self.state)
        # POSIX unit fixtures use a file mutex; the target native Windows
        # review uses the named global mutex, not this fixture-only file.
        # No production metadata is touched.
        (self.state/"control"/".control.lock").unlink(missing_ok=True)
        path=self.state/"control"/"control-ledger.db"
        before=path.read_bytes()
        proof=self.prove()
        self.assertEqual(path.read_bytes(),before)
        self.assertIsNotNone(proof.check(self.plan,self.days[0],"hourly",rows=1))
        with closing(sqlite3.connect(path)) as db,db:
            db.execute("UPDATE control_meta SET value='1' WHERE key='restore_pending'")
        self.assertIsNone(proof.check(self.plan,self.days[0],"hourly",rows=1))
        with self.assertRaises(PlanRejected):
            self.prove()

    def test_modern_hourly_and_association_files_only_admitted_when_selected_dates_disjoint(self):
        seed_disjoint_history(self.live,self.now)
        paths=[self.live/"hourly-rf-v2.db",self.live/"association.db"]
        before={p:p.read_bytes() for p in paths}
        proof=self.prove()
        self.assertIsNotNone(proof.check(self.plan,self.days[0],"hourly",rows=1))
        self.assertEqual({p:p.read_bytes() for p in paths},before)
        with closing(sqlite3.connect(self.live/"association.db")) as db,db:
            db.execute("UPDATE association_segments SET first_at=?,last_at=?",
                       (day_start(self.days[0])-10,day_start(self.days[0])+10))
        self.assertIsNone(proof.check(self.plan,self.days[0],"hourly",rows=1))
        with self.assertRaises(PlanRejected):
            self.prove()
        with closing(sqlite3.connect(self.live/"association.db")) as db,db:
            db.execute("UPDATE association_segments SET first_at=?,last_at=?",
                       (self.now-3600,self.now-3500))
        with closing(sqlite3.connect(self.live/"hourly-rf-v2.db")) as db,db:
            db.execute("INSERT INTO rf_seen_samples_v2 VALUES (?,?)",
                       ("fixture-selected",day_start(self.days[1])+60))
        with self.assertRaises(PlanRejected):
            self.prove()

    def test_parallel_inventory_counts_are_separate_from_legacy_deletion_and_busy_is_unknown(self):
        from awqm.manual_history_coverage import parallel_history_coverage
        seed_disjoint_history(self.live,self.now)
        days=("20261111","20261221")
        result=parallel_history_coverage(self.live,days,authorized=lambda:True)
        self.assertEqual(result["deletion_scope"],"legacy_radio_only")
        self.assertEqual(result["days"][0]["modern_hourly"],0)
        self.assertEqual(result["days"][1]["modern_hourly"],1)
        self.assertEqual(result["days"][1]["association_segments"],1)
        (self.live/"hourly-rf-v2.db-wal").write_bytes(b"fixture busy")
        result=parallel_history_coverage(self.live,days,authorized=lambda:True)
        self.assertEqual(result["states"]["modern_rf"],"unavailable")
        self.assertIsNone(result["days"][1]["modern_hourly"])
        self.assertEqual(result["days"][1]["association_segments"],1)
