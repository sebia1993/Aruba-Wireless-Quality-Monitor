"""A service group is display metadata, never a grant to read IPs or edit configuration."""
from http.client import HTTPSConnection
from ipaddress import IPv4Network
import json
from pathlib import Path
import ssl
import tempfile
import threading
import time
from types import SimpleNamespace
import unittest
from urllib.parse import urlencode

from awqm.audit import AuditLog
from tools.fixtures.https.auth import Auth
from awqm.diagnostic_view import DiagnosticView
from tools.fixtures.https.diagnostic_web import RestrictedTLS, handler_for
from tools.fixtures.https.display import service_groups
from awqm.storage import Store
from tools.fixtures.https.web_config import cert_expiry, tls_context
from tools.https_validation import certificate


class ServiceGroups(unittest.TestCase):
    def test_only_protected_config_controls_labels_and_operator_never_sees_management_ip(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            (root / "config").mkdir()
            labels = root / "config" / "display-groups.json"
            labels.write_text(json.dumps({"version": 1, "groups": [
                {"id": "ha-1", "type": "ha", "name": "HA 1", "members": [
                    {"controller": "w1", "role": "Active"}, {"controller": "w2", "role": "Standby"}]}]}),
                encoding="utf-8")
            original = labels.read_bytes()
            cert, key = certificate(root)
            targets = [SimpleNamespace(id=f"w{i}", ip=f"192.0.2.{i}") for i in (1, 2)]
            groups, error = service_groups(SimpleNamespace(root=root, targets=targets))
            self.assertFalse(error)
            cfg = SimpleNamespace(bind="127.0.0.1", port=0, authority="", networks=(IPv4Network("127.0.0.1/32"),),
                                  expires_at=cert_expiry(cert, "127.0.0.1"))
            audit = AuditLog(root/"audit.db")
            auth = Auth({"op": "operator", "admin": "admin"}, lambda user, password: password == "fixture",
                        audit_sink=audit.auth_event)
            view = DiagnosticView(Store(root/"data", mode="diagnostic"), time.time, key=b"fixture")
            at = int(time.time())
            view.store.restart_gap = dict(source="service", last_at=at-600, resumed_at=at, seconds=600,
                                          replayed=1, replayed_last_at=at-300, first_at=None)
            view.publish({"coherent_controllers": 0, "expected_controllers": 2}, ())
            handler = handler_for(view, auth, audit, cfg, service_targets=targets, display_groups=groups)
            with RestrictedTLS(cfg, handler, tls_context(cert, key)) as http:
                cfg.authority = f"127.0.0.1:{http.server_port}"
                trust = ssl.create_default_context(cafile=str(cert))
                worker = threading.Thread(target=http.serve_forever, daemon=True)
                worker.start()

                def request(path, body=None, cookie="", session_view=None):
                    conn = HTTPSConnection("127.0.0.1", http.server_port, context=trust, timeout=5)
                    try:
                        headers = {"Origin": "https://" + cfg.authority, "Cookie": cookie,
                                   "Content-Type": "application/x-www-form-urlencoded"}
                        if session_view:
                            headers["X-AWQM-View"] = session_view
                        conn.request("POST" if body is not None else "GET", path, body=body, headers=headers)
                        response = conn.getresponse()
                        return response.status, response.getheader("Set-Cookie"), response.read()
                    finally:
                        conn.close()

                try:
                    routes = (("/api/operations/overview", "controllers"), ("/api/observations/wlcs", "rows"))
                    for route, _ in routes:
                        self.assertEqual(request(route)[0], 401)
                    for user in ("op", "admin"):
                        status, header, _ = request("/auth/login", urlencode({"username": user, "password": "fixture"}))
                        self.assertEqual(status, 303)
                        cookie = header.split(";", 1)[0]
                        bound = auth.session(cookie.split("=",1)[1]).view_id
                        overview = "/api/operations/overview"
                        data = json.loads(request(overview, cookie=cookie, session_view=bound)[2])
                        self.assertEqual(data["collector_health"], {"restart_gap":view.store.restart_gap})
                        view.store.restart_gap["source"] = "desktop"
                        other = json.loads(request(overview, cookie=cookie, session_view=bound)[2])
                        self.assertNotIn("collector_health", other)
                        view.store.restart_gap["source"] = "service"
                        self.assertNotIn("collector_health", json.loads(request(overview, cookie=cookie)[2]))
                        narrowed = request(overview+"?controller=w1", cookie=cookie, session_view=bound)
                        self.assertEqual(narrowed[0], 200)
                        self.assertNotIn("collector_health", json.loads(narrowed[2]))
                        self.assertEqual(request(overview, cookie=cookie, session_view="expired")[0], 401)
                        for route, key in routes:
                            status, _, body = request(route, cookie=cookie)
                            self.assertEqual(status, 200)
                            row = json.loads(body)[key][0]
                            self.assertEqual(row["display_group"]["role"], "Active")
                            self.assertIsNone(row["membership"]["role"])
                            self.assertEqual(row["management_ip"], targets[0].ip if user == "admin" else None)
                            if user == "op":
                                self.assertNotIn(b"192.0.2.", body)
                        self.assertEqual(request("/api/desktop/devices", "action=set_display_groups", cookie)[0], 404)
                        self.assertEqual(labels.read_bytes(), original)
                finally:
                    http.shutdown()
                    worker.join()
