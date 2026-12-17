import http.client
import json
import threading
import unittest
from unittest.mock import patch

from awqm.desktop_app import Dashboard
from awqm.desktop_browser import DesktopBrowser
from awqm.desktop_preferences import base_display_address, parse_dashboard_port
from awqm.desktop_web import desktop_server


class TrayLifecycleV11Tests(unittest.TestCase):
    def test_port_is_bounded_ascii_integer(self):
        for raw, port in [("0", 0), (" 65535 ", 65535), ("1", 1)]:
            self.assertEqual(parse_dashboard_port(raw), port)
        for raw in ("", "65536", "１", "-1", "2.0", "1e4", "0x80"):
            with self.subTest(raw=raw), self.assertRaises(ValueError):
                parse_dashboard_port(raw)

    def test_display_address_strips_token_marker_and_credentials(self):
        self.assertEqual(base_display_address("http://127.0.0.1:9999/?awqm_window=abc#settings=private"),
                         "http://127.0.0.1:9999/")
        self.assertEqual(base_display_address("https://awqm.example/devices"), "https://awqm.example/devices")
        self.assertEqual(base_display_address("https://id:secret@awqm.example/"), "")

    def test_explicit_exit_signals_before_local_drain_not_ordinary_close(self):
        for explicit in (True, False):
            dashboard = Dashboard()
            observed = []
            dashboard.resources.callback(lambda: observed.append(dashboard.lifecycle()))
            if explicit:
                dashboard.request_shutdown()
            dashboard.close()
            dashboard.close()
            self.assertEqual(observed, ["shutdown_requested" if explicit else "running"])

    def test_closed_browser_tracker_neither_focuses_nor_launches(self):
        browser = DesktopBrowser()
        browser.opened_at = 0
        browser.closed.set()
        with patch("awqm.desktop_browser.activate_tab") as focus, patch("awqm.desktop_browser.webbrowser.open") as launch:
            self.assertFalse(browser.open("http://127.0.0.1:1/"))
        focus.assert_not_called()
        launch.assert_not_called()

    def test_local_drain_failure_recognized_independently_of_browser(self):
        class Device:
            def close(self):
                return False

        dashboard = Dashboard()
        dashboard.devices = Device()
        dashboard.resources.callback(dashboard._close_devices)
        dashboard.request_shutdown()
        with self.assertRaises(RuntimeError):
            dashboard.close()
        self.assertEqual(dashboard.lifecycle(), "shutdown_failed")

    def test_explicit_shutdown_is_local_authenticated_and_blocks_dispatch(self):
        state = "running"
        with desktop_server(0, settings_token="test-token", devices=None, lifecycle=lambda: state) as server:
            thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": .01})
            thread.start()
            def post(path, token="test-token", origin=None):
                conn = http.client.HTTPConnection("127.0.0.1", server.server_port, timeout=2)
                try:
                    conn.request("POST", path, "{}", headers={
                        "Origin": origin or f"http://127.0.0.1:{server.server_port}",
                        "X-AWQM-Settings": token,
                        "Content-Type": "application/json",
                    })
                    response = conn.getresponse()
                    return response.status, json.loads(response.read())
                finally:
                    conn.close()
            try:
                endpoint = "/api/desktop/lifecycle"
                self.assertEqual(post(endpoint), (200, {"state": "running"}))
                state = "shutdown_requested"
                self.assertEqual(post(endpoint, token="different-session")[0], 403)
                self.assertEqual(post(endpoint, origin="https://elsewhere.example")[0], 403)
                self.assertEqual(post(endpoint), (200, {"state": state}))
                for path in ("/api/desktop/devices", "/api/desktop/analysis", "/api/desktop/clients",
                             "/api/desktop/wlc-metadata-backup"):
                    status, data = post(path)
                    self.assertEqual((status, data["reason"]), (503, "desktop_shutdown"))
            finally:
                server.shutdown()
                thread.join(2)
