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

    def _mixed_fixture(self):
        from awqm.manual_history_mixed_protection import inspect_mixed_history_protection
        path=self.data/"radio_1h_202611.db"
        with closing(sqlite3.connect(path)) as db,db:
            db.execute(AGG_SCHEMA)
            db.executemany("INSERT INTO radio_aggregate VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                [(day_start(day),"r","e","5",36,"s",1,1,0,0,0,0,0,0,0,None,None,None,0)
                 for day in ("20261111","20261112")])
        with Store(self.data,mode="diagnostic") as core:
            with core._db(self.data/"core.db") as db:
                db.execute("INSERT INTO aggregate_manifest VALUES ('20261111',1,1,1,1)")
            snapshot=self.point.parent/"mixed"
            verified_backup(core,snapshot,include_raw=True,desktop_binding=desktop_backup_binding(self.state),
                            authorized=lambda:True,usage=lambda _:SimpleNamespace(total=10**12,free=10**11))
        for member in self.data.glob("*.db"):
            with closing(sqlite3.connect(member)) as db:
                db.execute("PRAGMA journal_mode=DELETE").fetchone()
        def proof():
            return inspect_mixed_history_protection(self.state,snapshot,("20261111",),
                owner=lambda:"fixture" if self.allowed else None,quiescent=lambda:True,wall_clock=lambda:self.now)
        return path,snapshot,proof

    def test_mixed_readonly_exact_retired_legacy_and_modern_backup(self):
        path,snapshot,proof=self._mixed_fixture()
        before={p:p.read_bytes() for p in self.state.rglob("*") if p.is_file()}
        result=proof()
        self.assertEqual([(r.day,r.kind,r.rows) for r in result.legacy_rows],[("20261111","hourly",1)])
        self.assertEqual(tuple(name for name,_ in result.legacy_stamps),(path.name,))
        self.assertEqual(before,{p:p.read_bytes() for p in self.state.rglob("*") if p.is_file()})
        with closing(sqlite3.connect(path)) as db,db:
            db.execute("UPDATE radio_aggregate SET utilization_sum=99 WHERE bucket=?",(day_start("20261111"),))
        with self.assertRaises(PlanRejected):proof()

    def _mixed_execute(self,*,native):
        from awqm.windows_manual_history_mixed import MixedHistoryApproval,_execute,execute_windows_mixed_history
        from unittest.mock import patch
        from uuid import uuid4
        path,snapshot,prove=self._mixed_fixture()
        modern=self.data/"hourly-rf-v2.db"
        retained=self._retained_modern()
        before={p.relative_to(self.state):p.read_bytes() for p in self.state.rglob("*")
                if p.is_file() and p not in (path,modern)}
        sid=self._native_fixture_acl() if native else None
        proof=prove()
        days=("20261111",)
        approval=MixedHistoryApproval(proof,owner="fixture",days=days,approved=True)
        @contextmanager
        def connect(name):
            with closing(sqlite3.connect((self.data/name).as_uri()+"?mode=rw",uri=True)) as db:yield db
        @contextmanager
        def lease():yield SimpleNamespace(active=lambda:True,connect=connect)
        @contextmanager
        def pin():yield lambda:True
        if native:
            with (patch("awqm.windows_manual_history_lease._native_desktop_state",return_value=self.state),
                  patch("awqm.collection_owner.NAME","Global\\AWQM-mixed-test-"+uuid4().hex),
                  patch("awqm.desktop_app.service_state",return_value="stopped")):
                outcome=execute_windows_mixed_history(proof,approval,owner="fixture",days=days,expected_sid=sid)
        else:outcome=_execute(proof,approval,owner="fixture",days=days,lease=lease,pin=pin)
        self.assertEqual(outcome,"completed")
        self.assertFalse(proof.current())
        with self.assertRaises(PlanRejected):approval.consume(proof,owner="fixture",days=days)
        with closing(sqlite3.connect(path)) as db:
            self.assertEqual(db.execute("SELECT bucket FROM radio_aggregate").fetchall(),[(day_start("20261112"),)])
        from awqm.manual_history_modern_evidence import _PARTITIONS
        with closing(sqlite3.connect(modern)) as db:
            for table,column in _PARTITIONS:
                self.assertEqual(db.execute(f"SELECT count(*) FROM {table} WHERE {column}<?",(day_start("20261112"),)).fetchone(),(0,))
        self.assertEqual(self._retained_modern(),retained)
        self.assertEqual(before,{p.relative_to(self.state):p.read_bytes() for p in self.state.rglob("*")
                                if p.is_file() and p not in (path,modern)})

    def test_private_mixed_approval_consumes_once_and_preserves_unselected(self):
        self._mixed_execute(native=False)

    @skipUnless(sys.platform=="win32","requires native mixed NTFS lease")
    def test_hosted_native_mixed_approval_holds_all_writers(self):
        self._mixed_execute(native=True)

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

    def _native_fixture_acl(self):
        import win32api
        import win32con
        import win32file
        import win32security as sec
        from awqm.windows_security import current_sid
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
        return sid

    @skipUnless(sys.platform=="win32","requires native fixed NTFS lease")
    def test_hosted_native_modern_exact_writer_and_backup_pin(self):
        from unittest.mock import patch
        from uuid import uuid4
        from awqm.windows_manual_history_modern import ModernHistoryApproval,execute_windows_modern_history
        sid=self._native_fixture_acl()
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

    def test_typed_modern_web_preview_and_backup_consent_do_not_enable_unqualified_writer(self):
        # Exercise the negative gate explicitly on every platform; production
        # is now qualified for modern-only dates by the positive native HTTP test.
        from unittest.mock import patch
        self.enterContext(patch("awqm.manual_history_candidate._MODERN_ROUTE_QUALIFIED",False))
        from awqm.manual_history_plan import ManualHistoryPlanner
        from awqm.manual_history_web import ManualHistoryReview
        from awqm.manual_history_candidate import NativeHistoryCandidate
        from contextlib import nullcontext
        backup=self.point.parent/("manual-"+"a"*32)
        self.point.rename(backup)
        review=ManualHistoryReview(ManualHistoryPlanner(self.data,wall_clock=lambda:self.now),
                    state_root=self.state,candidate=NativeHistoryCandidate(nullcontext))
        def call(action,**fields):
            return review.request(dict(action=action,**fields),owner="fixture",
                         authorized=lambda:self.allowed,quiescent=lambda:True)
        before={p.relative_to(self.state):p.read_bytes() for p in self.state.rglob("*") if p.is_file()}
        self.assertEqual(call("preview",days=["20261111"],kinds=["modern_rf","raw"])[0],409)
        code,preview=call("preview",days=["20261111"],kinds=["modern_rf"])
        self.assertEqual(code,200,preview)
        self.assertGreater(dict(preview["selected_rows_by_kind"])["modern_rf"],0)
        token=preview["receipt"]
        code,choices=call("backup_choices",receipt=token)
        self.assertEqual(code,200,choices)
        self.assertEqual(len(choices["backup_choices"]),1)
        code,verified=call("backup_select",receipt=token,backup_id=choices["backup_choices"][0]["id"])
        self.assertEqual(code,200,verified)
        self.assertTrue(verified["verified_backup"])
        code,ack=call("backup_acknowledge",receipt=token,backup_receipt=verified["backup_receipt"],acknowledged=True)
        self.assertEqual(code,200,ack)
        self.assertFalse(ack["execution_available"])
        self.assertEqual(call("approve",receipt=token,days=["20261111"],kinds=["modern_rf"],approved=True)[0],409)
        self.assertEqual(call("approve",receipt=token,days=["20261111"],kinds=["modern_rf"],approved=True)[0],409)
        self.assertEqual(before,{p.relative_to(self.state):p.read_bytes() for p in self.state.rglob("*") if p.is_file()})

    def test_typed_modern_candidate_uses_exact_one_use_receipt_and_preserves_other_dates(self):
        from unittest.mock import patch
        from contextlib import nullcontext
        from awqm.manual_history_plan import ManualHistoryPlanner
        from awqm.manual_history_web import ManualHistoryReview
        from awqm.manual_history_candidate import NativeHistoryCandidate
        from awqm.windows_manual_history_modern import _execute
        self.point.rename(self.point.parent/("manual-"+"a"*32))
        path=self.data/"hourly-rf-v2.db"
        retained=self._retained_modern()
        before={p.relative_to(self.state):p.read_bytes() for p in self.state.rglob("*") if p.is_file() and p!=path}
        gate=NativeHistoryCandidate(nullcontext)
        review=ManualHistoryReview(ManualHistoryPlanner(self.data,wall_clock=lambda:self.now),
                              state_root=self.state,candidate=gate)
        def request(action,**fields):
            return review.request(dict(action=action,**fields),owner="fixture",
                         authorized=lambda:self.allowed,quiescent=lambda:True)
        def approve_point():
            code,preview=request("preview",days=["20261111"],kinds=["modern_rf"])
            self.assertEqual(code,200,preview)
            receipt=preview["receipt"]
            code,choices=request("backup_choices",receipt=receipt)
            self.assertEqual(code,200,choices)
            code,verified=request("backup_select",receipt=receipt,backup_id=choices["backup_choices"][0]["id"])
            self.assertEqual(code,200,verified)
            code,ack=request("backup_acknowledge",receipt=receipt,backup_receipt=verified["backup_receipt"],acknowledged=True)
            self.assertEqual(code,200,ack)
            self.assertTrue(ack["execution_available"])
            return receipt
        @contextmanager
        def connect():
            with closing(sqlite3.connect(path)) as db:yield db
        @contextmanager
        def lease():yield SimpleNamespace(active=lambda:True,connect=connect)
        @contextmanager
        def pin():yield lambda:True
        invoked=[]
        def execute(proof,approval,*,owner,days,expected_sid):
            invoked.append((owner,days))
            return _execute(proof,approval,owner=owner,days=days,lease=lease,pin=pin)
        with (patch.object(gate,"available",return_value=True),
              # The real Windows backup binding needs the actual user SID;
              # only the platform-neutral fixture uses a synthetic identity.
              (nullcontext() if sys.platform=="win32" else
               patch("awqm.windows_security.current_sid",return_value="fixture")),
              patch("awqm.windows_manual_history_modern.execute_windows_modern_history",side_effect=execute)):
            receipt=approve_point()
            self.assertEqual(request("approve",receipt=receipt,days=["20261112"],kinds=["modern_rf"],approved=True)[0],409)
            self.assertEqual(invoked,[])
            receipt=approve_point()
            code,result=request("approve",receipt=receipt,days=["20261111"],kinds=["modern_rf"],approved=True)
            self.assertEqual(code,200,result)
            self.assertEqual(result["state"],"completed")
            self.assertEqual(len(result["results"]),1)
            self.assertGreater(result["results"][0]["deleted_rows"],0)
            self.assertEqual(invoked,[("fixture",("20261111",))])
            self.assertEqual(request("approve",receipt=receipt,days=["20261111"],kinds=["modern_rf"],approved=True)[0],409)
        self._assert_selected_only(before,retained)

    @skipUnless(sys.platform=="win32","requires exact native NTFS and normal local HTTP owner")
    def test_hosted_modern_candidate_exact_http_approval_and_native_writer(self):
        from unittest.mock import patch
        from threading import RLock,Thread
        from http.client import HTTPConnection
        from uuid import uuid4
        import json
        from awqm.desktop_operations import DesktopOperations
        from awqm.desktop_web import desktop_server
        from awqm.manual_history_web import ROUTE
        self.point.rename(self.point.parent/("manual-"+"a"*32))
        sid=self._native_fixture_acl()
        devices=SimpleNamespace(closed=False,handoff_pending=False,lock=RLock(),
            service_status=lambda:"stopped",profiles=SimpleNamespace(root=self.state),
            batch=None,_exception_probe=None,_ownership=lambda:"idle")
        devices.operations=DesktopOperations(devices,SimpleNamespace(status=lambda:{"writer_active":False}))
        server=self.enterContext(desktop_server(0,settings_token="fixture-token",devices=devices))
        thread=Thread(target=server.serve_forever,kwargs={"poll_interval":.02},daemon=True)
        thread.start();self.addCleanup(thread.join,3);self.addCleanup(server.shutdown)
        path=self.data/"hourly-rf-v2.db"
        retained=self._retained_modern()
        def post(action,*,token="fixture-token",**fields):
            c=HTTPConnection("127.0.0.1",server.server_port,timeout=45)
            try:
                c.request("POST","/api/desktop/analysis",body=json.dumps(dict(source=ROUTE,
                    fields={"payload":json.dumps(dict(action=action,**fields))})),headers={
                    "Content-Type":"application/json","Origin":f"http://127.0.0.1:{server.server_port}",
                    "X-AWQM-Settings":token})
                resp=c.getresponse()
                return resp.status,json.loads(resp.read())
            finally:c.close()
        with (patch("awqm.windows_manual_history_lease._native_desktop_state",return_value=self.state),
              patch("awqm.collection_owner.NAME","Global\\AWQM-modern-http-test-"+uuid4().hex),
              patch("awqm.desktop_app.service_state",return_value="stopped")):
            before={p.relative_to(self.state):p.read_bytes() for p in self.state.rglob("*") if p.is_file() and p!=path}
            code,preview=post("preview",days=["20261111"],kinds=["modern_rf"])
            self.assertEqual(code,200,preview)
            receipt=preview["receipt"]
            self.assertEqual(post("approve",token="wrong",receipt=receipt,days=["20261111"],
                         kinds=["modern_rf"],approved=True)[0],403)
            code,choices=post("backup_choices",receipt=receipt)
            self.assertEqual(code,200,choices)
            code,verified=post("backup_select",receipt=receipt,backup_id=choices["backup_choices"][0]["id"])
            self.assertEqual(code,200,verified)
            code,ack=post("backup_acknowledge",receipt=receipt,backup_receipt=verified["backup_receipt"],acknowledged=True)
            self.assertEqual(code,200,ack);self.assertTrue(ack["execution_available"])
            code,result=post("approve",receipt=receipt,days=["20261111"],kinds=["modern_rf"],approved=True)
            self.assertEqual(code,200,result);self.assertEqual(result["state"],"completed")
            self.assertEqual(post("approve",receipt=receipt,days=["20261111"],kinds=["modern_rf"],approved=True)[0],409)
            self._assert_selected_only(before,retained)

    def _mixed_http(self, *, native):
        from unittest.mock import patch
        from threading import RLock,Thread
        from http.client import HTTPConnection
        from uuid import uuid4
        import json
        from awqm.desktop_operations import DesktopOperations
        from awqm.desktop_web import desktop_server
        from awqm.manual_history_web import ROUTE
        from awqm.windows_manual_history_mixed import _execute
        legacy,snapshot,_=self._mixed_fixture()
        snapshot.rename(snapshot.parent/("manual-"+"b"*32))
        self.point.rename(self.point.parent/("manual-"+"a"*32))
        self._native_fixture_acl() if native else None
        devices=SimpleNamespace(closed=False,handoff_pending=False,lock=RLock(),
            service_status=lambda:"stopped",profiles=SimpleNamespace(root=self.state),
            batch=None,_exception_probe=None,_ownership=lambda:"idle")
        devices.operations=DesktopOperations(devices,SimpleNamespace(status=lambda:{"writer_active":False}))
        server=self.enterContext(desktop_server(0,settings_token="fixture-token",devices=devices))
        thread=Thread(target=server.serve_forever,kwargs={"poll_interval":.02},daemon=True)
        thread.start();self.addCleanup(thread.join,3);self.addCleanup(server.shutdown)
        modern=self.data/"hourly-rf-v2.db"
        days=["20261111"];kinds=["hourly","modern_rf"]
        retained=self._retained_modern()
        def post(action,*,token="fixture-token",**fields):
            c=HTTPConnection("127.0.0.1",server.server_port,timeout=45)
            try:
                c.request("POST","/api/desktop/analysis",body=json.dumps(dict(source=ROUTE,
                    fields={"payload":json.dumps(dict(action=action,**fields))})),headers={
                    "Content-Type":"application/json","Origin":f"http://127.0.0.1:{server.server_port}",
                    "X-AWQM-Settings":token})
                reply=c.getresponse()
                return reply.status,json.loads(reply.read())
            finally:c.close()
        def ready():
            code,preview=post("preview",days=days,kinds=kinds)
            self.assertEqual(code,200,preview)
            self.assertGreater(dict(preview["selected_rows_by_kind"])["modern_rf"],0)
            self.assertEqual(dict(preview["selected_rows_by_kind"])["hourly"],1)
            receipt=preview["receipt"]
            code,choices=post("backup_choices",receipt=receipt)
            self.assertEqual(code,200,choices);self.assertEqual(len(choices["backup_choices"]),2)
            for item in choices["backup_choices"]:
                code,verified=post("backup_select",receipt=receipt,backup_id=item["id"])
                if code==200:break
            self.assertEqual(code,200,verified);self.assertTrue(verified["mixed_rf"])
            code,ack=post("backup_acknowledge",receipt=receipt,backup_receipt=verified["backup_receipt"],acknowledged=True)
            self.assertEqual(code,200,ack);self.assertTrue(ack["execution_available"])
            return receipt
        @contextmanager
        def connect(name):
            with closing(sqlite3.connect((self.data/name).as_uri()+"?mode=rw",uri=True)) as db:yield db
        @contextmanager
        def lease():yield SimpleNamespace(active=lambda:True,connect=connect)
        @contextmanager
        def pin():yield lambda:True
        def execute(proof,approval,*,owner,days,expected_sid):
            return _execute(proof,approval,owner=owner,days=days,lease=lease,pin=pin)
        from contextlib import ExitStack
        with ExitStack() as stack:
            stack.enter_context(patch("awqm.windows_manual_history_lease._native_desktop_state",return_value=self.state))
            stack.enter_context(patch("awqm.collection_owner.NAME","Global\\AWQM-mixed-http-test-"+uuid4().hex))
            stack.enter_context(patch("awqm.desktop_app.service_state",return_value="stopped"))
            if not native:
                stack.enter_context(patch("awqm.manual_history_candidate.NativeHistoryCandidate.available",return_value=True))
                if sys.platform!="win32":
                    stack.enter_context(patch("awqm.windows_security.current_sid",return_value="fixture"))
                stack.enter_context(patch("awqm.windows_manual_history_mixed.execute_windows_mixed_history",side_effect=execute))
            before={p.relative_to(self.state):p.read_bytes() for p in self.state.rglob("*")
                    if p.is_file() and p not in (legacy,modern)}
            receipt=ready()
            self.assertEqual(post("approve",token="wrong",receipt=receipt,days=days,kinds=kinds,approved=True)[0],403)
            self.assertEqual(post("approve",receipt=receipt,days=days,kinds=["modern_rf"],approved=True)[0],409)
            receipt=ready()
            code,result=post("approve",receipt=receipt,days=days,kinds=kinds,approved=True)
            self.assertEqual(code,200,result);self.assertEqual(result["state"],"completed")
            self.assertEqual([(r["day"],r["kind"]) for r in result["results"]],[(days[0],k) for k in kinds])
            self.assertEqual(result["results"][0]["deleted_rows"],1)
            self.assertEqual(post("approve",receipt=receipt,days=days,kinds=kinds,approved=True)[0],409)
            self.assertEqual(self._retained_modern(),retained)
            from awqm.manual_history_modern_evidence import _PARTITIONS
            with closing(sqlite3.connect(modern)) as db:
                for table,column in _PARTITIONS:
                    self.assertEqual(db.execute(f"SELECT count(*) FROM {table} WHERE {column}<?",
                        (day_start("20261112"),)).fetchone(),(0,))
            with closing(sqlite3.connect(legacy)) as db:
                self.assertEqual(db.execute("SELECT bucket FROM radio_aggregate").fetchall(),[(day_start("20261112"),)])
            self.assertEqual(before,{p.relative_to(self.state):p.read_bytes() for p in self.state.rglob("*")
                    if p.is_file() and p not in (legacy,modern)})

    def test_mixed_http_exact_selection_and_consumption(self):
        self._mixed_http(native=False)

    @skipUnless(sys.platform=="win32","requires exact native NTFS and local HTTP owner")
    def test_hosted_mixed_http_exact_selection_and_consumption(self):
        self._mixed_http(native=True)
