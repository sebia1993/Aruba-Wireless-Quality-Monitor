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
from awqm.web_config import tls_context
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
    def test_ap_sibling_rebinding_rotation_and_unpublished_removal(self):
        from dataclasses import replace
        with tempfile.TemporaryDirectory() as root:
            p = Path(root)
            radio = make_radio(1)
            other = make_radio(2)
            sibling = replace(radio, radio_id=radio.ap_id + ":1", ap_name="AP-renamed")
            db = p / "interests.db"
            interests = UserInterests(db)

            def publication(name, radios, key):
                store = Store(p / name, mode="diagnostic")
                if radios:
                    store.save_batch(radios)
                view = DiagnosticView(store, lambda: 1000, key=key)
                view.publish({}, [(r.radio_id, 1000) for r in radios])
                return view

            view = publication("first", [radio, sibling, other], b"a"*32)
            anchor = view.token(radio.radio_id)
            group = view.ap_radios(anchor, ap_fingerprint=interests.ap_fingerprint)["group_id"]
            with self.assertRaises(InterestRejected):
                interests.add_ap("alice", group, view.token(other.radio_id), view)
            self.assertFalse(interests.add_ap("alice", group, anchor, view)["duplicate"])
            self.assertTrue(interests.add_ap("alice", group, view.token(sibling.radio_id), view)["duplicate"])
            self.assertNotIn(radio.ap_id.encode(), db.read_bytes())
            interests = UserInterests(db)
            restarted = publication("second", [sibling], b"b"*32)
            row, = interests.list("alice", restarted)["rows"]
            self.assertEqual(row["kind"], "aps")
            self.assertNotEqual(row["id"], group)
            self.assertEqual(row["anchor"], restarted.token(sibling.radio_id))
            self.assertEqual(row["id"], restarted.ap_radios(row["anchor"], ap_fingerprint=interests.ap_fingerprint)["group_id"])
            restarted.publish({}, available=False)
            stale, = interests.list("alice", restarted)["rows"]
            self.assertFalse(stale["currently_published"])
            self.assertEqual(stale["anchor"], row["anchor"])
            self.assertFalse(interests.remove("bob", row["id"], restarted)["removed"])
            empty = publication("empty", [], b"b"*32)
            absent, = interests.list("alice", empty)["rows"]
            self.assertEqual(absent["id"], row["id"])
            self.assertIsNone(absent["anchor"])
            self.assertFalse(absent["currently_published"])
            self.assertTrue(interests.remove("alice", absent["id"], empty)["removed"])

    def test_ap_and_radio_concurrent_limit_across_reopened_connections(self):
        from concurrent.futures import ThreadPoolExecutor

        with tempfile.TemporaryDirectory() as root:
            p = Path(root)
            store = Store(p / "data", mode="diagnostic")
            radios = [make_radio(i) for i in range(1, MAX_PER_USER + 1)]
            store.save_batch(radios)
            view = DiagnosticView(store, lambda: 1000)
            view.publish({}, [(r.radio_id, 1000) for r in radios])
            first, second = (UserInterests(p / "interests.db") for _ in range(2))
            for r in radios[:-1]:
                first.add("alice", view.token(r.radio_id), view)
            anchor = view.token(radios[-1].radio_id)
            ap = view.ap_radios(anchor, ap_fingerprint=first.ap_fingerprint)["group_id"]
            def attempt(add):
                try:
                    add()
                    return "saved"
                except InterestRejected as exc:
                    return exc.reason
            with ThreadPoolExecutor(2) as pool:
                results = list(pool.map(attempt, (lambda: first.add_ap("alice", ap, anchor, view),
                                                  lambda: second.add("alice", anchor, view))))
            self.assertCountEqual(results, ["saved", "interest_limit_reached"])
            self.assertEqual(first.list("alice", view)["total"], MAX_PER_USER)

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

                # Audit failure boundary after commit: HTTP does not report 200 success,
                # and retrying add is idempotent without duplicating the stored row.
                orig_record = audit.record
                def fail_audit(*args, **kwargs):
                    raise OSError("simulated audit disk failure")
                audit.record = fail_audit
                try:
                    st, _, _ = req("POST", "/api/interests/add",
                                   urlencode({"csrf": alice_csrf, "id": tok}), {**form, **alice_h})
                    self.assertNotEqual(st, 200)
                finally:
                    audit.record = orig_record
                st, _, body = req("POST", "/api/interests/add",
                                  urlencode({"csrf": alice_csrf, "id": tok}), {**form, **alice_h})
                self.assertEqual(st, 200)
                self.assertTrue(json.loads(body)["duplicate"])
                self.assertEqual(json.loads(req("GET", "/api/interests", headers=alice_h)[2])["total"], 1)
            finally:
                server.shutdown()
                server.server_close()
                thread.join(timeout=3)


class UserInterestsBackupRestoreTests(unittest.TestCase):
    def test_verified_backup_restore_and_validation(self):
        import sqlite3
        from awqm.maintenance import digest, restore_new, verified_backup, verify, write_json

        with tempfile.TemporaryDirectory() as root:
            p = Path(root)
            store = Store(p / "data", mode="diagnostic")
            r1, r2 = make_radio(1), make_radio(2)
            store.save_batch([r1, r2])
            view1 = DiagnosticView(store, lambda: 1000, key=b"1" * 32)
            view1.publish({"mode": "diagnostic"}, [(r1.radio_id, 1000), (r2.radio_id, 1000)])

            # Legacy backup without interests.db remains valid and restorable.
            legacy_dst = verified_backup(store, p / "backup-legacy")
            legacy_m = verify(legacy_dst)
            self.assertNotIn("interests.db", legacy_m["files"])
            restore_new(legacy_dst, p / "restored-legacy")

            # Register per-user interests and take a verified backup.
            interests = UserInterests(store.root / "interests.db", clock=lambda: 1000)
            interests.add("alice", view1.token(r1.radio_id), view1)
            interests.add("bob", view1.token(r2.radio_id), view1)
            ap = view1.ap_radios(view1.token(r1.radio_id), ap_fingerprint=interests.ap_fingerprint)["group_id"]
            interests.add_ap("ap-owner", ap, view1.token(r1.radio_id), view1)
            dst = verified_backup(store, p / "backup-with-interests")
            m = verify(dst)
            self.assertIn("interests.db", m["files"])

            # Restore to a new directory and verify ownership, labels, token rotation, isolation.
            restored_dir = restore_new(dst, p / "restored-new")
            restored_store = Store(restored_dir, mode="diagnostic")
            view2 = DiagnosticView(restored_store, lambda: 2000, key=b"2" * 32)
            view2.publish({"mode": "diagnostic"}, [(r1.radio_id, 1000), (r2.radio_id, 1000)])
            restored_interests = UserInterests(restored_dir / "interests.db", clock=lambda: 2000)

            alice_rows = restored_interests.list("alice", view2)["rows"]
            bob_rows = restored_interests.list("bob", view2)["rows"]
            self.assertEqual(len(alice_rows), 1)
            self.assertEqual(alice_rows[0]["label"], "AP-01 · 5GHz")
            self.assertEqual(len(bob_rows), 1)
            self.assertEqual(bob_rows[0]["label"], "AP-02 · 5GHz")
            restored_ap, = restored_interests.list("ap-owner", view2)["rows"]
            self.assertEqual(restored_ap["anchor"], view2.token(r1.radio_id))
            self.assertNotEqual(restored_ap["id"], ap)
            self.assertTrue(restored_interests.remove("ap-owner", restored_ap["id"], view2)["removed"])
            # Cross-user removal stays blocked; owner removal with rotated token succeeds.
            self.assertFalse(restored_interests.remove("bob", alice_rows[0]["id"], view2)["removed"])
            self.assertTrue(restored_interests.remove("alice", alice_rows[0]["id"], view2)["removed"])

            # Hash mismatch on interests.db is rejected.
            tampered = p / "backup-tampered"
            import shutil
            shutil.copytree(dst, tampered)
            (tampered / "interests.db").write_bytes(b"corrupt")
            with self.assertRaises(ValueError):
                verify(tampered)

            # Wrong schema in interests.db (even with matching sha256) is rejected.
            bad_schema = p / "backup-bad-schema"
            shutil.copytree(dst, bad_schema)
            (bad_schema / "interests.db").unlink()
            c = sqlite3.connect(bad_schema / "interests.db")
            try:
                c.execute("CREATE TABLE wrong_table(id INTEGER)")
                c.commit()
            finally:
                c.close()
            bad_m = json.loads((bad_schema / "manifest.json").read_text(encoding="utf-8"))
            bad_m["sha256"]["interests.db"] = digest(bad_schema / "interests.db")
            write_json(bad_schema / "manifest.json", bad_m)
            with self.assertRaises(sqlite3.OperationalError):
                verify(bad_schema)

            # Live backup fails cleanly if source interests.db is corrupt, leaving no partial backup dir.
            bad_store = Store(p / "bad-data", mode="diagnostic")
            bad_store.save_batch([r1])
            (bad_store.root / "interests.db").write_bytes(b"not a sqlite db")
            failed_dst = p / "backup-failed"
            with self.assertRaises((sqlite3.DatabaseError, ValueError)):
                verified_backup(bad_store, failed_dst)
            self.assertFalse(failed_dst.exists())


if __name__ == "__main__":
    unittest.main()
