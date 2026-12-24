import json
import os
import unittest
from email.message import Message
from io import BytesIO
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch
from urllib.error import HTTPError
from urllib.parse import urlsplit
from urllib.request import ProxyHandler, Request, build_opener

from awqm.desktop_app import Dashboard
from awqm.desktop_web import DesktopHandler, DesktopPostGate
from awqm.device_web import DeviceWeb
from awqm.device_profiles import Profiles


class DeviceSettingsEntryTests(unittest.TestCase):
    def setUp(self):
        # A regression in the injected profile factory must never write to the developer's profile.
        local = self.enterContext(TemporaryDirectory())
        self.enterContext(patch.dict(os.environ, {"LOCALAPPDATA": local}))

    def test_denied_post_writes_403_before_discarding_small_upload(self):
        for length, should_drain in (("2", True), ("32769", False), ("bad", False)):
            with self.subTest(length=length):
                handler = DesktopHandler.__new__(DesktopHandler)
                handler.path = "/api/desktop/devices"
                handler.server = Mock(server_port=8000, settings_token="correct", post_gate=DesktopPostGate())
                handler.headers = Message()
                handler.headers["Host"] = "localhost:8000"
                handler.headers["Origin"] = "http://localhost:8000"
                handler.headers["Content-Length"] = length
                handler.connection = Mock()
                handler.rfile = BytesIO(b"{}")
                positions_at_response = []
                handler._json = lambda status, value: positions_at_response.append((status, handler.rfile.tell()))
                handler.do_POST()
                self.assertEqual(positions_at_response, [(403, 0)])
                self.assertEqual(handler.rfile.tell(), 2 if should_drain else 0)
                handler.server.devices.dispatch.assert_not_called()

    def test_large_registered_inventory_is_atomic_and_never_connects(self):
        hosts = [f"198.18.{i // 256}.{i % 256}" for i in range(2500)]
        header = {"action": "configure", "username": "operator", "password": "fixture", "remember": False}
        lines = [json.dumps(header), *map(json.dumps, hosts)]
        body = "\n".join(lines).encode()
        self.assertGreater(len(body), 32768)
        opener = build_opener(ProxyHandler({}))
        with TemporaryDirectory() as root:
            profiles = Profiles(root)
            with patch("awqm.device_web.Profiles", return_value=profiles), Dashboard() as desktop:
                base = desktop.select(None)
                token = urlsplit(desktop.browser_url(desktop.local_devices())).fragment.removeprefix("settings=")
                headers = {"Origin": base[:-1], "X-AWQM-Settings": token,
                           "Content-Type": "application/x-ndjson"}
                def send(payload):
                    return opener.open(Request(base + "api/desktop/devices", data=payload, headers=headers), timeout=15)
                for tail in (b'"invalid-ip"', b'{"host":"192.0.2.1","fingerprint":""}'):
                    with self.assertRaises(HTTPError) as bad:
                        send(body + b"\n" + tail)
                    self.assertEqual(bad.exception.code, 400)
                    bad.exception.close()
                self.assertEqual(profiles.list(), [])
                with send(body) as response:
                    self.assertTrue(json.load(response)["ok"])
                self.assertEqual([p.host for p in profiles.list()], hosts)

    def test_browser_capability_never_exposes_password_or_token(self):
        opener = build_opener(ProxyHandler({}))
        with TemporaryDirectory() as root:
            with patch("awqm.device_web.Profiles", return_value=Profiles(root)), patch("awqm.desktop_app.resolve_service_dashboard", return_value="https://ops.example:8443/") as resolve:
                with Dashboard() as desktop:
                    base = desktop.select(None)
                    url = urlsplit(desktop.browser_url(desktop.local_devices()))
                    token = url.fragment.removeprefix("settings=")
                    self.assertGreaterEqual(len(token), 32)
                    self.assertEqual(url.path, "/devices")
                    self.assertEqual(desktop.browser_url("https://awqm.example/"), "https://awqm.example/")
                    with opener.open(base + "devices") as page:
                        self.assertIn("장비 및 계정 설정", page.read().decode())
                    with self.assertRaises(HTTPError) as result:
                        opener.open(base + "api/snapshot")
                    self.assertEqual(result.exception.code, 404)
                    result.exception.close()
                    def request(origin, key, data):
                        req = Request(base + "api/desktop/devices", data=json.dumps(data).encode(), method="POST",
                                      headers={"Origin": origin, "X-AWQM-Settings": key, "Content-Type": "application/json"})
                        return opener.open(req, timeout=3)
                    read = {"action":"read","id":"WLC-1","table":"AP","page":0}
                    for origin, key in ((base[:-1], "wrong"), ("http://outside.invalid", token)):
                        with self.assertRaises(HTTPError) as result:
                            request(origin, key, read)
                        self.assertEqual(result.exception.code, 403)
                        result.exception.close()
                    with request(base[:-1], token, read) as response:
                        body = response.read().decode()
                    self.assertNotIn(token, body)
                    self.assertEqual(json.loads(body)["slots"], [])
                    self.assertEqual(json.loads(body)["local_ownership"], "idle")
                    self.assertNotIn('"password":', body)
                    handoff = {"action":"prepare_handoff"}
                    for origin, key in ((base[:-1], "wrong"), ("http://outside.invalid", token)):
                        with self.assertRaises(HTTPError) as result:
                            request(origin, key, handoff)
                        self.assertEqual(result.exception.code, 403)
                        result.exception.close()
                    with request(base[:-1], token, handoff) as response:
                        self.assertTrue(json.load(response)["handoff_pending"])
                    with request(base[:-1], token, read) as response:
                        self.assertTrue(json.load(response)["handoff_pending"])
                    route = {"action":"service_dashboard"}
                    for origin, key in ((base[:-1], "wrong"), ("http://outside.invalid", token)):
                        with self.assertRaises(HTTPError) as result:
                            request(origin, key, route)
                        self.assertEqual(result.exception.code, 403)
                        result.exception.close()
                    resolve.assert_not_called()
                    with request(base[:-1], token, route) as response:
                        self.assertEqual(json.load(response), {"url":None})
                    resolve.assert_not_called()
                    with request(base[:-1], token, {"action":"enable_local"}) as response:
                        self.assertFalse(json.load(response)["handoff_pending"])
                    with self.assertRaises(HTTPError) as result:
                        request(base[:-1], token, route)
                    self.assertEqual(result.exception.code, 409)
                    result.exception.close()
                    resolve.assert_not_called()
                    search = {"action":"search","table":"AP","query":"test","page":0}
                    for origin, key in ((base[:-1], "wrong"), ("http://outside.invalid", token)):
                        with self.assertRaises(HTTPError) as result:
                            request(origin, key, search)
                        self.assertEqual(result.exception.code, 403)
                        result.exception.close()
                    with request(base[:-1], token, search) as response:
                        found = json.load(response)
                    self.assertEqual(found["table"]["scope"], "all")
                    self.assertEqual(found["table"]["total"], 0)
                    # Keep the genuine three-second capability check. On failure,
                    # capture only elapsed milestones, not request/response contents.
                    from collections import deque
                    from contextlib import ExitStack
                    from time import monotonic
                    from awqm import collection_policy
                    from awqm.device_monitor import DeviceMonitor
                    interval_milestones = deque(maxlen=20)
                    started = monotonic()
                    def observe(owner, name, label):
                        target = getattr(owner, name)
                        def invoke(*args, **kwargs):
                            interval_milestones.append((label, "enter", round((monotonic()-started)*1000)))
                            try:
                                result = target(*args, **kwargs)
                            except Exception:
                                interval_milestones.append((label, "failed", round((monotonic()-started)*1000)))
                                raise
                            interval_milestones.append((label, "return", round((monotonic()-started)*1000)))
                            return result
                        return patch.object(owner, name, invoke)
                    try:
                        with ExitStack() as trace:
                            for owner, name, label in (
                                (Profiles, "set_poll_interval", "profile_commit"),
                                (DeviceMonitor, "configure_interval", "monitor_update"),
                                (collection_policy, "save_collection_policy", "policy_write"),
                                (DeviceWeb, "_record_desktop_audit", "audit_commit"),
                            ):
                                trace.enter_context(observe(owner, name, label))
                            with request(base[:-1], token, {"action":"interval","seconds":120}) as response:
                                self.assertEqual(json.load(response), {"ok":True})
                        self.assertEqual(Profiles(root).poll_interval(), 120)
                    except Exception:
                        print("DEVICE_INTERVAL_EVIDENCE",list(interval_milestones),flush=True)
                        raise
                    from awqm.collection_owner import CollectionBusy
                    with patch.object(desktop.devices, "dispatch", side_effect=CollectionBusy("private detail")):
                        with self.assertRaises(HTTPError) as result:
                            request(base[:-1], token, read)
                        self.assertEqual(result.exception.code, 409)
                        error = result.exception.read().decode()
                        self.assertNotIn("private detail", error)
                        self.assertEqual(json.loads(error)["reason"], "unknown")
                        result.exception.close()
                    with self.assertRaises(HTTPError) as result:
                        request(base[:-1], token, {"action":"interval","seconds":1})
                    self.assertEqual(result.exception.code, 400)
                    result.exception.close()
