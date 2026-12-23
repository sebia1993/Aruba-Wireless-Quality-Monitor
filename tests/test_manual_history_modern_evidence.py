"""Synthetic modern RF date evidence, distinct from deletion authorization."""
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from contextlib import closing
import sqlite3
import shutil

from awqm.hourly_rf_store import HourlyRFStore
from awqm.storage import day_start
from awqm.manual_history_plan import PlanRejected


class ModernEvidenceTests(TestCase):
    def setUp(self):
        work=TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.root=Path(work.name)
        self.live=self.root/"live";self.live.mkdir()
        self.backup=self.root/"backup";self.backup.mkdir()
        a=day_start("20261111");b=day_start("20261112")
        store=HourlyRFStore(self.live,clock=lambda:b+3600)
        try:
            for at in (a+60,b+60):
                store.ingest_samples([dict(site="fixture",physical_ap_id="fixture:02:00:00:00:00:01",
                    radio_id="fixture-radio",band="5GHz",observed_at=at,ap_name="fixture",owner_wlc_id="WLC-1",
                    utilization=30,interference=2,noise=-95,clients=3)])
        finally:store.close()
        self.file=self.live/"hourly-rf-v2.db"
        with closing(sqlite3.connect(self.file)) as db:
            db.execute("PRAGMA journal_mode=DELETE").fetchone()
        shutil.copy2(self.file,self.backup/self.file.name)

    def read(self,days=("20261111",)):
        from awqm.manual_history_modern_evidence import inspect_modern_rf_selection
        return inspect_modern_rf_selection(self.live,self.backup,days,authorized=lambda:True)

    def test_selected_dates_exact_in_both_snapshots_no_mutation(self):
        before=self.file.read_bytes()
        proof=self.read()
        self.assertEqual(proof.days,("20261111",))
        self.assertEqual(proof.counts[0][1][0],("rf_hourly_v2",1))
        self.assertEqual(proof.counts[0][1][1],("rf_5m_v2",1))
        self.assertEqual(len(proof.counts),1)
        self.assertEqual(self.file.read_bytes(),before)
        self.assertEqual((self.backup/self.file.name).read_bytes(),before)

    def test_changed_selected_backup_record_is_not_evidence(self):
        with closing(sqlite3.connect(self.backup/self.file.name)) as db,db:
            db.execute("UPDATE rf_hourly_v2 SET util_sum=99 WHERE day_start=?",(day_start("20261111"),))
        with self.assertRaises(PlanRejected):self.read()

    def test_retained_cross_date_interval_is_not_a_disjoint_selection(self):
        with closing(sqlite3.connect(self.file)) as db,db:
            db.execute("UPDATE rf_hourly_v2 SET cur_streak_start=?,cur_streak_last=? WHERE day_start=?",
                       (day_start("20261111")+60,day_start("20261112")+60,day_start("20261112")))
        shutil.copy2(self.file,self.backup/self.file.name)
        with self.assertRaises(PlanRejected):self.read()

    def test_multiple_dates_and_unknown_schema_are_distinct(self):
        both=self.read(("20261111","20261112"))
        self.assertEqual([dict(counts)["rf_hourly_v2"] for _,counts in both.counts],[1,1])
        with closing(sqlite3.connect(self.file)) as db,db:
            db.execute("CREATE TRIGGER fixture AFTER DELETE ON rf_hourly_v2 BEGIN DELETE FROM rf_5m_v2; END")
        shutil.copy2(self.file,self.backup/self.file.name)
        with self.assertRaises(PlanRejected):self.read()

    def test_authority_and_missing_backup_fail_closed(self):
        from awqm.manual_history_modern_evidence import inspect_modern_rf_selection
        with self.assertRaises(PlanRejected):
            inspect_modern_rf_selection(self.live,self.backup,("20261111",),authorized=lambda:False)
        (self.backup/self.file.name).unlink()
        with self.assertRaises(PlanRejected):self.read()

    def test_matching_unknown_schema_still_rejected(self):
        with closing(sqlite3.connect(self.file)) as db,db:
            db.execute("ALTER TABLE rf_hourly_v2 ADD COLUMN fixture_unreviewed TEXT")
        shutil.copy2(self.file,self.backup/self.file.name)
        with self.assertRaises(PlanRejected):self.read()

    def test_owner_bound_verified_backup_copies_real_modern_rf_without_other_data(self):
        import json,hashlib
        from awqm.storage import Store
        from awqm.maintenance import verified_backup,verify
        from types import SimpleNamespace
        binding="desktop-v1:"+"a"*64
        space=lambda _:SimpleNamespace(total=10**12,free=10**11)
        with Store(self.live,mode="diagnostic") as base:
            # Keep a real WAL producer open during verified backup.
            live=HourlyRFStore(self.live)
            try:
                destination=self.root/"verified"
                p=verified_backup(base,destination,include_raw=True,usage=space,
                    desktop_binding=binding,authorized=lambda:True)
                manifest=verify(p)
                self.assertEqual(manifest["format"],2)
                self.assertEqual(manifest["include_modern_rf"],True)
                self.assertEqual(manifest["desktop_binding"],binding)
                self.assertIn("hourly-rf-v2.db",manifest["files"])
                self.assertEqual(manifest["sha256"]["hourly-rf-v2.db"],hashlib.sha256((p/self.file.name).read_bytes()).hexdigest())
                self.assertNotIn("association.db",manifest["files"])
                self.assertFalse((p/"hourly-rf-v2.db-wal").exists())
                with closing(sqlite3.connect(p/self.file.name)) as db:
                    self.assertEqual(db.execute("SELECT count(*) FROM rf_hourly_v2").fetchone(),(2,))
                manifest.pop("desktop_binding")
                (p/"manifest.json").write_text(json.dumps(manifest),encoding="utf8")
                with self.assertRaises(ValueError):verify(p)
                old=verified_backup(base,self.root/"legacy",include_raw=True,usage=space)
                self.assertEqual(verify(old)["format"],1)
                self.assertNotIn("hourly-rf-v2.db",verify(old)["files"])
            finally:live.close()

    def test_bound_selection_requires_actual_owner_point_and_history_bytes(self):
        from awqm.manual_history_modern_evidence import inspect_bound_modern_rf_selection
        from awqm.maintenance import verified_backup
        from awqm.storage import Store
        from awqm.storage_locations import desktop_backup_binding
        from types import SimpleNamespace
        import json
        state=self.root/"desktop";state.mkdir()
        data=state/"data";data.mkdir()
        backup_root=state/"backup";backup_root.mkdir()
        shutil.copy2(self.file,data/self.file.name)
        space=lambda _:SimpleNamespace(total=10**12,free=10**11)
        with Store(data,mode="diagnostic") as core:
            point=verified_backup(core,backup_root/"manual-fixture",include_raw=True,usage=space,
                authorized=lambda:True,desktop_binding=desktop_backup_binding(state))
        def inspect(owner=lambda:"fixture"):
            return inspect_bound_modern_rf_selection(state,point,("20261111",),owner=owner,
                quiescent=lambda:True,wall_clock=lambda:day_start("20261222"))
        proof=inspect()
        self.assertEqual(proof.selection.counts[0][1][0],("rf_hourly_v2",1))
        with self.assertRaises(PlanRejected):inspect(lambda:None)
        meta=json.loads((point/"manifest.json").read_bytes())
        meta["desktop_binding"]="desktop-v1:"+"a"*64
        (point/"manifest.json").write_text(json.dumps(meta),encoding="utf8")
        with self.assertRaises(PlanRejected):inspect()
