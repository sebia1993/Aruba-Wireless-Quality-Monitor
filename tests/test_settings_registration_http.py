"""Desktop-only review endpoint exercised through authenticated loopback HTTP."""
from concurrent.futures import ThreadPoolExecutor
import http.client
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event, Thread
import unittest
from unittest.mock import patch

from awqm.device_monitor import DeviceMonitor
from awqm.device_profiles import Profiles
from awqm.device_web import DeviceWeb
from awqm.desktop_web import desktop_server

TOKEN = "fixture-private-grant"
PIN = "SHA256:" + "A"*43


class DesktopRegistrationReview(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(TemporaryDirectory())) / "desktop"
        self.profiles = Profiles(root)
        self.monitor = DeviceMonitor()
        self.web = DeviceWeb(self.profiles, self.monitor)
        self.addCleanup(self.web.close)
        self.server = self.enterContext(desktop_server(0, settings_token=TOKEN, devices=self.web))
        self.thread = Thread(target=self.server.serve_forever,daemon=True)
        self.thread.start()
        self.addCleanup(self.thread.join,3)
        self.addCleanup(self.server.shutdown)
        self.ports = self.enterContext(ThreadPoolExecutor(3))
        self.body = {"action":"precheck_device_registration","raw":"192.0.2.1\n192.0.2.2",
                     "username":"fixture","password":"fixture-password","remember":False,
                     "revision":self.web.observation_scope_revision}

    def post(self, data, *, token=TOKEN, origin=None):
        port = self.server.server_port
        c = http.client.HTTPConnection("127.0.0.1",port,timeout=10)
        try:
            c.request("POST","/api/desktop/devices",json.dumps(data),{
                "Content-Type":"application/json","Origin":origin or f"http://127.0.0.1:{port}",
                "X-AWQM-Settings":token,
            })
            res=c.getresponse()
            return res.status,json.loads(res.read())
        finally:
            c.close()

    def test_review_is_not_registration_and_only_owner_gets_redacted_results(self):
        with patch("awqm.device_web.inspect_unregistered_connection",side_effect=[
                ("identified_mm",PIN),("auth_failed",None)]) as probe:
            self.assertEqual(self.post(self.body,token="wrong")[0],403)
            self.assertEqual(self.post(self.body,origin="https://not-local.example")[0],403)
            self.assertEqual(probe.call_count,0)
            status,body = self.post(self.body)
            self.assertEqual(status,200,body)
            self.assertEqual(body["statuses"],["identified_mm","auth_failed"])
            self.assertEqual(probe.call_count,2)
            self.assertNotIn(PIN,repr(body))
            self.assertNotIn(self.body["password"],repr(body))
            self.assertEqual(self.profiles.list(),[])
            self.assertEqual(self.profiles.default_username(),"")
            self.assertEqual(self.monitor.ownership_state(),"idle")
            self.assertTrue(self.monitor._login_blocked)
            self.assertEqual(self.post(self.body)[0],409)
            self.assertEqual(probe.call_count,2)

    def test_only_one_review_and_cancellation_holds_owner_until_close(self):
        entered, release = Event(), Event()
        def inspect(*args,stop,**kwargs):
            entered.set()
            if not release.wait(5):
                raise AssertionError("fixture transport did not release")
            self.assertTrue(stop.is_set())
            return "not_attempted",None
        try:
            with patch("awqm.device_web.inspect_unregistered_connection",side_effect=inspect) as probe:
                pending = self.ports.submit(self.post,self.body)
                self.assertTrue(entered.wait(3))
                self.assertEqual(self.post(self.body)[0],409)
                self.assertEqual(self.post({"action":"cancel_device_registration_review"}),(200,{"ok":True}))
                self.assertEqual(self.post(self.body)[0],409)
                self.assertNotEqual(self.monitor.ownership_state(),"idle")
                self.assertEqual(probe.call_count,1)
                release.set()
                status,reply=pending.result(5)
                self.assertEqual(status,409)
                self.assertNotIn("receipt",reply)
                self.assertEqual(self.monitor.ownership_state(),"idle")
        finally:
            release.set()

    def test_owner_rotation_during_review_invalidates_results(self):
        with patch("awqm.device_web.inspect_unregistered_connection",side_effect=lambda *a,**k: (
                setattr(self.server,"client_owner","changed") or ("identified_mm",PIN))):
            status,data=self.post(self.body)
            self.assertEqual(status,403)
            self.assertNotIn("receipt",data)
            self.assertEqual(self.profiles.list(),[])

    def test_ten_address_preview_distinguishes_classified_unknown_and_login_failure(self):
        preview = {**self.body,"raw":"\n".join(f"192.0.2.{i}" for i in range(1,11))}
        responses = [(state,PIN) for state in (
            "identified_mm","verified_mm","identified_wlc","identified_wlc","identified_wlc",
            "identified_wlc","identified_wlc","verified_wlc","role_unknown")]
        responses.append(("auth_failed",None))
        with patch("awqm.device_web.inspect_unregistered_connection",side_effect=responses) as probe:
            status,data=self.post(preview)
            self.assertEqual(status,200,data)
            self.assertEqual(data["statuses"].count("role_unknown"),1)
            self.assertEqual(data["statuses"][-1],"auth_failed")
            self.assertEqual(probe.call_count,10)
            self.assertEqual(self.profiles.list(),[])  # This is not S04 registration or collection.

    def test_service_handoff_cancels_connection_and_waits_for_transport_close(self):
        entered,release = Event(),Event()
        def inspect(*args,stop,**kwargs):
            entered.set()
            if not release.wait(5):
                raise AssertionError("fixture transport did not release")
            self.assertTrue(stop.is_set())
            return "not_attempted",None
        try:
            with patch("awqm.device_web.inspect_unregistered_connection",side_effect=inspect):
                pending=self.ports.submit(self.post,self.body)
                self.assertTrue(entered.wait(3))
                status,result=self.post({"action":"prepare_handoff"})
                self.assertEqual(status,200,result)
                self.assertEqual(result["local_ownership"],"draining")
                release.set()
                status,result=pending.result(5)
                self.assertEqual(status,409,result)
                self.assertNotIn("receipt",result)
                self.assertEqual(self.monitor.ownership_state(),"idle")
        finally:
            release.set()

    def test_http_to_actual_pinned_ssh_keeps_profile_and_account_uncommitted(self):
        from functools import partial
        import paramiko
        from awqm.registration_preview import inspect_unregistered_connection
        from tools.ssh_validation import PASSWORD, USER, server

        key = paramiko.RSAKey.generate(2048)
        with server(key, commands=(("no paging",""),("show version",
                "ArubaOS (MODEL: ArubaMM-VA), Version 8.10.0.24"))) as (port, peer, _):
            with patch("awqm.device_web.inspect_unregistered_connection",
                       side_effect=partial(inspect_unregistered_connection,_port=port)):
                status,result = self.post({**self.body, "raw":"127.0.0.1",
                                           "username":USER,"password":PASSWORD})
        self.assertEqual(status,200,result)
        self.assertEqual(result["statuses"],["identified_mm"])
        self.assertNotIn(key.fingerprint,repr(result))
        self.assertEqual(peer.commands,["no paging","show version"])
        self.assertEqual(self.profiles.list(),[])
        self.assertEqual(self.profiles.default_username(),"")
