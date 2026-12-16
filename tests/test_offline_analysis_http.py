from contextlib import contextmanager
from http.client import HTTPConnection
import json
import threading
import unittest
from urllib.parse import quote

from awqm.desktop_web import desktop_server
from awqm.offline_analysis_http import OFFLINE_PREFIX
from awqm.offline_analysis_package import MAX_PACKAGE_BYTES, encode_package
from test_offline_analysis_package import sample


@contextmanager
def running():
    # No operations, monitor or DB object is supplied to the real HTTP server.
    with desktop_server(0, settings_token="synthetic-fixture", devices=None) as server:
        thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": .01})
        thread.start()
        try:
            yield server.server_port
        finally:
            server.shutdown()
            thread.join(timeout=2)


def post(port, path, body=b"", *, token=None, password=None, media=None, origin=None, extra=None):
    connection = HTTPConnection("127.0.0.1", port, timeout=3)
    headers = {"Origin": origin or f"http://127.0.0.1:{port}", "X-AWQM-Settings": "synthetic-fixture"}
    if token:
        headers["X-AWQM-Offline-View"] = token
    if password:
        headers["X-AWQM-Offline-Password"] = quote(password, safe="")
    if media:
        headers["Content-Type"] = media
    headers.update(extra or {})
    try:
        connection.request("POST", OFFLINE_PREFIX + path, body, headers)
        response = connection.getresponse()
        assert response.getheader("Cache-Control") == "no-store"
        return response.status, json.loads(response.read())
    finally:
        connection.close()


class OfflineAnalysisHTTPTests(unittest.TestCase):
    def test_encrypted_open_scope_cancel_and_failed_replacement_without_operations(self):
        manifest, sections = sample()
        password = "fixture-암호"
        data = encode_package(manifest, sections, password=password)
        with running() as port:
            self.assertEqual(post(port, "new", origin="http://localhost:1234")[0], 403)
            self.assertEqual(post(port, "new", extra={"X-AWQM-Settings": "bad"})[0], 403)
            self.assertEqual(post(port, "new?token=fixture")[0], 404)
            a = post(port, "new")[1]["view"]
            b = post(port, "new")[1]["view"]
            self.assertEqual(post(port, "new")[0], 503)
            upload = dict(token=a, media="application/octet-stream")
            self.assertEqual(post(port, "open", data, **upload)[0], 400)
            status, opened = post(port, "open", data, password=password, **upload)
            self.assertEqual((status, opened["mode"], opened["read_only"]), (200, "offline", True))
            self.assertNotIn(password, str(opened))
            query = json.dumps({"generation": opened["generation"], "name": "wlc"}).encode()
            read = dict(token=a, media="application/json")
            self.assertEqual(post(port, "section", query, **read)[1]["total"], 1)
            self.assertEqual(post(port, "section", query, token=b, media="application/json")[0], 409)
            status, error = post(port, "open", data, password="wrong secret", **upload)
            self.assertEqual(status, 400)
            self.assertNotIn("wrong secret", str(error))
            self.assertEqual(post(port, "open", b"", extra={"Content-Length": str(MAX_PACKAGE_BYTES+1)}, **upload)[0], 413)
            self.assertEqual(post(port, "section", query, **read)[1]["total"], 1)
            self.assertEqual(post(port, "section", b'{"generation":1,"name":"wlc","name":"ap"}', **read)[0], 400)
            self.assertEqual(post(port, "reboot", b"{}", **read)[0], 404)
            self.assertEqual(post(port, "close", token=a), (200, {"closed":True}))
            self.assertEqual(post(port, "section", query, **read)[0], 409)
            self.assertEqual(post(port, "open", data, password=password, **upload)[0], 409)
            self.assertEqual(post(port, "new")[0], 200)
