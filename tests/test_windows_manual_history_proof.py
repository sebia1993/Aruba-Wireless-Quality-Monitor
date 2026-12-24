"""Native read-only proof pins for manual deletion qualification, temp fixtures only."""
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import sys
from unittest import TestCase,skipUnless
from unittest.mock import Mock,patch

from awqm.manual_history_plan import PlanRejected
from awqm.windows_manual_history_lease import _pin
from awqm.windows_manual_history_proof import _proof_paths,_pin_existing_proof


class WindowsHistoryProofTest(TestCase):
    def test_readonly_evidence_holds_no_write_or_delete_sharing(self):
        handle=Mock()
        files=SimpleNamespace(CreateFile=Mock(return_value=handle),FILE_FLAG_OPEN_REPARSE_POINT=0x200000)
        con=SimpleNamespace(READ_CONTROL=0x20000,FILE_SHARE_READ=1,FILE_SHARE_WRITE=2,
                            OPEN_EXISTING=3,FILE_FLAG_BACKUP_SEMANTICS=0x02000000)
        rights=SimpleNamespace(FILE_LIST_DIRECTORY=1,FILE_READ_DATA=1,FILE_READ_ATTRIBUTES=0x80)
        with (patch.dict(sys.modules,win32file=files,win32con=con,ntsecuritycon=rights),
              patch("awqm.windows_manual_history_lease._handle_id",return_value=(1,2)),
              patch("awqm.windows_manual_history_lease._handle_acl")):
            with _pin(Path("manifest.json"),directory=False,volume=1,owner="owner",share_write=False):
                files.CreateFile.assert_called_once_with("manifest.json",0x20081,1,None,3,0x200000,None)

    def test_proof_locations_exclude_live_writer_and_abort_unpinnable_absence(self):
        class Proof:
            state=Path("/test")
            live=state/"data"
            backup=state/"backup"/"chosen"
            file_name="radio_1h_202611.db"
            plan=SimpleNamespace(days=("20261111",))
            binding=((((1,2), (("core.db",(1,3)),("radio_1h_202611.db",(1,4)))),"digest"),
                     ((),(("core.db",(1,5)),("ap-focus.db",(1,6)),
                           ("hang-investigations.sqlite3",(1,7)),("user-interventions.db",(1,8)))))
        roots,files=_proof_paths(Proof())
        self.assertIn(Proof.state/"control",roots)
        self.assertIn(Proof.backup/Proof.file_name,files)
        self.assertNotIn(Proof.live/Proof.file_name,files)
        malformed=Proof()
        malformed.binding=(Proof.binding[0],((),(("core.db",(1,5)),("ap-focus.db",None))))
        with self.assertRaises(PlanRejected):
            _proof_paths(malformed)

    @skipUnless(sys.platform=="win32","requires fixed native NTFS")
    def test_native_proof_file_rejects_write_and_delete_then_releases(self):
        import win32api
        import win32con as c
        import win32file as f
        from pywintypes import error
        from ntsecuritycon import DELETE
        with TemporaryDirectory() as tmp:
            root=Path(tmp).resolve()/"proof"
            root.mkdir()
            if f.GetDriveType(root.anchor)!=c.DRIVE_FIXED or win32api.GetVolumeInformation(root.anchor)[4]!="NTFS":
                self.skipTest("fixed NTFS required")
            path=root/"manifest.json"
            path.write_text("synthetic")
            def open_right(access):
                return f.CreateFile(str(path),access,c.FILE_SHARE_READ|c.FILE_SHARE_WRITE|c.FILE_SHARE_DELETE,
                                    None,c.OPEN_EXISTING,f.FILE_FLAG_OPEN_REPARSE_POINT,None)
            open_right(c.GENERIC_WRITE|DELETE).Close()
            with _pin_existing_proof((root,),(path,),allowed=lambda:True,sid=None) as active:
                self.assertTrue(active())
                self.assertEqual(path.read_text(),"synthetic")
                for access in (c.GENERIC_WRITE,DELETE):
                    with self.assertRaises(error) as caught:
                        open_right(access).Close()
                    self.assertEqual(caught.exception.winerror,32)
            self.assertFalse(active())
            open_right(c.GENERIC_WRITE|DELETE).Close()
            self.assertEqual(path.read_text(),"synthetic")

    @skipUnless(sys.platform=="win32","requires native NTFS/SID and SQLite writer cohort")
    def test_native_exact_date_transaction_preserves_backup_and_operator_evidence(self):
        import sqlite3
        from collections import Counter
        from contextlib import closing
        from uuid import uuid4
        import win32api
        import win32con
        import win32file
        import win32security as sec

        from awqm.ap_focus_history import APFocusHistory
        from awqm.collection_owner import local_collection_lease
        from awqm.hang_investigation import HangInvestigationManager
        from awqm.maintenance import verified_backup
        from awqm.manual_history_plan import ManualHistoryPlanner
        from awqm.manual_history_protection import build_history_protection
        from awqm.quality_ledger import QualityLedger
        from awqm.storage import AGG_SCHEMA, RAW_SCHEMA, Store, day_start
        from awqm.user_interventions import UserInterventionStore
        from awqm.windows_manual_history_proof import execute_protected_windows_aggregate
        from awqm.windows_security import current_sid

        with TemporaryDirectory() as tmp:
            root=Path(tmp).resolve()
            if (win32file.GetDriveType(root.anchor)!=win32con.DRIVE_FIXED
                    or win32api.GetVolumeInformation(root.anchor)[4]!="NTFS"):
                self.skipTest("fixed NTFS required")
            state=root/"AWQM"/"desktop"
            data=state/"data"
            backup=state/"backup"/("manual-"+"a"*32)
            control=state/"control"
            sid=current_sid()
            now=day_start("20261222")
            days=("20261111","20261114")
            kept=day_start("20261112")
            target=data/"radio_1h_202611.db"
            control.mkdir(parents=True)
            with Store(data,mode="diagnostic") as store:
                QualityLedger(store)
                with closing(sqlite3.connect(target)) as db,db:
                    db.execute(AGG_SCHEMA)
                    db.executemany("INSERT INTO radio_aggregate VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                        [(bucket,"r","e","5",36,"s",1,1,0,0,0,0,0,0,0,None,None,None,0)
                         for bucket in (day_start(days[0]), kept, day_start(days[1]))])
                with store._db(data/"core.db") as db:
                    db.executemany("INSERT INTO aggregate_manifest VALUES (?,1,1,1,1)",[(d,) for d in days])
                verified_backup(store,backup,include_aggregates=True,
                                usage=lambda _:SimpleNamespace(total=10**12,free=10**11))
            # A successfully retired raw day may keep an exact empty raw
            # shard. This must be pinned as independent evidence, not used
            # as a writer or silently considered rebuildable.
            for day in days:
                with closing(sqlite3.connect(data/f"radio_{day}.db")) as db:
                    db.execute(RAW_SCHEMA);db.commit()
            APFocusHistory(data/"ap-focus.db",lambda:now).set_location("a"*64,"Synthetic building")
            from awqm.user_interests import UserInterests
            UserInterests(data/"interests.db",clock=lambda:now)
            with closing(sqlite3.connect(data/"interests.db")) as db,db:
                db.execute("INSERT INTO physical_ap_aliases VALUES (?,?,?)",
                           ("fixture-user","a"*64,"Synthetic AP"))
            (data/"maintenance.json").write_text('{"status":"idle","last_attempt":123}',encoding="utf-8")
            from awqm.control_ledger import ControlLedger
            ControlLedger(state)
            from test_manual_history_protection import seed_disjoint_history
            seed_disjoint_history(data,now)
            HangInvestigationManager(state,clock=lambda:now)
            UserInterventionStore(data/"user-interventions.db")
            for path in data.iterdir():
                if path.suffix in (".db",".sqlite3"):
                    with closing(sqlite3.connect(path)) as db:
                        db.execute("PRAGMA journal_mode=DELETE").fetchone()
            operator=data/"user-interventions.db"
            with closing(sqlite3.connect(operator)) as db,db:
                db.execute("""INSERT INTO user_interventions(kind,target,started_at,detail,created_at)
                              VALUES ('pause','fixture',?,'kept operator note',?)""",(now,now))
            # Secure leaves before replacing any inherited parent grants. Directory
            # grants also cover new fixture-only children (e.g. SQLite journals).
            # Leave the original owner untouched; native proof accepts these three
            # owners, and the CI token need not have WRITE_OWNER.
            trusted_owners={sid,"S-1-5-18","S-1-5-32-544"}
            dacl={directory:sec.ConvertStringSecurityDescriptorToSecurityDescriptor(
                f"D:P(A;{flags};FA;;;{sid})(A;{flags};FA;;;SY)(A;{flags};FA;;;BA)",
                sec.SDDL_REVISION_1).GetSecurityDescriptorDacl()
                for directory,flags in ((False,""),(True,"OICI"))}
            paths=sorted((state,*state.rglob("*")),key=lambda path:len(path.parts),reverse=True)
            for path in paths:
                try:
                    sec.SetNamedSecurityInfo(str(path),sec.SE_FILE_OBJECT,
                        sec.DACL_SECURITY_INFORMATION|sec.PROTECTED_DACL_SECURITY_INFORMATION,
                        None,None,dacl[path.is_dir()],None)
                    info=sec.GetNamedSecurityInfo(str(path),sec.SE_FILE_OBJECT,
                                                 sec.OWNER_SECURITY_INFORMATION)
                except Exception as exc:
                    raise AssertionError(f"ACL fixture setup failed at {path.relative_to(state)}") from exc
                self.assertIn(sec.ConvertSidToStringSid(info.GetSecurityDescriptorOwner()),
                              trusted_owners,str(path.relative_to(state)))
            planner=ManualHistoryPlanner(data,wall_clock=lambda:now)
            active=["fixture-owner",True]
            owner=lambda:active[0]
            quiescent=lambda:active[1]
            files=lambda:{p.relative_to(state):p.read_bytes() for p in state.rglob("*") if p.is_file()}
            def review():
                plan=planner.preview(days,("hourly",),owner=owner,quiescent=quiescent)
                proof=build_history_protection(state,backup,plan,owner=owner,
                    quiescent=quiescent,wall_clock=lambda:now)
                return plan,proof
            def apply(plan,proof,*,expected=sid,approved=True,chosen=days):
                return execute_protected_windows_aggregate(planner,plan.receipt,chosen,("hourly",),
                    proof=proof,expected_sid=expected,owner=owner,quiescent=quiescent,approved=approved)

            original=files()
            with self.assertRaises(PlanRejected):
                review()
            self.assertEqual(files(),original)
            with closing(sqlite3.connect(operator)) as db:
                self.assertEqual(db.execute("SELECT detail FROM user_interventions").fetchall(),
                                 [("kept operator note",)])
            # Only the fixture removes its own seed; the product is never
            # authorized to skip or change this non-empty operator ledger.
            with closing(sqlite3.connect(operator)) as db,db:
                db.execute("DELETE FROM user_interventions")
            before=files()
            # Native handle/ACL/owners/OS mutexes/SQLite are real. Redirect
            # only known-folder discovery and the test-specific mutex name so
            # running this fixture cannot take a real application's lock.
            with (patch("awqm.windows_manual_history_lease._native_desktop_state",return_value=state),
                  patch("awqm.collection_owner.NAME","Global\\AWQM-history-test-"+uuid4().hex),
                  patch("awqm.desktop_app.service_state",return_value="stopped")):
                plan,proof=review()
                for args in ({"approved":False},{"chosen":(days[0],)}):
                    with self.assertRaises(PlanRejected):
                        apply(plan,proof,**args)
                active[0]="other-owner"
                with self.assertRaises(PlanRejected):
                    apply(plan,proof)
                active[:]=["fixture-owner",False]
                with self.assertRaises(PlanRejected):
                    apply(plan,proof)
                active[1]=True
                with local_collection_lease():
                    locked=apply(plan,proof)
                self.assertEqual(Counter(r.status for r in locked),{"failed":2})
                self.assertEqual(files(),before)
                plan,proof=review()
                denied=apply(plan,proof,expected="S-1-5-18" if sid!="S-1-5-18" else "S-1-5-19")
                self.assertEqual(Counter(r.status for r in denied),{"failed":2})
                self.assertEqual(files(),before)
                # Positive path traverses real authenticated loopback HTTP,
                # exact source gate (not patched) and native proof/SQLite.
                from threading import RLock,Thread
                from http.client import HTTPConnection
                import json
                from awqm.desktop_operations import DesktopOperations
                from awqm.desktop_web import desktop_server
                from awqm.manual_history_web import ROUTE
                from awqm.manual_history_candidate import _NATIVE_ROUTE_QUALIFIED
                self.assertIs(_NATIVE_ROUTE_QUALIFIED,True)
                devices=SimpleNamespace(closed=False,handoff_pending=False,lock=RLock(),
                    service_status=lambda:"stopped",profiles=SimpleNamespace(root=state),
                    batch=None,_exception_probe=None,_ownership=lambda:"idle")
                devices.operations=DesktopOperations(devices,SimpleNamespace(status=lambda:{"writer_active":False}))
                route=devices.operations._manual_history
                route._planner._wall_clock=lambda:now
                route._backups._prove=lambda *a,**kw:build_history_protection(*a,**kw,wall_clock=lambda:now)
                with desktop_server(0,settings_token="fixture-token",devices=devices) as server:
                    thread=Thread(target=server.serve_forever,kwargs={"poll_interval":.02},daemon=True)
                    thread.start()
                    try:
                        def request(fields,token="fixture-token"):
                            c=HTTPConnection("127.0.0.1",server.server_port,timeout=60)
                            try:
                                c.request("POST","/api/desktop/analysis",body=json.dumps(dict(source=ROUTE,
                                    fields={"payload":json.dumps(fields)})),headers={
                                    "Content-Type":"application/json","Origin":f"http://127.0.0.1:{server.server_port}",
                                    "X-AWQM-Settings":token})
                                reply=c.getresponse()
                                return reply.status,json.loads(reply.read())
                            finally:c.close()
                        wanted={"action":"preview","days":list(days),"kinds":["hourly"]}
                        self.assertEqual(request(wanted,token="invalid")[0],403)
                        code,plan=request(wanted)
                        self.assertEqual(code,200,plan)
                        base={"receipt":plan["receipt"]}
                        code,candidates=request(base|{"action":"backup_choices"})
                        self.assertEqual(code,200)
                        code,selected=request(base|{"action":"backup_select","backup_id":candidates["backup_choices"][0]["id"]})
                        self.assertEqual(code,200,selected)
                        code,ack=request(base|{"action":"backup_acknowledge","backup_receipt":selected["backup_receipt"],
                                               "acknowledged":True})
                        self.assertEqual((code,ack["execution_available"]),(200,True))
                        self.assertEqual(files(),before)
                        approval=base|{"action":"approve","days":list(days),"kinds":["hourly"],"approved":True}
                        code,report=request(approval,token="invalid")
                        self.assertEqual(code,403)
                        code,report=request(approval)
                        self.assertEqual((code,report["state"]),(200,"completed"),report)
                        self.assertEqual([(r["day"],r["status"],r["deleted_rows"]) for r in report["results"]],
                                         [(day,"completed",1) for day in days])
                        self.assertEqual(request(approval),(409,{"state":"stale"}))
                    finally:
                        server.shutdown();thread.join(3)
            with closing(sqlite3.connect(target)) as db:
                self.assertEqual(db.execute("SELECT bucket FROM radio_aggregate").fetchall(),[(kept,)])
            after=files()
            expected=target.relative_to(state)
            self.assertNotEqual(after.pop(expected),before.pop(expected))
            self.assertEqual(after,before)
