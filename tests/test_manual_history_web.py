"""Desktop local route guard, selected-day preview and honest blocked approval."""
from contextlib import closing
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
from unittest import TestCase

from awqm.manual_history_plan import ManualHistoryPlanner
from awqm.manual_history_web import ManualHistoryReview
from awqm.storage import AGG_SCHEMA, day_start


class ManualHistoryWebTest(TestCase):
    def setUp(self):
        directory = Path(self.enterContext(TemporaryDirectory()))
        self.db = directory / "radio_5m_202611.db"
        with closing(sqlite3.connect(self.db)) as db:
            db.execute(AGG_SCHEMA)
            for d in ("20261111","20261112","20261114"):
                db.execute("INSERT INTO radio_aggregate VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (day_start(d),"ap","epoch","5",36,"test",1,1,0,0,0,0,0,0,0,None,None,None,0))
            db.commit()
        self.raw = self.db.read_bytes()
        self.review = ManualHistoryReview(ManualHistoryPlanner(directory,
            wall_clock=lambda:day_start("20261115")))
        self.open = True

    def ask(self, fields, *, owner="fixture", idle=True):
        return self.review.request(fields,owner=owner,authorized=lambda:self.open,quiescent=lambda:idle)

    def test_period_starts_at_zero_and_only_selected_days_previewed(self):
        status, data = self.ask({"action":"inventory","first":"20261111","last":"20261114"},idle=False)
        self.assertEqual(status,200)
        self.assertEqual(data["selected_days"],[])
        self.assertEqual([d["day"] for d in data["days"]],["20261111","20261112","20261113","20261114"])
        status, plan=self.ask({"action":"preview","days":["20261114","20261111"],"kinds":["five_minute"]})
        self.assertEqual(status,200)
        self.assertEqual(plan["days"],("20261111","20261114"))
        self.assertEqual(plan["selected_rows_by_kind"],(("five_minute",2),))
        self.assertFalse(plan["execution_available"])
        request={"action":"approve","receipt":plan["receipt"],"days":list(plan["days"]),
                 "kinds":list(plan["kinds"]),"approved":True}
        status,result=self.ask(request)
        self.assertEqual((status,result["state"]),(409,"blocked"))
        self.assertEqual(self.ask(request)[1]["state"],"stale")
        self.assertEqual(self.db.read_bytes(),self.raw)

    def test_cancel_wrong_owner_scope_busy_and_malformed_leave_database_intact(self):
        request={"action":"preview","days":["20261111"],"kinds":["five_minute"]}
        self.assertEqual(self.ask(request,idle=False)[0],409)
        self.assertEqual(self.ask({**request,"path":"/fixture"})[0],400)
        _,plan=self.ask(request)
        cancel={"action":"cancel","receipt":plan["receipt"]}
        self.assertEqual(self.ask(cancel,owner="other")[0],409)
        self.assertEqual(self.ask(cancel),(200,{"state":"cancelled"}))
        self.assertEqual(self.ask(cancel)[0],409)
        self.open=False
        self.assertEqual(self.ask(request)[0],403)
        self.assertEqual(self.db.read_bytes(),self.raw)

    def test_actual_desktop_loopback_enforces_origin_token_and_blocks_execution(self):
        import http.client
        import json
        from threading import RLock,Thread
        from types import SimpleNamespace
        from awqm.desktop_web import desktop_server
        from awqm.desktop_operations import DesktopOperations
        from awqm.manual_history_web import ROUTE

        devices=SimpleNamespace(closed=False,handoff_pending=False,service_status=lambda:"stopped",
                                profiles=SimpleNamespace(root=self.db.parent.parent),lock=RLock(),
                                batch=None,_exception_probe=None,_ownership=lambda:"idle")
        diagnostics=SimpleNamespace(status=lambda:{"writer_active":False})
        operations=devices.operations=DesktopOperations(devices,diagnostics)
        operations._manual_history=self.review
        server=self.enterContext(desktop_server(0,settings_token="fixture-token",devices=devices))
        thread=Thread(target=server.serve_forever,daemon=True)
        thread.start()
        self.addCleanup(thread.join, 5)
        self.addCleanup(server.shutdown)
        port=server.server_port

        def post(fields, *, token="fixture-token", origin=None, source=ROUTE):
            conn=http.client.HTTPConnection("127.0.0.1",port,timeout=5)
            try:
                payload={"source":source,"fields":{"payload":json.dumps(fields)}}
                conn.request("POST","/api/desktop/analysis",body=json.dumps(payload),
                    headers={"Content-Type":"application/json","X-AWQM-Settings":token,
                             "Origin":origin or f"http://127.0.0.1:{port}"})
                reply=conn.getresponse()
                self.assertEqual(reply.getheader("Cache-Control"),"no-store")
                return reply.status,json.loads(reply.read())
            finally:
                conn.close()

        request={"action":"preview","days":["20261111","20261114"],"kinds":["five_minute"]}
        self.assertEqual(post(request,token="wrong")[0],403)
        self.assertEqual(post(request,origin="http://example.invalid")[0],403)
        self.assertGreaterEqual(post(request,source=ROUTE+"?scope=other")[0],400)
        status,plan=post(request)
        self.assertEqual((status,plan["days"]),(200,request["days"]))
        run={**request,"action":"approve","receipt":plan["receipt"],"approved":True}
        self.assertEqual(post(run)[1]["state"],"blocked")
        self.assertEqual(post(run)[1]["state"],"stale")
        devices.service_status=lambda:"running"
        self.assertEqual(post(request)[0],403)
        self.assertEqual(self.db.read_bytes(),self.raw)
