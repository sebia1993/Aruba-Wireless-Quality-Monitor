"""Windows-compatible local listener fallback; no remote service is contacted."""
import errno
from http.client import HTTPConnection
import socket
from threading import Thread
import unittest
from unittest.mock import patch

from awqm.desktop_web import desktop_server


class LocalPortBoundsTests(unittest.TestCase):
    def test_occupied_preferred_port_selects_one_functional_loopback_listener(self):
        with socket.socket() as guard:
            # Reserve with listening enabled so a reuse flag cannot overlap.
            guard.bind(("127.0.0.1", 0))
            guard.listen()
            chosen = guard.getsockname()[1]
            with desktop_server(chosen, settings_token="fixture", devices=object()) as server:
                self.assertEqual(server.server_address[0], "127.0.0.1")
                self.assertNotEqual(server.server_port, chosen)
                thread = Thread(target=server.serve_forever, daemon=True)
                thread.start()
                try:
                    client = HTTPConnection("127.0.0.1", server.server_port, timeout=3)
                    try:
                        client.request("GET", "/app.ico")
                        self.assertEqual(client.getresponse().status, 200)
                    finally:
                        client.close()
                finally:
                    server.shutdown()
                    thread.join(3)

    def test_windows_reserved_loopback_port_falls_back_without_reuse(self):
        denied = PermissionError(errno.EACCES, "fixture")
        denied.winerror = 10013
        with patch("awqm.desktop_web.BoundedLocalHTTPServer") as start:
            fake = start.return_value
            start.side_effect = (denied, fake)
            with desktop_server(5000, settings_token="fixture", devices=object()) as server:
                self.assertIs(server, fake)
            self.assertEqual([call.args[0] for call in start.call_args_list],
                             [("127.0.0.1", 5000), ("127.0.0.1", 0)])

    def test_ephemeral_bind_failure_is_not_retried(self):
        denied = PermissionError(errno.EACCES, "fixture")
        denied.winerror = 10013
        with patch("awqm.desktop_web.BoundedLocalHTTPServer", side_effect=denied) as start:
            with self.assertRaises(PermissionError):
                with desktop_server(0, settings_token="fixture", devices=object()):
                    self.fail("second attempt after OS-assigned port failed")
            start.assert_called_once()

    def test_non_collision_is_not_retried(self):
        with patch("awqm.desktop_web.BoundedLocalHTTPServer",
                   side_effect=OSError(errno.EACCES, "fixture")) as start:
            with self.assertRaises(OSError):
                with desktop_server(5000, settings_token="fixture", devices=object()):
                    self.fail("unauthorized fallback")
        start.assert_called_once()
