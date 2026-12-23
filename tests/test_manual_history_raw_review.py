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
from awqm.storage_locations import desktop_backup_binding
from test_retention import sample


class RawBackupReview(TestCase):
    def setUp(self):
        self.root=Path(self.enterContext(TemporaryDirectory())).resolve()
        self.data=self.root/"data"
        self.backup=self.root/"backup"/"fixture-raw"
        self.backup.parent.mkdir()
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
                desktop_binding=desktop_backup_binding(self.root),authorized=lambda:True,usage=lambda _:SimpleNamespace(total=10**12,free=10**11))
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

    def test_raw_backup_rejects_unbound_foreign_or_service_manifest(self):
        import json
        marker=self.backup/"manifest.json"
        original=json.loads(marker.read_text(encoding="utf-8"))
        for kind in ("unbound","foreign","service"):
            obj=dict(original)
            if kind=="unbound":obj.pop("desktop_binding")
            elif kind=="foreign":obj["desktop_binding"]="desktop-v1:"+"f"*64
            else:obj["service_binding"]="service-v1:"+"e"*64
            marker.write_text(json.dumps(obj),encoding="utf-8")
            before=self.snapshot()
            with self.assertRaises(PlanRejected):
                self.proof()
            self.assertEqual(self.snapshot(),before)
        marker.write_text(json.dumps(original),encoding="utf-8")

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

    def test_raw_saved_point_is_selectable_by_opaque_choice_without_mutation(self):
        from awqm.manual_history_backup_choice import ManualHistoryBackupChoice
        from awqm.manual_history_web import ManualHistoryReview
        import json
        self.backup=self.backup.rename(self.backup.parent/("manual-"+"b"*32))
        not_raw=self.backup.parent/("manual-"+"c"*32)
        not_raw.mkdir()
        marker=json.loads((self.backup/"manifest.json").read_bytes())
        marker["include_raw"]=False
        (not_raw/"manifest.json").write_text(json.dumps(marker))
        before=self.snapshot()
        review=ManualHistoryReview(self.planner,state_root=self.root)
        def ask(value):
            return review.request(value,owner="fixture",authorized=lambda:True,quiescent=self.idle)
        status,plan=ask({"action":"preview","days":list(self.days),"kinds":["raw"]})
        self.assertEqual(status,200)
        receipt=plan["receipt"]
        status,offered=ask({"action":"backup_choices","receipt":receipt})
        self.assertEqual(status,200)
        self.assertEqual(len(offered["backup_choices"]),1)
        chosen=offered["backup_choices"][0]["id"]
        self.assertNotIn(self.backup.name,str(offered))
        status,proof=ask({"action":"backup_select","receipt":receipt,"backup_id":chosen})
        self.assertEqual(status,200)
        self.assertEqual(proof["raw_rows_by_day"],tuple((day,1) for day in self.days))
        self.assertFalse(proof["execution_available"])
        self.assertEqual(ask({"action":"backup_acknowledge","receipt":receipt,
                              "backup_receipt":proof["backup_receipt"],"acknowledged":True}),
                         (200,{"state":"backup_acknowledged_not_queued","execution_available":False}))
        self.assertEqual(ask({"action":"approve","receipt":receipt,"days":list(self.days),"kinds":["raw"],"approved":True})[0],409)
        self.assertEqual(self.snapshot(),before)

    def test_raw_candidate_dispatch_uses_only_review_bound_point_and_exact_rows(self):
        from contextlib import nullcontext
        from unittest.mock import patch
        from awqm.manual_history_candidate import NativeHistoryCandidate
        from awqm.manual_history_raw_review import build_raw_selection_protection
        from awqm.windows_security import current_sid as live_sid
        # Resolve all native module imports before mocking the boundary SID.
        from awqm import windows_raw_coordinator as raw_native
        from awqm import windows_raw_phase_store as raw_phase
        self.assertIs(raw_native.current_sid,live_sid)
        self.assertIs(raw_phase.current_sid,live_sid)
        plan=self.planner.preview(self.days,("raw",),owner=self.owner,quiescent=self.idle)
        proof=build_raw_selection_protection(self.root,self.backup,plan,
                 owner=self.owner,quiescent=self.idle,wall_clock=lambda:self.now)
        gate=NativeHistoryCandidate(nullcontext)
        import sys
        self.assertEqual(gate.available(plan),sys.platform=="win32")
        mark=desktop_backup_binding(self.root)
        before=self.snapshot()
        with (patch.object(gate,"available",return_value=True),
              patch("awqm.windows_security.current_sid",return_value="fixture-sid"),
              patch("awqm.storage_locations.desktop_backup_binding",return_value=mark),
              patch("awqm.windows_raw_coordinator.run_protected_windows_raw_candidate",
                    return_value={"state":"completed","deleted_rows":2,"actual_reclaimed_bytes":None}) as run):
            rows=gate.execute(self.planner,plan.receipt,plan.days,plan.kinds,proof=proof,
                owner=self.owner,quiescent=self.idle,approved=True)
            self.assertEqual([(row.day,row.kind,row.status,row.deleted_rows,row.reclaim_bytes) for row in rows],
                             [(day,"raw","completed",1,None) for day in self.days])
            self.assertEqual(run.call_args.args,(self.planner,plan.receipt,plan.days))
            self.assertEqual(run.call_args.kwargs["backup"],self.backup)
            self.assertEqual(run.call_args.kwargs["state"],self.root)
            self.assertTrue(run.call_args.kwargs["approved"])
            for days,kinds,owner in (((self.days[0],),plan.kinds,self.owner),
                                     (plan.days,("hourly",),self.owner),
                                     (plan.days,plan.kinds,lambda:"other-owner")):
                with self.assertRaises(PlanRejected):
                    gate.execute(self.planner,plan.receipt,days,kinds,proof=proof,
                        owner=owner,quiescent=self.idle,approved=True)
            run.assert_called_once()
            marker=self.backup/"manifest.json"
            original=marker.read_bytes()
            marker.write_bytes(original+b" ")
            with self.assertRaises(PlanRejected):
                gate.execute(self.planner,plan.receipt,plan.days,plan.kinds,proof=proof,
                    owner=self.owner,quiescent=self.idle,approved=True)
            run.assert_called_once()
            marker.write_bytes(original)
        self.assertEqual(self.snapshot(),before)
        # A route mock must never leave an imported native module holding
        # a synthetic SID callable for later same-process Windows tests.
        self.assertIs(raw_native.current_sid,live_sid)
        self.assertIs(raw_phase.current_sid,live_sid)
