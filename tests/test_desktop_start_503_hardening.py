"""Regression tests for Desktop collection start/stop audit resilience and safe 503 classification."""
from contextlib import ExitStack, closing
from concurrent.futures import Future
import http.client
import json
import os
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from awqm.audit import AuditLog
from awqm.desktop_web import desktop_server
from awqm.device_monitor import DeviceMonitor
from awqm.device_profiles import Profiles
from awqm.device_web import DeviceWeb
from awqm.dpapi import DPAPIError
from awqm.internal_diagnostics import reset_suppressed_exceptions, suppressed_exception_snapshot
from awqm.local_diagnostics import LocalDiagnostics


def _post_devices(port, token, payload):
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    body = json.dumps(payload).encode("utf-8")
    headers = {
        "Host": f"127.0.0.1:{port}",
        "Origin": f"http://127.0.0.1:{port}",
        "Content-Type": "application/json",
        "Content-Length": str(len(body)),
        "X-AWQM-Settings": token,
    }
    conn.request("POST", "/api/desktop/devices", body=body, headers=headers)
    resp = conn.getresponse()
    raw = resp.read().decode("utf-8")
    conn.close()
    return resp.status, json.loads(raw)


class DesktopStart503HardeningTests(unittest.TestCase):
    def setUp(self):
        reset_suppressed_exceptions()

    def _run_server(self, web, fn):
        token = "fixture-desktop-token"
        with desktop_server(0, settings_token=token, devices=web) as server:
            thread = threading.Thread(
                target=server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True
            )
            thread.start()
            try:
                return fn(server.server_port, token)
            finally:
                server.shutdown()
                thread.join(timeout=3)

    def test_header_start_and_lifecycle_actions_succeed_when_audit_db_fails(self):
        with TemporaryDirectory() as tmp, ExitStack() as cleanup:
            root = Path(tmp)
            profiles = Profiles(root)
            profiles.configure_shared("fixture", "local-fixture", False, ["192.0.2.1"])
            monitor = Mock(spec=DeviceMonitor)
            # This scenario isolates a damaged audit database. A real
            # account hold must still block resume even if auditing fails.
            monitor.login_blocked = False
            monitor.state.return_value = {}
            monitor.ownership_state.return_value = "idle"
            done = Future()
            done.set_result("success")
            monitor.start.return_value = done
            web = DeviceWeb(profiles, monitor)
            cleanup.callback(web.close)

            # Corrupt logs/web-audit.db to force sqlite3.DatabaseError on DesktopOperations.record()
            (root / "logs").mkdir(parents=True, exist_ok=True)
            (root / "logs" / "web-audit.db").write_bytes(b"corrupt-audit-db")

            def exercise(port, token):
                status, body = _post_devices(port, token, {"action": "header_start"})
                self.assertEqual(status, 200)
                self.assertTrue(body["ok"])
                self.assertEqual(body["start_state"], "starting")
                self.assertIs(body.get("audit_recorded"), False)

                status, body = _post_devices(port, token, {"action": "stop_all"})
                self.assertEqual(status, 200)
                self.assertTrue(body["ok"])
                self.assertTrue(body["stopped"])
                self.assertIs(body.get("audit_recorded"), False)

                status, body = _post_devices(
                    port, token,
                    {"action": "start_with_session_password", "password": "local-fixture", "remember": False},
                )
                self.assertEqual(status, 200)
                self.assertTrue(body["ok"])
                self.assertIs(body.get("audit_recorded"), False)

                status, body = _post_devices(port, token, {"action": "pause_wlc", "id": "WLC-1"})
                self.assertEqual(status, 200)
                self.assertTrue(body["ok"])
                self.assertIs(body.get("audit_recorded"), False)

                status, body = _post_devices(port, token, {"action": "resume_wlc", "id": "WLC-1"})
                self.assertEqual(status, 200)
                self.assertTrue(body["ok"])
                self.assertIs(body.get("audit_recorded"), False)

            self._run_server(web, exercise)
            snap = suppressed_exception_snapshot()
            locations = {entry["location"] for entry in snap["entries"]}
            self.assertIn("device_web.desktop_audit", locations)

    def test_healthy_audit_records_header_start_but_skips_noop(self):
        with TemporaryDirectory() as tmp, ExitStack() as cleanup:
            root = Path(tmp)
            profiles = Profiles(root)
            profiles.configure_shared("fixture", "local-fixture", False, ["192.0.2.1"])
            monitor = Mock(spec=DeviceMonitor)
            monitor.state.return_value = {"running": True}
            monitor.ownership_state.return_value = "active"
            web = DeviceWeb(profiles, monitor)
            cleanup.callback(web.close)

            # No-op already_running must not write desktop_collection_started
            res_noop = web.dispatch({"action": "header_start"})
            self.assertEqual(res_noop, {"ok": True, "start_state": "already_running"})
            self.assertIsNone(web.operations._audit)

            monitor.state.return_value = {}
            monitor.ownership_state.return_value = "idle"
            done = Future()
            done.set_result("success")
            monitor.start.return_value = done
            res_start = web.dispatch({"action": "header_start"})
            self.assertEqual(res_start, {"ok": True, "start_state": "starting"})
            with closing(sqlite3.connect(root / "logs" / "web-audit.db")) as db:
                rows = db.execute("SELECT event, target FROM audit").fetchall()
            self.assertEqual(rows, [("desktop_collection_started", "header")])

    def test_503_responses_expose_fixed_safe_reasons_without_leaking_paths_or_secrets(self):
        healthy_disk = lambda _: SimpleNamespace(total=500 * 10**9, used=100 * 10**9, free=400 * 10**9)

        # 1. Corrupt core.db -> database_integrity_failed
        with TemporaryDirectory() as tmp, ExitStack() as cleanup, patch("shutil.disk_usage", side_effect=healthy_disk):
            root = Path(tmp)
            profiles = Profiles(root)
            profiles.configure_shared("fixture", "local-fixture", False, ["192.0.2.1"])
            (root / "data").mkdir(parents=True, exist_ok=True)
            (root / "data" / "core.db").write_bytes(b"not-a-sqlite-db")
            web = DeviceWeb(profiles)
            cleanup.callback(web.close)

            def check(port, token):
                status, body = _post_devices(port, token, {"action": "header_start"})
                self.assertEqual(status, 503)
                self.assertEqual(body["reason"], "database_integrity_failed")
                self.assertNotIn(str(root), json.dumps(body))
                s2, snap = _post_devices(port, token, {"action": "read", "id": None, "table": "장비", "page": 0})
                self.assertEqual(s2, 200)
                self.assertEqual(snap["history_storage"], {
                    "suspended": True, "reason": "write_unavailable", "failure": body,
                })

            self._run_server(web, check)

        # 2. Future user_version -> future_database_schema
        with TemporaryDirectory() as tmp, ExitStack() as cleanup, patch("shutil.disk_usage", side_effect=healthy_disk):
            root = Path(tmp)
            profiles = Profiles(root)
            profiles.configure_shared("fixture", "local-fixture", False, ["192.0.2.1"])
            (root / "data").mkdir(parents=True, exist_ok=True)
            with closing(sqlite3.connect(root / "data" / "core.db")) as c:
                c.execute("PRAGMA user_version=99")
                c.commit()
            web = DeviceWeb(profiles)
            cleanup.callback(web.close)

            def check(port, token):
                status, body = _post_devices(port, token, {"action": "header_start"})
                self.assertEqual(status, 503)
                self.assertEqual(body["reason"], "future_database_schema")
                self.assertIn("최신 AWQM.exe", body["error"])
                self.assertNotIn(str(root), json.dumps(body))

            self._run_server(web, check)

        # 3. Symlink inside data/ -> storage_path_rejected
        with TemporaryDirectory() as tmp, ExitStack() as cleanup, patch("shutil.disk_usage", side_effect=healthy_disk):
            root = Path(tmp)
            profiles = Profiles(root)
            profiles.configure_shared("fixture", "local-fixture", False, ["192.0.2.1"])
            (root / "data").mkdir(parents=True, exist_ok=True)
            try:
                (root / "data" / "redir.tmp").symlink_to(root / "outside")
            except OSError:
                self.skipTest("symlink creation not permitted in this environment")
            web = DeviceWeb(profiles)
            cleanup.callback(web.close)

            def check(port, token):
                status, body = _post_devices(port, token, {"action": "header_start"})
                self.assertEqual(status, 503)
                self.assertEqual(body["reason"], "storage_path_rejected")
                self.assertNotIn(str(root), json.dumps(body))

            self._run_server(web, check)

        # 4. Critical disk space -> disk_protection
        low_disk = lambda _: SimpleNamespace(total=100 * 10**9, used=98 * 10**9, free=2 * 10**9)
        with TemporaryDirectory() as tmp, ExitStack() as cleanup:
            root = Path(tmp)
            profiles = Profiles(root)
            profiles.configure_shared("fixture", "local-fixture", False, ["192.0.2.1"])
            web = DeviceWeb(profiles)
            web.operations.diagnostics._usage = low_disk
            cleanup.callback(web.close)

            def check(port, token):
                status, body = _post_devices(port, token, {"action": "header_start"})
                self.assertEqual(status, 503)
                self.assertEqual(body["reason"], "disk_protection")
                self.assertIn("저장 공간", body["error"])
                s2, snap = _post_devices(port, token, {"action": "read", "id": None, "table": "장비", "page": 0})
                self.assertEqual(s2, 200)
                self.assertEqual(snap["history_storage"], {"suspended": True, "reason": "disk_low"})

            self._run_server(web, check)

        # 5. DPAPI failure on start_with_session_password(remember=True) -> dpapi_unavailable
        with TemporaryDirectory() as tmp, ExitStack() as cleanup, patch("shutil.disk_usage", side_effect=healthy_disk):
            root = Path(tmp)
            profiles = Profiles(root)
            profiles.configure_shared("fixture", "local-fixture", False, ["192.0.2.1"])
            web = DeviceWeb(profiles)
            cleanup.callback(web.close)

            with patch("awqm.device_profiles.dpapi.protect", side_effect=DPAPIError("SECRET_NATIVE_DETAIL")):
                def check(port, token):
                    status, body = _post_devices(
                        port, token,
                        {"action": "start_with_session_password", "password": "local-fixture", "remember": True},
                    )
                    self.assertEqual(status, 503)
                    self.assertEqual(body["reason"], "dpapi_unavailable")
                    self.assertIn("세션 비밀번호", body["error"])
                    self.assertNotIn("SECRET_NATIVE_DETAIL", json.dumps(body))

                self._run_server(web, check)

        # 6. SQLite lock during open_writer -> storage_locked while keeping storage_error == OperationalError
        with TemporaryDirectory() as tmp, ExitStack() as cleanup, patch("shutil.disk_usage", side_effect=healthy_disk):
            root = Path(tmp)
            profiles = Profiles(root)
            profiles.configure_shared("fixture", "local-fixture", False, ["192.0.2.1"])
            web = DeviceWeb(profiles)
            cleanup.callback(web.close)

            with patch(
                "awqm.local_diagnostics.build_diagnostic_runtime",
                side_effect=sqlite3.OperationalError("database is locked: /secret/path"),
            ):
                def check(port, token):
                    status, body = _post_devices(port, token, {"action": "header_start"})
                    self.assertEqual(status, 503)
                    self.assertEqual(body["reason"], "storage_locked")
                    self.assertNotIn("/secret/path", json.dumps(body))
                    self.assertEqual(web.operations.diagnostics.status()["storage_error"], "OperationalError")

                self._run_server(web, check)

        # 7. Profile DB failure -> profile_db_unavailable
        with TemporaryDirectory() as tmp, ExitStack() as cleanup, patch("shutil.disk_usage", side_effect=healthy_disk):
            root = Path(tmp)
            profiles = Profiles(root)
            profiles.configure_shared("fixture", "local-fixture", False, ["192.0.2.1"])
            web = DeviceWeb(profiles)
            cleanup.callback(web.close)

            with patch("awqm.device_profiles.sqlite3.connect", side_effect=sqlite3.OperationalError("PRIVATE_DB_PATH")):
                def check(port, token):
                    status, body = _post_devices(port, token, {"action": "header_start"})
                    self.assertEqual(status, 503)
                    self.assertEqual(body["reason"], "profile_db_unavailable")
                    self.assertNotIn("PRIVATE_DB_PATH", json.dumps(body))

                self._run_server(web, check)

        # 8. Closed session still returns session_closed even when underlying error is RuntimeError
        with TemporaryDirectory() as tmp, patch("shutil.disk_usage", side_effect=healthy_disk):
            root = Path(tmp)
            profiles = Profiles(root)
            profiles.configure_shared("fixture", "local-fixture", False, ["192.0.2.1"])
            web = DeviceWeb(profiles)
            web.close()

            def check(port, token):
                status, body = _post_devices(port, token, {"action": "header_start"})
                self.assertEqual(status, 503)
                self.assertEqual(body["reason"], "session_closed")

            self._run_server(web, check)

    def test_audit_log_wal_initialization_persists_and_reopens_cleanly(self):
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "web-audit.db"
            audit = AuditLog(path)
            self.assertTrue(audit._wal_initialized)
            audit.record("desktop-user", "desktop_collection_started", "header")
            audit.record("desktop-user", "desktop_collection_stopped", "all")
            self.assertEqual(audit.summary()["events"], 2)
            # Reopening a second instance works identically
            self.assertEqual(AuditLog(path).summary()["events"], 2)


if __name__ == "__main__":
    unittest.main()
