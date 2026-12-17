"""New local routes obey the shutdown boundary shared by the two changes."""
from http.client import HTTPConnection
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.parse import urlsplit
import unittest
from unittest.mock import patch

from tools.desktop_http_fixture import server


class OfflineShutdownIntegrationTests(unittest.TestCase):
    def test_closing_app_rejects_new_offline_and_restore_work(self):
        with TemporaryDirectory() as folder, server(
            Path(folder), lifecycle=lambda: "stopping"
        ) as (url, token, devices):
            address = urlsplit(url)

            def request(path, payload="{}"):
                client = HTTPConnection(address.hostname, address.port, timeout=4)
                try:
                    client.request("POST", path, payload, headers={
                        "Content-Type": "application/json",
                        "Origin": url.rstrip("/"), "X-AWQM-Settings": token,
                    })
                    reply = client.getresponse()
                    return reply.status, json.loads(reply.read())
                finally:
                    client.close()

            self.assertEqual(request("/api/desktop/lifecycle"), (200, {"state": "stopping"}))
            with patch.object(devices.operations, "policy_file_restore", side_effect=AssertionError), \
                    patch.object(devices.operations, "offline_radio_file", side_effect=AssertionError):
                for path in ("/api/desktop/offline-analysis/new",
                             "/api/desktop/offline-analysis/open",
                             "/api/desktop/offline-observations/preview",
                             "/api/desktop/offline-observations",
                             "/api/v15/backup/policy-preview",
                             "/api/v15/backup/policy-apply"):
                    with self.subTest(path=path):
                        status, data = request(path)
                        self.assertEqual((status, data.get("reason")), (503, "desktop_shutdown"))
            self.assertEqual(devices.monitor.requests, [])
