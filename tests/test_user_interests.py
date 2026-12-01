"""Per-user durable AP/Radio interest targets, token rotation, and HTTPS isolation tests."""
import http.client
import json
import ssl
import tempfile
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import urlencode

from awqm.audit import AuditLog
from awqm.auth import Auth
from awqm.diagnostic_view import DiagnosticView
from awqm.diagnostic_web import RestrictedTLS, handler_for
from awqm.secure_preview import tls_context
from awqm.storage import Radio, Store
from awqm.user_interests import MAX_PER_USER, InterestRejected, UserInterests
from test_diagnostic_web import certificate


def make_radio(idx, at=1000):
    return Radio(
        radio_id=f"site:02:00:00:00:00:{idx:02x}:0",
        ap_id=f"site:02:00:00:00:00:{idx:02x}",
        ap_name=f"AP-{idx:02d}",
        controller="w1",
        band="5GHz",
        channel=36,
        utilization=40,
        interference=5,
        noise=-92,
        clients=10,
        observed_at=at,
        epoch="e1",
        source="aos8-cli-unvalidated",
        complete=True,
    )


class UserInterestsUnitTests(unittest.TestCase):
    def test_per_user_isolation_token_rotation_and_limit(self):
        with tempfile.TemporaryDirectory() as root:
            p = Path(root)
            store = Store(p / "data", mode="diagnostic")
            radios = [make_radio(i) for i in range(1, MAX_PER_USER + 2)]
            store.save_batch(radios)
            view1 = DiagnosticView(store, lambda: 1000, key=b"k" * 32)
            view1.publish({"mode": "diagnostic"}, [(r.radio_id, r.observed_at) for r in radios])
            interests = UserInterests(p / "interests.db", clock=lambda: 1000)

            tok1 = view1.token(radios[0].radio_id)
            added = interests.add("alice", tok1, view1)
            self.assertTrue(added["saved"])
            self.assertFalse(added["duplicate"])
            self.assertEqual(added["id"], tok1)
            self.assertTrue(interests.add("alice", tok1, view1)["duplicate"])

            # Bob cannot see or remove Alice's interests.
            self.assertEqual(interests.list("bob", view1)["total"], 0)
            self.assertFalse(interests.remove("bob", tok1, view1)["removed"])
            self.assertEqual(interests.list("alice", view1)["total"], 1)

            # Service restart rotates the HMAC key: list() re-issues a fresh valid token.
            view2 = DiagnosticView(store, lambda: 1000, key=b"z" * 32)
            view2.publish({"mode": "diagnostic"}, [(r.radio_id, r.observed_at) for r in radios])
            tok2 = view2.token(radios[0].radio_id)
            self.assertNotEqual(tok1, tok2)
            listed = interests.list("alice", view2)
            self.assertEqual(listed["total"], 1)
            self.assertEqual(listed["rows"][0]["id"], tok2)
            self.assertTrue(listed["rows"][0]["currently_published"])
            self.assertNotIn(radios[0].radio_id, json.dumps(listed))
            # Removal works with the re-issued token.
            self.assertTrue(interests.remove("alice", tok2, view2)["removed"])
            self.assertEqual(interests.list("alice", view2)["total"], 0)

            # Enforce per-user bounded limit (MAX_PER_USER).
            for r in radios[:MAX_PER_USER]:
                interests.add("alice", view2.token(r.radio_id), view2)
            with self.assertRaises(InterestRejected) as ctx:
                interests.add("alice", view2.token(radios[MAX_PER_USER].radio_id), view2)
            self.assertEqual(ctx.exception.status, 409)

    def test_reopen_and_unpublished_radio_removal(self):
        with tempfile.TemporaryDirectory() as root:
            p = Path(root)
            store = Store(p / "data", mode="diagnostic")
            r1 = make_radio(1)
            store.save_batch([r1])
            view1 = DiagnosticView(store, lambda: 1000, key=b"a" * 32)
            view1.publish({"mode": "diagnostic"}, [(r1.radio_id, r1.observed_at)])
            db_path = p / "interests.db"
            UserInterests(db_path, clock=lambda: 1000).add("alice", view1.token(r1.radio_id), view1)

            # Reopen DB with rotated HMAC key and a view where the radio is not in current observations.
            empty_store = Store(p / "data2", mode="diagnostic")
            view2 = DiagnosticView(empty_store, lambda: 2000, key=b"b" * 32)
            view2.publish({"mode": "diagnostic"}, [])
            reopened = UserInterests(db_path, clock=lambda: 2000)
            listed = reopened.list("alice", view2)
            self.assertEqual(listed["total"], 1)
            row = listed["rows"][0]
            self.assertFalse(row["currently_published"])
            self.assertEqual(row["id"], view2.token(r1.radio_id))
            # Unpublished target can still be removed by the owner using the re-issued token.
            self.assertTrue(reopened.remove("alice", row["id"], view2)["removed"])
            self.assertEqual(reopened.list("alice", view2)["total"], 0)


class UserInterestsHTTPTests(unittest.TestCase):
    def test_authenticated_csrf_and_user_isolation_over_https(self):
        with tempfile.TemporaryDirectory() as root:
            p = Path(root)
            cert, key = certificate(p)
            store = Store(p / "data", mode="diagnostic")
            r1 = make_radio(1)
            store.save_batch([r1])
            view = DiagnosticView(store, lambda: 1000, key=b"s" * 32)
            view.publish({"mode": "diagnostic"}, [(r1.radio_id, r1.observed_at)])
            interests = UserInterests(p / "interests.db", clock=lambda: 1000)
            audit = AuditLog(p / "audit.db")
            roles = {"alice": "operator", "bob": "admin"}
            auth = Auth(roles, lambda u, pw: pw == "pw", audit_sink=audit.auth_event)
            from ipaddress import IPv4Network
            from awqm.web_config import WebConfig, cert_expiry
            cfg = WebConfig("127.0.0.1", "127.0.0.1:0", 0, (IPv4Network("127.0.0.1/32"),), "w1", cert, key, roles, cert_expiry(cert, "127.0.0.1"))
            proxy = SimpleNamespace(**vars(cfg))
            server = RestrictedTLS(
                proxy,
                handler_for(view, auth, audit, proxy, interests=interests),
                tls_context(cert, key),
            )
            port = server.server_port
            proxy.authority = f"127.0.0.1:{port}"
            origin = "https://" + proxy.authority
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            client_ctx = ssl.create_default_context(cafile=str(cert))

            def req(method, path, body=None, headers=None):
                conn = http.client.HTTPSConnection("127.0.0.1", port, context=client_ctx, timeout=5)
                try:
                    hdrs = {"Origin": origin, **(headers or {})}
                    conn.request(method, path, body=body, headers=hdrs)
                    resp = conn.getresponse()
                    return resp.status, dict(resp.getheaders()), resp.read()
                finally:
                    conn.close()

            def login(user):
                st, hdrs, _ = req("POST", "/auth/login",
                                  urlencode({"username": user, "password": "pw"}),
                                  {"Content-Type": "application/x-www-form-urlencoded"})
                self.assertEqual(st, 303)
                cookie = hdrs["Set-Cookie"].split(";", 1)[0]
                h = {"Cookie": cookie}
                _, _, page = req("GET", "/", headers=h)
                csrf = page.decode().split('name="csrf" value="', 1)[1].split('"', 1)[0]
                return h, csrf

            try:
                form = {"Content-Type": "application/x-www-form-urlencoded"}
                tok = view.token(r1.radio_id)
                self.assertEqual(req("GET", "/api/interests")[0], 401)
                self.assertEqual(req("POST", "/api/interests/add", urlencode({"csrf": "x", "id": tok}), form)[0], 401)

                alice_h, alice_csrf = login("alice")
                bob_h, bob_csrf = login("bob")

                # Invalid CSRF rejected.
                self.assertEqual(req("POST", "/api/interests/add",
                                     urlencode({"csrf": "bad", "id": tok}), {**form, **alice_h})[0], 401)
                # Alice saves target.
                st, _, body = req("POST", "/api/interests/add",
                                  urlencode({"csrf": alice_csrf, "id": tok}), {**form, **alice_h})
                self.assertEqual(st, 200)
                self.assertTrue(json.loads(body)["saved"])

                # Alice sees it; Bob does not; Bob cannot remove it.
                st, _, body = req("GET", "/api/interests", headers=alice_h)
                self.assertEqual(st, 200)
                self.assertEqual(json.loads(body)["total"], 1)
                self.assertNotIn(r1.radio_id, body.decode())

                st, _, body = req("GET", "/api/interests", headers=bob_h)
                self.assertEqual(st, 200)
                self.assertEqual(json.loads(body)["total"], 0)

                st, _, body = req("POST", "/api/interests/remove",
                                  urlencode({"csrf": bob_csrf, "id": tok}), {**form, **bob_h})
                self.assertEqual(st, 200)
                self.assertFalse(json.loads(body)["removed"])

                # Alice removes it cleanly.
                st, _, body = req("POST", "/api/interests/remove",
                                  urlencode({"csrf": alice_csrf, "id": tok}), {**form, **alice_h})
                self.assertEqual(st, 200)
                self.assertTrue(json.loads(body)["removed"])
                self.assertEqual(json.loads(req("GET", "/api/interests", headers=alice_h)[2])["total"], 0)
            finally:
                server.shutdown()
                server.server_close()
                thread.join(timeout=3)


if __name__ == "__main__":
    unittest.main()
