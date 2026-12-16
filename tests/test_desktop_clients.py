import json
import tempfile
import time
import unittest
from http.client import HTTPConnection
from pathlib import Path
from threading import Thread
from unittest.mock import patch

from awqm.desktop_clients import AssociationIndex, matches, normalize_mac
from awqm.desktop_web import desktop_server
from awqm.device_profiles import Profiles
from awqm.device_monitor import DeviceMonitor
from awqm.device_web import DeviceWeb
from tools.fixtures.fixture_session import FixtureSession

MAC = "02:00:00:01:00:01"
ROW = dict(ap_name="LAB-01", ssid="DEMO", bssid="02:ff:00:01:00:01", client_mac=MAC,
           authenticated=False, active=True)


class DesktopClients(unittest.TestCase):
    def test_full_match_volatile_index_and_ambiguity(self):
        mac = normalize_mac(MAC)
        for value in (MAC, "0200.0001.0001", "02-00-00-01-00-01", mac):
            self.assertEqual(normalize_mac(value), mac)
        self.assertEqual(normalize_mac("AbCD.ef01.2345"), "abcdef012345")
        for value in ("02", "02-00:00:01:00:01", MAC+";id", "g20000010001", None, "*"):
            with self.assertRaises(ValueError):
                normalize_mac(value)
        index = AssociationIndex.build([ROW, dict(ROW, active=False)], 900, 300, [dict(ROW, band="6GHz")])
        self.assertEqual(index.count, 1)
        self.assertNotIn(MAC, repr(index.entries))
        both = {"w1": (index, False), "w2": (AssociationIndex.build([dict(ROW, ap_name="ROAM")], 900, 300), False)}
        self.assertEqual(matches(both, both, mac, 999)["status"], "ambiguous")
        hit = matches(both, both, mac, 999, ap="LAB", ssid="DEMO")
        self.assertEqual(hit["status"], "observed")
        self.assertEqual(hit["rows"][0]["band"], "6GHz")
        self.assertFalse(hit["rows"][0]["authenticated"])
        self.assertNotIn(MAC, json.dumps(hit))
        self.assertEqual(matches(both, both, mac, 999, ssid="other")["status"], "no_match")
        self.assertEqual(matches(both, ["w1", "w3"], mac, 999)["status"], "partial")
        self.assertEqual(matches(both, ["w1"], mac, 1201)["status"], "stale")
        self.assertEqual(matches(both, ["w1"], mac, 1501)["status"], "unavailable")
        self.assertEqual(matches(both, ["w1"], mac, 899)["rows"], [])
        self.assertEqual(matches({"w1": (AssociationIndex.build([], 1000, 300), False)}, ["w1"], mac, 1000)["status"], "no_match")

    def test_bounded_index_and_response(self):
        from awqm import desktop_clients as dc
        for field, value in [("MAX_CONNECTIONS", 3), ("MAX_BYTES", 1900)]:
            with patch.object(dc, field, value):
                index = AssociationIndex.build([ROW]*20, 300, 60)
                self.assertTrue(index.partial)
                self.assertLessEqual(index.used, dc.MAX_BYTES)
                self.assertLessEqual(index.count, dc.MAX_CONNECTIONS)
        full = AssociationIndex.build([ROW]*1000, 300, 60)
        hit = matches({"w1": (full, False)}, ["w1"], normalize_mac(MAC), 300)
        self.assertTrue(hit["truncated"])
        self.assertEqual(len(hit["rows"]), dc.MAX_RESULTS)

    def test_loopback_scope_origin_lifetime_and_wire_counts(self):
        with tempfile.TemporaryDirectory() as root:
            profiles = Profiles(Path(root))
            profiles.configure_shared("fixture", "fixture-only", False, ["192.0.2.1"])
            devices = DeviceWeb(profiles=profiles, monitor=DeviceMonitor(interval=.5))
            session = FixtureSession(1)
            commands = []
            original = session.run
            def collect(command, **kwargs):
                commands.append(command)
                return original(command, **kwargs)
            session.run = collect
            devices.monitor._factory = lambda *a, **kw: session
            try:
                devices.dispatch({"action":"start_all"})
                deadline = time.monotonic()+5
                while not devices.monitor.client_indexes(devices._saved(), ["WLC-1"], int(time.time())).get("WLC-1", (None,))[0]:
                    if time.monotonic() > deadline:
                        self.fail("No association from routine synthetic poll")
                    time.sleep(.02)
                with desktop_server(0, settings_token="fixture", devices=devices) as server:
                    thread = Thread(target=server.serve_forever, daemon=True)
                    thread.start()
                    try:
                        def lookup(origin=None, key="fixture", **fields):
                            conn = HTTPConnection("127.0.0.1", server.server_port, timeout=3)
                            try:
                                conn.request("POST", "/api/desktop/clients",
                                    json.dumps({"action":"lookup","mac":MAC,**fields}),
                                    {"Content-Type":"application/json", "X-AWQM-Settings":key,
                                     "Origin": origin or "http://127.0.0.1:"+str(server.server_port)})
                                reply = conn.getresponse()
                                payload = reply.read()
                                self.assertNotIn(MAC.encode(), payload)
                                self.assertEqual(reply.getheader("Cache-Control"), "no-store")
                                return reply.status, json.loads(payload)
                            finally:
                                conn.close()
                        self.assertEqual(lookup(origin="http://invalid.invalid")[0], 403)
                        self.assertEqual(lookup(key="wrong")[0], 403)
                        self.assertEqual(lookup(mac="02:00")[0], 400)
                        self.assertEqual(lookup(command="test")[0], 400)
                        self.assertEqual(lookup(controller="WLC-2")[1]["status"], "blocked")
                        before = list(commands)
                        self.assertEqual(lookup(controller="WLC-1")[1]["status"], "observed")
                        self.assertEqual(lookup(ssid="other")[1]["status"], "no_match")
                        self.assertEqual(before, commands)
                        devices.monitor.stop("WLC-1")
                        self.assertEqual(lookup()[1]["status"], "unavailable")
                    finally:
                        server.shutdown()
                        thread.join()
            finally:
                devices.close()
            for path in Path(root).rglob("*"):
                if path.is_file():
                    self.assertNotIn(MAC.encode(), path.read_bytes(), path.name)
