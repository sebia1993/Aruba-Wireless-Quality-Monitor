"""Raw history coordinator qualification on disposable exact native SQLite data."""
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from contextlib import closing
from unittest import TestCase,skipUnless
from unittest.mock import patch
from uuid import uuid4
import sqlite3,sys

from awqm.manual_history_plan import PlanRejected,ManualHistoryPlanner
from awqm.manual_history_raw_candidate import make_raw_candidate_intent,require_raw_candidate_startup_clear
from awqm.maintenance import verified_backup
from awqm.storage import Store,day_start
from awqm.storage_locations import desktop_backup_binding
from awqm.quality_ledger import QualityLedger
from test_retention import sample


class RawCoordinatorTests(TestCase):
    def fixture(self,root,*,native=False):
        root=Path(root).resolve()/"AWQM"/"desktop"
        data=root/"data"; parent=root/"backup"; control=root/"control"
        if native:
            from awqm.storage_locations import _mkdir_storage_stage
            (root.parent).mkdir()
            for item in (root,data,parent,control):
                _mkdir_storage_stage(item,desktop_private=True)
        else:
            for item in (data,parent,control):
                item.mkdir(parents=True)
        backup=parent/("manual-"+"a"*32)
        days=("20261130","20261201"); kept="20261202"; now=day_start("20270201")
        with Store(data,mode="diagnostic") as store:
            QualityLedger(store)
            for day in (*days,kept):
                store.save(sample(day_start(day)+3600))
            for day in days:
                store.aggregate_day(day,day_start("20261203"))
            verified_backup(store,backup,include_aggregates=True,include_raw=True,
                            desktop_binding=desktop_backup_binding(root),authorized=lambda:True,usage=lambda _:SimpleNamespace(total=10**12,free=10**11))
        return root,data,backup,days,kept,now

    def dependencies(self,root,data,now):
        from awqm.ap_focus_history import APFocusHistory
        from awqm.hang_investigation import HangInvestigationManager
        from awqm.user_interventions import UserInterventionStore
        APFocusHistory(data/"ap-focus.db",lambda:now)
        HangInvestigationManager(root,clock=lambda:now)
        UserInterventionStore(data/"user-interventions.db")
        for name in ("ap-focus.db","hang-investigations.sqlite3","user-interventions.db"):
            with closing(sqlite3.connect(data/name)) as db:
                self.assertEqual(db.execute("PRAGMA journal_mode=DELETE").fetchone(),("delete",))

    def test_dependency_members_never_pin_a_writer_read_only_or_accept_absence(self):
        from awqm.windows_raw_coordinator import _dependency_paths
        root,data,backup,days,kept,now=self.fixture(self.enterContext(TemporaryDirectory()))
        owner=lambda:"fixture"
        planner=ManualHistoryPlanner(data,wall_clock=lambda:now)
        rec=planner.preview(days,("raw",),owner=owner,quiescent=lambda:True)
        intent=make_raw_candidate_intent(planner,rec.receipt,days,state=root,backup=backup,
                    owner=owner,quiescent=lambda:True,approved=True,operation="a"*32)
        with self.assertRaises(PlanRejected):
            _dependency_paths(root,intent,lambda:True)
        self.dependencies(root,data,now)
        folders,files,names=_dependency_paths(root,intent,lambda:True)
        self.assertEqual(set(p.name for p in files),{"ap-focus.db","hang-investigations.sqlite3","user-interventions.db",
            "radio_5m_202611.db","radio_1h_202611.db","radio_5m_202612.db","radio_1h_202612.db"})
        self.assertNotIn(data/"core.db",files)
        self.assertNotIn(data/"radio_20261130.db",files)
        self.assertIn(root/"control",folders)
        self.assertIn("radio_"+kept+".db",names)

    def test_strict_control_guard_never_ignores_an_interrupted_ledger(self):
        from contextlib import nullcontext
        from awqm.control_ledger import settings_restore_guard,ControlRestoreBlocked
        root=Path(self.enterContext(TemporaryDirectory())).resolve()
        control=root/"control"; control.mkdir()
        ledger=control/"control-ledger.db"
        with patch("awqm.control_ledger.cross_session_mutex",return_value=nullcontext()) as guard:
            with settings_restore_guard(root,strict_global=True):
                self.assertEqual(list(control.iterdir()),[])
            guard.assert_called_once_with(root,strict_global=True)
            sidecar=control/"control-ledger.db-wal"
            sidecar.write_bytes(b"unresolved synthetic journal")
            with self.assertRaises(ControlRestoreBlocked):
                with settings_restore_guard(root,strict_global=True):
                    self.fail("unresolved write admitted")
            self.assertEqual(sidecar.read_bytes(),b"unresolved synthetic journal")
            self.assertFalse(ledger.exists())

    def test_final_explicit_approval_is_required_before_any_native_scope_access(self):
        from awqm.windows_raw_coordinator import run_protected_windows_raw_candidate
        with patch("awqm.windows_raw_coordinator._canonical_root") as lookup:
            with self.assertRaises(PlanRejected):
                run_protected_windows_raw_candidate(None,"unapproved",(),state=Path("unused"),backup=Path("unused"),
                    expected_sid="fixture",owner=lambda:"fixture",quiescent=lambda:True,approved=False,operation="a"*32)
            lookup.assert_not_called()

    @skipUnless(sys.platform=="win32","requires real native NTFS and SQLite")
    def test_native_approved_two_dates_atomic_retirement_and_preserved_backup(self):
        from awqm.windows_raw_coordinator import run_protected_windows_raw_candidate
        from awqm.windows_security import current_sid
        from awqm.manual_history_raw_candidate import _storage_mode
        root,data,backup,days,kept,now=self.fixture(self.enterContext(TemporaryDirectory()),native=True)
        self.dependencies(root,data,now)
        from awqm.ap_focus_history import APFocusHistory
        from awqm.user_interests import UserInterests
        APFocusHistory(data/"ap-focus.db",lambda:now).set_location("a"*64,"Synthetic building")
        UserInterests(data/"interests.db",clock=lambda:now)
        with closing(sqlite3.connect(data/"interests.db")) as db,db:
            db.execute("INSERT INTO physical_ap_interests VALUES (?,?,?)",
                       ("fixture-user","a"*64,now))
        (data/"maintenance.json").write_text('{"status":"idle","last_attempt":123}',encoding="utf-8")
        from awqm.control_ledger import ControlLedger
        ControlLedger(root)
        from test_manual_history_protection import seed_disjoint_history
        seed_disjoint_history(data,now)
        control_bytes=(root/"control"/"control-ledger.db").read_bytes()
        original={p.name:p.read_bytes() for p in backup.iterdir()}
        preserved={p.name:p.read_bytes() for p in data.iterdir() if p.name not in {"core.db",*(f"radio_{d}.db" for d in days)}}
        modes=tuple(_storage_mode(data/name) for name in ("core.db",*(f"radio_{d}.db" for d in days)))
        planner=ManualHistoryPlanner(data,wall_clock=lambda:now)
        owner=lambda:"native disposable review"
        before=planner.preview(days,("raw",),owner=owner,quiescent=lambda:True)
        # Only known-folder discovery and the test machine lock name are
        # redirected. Actual Windows handles, owner/ACL, SQLite and journal
        # conversion, control lock and phase transitions remain real.
        with (patch("awqm.windows_manual_history_lease._native_desktop_state",return_value=root),
              patch("awqm.collection_owner.NAME","Global\\AWQM-raw-coordinator-"+uuid4().hex),
              patch("awqm.desktop_app.service_state",return_value="stopped")):
            result=run_protected_windows_raw_candidate(planner,before.receipt,days,state=root,backup=backup,
                expected_sid=current_sid(),owner=owner,quiescent=lambda:True,approved=True,operation="b"*32)
        self.assertEqual(result,{"state":"completed","deleted_rows":2,"actual_reclaimed_bytes":None})
        require_raw_candidate_startup_clear(root)
        self.assertEqual(tuple(_storage_mode(data/name) for name in ("core.db",*(f"radio_{d}.db" for d in days))),modes)
        with closing(sqlite3.connect(data/"core.db")) as db:
            for day in days:
                self.assertEqual(db.execute("SELECT retired FROM aggregate_manifest WHERE day=?",(day,)).fetchone(),(1,))
        for day in (*days,kept):
            with closing(sqlite3.connect(data/f"radio_{day}.db")) as db:
                self.assertEqual(db.execute("SELECT COUNT(*) FROM radio_raw").fetchone(),(int(day==kept),))
        self.assertEqual({p.name:p.read_bytes() for p in backup.iterdir()},original)
        self.assertEqual({name:(data/name).read_bytes() for name in preserved},preserved)
        self.assertEqual((root/"control"/"control-ledger.db").read_bytes(),control_bytes)
        self.assertTrue((root/(".awqm-raw-retirement-closed-"+"b"*32)).is_file())

    @skipUnless(sys.platform=="win32","requires real native NTFS and SQLite")
    def test_native_revocation_before_or_after_commit_fences_restart_without_retry(self):
        from awqm import windows_raw_coordinator as coordinator
        from awqm.windows_security import current_sid
        for after_commit in (False,True):
            with self.subTest(after_commit=after_commit), TemporaryDirectory() as temporary:
                root,data,backup,days,kept,now=self.fixture(temporary,native=True)
                self.dependencies(root,data,now)
                original={p.name:p.read_bytes() for p in backup.iterdir()}
                owner=lambda:"native disposable interrupted review"
                allowed=[True]; quiescent=lambda:allowed[0]
                planner=ManualHistoryPlanner(data,wall_clock=lambda:now)
                rec=planner.preview(days,("raw",),owner=owner,quiescent=quiescent)
                real_execute=coordinator.execute_raw_delete_candidate
                calls=[]
                def interrupt(*args,**kwargs):
                    calls.append(True)
                    if not after_commit:
                        allowed[0]=False
                    result=real_execute(*args,**kwargs)
                    allowed[0]=False
                    return result
                with (patch("awqm.windows_manual_history_lease._native_desktop_state",return_value=root),
                      patch("awqm.collection_owner.NAME","Global\\AWQM-raw-coordinator-"+uuid4().hex),
                      patch("awqm.desktop_app.service_state",return_value="stopped"),
                      patch.object(coordinator,"execute_raw_delete_candidate",side_effect=interrupt)):
                    with self.assertRaises(PlanRejected):
                        coordinator.run_protected_windows_raw_candidate(planner,rec.receipt,days,state=root,backup=backup,
                            expected_sid=current_sid(),owner=owner,quiescent=quiescent,approved=True,operation="c"*32)
                    self.assertEqual(calls,[True])
                    with self.assertRaises(PlanRejected):
                        require_raw_candidate_startup_clear(root)
                    # Restored consent alone must not retry or clear an unclosed transaction.
                    allowed[0]=True
                    with self.assertRaises(PlanRejected):
                        coordinator.run_protected_windows_raw_candidate(planner,rec.receipt,days,state=root,backup=backup,
                            expected_sid=current_sid(),owner=owner,quiescent=quiescent,approved=True,operation="c"*32)
                    self.assertEqual(calls,[True])
                with closing(sqlite3.connect(data/"core.db")) as db:
                    for day in days:
                        self.assertEqual(db.execute("SELECT retired FROM aggregate_manifest WHERE day=?",(day,)).fetchone(),(int(after_commit),))
                for day in (*days,kept):
                    with closing(sqlite3.connect(data/f"radio_{day}.db")) as db:
                        self.assertEqual(db.execute("SELECT COUNT(*) FROM radio_raw").fetchone(),(int(not after_commit or day==kept),))
                self.assertEqual({p.name:p.read_bytes() for p in backup.iterdir()},original)
                self.assertTrue((root/".awqm-raw-retirement-qualification").is_dir())
                self.assertFalse((root/(".awqm-raw-retirement-closed-"+"c"*32)).exists())

    def test_durable_recovery_owner_is_bound_to_windows_identity_not_browser_session(self):
        from awqm.windows_raw_coordinator import raw_recovery_owner_tag
        root,data,*_=self.fixture(self.enterContext(TemporaryDirectory()))
        other_root,other_data,*_=self.fixture(self.enterContext(TemporaryDirectory()))
        sid="S-1-5-21-100-200-300-1001"
        tag=raw_recovery_owner_tag(root,sid)
        self.assertEqual(tag,raw_recovery_owner_tag(root,sid))
        self.assertNotEqual(tag,raw_recovery_owner_tag(other_root,sid))
        self.assertNotEqual(tag,raw_recovery_owner_tag(root,"S-1-5-21-100-200-300-1002"))
        self.assertNotIn(sid,tag)
        self.assertEqual(len(tag),64)

    def test_recovery_saved_point_is_discovered_from_exact_identity_and_manifest(self):
        from awqm.windows_raw_coordinator import find_raw_recovery_saved_point
        root,data,backup,days,kept,now=self.fixture(self.enterContext(TemporaryDirectory()))
        owner=lambda:"fixture"
        planner=ManualHistoryPlanner(data,wall_clock=lambda:now)
        rec=planner.preview(days,("raw",),owner=owner,quiescent=lambda:True)
        intent=make_raw_candidate_intent(planner,rec.receipt,days,state=root,backup=backup,
                    owner=owner,quiescent=lambda:True,approved=True,operation="a"*32)
        self.assertEqual(find_raw_recovery_saved_point(root,intent,allowed=lambda:True),backup)
        from shutil import copytree
        copytree(backup,backup.parent/("manual-"+"b"*32))
        self.assertEqual(find_raw_recovery_saved_point(root,intent,allowed=lambda:True),backup)
        with self.assertRaises(PlanRejected):
            find_raw_recovery_saved_point(root,intent,allowed=lambda:False)
        marker=backup/"manifest.json"
        original=marker.read_bytes()
        marker.write_bytes(original+b" ")
        with self.assertRaises(PlanRejected):
            find_raw_recovery_saved_point(root,intent,allowed=lambda:True)

    def test_recovery_discovery_requires_a_live_native_owner_before_reading(self):
        from awqm.windows_raw_coordinator import discover_protected_raw_recovery
        with patch("awqm.windows_raw_coordinator._canonical_root") as lookup:
            with self.assertRaises(PlanRejected):
                discover_protected_raw_recovery(state=Path("unused"),expected_sid="fixture",
                    owner=lambda:None,quiescent=lambda:False)
            lookup.assert_not_called()

    def test_recovery_requires_new_explicit_approval_before_native_scope_access(self):
        from awqm.windows_raw_coordinator import recover_protected_windows_raw_candidate
        with patch("awqm.windows_raw_coordinator._canonical_root") as lookup:
            with self.assertRaises(PlanRejected):
                recover_protected_windows_raw_candidate(None,state=Path("unused"),backup=Path("unused"),
                    expected_sid="fixture",owner=lambda:"fixture",quiescent=lambda:True,approved=False)
            lookup.assert_not_called()

    @skipUnless(sys.platform=="win32","requires real native NTFS and SQLite")
    def test_native_explicit_recovery_reconciles_known_interrupted_terminal_without_delete(self):
        from awqm import windows_raw_coordinator as coordinator
        from awqm.windows_security import current_sid
        from awqm.manual_history_raw_candidate import _storage_mode
        for after_commit in (False,True):
            with self.subTest(after_commit=after_commit), TemporaryDirectory() as temporary:
                root,data,backup,days,kept,now=self.fixture(temporary,native=True)
                self.dependencies(root,data,now)
                original={p.name:p.read_bytes() for p in backup.iterdir()}
                paths=tuple(data/name for name in ("core.db",*(f"radio_{d}.db" for d in days)))
                modes=tuple(_storage_mode(p) for p in paths)
                owner=lambda:"same reviewed native recovery owner"
                allowed=[True]; quiescent=lambda:allowed[0]
                planner=ManualHistoryPlanner(data,wall_clock=lambda:now)
                rec=planner.preview(days,("raw",),owner=owner,quiescent=quiescent)
                real_execute=coordinator.execute_raw_delete_candidate
                intents=[]
                def interrupt(live,intent,**kwargs):
                    intents.append(intent)
                    if not after_commit:
                        allowed[0]=False
                    result=real_execute(live,intent,**kwargs)
                    allowed[0]=False
                    return result
                with (patch("awqm.windows_manual_history_lease._native_desktop_state",return_value=root),
                      patch("awqm.collection_owner.NAME","Global\\AWQM-raw-recovery-"+uuid4().hex),
                      patch("awqm.desktop_app.service_state",return_value="stopped"),
                      patch.object(coordinator,"execute_raw_delete_candidate",side_effect=interrupt)):
                    with self.assertRaises(PlanRejected):
                        coordinator.run_protected_windows_raw_candidate(planner,rec.receipt,days,state=root,backup=backup,
                            expected_sid=current_sid(),owner=owner,quiescent=quiescent,approved=True,operation="d"*32)
                    self.assertEqual(len(intents),1)
                    allowed[0]=True
                    with self.assertRaises(PlanRejected):
                        coordinator.recover_protected_windows_raw_candidate(intents[0],state=root,backup=backup,
                            expected_sid=current_sid(),owner=owner,quiescent=quiescent,approved=False)
                    with self.assertRaises(PlanRejected):
                        require_raw_candidate_startup_clear(root)
                    # A restarted Desktop has a newly authenticated web owner.
                    # Durable scope is still the original Windows SID and root.
                    owner_after_restart=lambda:"new independently authenticated recovery session"
                    actual_intent,actual_backup,stage=coordinator.discover_protected_raw_recovery(
                        state=root,expected_sid=current_sid(),owner=owner_after_restart,quiescent=quiescent)
                    self.assertEqual((actual_intent,actual_backup),(intents[0],backup))
                    self.assertEqual(stage,"delete_mode_verified")
                    with patch.object(coordinator,"execute_raw_delete_candidate") as execute_again:
                        outcome=coordinator.recover_protected_windows_raw_candidate(actual_intent,state=root,backup=actual_backup,
                            expected_sid=current_sid(),owner=owner_after_restart,quiescent=quiescent,approved=True)
                        execute_again.assert_not_called()
                    self.assertEqual(len(intents),1)
                self.assertEqual(outcome,"committed" if after_commit else "rolled_back")
                require_raw_candidate_startup_clear(root)
                self.assertEqual(tuple(_storage_mode(p) for p in paths),modes)
                self.assertEqual({p.name:p.read_bytes() for p in backup.iterdir()},original)
                with closing(sqlite3.connect(data/"core.db")) as db:
                    for day in days:
                        self.assertEqual(db.execute("SELECT retired FROM aggregate_manifest WHERE day=?",(day,)).fetchone(),(int(after_commit),))
                for day in (*days,kept):
                    with closing(sqlite3.connect(data/f"radio_{day}.db")) as db:
                        self.assertEqual(db.execute("SELECT COUNT(*) FROM radio_raw").fetchone(),(int(not after_commit or day==kept),))

    @skipUnless(sys.platform=="win32","requires real native NTFS and SQLite")
    def test_native_recovery_completes_protected_receipt_without_second_delete(self):
        from awqm import windows_raw_coordinator as coordinator
        from awqm.windows_raw_phase_store import WindowsRawPhaseCandidateStore
        from awqm.windows_security import current_sid
        for interruption in ("archive_terminal","closeout_terminal_candidate"):
            with self.subTest(interruption=interruption), TemporaryDirectory() as temporary:
                root,data,backup,days,kept,now=self.fixture(temporary,native=True)
                self.dependencies(root,data,now)
                original={p.name:p.read_bytes() for p in backup.iterdir()}
                owner=lambda:"native receipt recovery owner"
                planner=ManualHistoryPlanner(data,wall_clock=lambda:now)
                rec=planner.preview(days,("raw",),owner=owner,quiescent=lambda:True)
                intents=[]
                def interrupted(_phase,intent,*args,**kwargs):
                    intents.append(intent)
                    raise PlanRejected("synthetic stopped before next protected receipt step")
                with (patch("awqm.windows_manual_history_lease._native_desktop_state",return_value=root),
                      patch("awqm.collection_owner.NAME","Global\\AWQM-raw-receipt-"+uuid4().hex),
                      patch("awqm.desktop_app.service_state",return_value="stopped")):
                    with patch.object(WindowsRawPhaseCandidateStore,interruption,interrupted):
                        with self.assertRaises(PlanRejected):
                            coordinator.run_protected_windows_raw_candidate(planner,rec.receipt,days,state=root,backup=backup,
                                expected_sid=current_sid(),owner=owner,quiescent=lambda:True,approved=True,operation="e"*32)
                    self.assertEqual(len(intents),1)
                    self.assertTrue((root/".awqm-raw-retirement-closeout").is_file())
                    self.assertEqual((root/".awqm-raw-retirement-qualification").is_dir(),interruption=="archive_terminal")
                    self.assertEqual((root/(".awqm-raw-retirement-receipt-"+"e"*32)).is_dir(),interruption=="closeout_terminal_candidate")
                    with self.assertRaises(PlanRejected):
                        require_raw_candidate_startup_clear(root)
                    discovered,saved,stage=coordinator.discover_protected_raw_recovery(
                        state=root,expected_sid=current_sid(),owner=owner,quiescent=lambda:True)
                    self.assertEqual((discovered,saved),(intents[0],backup))
                    self.assertIn(stage,("modes_restored","archived"))
                    with patch.object(coordinator,"execute_raw_delete_candidate") as execute:
                        outcome=coordinator.recover_protected_windows_raw_candidate(discovered,state=root,backup=saved,
                            expected_sid=current_sid(),owner=owner,quiescent=lambda:True,approved=True)
                        execute.assert_not_called()
                    self.assertEqual(outcome,"committed")
                require_raw_candidate_startup_clear(root)
                self.assertEqual({p.name:p.read_bytes() for p in backup.iterdir()},original)
                for day in (*days,kept):
                    with closing(sqlite3.connect(data/f"radio_{day}.db")) as db:
                        self.assertEqual(db.execute("SELECT COUNT(*) FROM radio_raw").fetchone(),(int(day==kept),))

    @skipUnless(sys.platform=="win32","requires native protected raw writer")
    def test_exact_opaque_approval_route_reaches_native_raw_writer_once(self):
        from contextlib import nullcontext
        from awqm.manual_history_candidate import NativeHistoryCandidate
        from awqm.manual_history_raw_review import build_raw_selection_protection
        from awqm.manual_history_web import ManualHistoryReview
        from awqm.windows_security import current_sid
        root,data,backup,days,kept,now=self.fixture(self.enterContext(TemporaryDirectory()),native=True)
        self.dependencies(root,data,now)
        original={p.name:p.read_bytes() for p in backup.iterdir()}
        planner=ManualHistoryPlanner(data,wall_clock=lambda:now)
        gate=NativeHistoryCandidate(nullcontext)
        review=ManualHistoryReview(planner,state_root=root,candidate=gate)
        # Only virtual clock and exact native known-folder discovery,
        # disposable mutex name and route qualification are fixture seams.
        # Real NTFS handles, current SID, strict global guard and SQLite stay real.
        review._backups._prove=lambda *args,**kwargs:build_raw_selection_protection(
            *args,**kwargs,wall_clock=lambda:now)
        def ask(value,owner="fixture"):
            return review.request(value,owner=owner,authorized=lambda:True,quiescent=lambda:True)
        with (patch.object(gate,"available",return_value=True),
              patch("awqm.windows_manual_history_lease._native_desktop_state",return_value=root),
              patch("awqm.collection_owner.NAME","Global\\AWQM-raw-approved-route-"+uuid4().hex),
              patch("awqm.desktop_app.service_state",return_value="stopped")):
            status,plan=ask({"action":"preview","days":list(days),"kinds":["raw"]})
            self.assertEqual(status,200)
            receipt=plan["receipt"]
            _,points=ask({"action":"backup_choices","receipt":receipt})
            self.assertEqual(len(points["backup_choices"]),1)
            opaque=points["backup_choices"][0]["id"]
            self.assertNotIn(str(backup),str(points))
            self.assertEqual(ask({"action":"backup_select","receipt":receipt,"backup_id":opaque},owner="other")[0],409)
            status,selected=ask({"action":"backup_select","receipt":receipt,"backup_id":opaque})
            self.assertEqual(status,200)
            self.assertEqual(ask({"action":"backup_acknowledge","receipt":receipt,
                                  "backup_receipt":selected["backup_receipt"],"acknowledged":True})[1],
                                  {"state":"backup_acknowledged_not_queued","execution_available":True})
            request={"action":"approve","receipt":receipt,"days":list(days),"kinds":["raw"],"approved":True}
            status,result=ask(request)
            self.assertEqual((status,result["state"]),(200,"completed"))
            self.assertEqual([(row["day"],row["deleted_rows"]) for row in result["results"]],
                             [(day,1) for day in days])
            self.assertEqual(ask(request),(409,{"state":"stale"}))
        self.assertEqual({p.name:p.read_bytes() for p in backup.iterdir()},original)
        require_raw_candidate_startup_clear(root)
        for day in (*days,kept):
            with closing(sqlite3.connect(data/f"radio_{day}.db")) as db:
                self.assertEqual(db.execute("SELECT COUNT(*) FROM radio_raw").fetchone(),(int(day==kept),))

    @skipUnless(sys.platform=="win32","requires real native HTTP and NTFS protected writer")
    def test_hosted_native_raw_exact_http_review_and_preserved_aggregates(self):
        from threading import RLock,Thread
        from http.client import HTTPConnection
        import json
        from awqm.desktop_operations import DesktopOperations
        from awqm.desktop_web import desktop_server
        from awqm.manual_history_web import ROUTE
        from awqm.manual_history_raw_review import build_raw_selection_protection
        root,data,backup,days,kept,now=self.fixture(self.enterContext(TemporaryDirectory()),native=True)
        self.dependencies(root,data,now)
        before_backup={p.name:p.read_bytes() for p in backup.iterdir()}
        before_retained={p.name:p.read_bytes() for p in data.iterdir()
                         if p.name not in ("core.db",*(f"radio_{day}.db" for day in days))}
        devices=SimpleNamespace(closed=False,handoff_pending=False,lock=RLock(),
            service_status=lambda:"stopped",profiles=SimpleNamespace(root=root),
            batch=None,_exception_probe=None,_ownership=lambda:"idle")
        devices.operations=DesktopOperations(devices,SimpleNamespace(status=lambda:{"writer_active":False}))
        review=devices.operations._manual_history
        review._planner._wall_clock=lambda:now
        review._backups._prove=lambda *args,**kwargs:build_raw_selection_protection(*args,**kwargs,wall_clock=lambda:now)
        server=self.enterContext(desktop_server(0,settings_token="fixture-token",devices=devices))
        thread=Thread(target=server.serve_forever,kwargs={"poll_interval":.02},daemon=True)
        thread.start();self.addCleanup(thread.join,3);self.addCleanup(server.shutdown)
        def post(action,*,token="fixture-token",**fields):
            c=HTTPConnection("127.0.0.1",server.server_port,timeout=60)
            try:
                c.request("POST","/api/desktop/analysis",body=json.dumps(dict(source=ROUTE,
                    fields={"payload":json.dumps(dict(action=action,**fields))})),headers={
                    "Content-Type":"application/json","Origin":f"http://127.0.0.1:{server.server_port}",
                    "X-AWQM-Settings":token})
                reply=c.getresponse()
                return reply.status,json.loads(reply.read())
            finally:c.close()
        from awqm.manual_history_raw_candidate import RAW_NATIVE_ROUTE_QUALIFIED
        self.assertIs(RAW_NATIVE_ROUTE_QUALIFIED,True)
        with (patch("awqm.windows_manual_history_lease._native_desktop_state",return_value=root),
              patch("awqm.collection_owner.NAME",r"Global\AWQM-raw-http-test-"+uuid4().hex),
              patch("awqm.desktop_app.service_state",return_value="stopped")):
            self.assertEqual(post("preview",token="invalid",days=list(days),kinds=["raw"])[0],403)
            code,preview=post("preview",days=list(days),kinds=["raw"])
            self.assertEqual(code,200,preview)
            receipt=preview["receipt"]
            code,choices=post("backup_choices",receipt=receipt)
            self.assertEqual(code,200,choices);self.assertEqual(len(choices["backup_choices"]),1)
            code,verified=post("backup_select",receipt=receipt,backup_id=choices["backup_choices"][0]["id"])
            self.assertEqual(code,200,verified)
            code,ack=post("backup_acknowledge",receipt=receipt,backup_receipt=verified["backup_receipt"],acknowledged=True)
            self.assertEqual(code,200,ack);self.assertTrue(ack["execution_available"])
            code,result=post("approve",receipt=receipt,days=list(days),kinds=["raw"],approved=True)
            self.assertEqual((code,result.get("state")),(200,"completed"),result)
            self.assertEqual([(row["day"],row["deleted_rows"]) for row in result["results"]],[(day,1) for day in days])
            self.assertEqual(post("approve",receipt=receipt,days=list(days),kinds=["raw"],approved=True)[0],409)
        require_raw_candidate_startup_clear(root)
        self.assertEqual({p.name:p.read_bytes() for p in backup.iterdir()},before_backup)
        self.assertEqual({name:(data/name).read_bytes() for name in before_retained},before_retained)
        for day in (*days,kept):
            with closing(sqlite3.connect(data/f"radio_{day}.db")) as db:
                self.assertEqual(db.execute("SELECT COUNT(*) FROM radio_raw").fetchone(),(int(day==kept),))

    @skipUnless(sys.platform=="win32","requires actual native protected recovery")
    def test_native_startup_prompt_cancel_then_explicit_recovery_without_second_delete(self):
        from awqm import windows_raw_coordinator as coordinator
        from awqm.raw_recovery_startup import native_startup_raw_recovery
        from awqm.windows_security import current_sid
        from awqm.manual_history_raw_candidate import _storage_mode
        import win32con as c
        for after_commit in (False,True):
            with self.subTest(after_commit=after_commit), TemporaryDirectory() as temporary:
                root,data,backup,days,kept,now=self.fixture(temporary,native=True)
                self.dependencies(root,data,now)
                original={p.name:p.read_bytes() for p in backup.iterdir()}
                paths=tuple(data/name for name in ("core.db",*(f"radio_{d}.db" for d in days)))
                modes=tuple(_storage_mode(p) for p in paths)
                owner=lambda:"native fixture"
                allowed=[True]; quiescent=lambda:allowed[0]
                planner=ManualHistoryPlanner(data,wall_clock=lambda:now)
                rec=planner.preview(days,("raw",),owner=owner,quiescent=quiescent)
                execute=coordinator.execute_raw_delete_candidate
                def interrupt(live,intent,**kwargs):
                    if not after_commit:
                        allowed[0]=False
                    result=execute(live,intent,**kwargs)
                    allowed[0]=False
                    return result
                with (patch("awqm.windows_manual_history_lease._native_desktop_state",return_value=root),
                      patch("awqm.collection_owner.NAME","Global\\AWQM-raw-startup-"+uuid4().hex),
                      patch("awqm.desktop_app.service_state",return_value="stopped"),
                      patch.object(coordinator,"execute_raw_delete_candidate",side_effect=interrupt)):
                    with self.assertRaises(PlanRejected):
                        coordinator.run_protected_windows_raw_candidate(planner,rec.receipt,days,state=root,backup=backup,
                            expected_sid=current_sid(),owner=owner,quiescent=quiescent,approved=True,operation="f"*32)
                allowed[0]=True
                with (patch("awqm.windows_manual_history_lease._native_desktop_state",return_value=root),
                      patch("awqm.collection_owner.NAME","Global\\AWQM-raw-startup-"+uuid4().hex),
                      patch("awqm.desktop_app.service_state",return_value="stopped"),
                      patch.object(coordinator,"execute_raw_delete_candidate") as again,
                      patch("win32gui.MessageBox",side_effect=[c.IDYES,c.IDNO]) as dialog):
                    self.assertFalse(native_startup_raw_recovery(root))
                    with self.assertRaises(PlanRejected):
                        require_raw_candidate_startup_clear(root)
                    self.assertEqual(dialog.call_count,2)
                    for call in dialog.call_args_list:
                        self.assertTrue(call.args[3]&c.MB_DEFBUTTON2)
                    dialog.reset_mock(side_effect=True)
                    dialog.side_effect=[c.IDYES,c.IDYES,c.IDOK]
                    self.assertTrue(native_startup_raw_recovery(root))
                    self.assertEqual(dialog.call_count,3)
                    message=dialog.call_args_list[1].args[1]
                    self.assertIn("2026-11-30",message)
                    self.assertIn("2026-12-01",message)
                    self.assertNotIn(str(root),message)
                    self.assertIn("삭제를 다시 실행하지",message)
                    again.assert_not_called()
                require_raw_candidate_startup_clear(root)
                self.assertEqual(tuple(_storage_mode(p) for p in paths),modes)
                self.assertEqual({p.name:p.read_bytes() for p in backup.iterdir()},original)
                for day in (*days,kept):
                    with closing(sqlite3.connect(data/f"radio_{day}.db")) as db:
                        self.assertEqual(db.execute("SELECT COUNT(*) FROM radio_raw").fetchone(),(int(not after_commit or day==kept),))
