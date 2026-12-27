"""Synthetic HTTP qualification of the failure-only installed trial diagnostics."""
import json
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Thread
from unittest import TestCase
from urllib.request import urlopen, Request

from tools.unified_installed_trial import registration_step


class RegistrationDiagnosticTests(TestCase):
    def test_real_http_failure_is_categorical_and_never_retried(self):
        actions = ("interval", "quiet_collection", "read", "configure", "start_all")
        votes = []
        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass
            def do_POST(self):
                data = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                votes.append(data["action"])
                self.send_response(503)
                self.end_headers()
                self.wfile.write(json.dumps({"reason":"disk_protection",
                    "error":"private /path secret-not-for-logs",
                    "host":"192.0.2.99"}).encode())
        with HTTPServer(("127.0.0.1", 0), Handler) as server, TemporaryDirectory() as root:
            thread = Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                def devices(data):
                    req = Request(f"http://127.0.0.1:{server.server_port}/devices",
                                  data=json.dumps(data).encode(), method="POST")
                    with urlopen(req, timeout=5) as response:
                        return json.load(response)
                for action in actions:
                    with self.assertRaises(RuntimeError) as caught:
                        registration_step(devices, {"action":action, "password":"fixture-secret"}, Path(root))
                    text = str(caught.exception)
                    result = json.loads(text.split(": ",1)[1])
                    self.assertEqual(result["action"],action)
                    self.assertEqual(result["status"],503)
                    self.assertEqual(result["categories"],{"reason":"disk_protection"})
                    self.assertGreater(result["disk"]["total_mib"],0)
                    self.assertGreaterEqual(result["disk"]["free_mib"],0)
                    for secret in ("private", "/path", "fixture-secret", "192.0.2.99", root):
                        self.assertNotIn(secret,text)
                self.assertEqual(votes,list(actions))
            finally:
                server.shutdown()
                thread.join(5)

    def test_success_returns_same_payload_exactly_once(self):
        payload = {"ok":True}
        seen = []
        data = {"action":"configure"}
        def request(actual):
            seen.append(actual)
            return payload
        self.assertIs(registration_step(request, data, Path(".")),payload)
        self.assertEqual(seen,[data])
