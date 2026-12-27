"""Exercise the real local and HTTPS route boundaries with synthetic clock/data."""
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
from tools.fixtures.https.diagnostic_web import COOKIE, RestrictedTLS, handler_for
from awqm.operator_event_timeline import TimelineEvent, TimelineSource
from tools.fixtures.https.web_config import WebConfig, cert_expiry, tls_context
from test_diagnostic_web import certificate
import test_operator_event_timeline as fixture

WLC = fixture.WLC
NOW = fixture.NOW


PATH = "/api/observations/event-timeline"
QUERY = PATH + "?wlc=" + WLC


def source(slot, *, now):
    return TimelineSource("partial", None, (TimelineEvent("firmware_change", now-5, slot),))


class TimelineHTTPTests(unittest.TestCase):
    def serve(self, server):
        thread=Thread(target=server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(thread.join, 5)
        self.addCleanup(server.shutdown)

    def test_desktop_enforces_current_registered_profile_and_no_store(self):
        root=Path(self.enterContext(TemporaryDirectory()))
        key = "fixture-key"
        profile = SimpleNamespace(id=WLC, host="192.0.2.1", username="fixture", fingerprint=key)
        config = SimpleNamespace(root=root,host_key_fingerprints=lambda:{profile.host:key})
        devices = SimpleNamespace(lock=RLock(),closed=False,handoff_pending=False,profiles=config,
                                  _saved=lambda:{WLC:profile},observation_scope_revision=1)
        seen=[]
        def read(slot,*,now,expected_profile,expected_key):
            self.assertIs(expected_profile,profile)
            self.assertEqual(expected_key,key)
            seen.append(slot)
            return source(slot,now=NOW if now is None else now)
        mac=fixture.AP.partition(":")[2]
        devices.monitor=SimpleNamespace(command_timeline_source=read,
            ap_flap_timeline_events=lambda slot: ((mac,"FixtureAP",(3,NOW-2)),(mac,"FixtureAP",(3,NOW-3)))
            if slot==WLC else (),
        )
        view=fixture.TimelineQueryTests().view()
        devices.operations=DesktopOperations(devices,SimpleNamespace(view=lambda:view))
        server=self.enterContext(desktop_server(0,settings_token="fixture-desktop",devices=devices))
        self.serve(server)
        authority=f"127.0.0.1:{server.server_port}"
        def post(path=QUERY,token="fixture-desktop"):
            con=HTTPConnection("127.0.0.1",server.server_port,timeout=5)
            try:
                con.request("POST","/api/desktop/analysis",json.dumps({"source":path}),
                            {"Content-Type":"application/json","Origin":f"http://{authority}",
                             "X-AWQM-Settings":token})
                res=con.getresponse()
                return res.status,res.getheader("Cache-Control"),json.loads(res.read())
            finally:
                con.close()
        self.assertEqual(post(token="wrong")[0],403)
        self.assertEqual(post(PATH+"?wlc=Unknown")[0],404)
        status,cache,data=post()
        self.assertEqual((status,cache),(200,"no-store"))
        self.assertIn("firmware_change",[item["kind"] for item in data["events"]])
        self.assertEqual(data["warning_groups"],[{"first":0,"count":2}])
        self.assertTrue(all(slot==WLC for slot in seen))
        self.assertEqual(len(seen),2)
        self.assertNotIn(key,str(data))
        def rotate(*args,**kwargs):
            devices.observation_scope_revision+=1
            return read(*args,**kwargs)
        devices.monitor.command_timeline_source=rotate
        self.assertEqual(post()[0],409)

    def test_service_checks_view_marker_scope_origin_and_rechecks_session(self):
        root=Path(self.enterContext(TemporaryDirectory()))
        cert,key=certificate(root)
        cfg=SimpleNamespace(**vars(WebConfig("127.0.0.1","127.0.0.1:0",0,(IPv4Network("127.0.0.1/32"),),
                           WLC,cert,key,{},cert_expiry(cert,"127.0.0.1"))))
        auth=Auth({"op":"operator"},lambda *_:True)
        token=auth.login("op","fixture")
        session=auth.session(token)
        audit=AuditLog(root/"test-audit.db")
        view=fixture.TimelineQueryTests().view()
        revoke=False
        calls=[]
        def read(slot,*,now):
            calls.append(slot)
            if revoke:
                auth.logout(token,session.csrf)
            return source(slot,now=NOW if now is None else now)
        handler=handler_for(view,auth,audit,cfg,service_targets=[SimpleNamespace(id=WLC)],command_timeline=read)
        server=self.enterContext(RestrictedTLS(cfg,handler,tls_context(cert,key)))
        cfg.authority=f"127.0.0.1:{server.server_port}"
        self.serve(server)
        context=ssl.create_default_context(cafile=str(cert))
        headers={"Cookie":f"{COOKIE}={token}","X-AWQM-View":session.view_id}
        def get(path=QUERY,headers=headers):
            con=HTTPSConnection("127.0.0.1",server.server_port,context=context,timeout=5)
            try:
                con.request("GET",path,headers=headers)
                res=con.getresponse()
                return res.status,res.getheader("Cache-Control"),json.loads(res.read())
            finally:
                con.close()
        self.assertEqual(get(headers={})[0],401)
        self.assertEqual(get(headers={"Cookie":headers["Cookie"]})[0],403)
        self.assertEqual(get(headers={**headers,"Origin":"https://example.invalid"})[0],403)
        self.assertEqual(get(PATH+"?wlc=WLC-2")[0],404)
        status,cache,data=get()
        self.assertEqual((status,cache),(200,"no-store"))
        self.assertEqual([item["kind"] for item in data["events"]],["firmware_change"])
        self.assertEqual(calls,[WLC])
        revoke=True
        self.assertEqual(get()[0],401)
