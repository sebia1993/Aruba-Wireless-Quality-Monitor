"""Host-gated route to real isolated SQLite; native locks represented by fixture guards."""
from contextlib import closing,contextmanager
from http.client import HTTPConnection
import json
import sqlite3
from threading import RLock,Thread
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch

from awqm.desktop_operations import DesktopOperations
from awqm.desktop_web import desktop_server
from awqm.manual_history_protection import build_history_protection
from awqm.manual_history_web import ROUTE
from awqm.storage import day_start
from tests import test_manual_history_protection


class CandidateRouteTest(TestCase):
    def test_qualified_fixture_only_removes_selected_dates_and_never_replays(self):
        self._exercise("complete")

    def test_native_writer_blocks_other_authenticated_http_and_closes_ui_store(self):
        self._exercise("exclusive")

    def test_stopped_writer_alone_does_not_admit_busy_or_unknown_device_owner(self):
        self._exercise("busy")

    def test_changed_backup_bytes_after_acknowledgement_holds_original(self):
        self._exercise("backup")

    def test_revocation_during_first_delete_rolls_back_every_date(self):
        self._exercise("revoke")

    def _exercise(self,mode):
        fixture=test_manual_history_protection.BoundProtectionTest()
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        root=fixture.state
        backup=fixture.backup.rename(fixture.backup.parent/("manual-"+"a"*32))
        devices=SimpleNamespace(closed=False,handoff_pending=False,lock=RLock(),
                                service_status=lambda:"stopped",profiles=SimpleNamespace(root=root),
                                batch=None,_exception_probe=None,_ownership=lambda:"idle")
        devices.operations=DesktopOperations(devices,SimpleNamespace(status=lambda:{"writer_active":False}))
        review=devices.operations._manual_history
        gate=review._candidate
        import sys
        self.assertEqual(gate.available(fixture.plan),sys.platform=="win32")
        self.assertIsNotNone(review._backups)
        review._backups._prove=lambda *args,**kwargs:build_history_protection(*args,**kwargs,
            wall_clock=lambda:fixture.now)
        server=self.enterContext(desktop_server(0,settings_token="fixture-token",devices=devices))
        thread=Thread(target=server.serve_forever,kwargs={"poll_interval":.02},daemon=True)
        thread.start()
        self.addCleanup(thread.join,3)
        self.addCleanup(server.shutdown)
        events=[]
        held=[True]
        observed=[]

        @contextmanager
        def native(state,live,sid,*,file_names,authorized,quiescent):
            self.assertEqual((state,live,file_names),(root,fixture.live,(fixture.name,)))
            self.assertTrue(authorized() and quiescent())
            if mode=="exclusive":
                observed.append((lifecycle_status(),devices.operations._v15 is None))
                if observed[-1]!=(423,True):
                    from awqm.manual_history_plan import PlanRejected
                    raise PlanRejected("unsafe fixture native admission")
            events.append("writer")
            class Lease:
                def active(self):return held[0] and authorized() and quiescent()
                @contextmanager
                def connect(self,path,name,*,day):
                    events.append("sqlite")
                    with closing(sqlite3.connect(path/name)) as db:
                        if mode=="revoke":
                            def observe(sql):
                                if sql.startswith("DELETE"):
                                    held[0]=False
                            db.set_trace_callback(observe)
                        yield db
            yield Lease()

        @contextmanager
        def proof_pin(proof,sid,*,allowed):
            self.assertEqual(proof.backup,backup)
            self.assertTrue(allowed())
            events.append("evidence")
            yield lambda:held[0] and allowed()

        def post(fields,token="fixture-token"):
            conn=HTTPConnection("127.0.0.1",server.server_port,timeout=5)
            try:
                conn.request("POST","/api/desktop/analysis",body=json.dumps({"source":ROUTE,
                    "fields":{"payload":json.dumps(fields)}}),headers={"Content-Type":"application/json",
                    "Origin":f"http://127.0.0.1:{server.server_port}","X-AWQM-Settings":token})
                response=conn.getresponse()
                return response.status,json.loads(response.read())
            finally:
                conn.close()

        def lifecycle_status():
            conn=HTTPConnection("127.0.0.1",server.server_port,timeout=5)
            try:
                conn.request("POST","/api/desktop/lifecycle",body="{}",headers={
                    "Content-Type":"application/json","Origin":f"http://127.0.0.1:{server.server_port}",
                    "X-AWQM-Settings":"fixture-token"})
                response=conn.getresponse()
                response.read()
                return response.status
            finally:
                conn.close()

        def files():
            return {p.relative_to(root):p.read_bytes() for p in root.rglob("*") if p.is_file()}

        with (patch.object(gate,"available",return_value=True),
              patch("awqm.windows_security.current_sid",return_value="fixture-sid"),
              patch("awqm.windows_manual_history_lease.windows_desktop_aggregate_lease",native),
              patch("awqm.windows_manual_history_proof.pin_reviewed_windows_history_proof",proof_pin)):
            original=files()
            _,plan=post({"action":"preview","days":fixture.days,"kinds":["hourly"]})
            body={"receipt":plan["receipt"]}
            run={**body,"action":"approve","days":fixture.days,"kinds":["hourly"],"approved":True}
            self.assertEqual(post(run,token="wrong")[0],403)
            self.assertEqual(post(run)[0],409)  # Preview alone cannot execute.
            self.assertEqual(events,[])
            _,plan=post({"action":"preview","days":fixture.days,"kinds":["hourly"]})
            body={"receipt":plan["receipt"]}
            run["receipt"]=plan["receipt"]
            _,offers=post(body|{"action":"backup_choices"})
            _,point=post(body|{"action":"backup_select","backup_id":offers["backup_choices"][0]["id"]})
            _,ack=post(body|{"action":"backup_acknowledge","backup_receipt":point["backup_receipt"],
                              "acknowledged":True})
            self.assertEqual(ack,{"state":"backup_acknowledged_not_queued","execution_available":True})
            self.assertEqual(events,[])
            self.assertEqual(files(),original)
            if mode=="backup":
                marker=backup/"manifest.json"
                obj=json.loads(marker.read_bytes())
                obj["created_at"]="2026-01-01T00:00:00+00:00"
                marker.write_text(json.dumps(obj),encoding="utf-8")
                original=files()
            if mode=="busy":
                for changes in ({"batch":object()}, {"_exception_probe":object()},
                                {"_ownership":lambda:"unknown"}):
                    old={name:getattr(devices,name) for name in changes}
                    try:
                        for name,value in changes.items():
                            setattr(devices,name,value)
                        self.assertEqual(post(run),(409,{"state":"not_ready"}))
                        self.assertEqual(events,[])
                        self.assertEqual(files(),original)
                    finally:
                        for name,value in old.items():
                            setattr(devices,name,value)
                self.assertEqual(post({"action":"cancel","receipt":run["receipt"]}),
                                 (200,{"state":"cancelled"}))
                self.assertEqual(post(run),(409,{"state":"stale"}))
                return
            if mode=="exclusive":
                closed=[]
                devices.operations._v15=SimpleNamespace(close=lambda:closed.append(True))
            status,result=post(run)
            if mode=="exclusive":
                self.assertEqual(observed,[(423,True)],
                    "native admission must deny concurrent authenticated HTTP and close the UI store")
                self.assertEqual(closed,[True])
                self.assertEqual(lifecycle_status(),200)
            self.assertEqual(post(run),(409,{"state":"stale"}))
            if mode in ("complete","exclusive"):
                self.assertEqual((status,result["state"]),(200,"completed"))
                self.assertEqual(events,["writer","evidence","sqlite"])
                self.assertEqual([row["deleted_rows"] for row in result["results"]],[1,1])
                current=files()
                target=(fixture.live/fixture.name).relative_to(root)
                self.assertNotEqual(original.pop(target),current.pop(target))
                self.assertEqual(current,original)
                with closing(sqlite3.connect(fixture.live/fixture.name)) as db:
                    self.assertEqual(db.execute("SELECT bucket FROM radio_aggregate").fetchall(),[(day_start("20261112"),)])
            else:
                self.assertEqual(status,409)
                self.assertEqual(files(),original)
                self.assertEqual(events,[] if mode=="backup" else ["writer","evidence","sqlite"])
