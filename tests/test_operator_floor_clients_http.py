"""Exercise the actual Desktop and authenticated HTTPS floor chart routes."""
from http.client import HTTPConnection, HTTPSConnection
from ipaddress import IPv4Network
import json
from pathlib import Path
import ssl
from tempfile import TemporaryDirectory
from threading import RLock, Thread
from types import SimpleNamespace
import unittest

from awqm.audit import AuditLog
from tools.fixtures.https.auth import Auth
from awqm.desktop_operations import DesktopOperations
from awqm.desktop_web import desktop_server
from awqm.diagnostic_view import DiagnosticView
from tools.fixtures.https.diagnostic_web import COOKIE, RestrictedTLS, handler_for
from awqm.model import Radio
from awqm.storage import Store
from tools.fixtures.https.web_config import WebConfig, cert_expiry, tls_context
from test_diagnostic_web import certificate
from test_operator_floor_clients import WALL, OWNER, ap, samples, FloorClientHistory, complete_area_counts

WLC = "WLC-A"


class FloorClientHTTPTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        store = self.enterContext(Store(self.root / "data", mode="diagnostic"))
        inv = [ap(1), ap(2)]
        self.history = FloorClientHistory()
        self.history.record(complete_area_counts(inv, samples(inv, [4,0]), OWNER), 15, WALL+15)
        reports = []
        for row in inv:
            physical = "lab:"+row["mac"]
            radio = Radio(physical+":0",physical,row["name"],WLC,"5GHz",44,WALL+20,
                          20,12,-90,source="aos8-cli-unvalidated")
            store.save(radio)
            reports.append((radio.radio_id,WALL+20))
        self.view = DiagnosticView(store,lambda:WALL+21,selected_controllers=(WLC,))
        self.view.publish({}, reports)
        area = self.view.token("operator-area\0lab\0WLC-A\0LAB-3F")
        self.path = "/api/observations/area-client-trend?id="+area
        self.week_path = "/api/observations/area-client-week?id="+area

    def serve(self, server):
        thread = Thread(target=server.serve_forever,daemon=True)
        thread.start()
        self.addCleanup(thread.join,5)
        self.addCleanup(server.shutdown)

    def test_desktop_requires_exact_saved_key_and_rechecks_scope(self):
        profile = SimpleNamespace(id=WLC,host=OWNER,username="fixture",fingerprint="fixture-key")
        key = [profile.fingerprint]
        cfg = SimpleNamespace(root=self.root,host_key_fingerprints=lambda:{profile.host:key[0]})
        devices = SimpleNamespace(lock=RLock(),closed=False,handoff_pending=False,profiles=cfg,
                                  _saved=lambda:{WLC:profile},observation_scope_revision=1)
        rotate = False
        def read(slot,label,members,*,expected_profile,expected_key):
            self.assertEqual((slot,expected_profile,expected_key),(WLC,profile,"fixture-key"))
            if rotate:
                key[0] = "rotated"
            return self.history.trend(label,WALL+21,expected_members=members)
        def week(slot,groups,*,expected_profile,expected_key):
            self.assertEqual((slot,expected_profile,expected_key),(WLC,profile,"fixture-key"))
            return self.history.weekly(groups,WALL+21)
        devices.monitor = SimpleNamespace(ap_floor_clients=read,ap_floor_client_week=week)
        devices.operations = DesktopOperations(devices,SimpleNamespace(view=lambda:self.view))
        server = self.enterContext(desktop_server(0,settings_token="fixture-desktop",devices=devices))
        self.serve(server)
        def post(token,path=self.path):
            con = HTTPConnection("127.0.0.1",server.server_port,timeout=5)
            try:
                con.request("POST","/api/desktop/analysis",json.dumps({"source":path}),
                            {"Content-Type":"application/json","Origin":f"http://127.0.0.1:{server.server_port}",
                             "X-AWQM-Settings":token})
                resp=con.getresponse()
                return resp.status,resp.getheader("Cache-Control"),json.loads(resp.read())
            finally:
                con.close()
        self.assertEqual(post("wrong")[0],403)
        status,cache,result=post("fixture-desktop")
        self.assertEqual((status,cache),(200,"no-store"))
        self.assertEqual(result["trend"]["points"][0]["clients"],4)
        status,cache,result=post("fixture-desktop",self.week_path)
        self.assertEqual((status,cache,result["week"]["state"]),(200,"no-store","insufficient"))
        self.assertEqual(post("wrong",self.week_path)[0],403)
        rotate=True
        self.assertEqual(post("fixture-desktop")[0],409)

    def test_service_revalidates_operator_view_and_revocation(self):
        cert,key=certificate(self.root)
        cfg=SimpleNamespace(**vars(WebConfig("127.0.0.1","127.0.0.1:0",0,(IPv4Network("127.0.0.1/32"),),
                              WLC,cert,key,{},cert_expiry(cert,"127.0.0.1"))))
        auth=Auth({"op":"operator"},lambda *_:True)
        token=auth.login("op","fixture")
        session=auth.session(token)
        revoke=False
        def read(label,members):
            if revoke:
                auth.logout(token,session.csrf)
            return self.history.trend(label,WALL+21,expected_members=members)
        def week(groups):
            if revoke:
                auth.logout(token,session.csrf)
            return self.history.weekly(groups,WALL+21)
        handler=handler_for(self.view,auth,AuditLog(self.root/"audit.db"),cfg,
                            service_targets=[SimpleNamespace(id=WLC)],
                            workers={WLC:SimpleNamespace(ap_floor_clients=read,ap_floor_client_week=week)})
        server=self.enterContext(RestrictedTLS(cfg,handler,tls_context(cert,key)))
        cfg.authority=f"127.0.0.1:{server.server_port}"
        self.serve(server)
        context=ssl.create_default_context(cafile=str(cert))
        headers={"Cookie":f"{COOKIE}={token}","X-AWQM-View":session.view_id}
        def get(h,path=self.path):
            con=HTTPSConnection("127.0.0.1",server.server_port,context=context,timeout=5)
            try:
                con.request("GET",path,headers=h)
                resp=con.getresponse()
                return resp.status,resp.getheader("Cache-Control"),json.loads(resp.read())
            finally:
                con.close()
        self.assertEqual(get({})[0],401)
        self.assertEqual(get({"Cookie":headers["Cookie"]})[0],403)
        self.assertEqual(get({**headers,"Origin":"https://example.invalid"})[0],403)
        status,cache,data=get(headers)
        self.assertEqual((status,cache),(200,"no-store"))
        self.assertEqual(data["trend"]["points"][0]["clients"],4)
        status,cache,data=get(headers,self.week_path)
        self.assertEqual((status,cache,data["week"]["state"]),(200,"no-store","insufficient"))
        self.assertEqual(get({"Cookie":headers["Cookie"]},self.week_path)[0],403)
        revoke=True
        self.assertEqual(get(headers,self.week_path)[0],401)
