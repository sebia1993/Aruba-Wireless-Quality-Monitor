"""Exact synthetic modern-only protection; no product or operating device writes."""
from contextlib import closing,contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase,skipUnless
import sqlite3
import sys
from awqm.storage import Store, AGG_SCHEMA, day_start
from awqm.hourly_rf_store import HourlyRFStore
from awqm.maintenance import verified_backup
from awqm.quality_ledger import QualityLedger
from awqm.manual_history_plan import PlanRejected
from awqm.storage_locations import desktop_backup_binding


class ModernProtectionTests(TestCase):
    def setUp(self):
        self.state=Path(self.enterContext(TemporaryDirectory())).resolve()/"AWQM"/"desktop"
        (self.state/"control").mkdir(parents=True)
        self.data=self.state/"data"
        self.point=self.state/"backup"/"fixture"
        self.point.parent.mkdir()
        self.now=day_start("20261222")
        with Store(self.data,mode="diagnostic") as core:
            QualityLedger(core)
            modern=HourlyRFStore(self.data,clock=lambda:self.now)
            for day in ("20261111","20261112"):
                modern.ingest_samples([dict(site="fixture",physical_ap_id="fixture:02:00:00:00:00:01",
                    radio_id="r0",band="5GHz",observed_at=day_start(day)+60,ap_name="fixture",
                    owner_wlc_id="WLC-1",utilization=20,interference=2,noise=-96,clients=3)])
            modern.close()
            verified_backup(core,self.point,include_raw=True,desktop_binding=desktop_backup_binding(self.state),authorized=lambda:True,
                            usage=lambda _:SimpleNamespace(total=10**12,free=10**11))
        for path in self.data.glob("*.db"):
            with closing(sqlite3.connect(path)) as db:
                db.execute("PRAGMA journal_mode=DELETE").fetchone()
        self.allowed=True

    def prove(self):
        from awqm.manual_history_modern_protection import build_modern_history_protection
        return build_modern_history_protection(self.state,self.point,("20261111",),
                owner=lambda:"fixture" if self.allowed else None,quiescent=lambda:True,
                wall_clock=lambda:self.now)

    def test_modern_only_proof_preserves_disjoint_legacy_file_and_core(self):
        path=self.data/"radio_1h_202611.db"
        with closing(sqlite3.connect(path)) as db,db:
            db.execute(AGG_SCHEMA)
            db.execute("INSERT INTO radio_aggregate VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (day_start("20261112"),"r","e","5",36,"s",1,1,0,0,0,0,0,0,0,None,None,None,0))
        before={p.name:p.read_bytes() for p in self.data.glob("*.db")}
        proof=self.prove()
        self.assertTrue(proof.current())
        self.assertIn(path.name,dict(proof.dependencies))
        self.assertEqual({p.name:p.read_bytes() for p in self.data.glob("*.db")},before)
        self.allowed=False
        self.assertFalse(proof.current())

    def test_legacy_overlap_or_manifest_blocks_no_partial_scope(self):
        path=self.data/"radio_1h_202611.db"
        with closing(sqlite3.connect(path)) as db,db:
            db.execute(AGG_SCHEMA)
            db.execute("INSERT INTO radio_aggregate VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (day_start("20261111"),"r","e","5",36,"s",1,1,0,0,0,0,0,0,0,None,None,None,0))
        with self.assertRaises(PlanRejected): self.prove()
        with closing(sqlite3.connect(path)) as db,db:
            db.execute("DELETE FROM radio_aggregate")
        with closing(sqlite3.connect(self.data/"core.db")) as db,db:
            db.execute("INSERT INTO aggregate_manifest VALUES ('20261111',1,1,1,1)")
        with self.assertRaises(PlanRejected): self.prove()

    def test_core_latest_and_operator_evidence_are_not_unchecked(self):
        with closing(sqlite3.connect(self.data/"core.db")) as db,db:
            db.execute("INSERT INTO latest VALUES ('fixture',?, '{}','valid')",(day_start("20261111"),))
        with self.assertRaises(PlanRejected):self.prove()

    def test_changed_backup_or_dependency_revokes_proof(self):
        proof=self.prove()
        with closing(sqlite3.connect(self.data/"core.db")) as db,db:
            db.execute("INSERT INTO metadata VALUES ('fixture-change','new')")
        self.assertFalse(proof.current())


    def _retained_modern(self):
        from awqm.manual_history_modern_evidence import _PARTITIONS
        with closing(sqlite3.connect(self.data/"hourly-rf-v2.db")) as db:
            return {table:sorted(db.execute(f"SELECT * FROM {table} WHERE {column}>=?",
                        (day_start("20261112"),)).fetchall(),key=repr) for table,column in _PARTITIONS}

    def _assert_selected_only(self,before,retained):
        from awqm.manual_history_modern_evidence import _PARTITIONS
        with closing(sqlite3.connect(self.data/"hourly-rf-v2.db")) as db:
            for table,column in _PARTITIONS:
                self.assertEqual(db.execute(f"SELECT count(*) FROM {table} WHERE {column}<?",
                    (day_start("20261112"),)).fetchone(),(0,))
        self.assertEqual(self._retained_modern(),retained)
        self.assertTrue(retained["rf_hourly_v2"] and retained["rf_5m_v2"])
        self.assertEqual({p.relative_to(self.state):p.read_bytes() for p in self.state.rglob("*")
                if p.is_file() and p!=self.data/"hourly-rf-v2.db"},before)

    def test_actual_held_wal_to_rollback_and_one_use_selection(self):
        from awqm.windows_manual_history_modern import ModernHistoryApproval,_execute,_native_proof_paths
        path=self.data/"hourly-rf-v2.db"
        with closing(sqlite3.connect(path)) as db:
            self.assertEqual(db.execute("PRAGMA journal_mode=WAL").fetchone(),("wal",))
        proof=self.prove()
        folders,files=_native_proof_paths(proof)
        self.assertNotIn(path,files)
        self.assertIn(self.point/path.name,files)
        retained=self._retained_modern()
        before={p.relative_to(self.state):p.read_bytes() for p in self.state.rglob("*") if p.is_file() and p!=path}
        @contextmanager
        def connect():
            with closing(sqlite3.connect(path)) as db:yield db
        @contextmanager
        def lease():
            yield SimpleNamespace(active=lambda:True,connect=connect)
        @contextmanager
        def pin():
            yield lambda:True
        approval=ModernHistoryApproval(proof,owner="fixture",days=("20261111",),approved=True)
        self.assertEqual(_execute(proof,approval,owner="fixture",days=("20261111",),lease=lease,pin=pin),"completed")
        self._assert_selected_only(before,retained)
        with self.assertRaises(PlanRejected):
            _execute(proof,approval,owner="fixture",days=("20261111",),lease=lease,pin=pin)

    @skipUnless(sys.platform=="win32","requires native fixed NTFS lease")
    def test_hosted_native_modern_exact_writer_and_backup_pin(self):
        from unittest.mock import patch
        from uuid import uuid4
        import win32api
        import win32con
        import win32file
        import win32security as sec
        from awqm.windows_security import current_sid
        from awqm.windows_manual_history_modern import ModernHistoryApproval,execute_windows_modern_history
        if (win32file.GetDriveType(self.state.anchor)!=win32con.DRIVE_FIXED
                or win32api.GetVolumeInformation(self.state.anchor)[4]!="NTFS"):
            self.skipTest("fixed NTFS fixture required")
        sid=current_sid()
        dacl={directory:sec.ConvertStringSecurityDescriptorToSecurityDescriptor(
            f"D:P(A;{flags};FA;;;{sid})(A;{flags};FA;;;SY)(A;{flags};FA;;;BA)",
            sec.SDDL_REVISION_1).GetSecurityDescriptorDacl()
            for directory,flags in ((False,""),(True,"OICI"))}
        for file in sorted((self.state,*self.state.rglob("*")),key=lambda p:len(p.parts),reverse=True):
            sec.SetNamedSecurityInfo(str(file),sec.SE_FILE_OBJECT,
                sec.DACL_SECURITY_INFORMATION|sec.PROTECTED_DACL_SECURITY_INFORMATION,
                None,None,dacl[file.is_dir()],None)
        path=self.data/"hourly-rf-v2.db"
        with closing(sqlite3.connect(path)) as db:
            self.assertEqual(db.execute("PRAGMA journal_mode=WAL").fetchone(),("wal",))
        retained=self._retained_modern()
        before={p.relative_to(self.state):p.read_bytes() for p in self.state.rglob("*") if p.is_file() and p!=path}
        with (patch("awqm.windows_manual_history_lease._native_desktop_state",return_value=self.state),
              patch("awqm.collection_owner.NAME","Global\\AWQM-modern-test-"+uuid4().hex),
              patch("awqm.desktop_app.service_state",return_value="stopped")):
            proof=self.prove()
            approval=ModernHistoryApproval(proof,owner="fixture",days=("20261111",),approved=True)
            self.assertEqual(execute_windows_modern_history(proof,approval,owner="fixture",
                days=("20261111",),expected_sid=sid),"completed")
            self._assert_selected_only(before,retained)
