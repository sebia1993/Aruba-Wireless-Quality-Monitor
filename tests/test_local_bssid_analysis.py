"""The local operator can resolve BSSIDs without retaining them or contacting a WLC."""
from http.client import HTTPConnection
import json
import threading
import unittest
from unittest.mock import Mock

from awqm.desktop_web import desktop_server
from awqm.local_bssid_analysis import local_bssid_analysis
from awqm.operations_shell import operations_shell
from test_monitor_ap_list import AP, ROW, fixture


def request():
    return {"ap_name": AP, "band": "5GHz", "channel": 44, "width": 20, "secondary": None,
            "capture": fixture(), "managed": ""}


class LocalBssidTests(unittest.TestCase):
    def test_only_successful_local_bss_sources_and_reported_ownership_exclude(self):
        bssid = ROW.split()[0]
        src = {"command": "show ap bss-table", "status": "parsed", "stale": False}
        cache = {"slots": {"W": {"running": True, "sources": [src]}},
                 "bss_rows": [{"controller": "W", "bss_at": None, "bssid": bssid}]}
        first = local_bssid_analysis(request(), lambda: cache)
        self.assertEqual(first["candidates"][0]["bssid"], bssid)
        cache["bss_rows"][0]["bss_at"] = "2026-12-07 12:00"
        second = local_bssid_analysis(request(), lambda: cache)
        self.assertEqual((second["candidate_count"], second["cached_bssids"]), (0, 1))
        src["stale"] = True
        self.assertEqual(local_bssid_analysis(request(), lambda: cache)["candidate_count"], 1)
        self.assertEqual(local_bssid_analysis({**request(), "managed": bssid}, lambda: None)["candidate_count"], 0)

    def test_desktop_post_requires_same_origin_token_and_complete_telemetry(self):
        devices = Mock(closed=False)
        devices.operations.desktop_observation_cache.return_value = None
        with desktop_server(0, settings_token="desktop-test", devices=devices) as server:
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            host = f"127.0.0.1:{server.server_port}"
            headers = {"Origin": "http://" + host, "Content-Type": "application/json", "X-AWQM-Settings": "desktop-test"}
            def post(data, extra=None):
                connection = HTTPConnection("127.0.0.1", server.server_port)
                try:
                    connection.request("POST", "/api/desktop/external-bssid", json.dumps(data), {**headers, **(extra or {})})
                    response = connection.getresponse()
                    self.assertEqual(response.headers["Cache-Control"], "no-store")
                    return response.status, response.read().decode()
                finally:
                    connection.close()
            try:
                self.assertEqual(post(request(), {"Origin": "https://example.com"})[0], 403)
                self.assertEqual(post(request(), {"X-AWQM-Settings": "bad"})[0], 403)
                self.assertEqual(post({**request(), "capture": "incomplete private-marker"})[0], 400)
                devices.operations.desktop_observation_cache.assert_not_called()
                code, raw = post(request())
                self.assertEqual(code, 200)
                rows = json.loads(raw)["candidates"]
                self.assertEqual((rows[0]["essid"], rows[0]["bssid"]), ("DEMO-SSID", ROW.split()[0]))
                self.assertEqual(rows[0]["idle_ticks"], "0")
                self.assertNotIn("Monitored AP Table", raw)
                devices.operations.desktop_observation_cache.side_effect = ValueError("not-public-identifier")
                code, raw = post(request())
                self.assertEqual(code, 400)
                self.assertNotIn("not-public-identifier", raw)
                code, raw = post({**request(), "managed": "private-marker"})
                self.assertEqual(code, 400)
                self.assertNotIn("private-marker", raw)
                self.assertNotIn(b'id="bssid-compare"', operations_shell(desktop=False, role="admin"))
                self.assertIn(b'id="bssid-compare"', operations_shell(desktop=True, role="operator"))
            finally:
                server.shutdown()
                thread.join()
