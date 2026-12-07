"""Phase 2 tests: SQLite pooling/WAL tuning, BoundedLocalHTTPServer, and safe desktop shutdown."""
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from http.client import HTTPConnection
import json
from pathlib import Path
import socket
import sqlite3
from tempfile import TemporaryDirectory
import threading
import time
import unittest
from unittest.mock import patch

from awqm.desktop_app import SHUTDOWN_JOIN_TIMEOUT, _ShutdownCoordinator
from awqm.desktop_web import desktop_server
from awqm.device_monitor import DeviceMonitor
from awqm.device_profiles import Profiles
from awqm.device_web import DeviceWeb
from awqm.http_bounds import (
    BoundedLocalHTTPServer,
    DEFAULT_LOCAL_MAX_CONNECTIONS,
    DEFAULT_LOCAL_SOCKET_TIMEOUT,
)
from awqm.model import Radio
from awqm.storage import Store, day_start


T = day_start("20261101") + 3600


def _radio(index, t=T, u=35):
    return Radio(
        f"r{index}:0", f"r{index}", "DEMO", f"WLC-{(index % 4) + 1}",
        "5GHz", 44, t, u, 4, -94, 2, source="aos8-cli-unvalidated", epoch="1",
    )


class Phase2RuntimeStabilityTests(unittest.TestCase):
    def test_sqlite_pool_reuses_connections_sets_pragmas_and_closes_cleanly(self):
        with TemporaryDirectory() as root:
            with Store(root, pooled=True) as store:
                core = store.root / "core.db"
                with store._db(core) as c1:
                    conn_id_1 = id(c1)
                    self.assertEqual(c1.execute("PRAGMA journal_mode").fetchone()[0].lower(), "wal")
                    self.assertEqual(c1.execute("PRAGMA busy_timeout").fetchone()[0], 15000)
                    # synchronous=NORMAL is 1 in SQLite.
                    self.assertEqual(c1.execute("PRAGMA synchronous").fetchone()[0], 1)
                with store._db(core) as c2:
                    self.assertEqual(id(c2), conn_id_1)
                # full_sync temporarily elevates to FULL (2) for backup/checkpoint, then restores NORMAL (1).
                with store._db(core, full_sync=True) as c3:
                    self.assertEqual(id(c3), conn_id_1)
                    self.assertEqual(c3.execute("PRAGMA synchronous").fetchone()[0], 2)
                with store._db(core) as c4:
                    self.assertEqual(c4.execute("PRAGMA synchronous").fetchone()[0], 1)

                # Explicit close drains every cached connection cleanly.
                store.close()
                self.assertEqual(store._conn_pool, {})
                self.assertEqual(store._pool_order, [])

            # Default scoped mode releases handles and leaves clean WAL sidecars after save().
            scoped = Store(root)
            scoped.save(_radio(0))
            self.assertEqual(scoped._conn_pool, {})
            wal = Path(root) / "core.db-wal"
            self.assertTrue(not wal.exists() or wal.stat().st_size == 0)

    def test_same_uses_canonical_string_fast_path_and_legacy_json_fallback(self):
        canonical = '{"a": 1, "b": 2}'
        legacy = '{"b":2,"a":1}'
        with patch("awqm.storage.json.loads", side_effect=AssertionError("should not parse identical strings")):
            self.assertTrue(Store._same(canonical, canonical))
        self.assertTrue(Store._same(canonical, legacy))
        self.assertFalse(Store._same(canonical, '{"a": 1, "b": 3}'))

    def test_multithread_read_write_stress_has_zero_database_locked_errors(self):
        with TemporaryDirectory() as root:
            with Store(root, pooled=True) as store:
                errors = []

                def writer(worker_id):
                    try:
                        for step in range(25):
                            rows = [_radio(worker_id * 10 + j, t=T + step * 60, u=20 + (step % 50)) for j in range(4)]
                            store.save_batch(rows)
                    except Exception as exc:
                        errors.append(exc)

                def reader(worker_id):
                    try:
                        for step in range(40):
                            snap = store.snapshot()
                            self.assertEqual(snap["mode"], "diagnostic")
                            store.history(f"r{(worker_id % 4) * 10}:0", T, T + 3600, "raw", limit=100)
                    except Exception as exc:
                        errors.append(exc)

                with ThreadPoolExecutor(max_workers=10) as pool:
                    futures = [pool.submit(writer, i) for i in range(4)] + [pool.submit(reader, i) for i in range(6)]
                    for fut in futures:
                        fut.result(timeout=15)

                self.assertEqual(errors, [])
                self.assertEqual(store.pending_count(), 0)
                self.assertEqual(len(store.snapshot()["radios"]), 16)

    def test_bounded_local_http_server_enforces_concurrency_timeout_and_security_headers(self):
        self.assertEqual(DEFAULT_LOCAL_MAX_CONNECTIONS, 24)
        self.assertEqual(DEFAULT_LOCAL_SOCKET_TIMEOUT, 10.0)
        token = "local-test-token-123456"
        with TemporaryDirectory() as root:
            web = DeviceWeb(Profiles(Path(root) / "desktop"), DeviceMonitor(lambda *a, **k: None))
            try:
                with desktop_server(0, settings_token=token, devices=web, max_connections=3, socket_timeout=0.4) as srv:
                    self.assertIsInstance(srv, BoundedLocalHTTPServer)
                    self.assertEqual(srv.max_connections, 3)
                    self.assertEqual(srv.request_queue_size, DEFAULT_LOCAL_MAX_CONNECTIONS)
                    self.assertAlmostEqual(srv.socket_timeout, 0.4)
                    port = srv.server_port
                    thread = threading.Thread(target=srv.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
                    thread.start()
                    held = []
                    try:
                        # Fill all 3 concurrent connection slots with slow open sockets.
                        for _ in range(3):
                            s = socket.create_connection(("127.0.0.1", port), timeout=2)
                            s.sendall(b"GET / HTTP/1.0\r\n")  # Incomplete headers -> stays active
                            held.append(s)
                        time.sleep(0.08)

                        # 4th simultaneous connection must be rejected immediately with 503.
                        conn = HTTPConnection("127.0.0.1", port, timeout=2)
                        try:
                            conn.request("GET", "/", headers={"Host": f"127.0.0.1:{port}"})
                            resp = conn.getresponse()
                            body = json.loads(resp.read().decode("utf-8"))
                            self.assertEqual(resp.status, 503)
                            self.assertEqual(body["error"], "too_many_connections")
                        finally:
                            conn.close()

                        # Wait past the 0.4s socket_timeout -> idle sockets are evicted and slots reopen!
                        time.sleep(0.55)
                        conn = HTTPConnection("127.0.0.1", port, timeout=2)
                        try:
                            conn.request("GET", "/", headers={"Host": f"127.0.0.1:{port}"})
                            resp = conn.getresponse()
                            resp.read()
                            self.assertEqual(resp.status, 200)
                        finally:
                            conn.close()

                        # Existing Host / Origin / X-AWQM-Settings token protection still holds.
                        conn = HTTPConnection("127.0.0.1", port, timeout=2)
                        try:
                            conn.request(
                                "POST",
                                "/api/desktop/devices",
                                body=b'{"action":"read","id":null,"table":"AP","page":0}',
                                headers={
                                    "Host": f"127.0.0.1:{port}",
                                    "Origin": f"http://127.0.0.1:{port}",
                                    "Content-Type": "application/json",
                                    "X-AWQM-Settings": "wrong-token",
                                },
                            )
                            resp = conn.getresponse()
                            resp.read()
                            self.assertEqual(resp.status, 403)
                        finally:
                            conn.close()
                    finally:
                        for s in held:
                            s.close()
                        srv.shutdown()
                        thread.join(timeout=3)
            finally:
                web.close()

    def test_shutdown_coordinator_joins_cleanup_and_handles_endsession_safely(self):
        self.assertEqual(SHUTDOWN_JOIN_TIMEOUT, 5.0)
        closed_events = []
        notified = threading.Event()
        release = threading.Event()

        class SlowDashboard:
            def close(self):
                release.wait(2.0)
                closed_events.append("closed")

        coord = _ShutdownCoordinator(SlowDashboard(), join_timeout=2.0)
        worker = coord.start_async(on_complete=notified.set)
        self.assertIsNotNone(worker)
        self.assertFalse(worker.daemon)
        self.assertEqual(worker.name, "AWQM-shutdown")
        # Idempotent start returns the same worker.
        self.assertIs(coord.start_async(), worker)
        threading.Timer(0.1, release.set).start()
        self.assertTrue(coord.wait(timeout=2.0))
        self.assertTrue(coord.completed)
        self.assertTrue(notified.is_set())
        self.assertEqual(closed_events, ["closed"])

        # WM_QUERYENDSESSION -> WM_ENDSESSION path flushes DB & SSH once cleanly before exit.
        end_closed = []
        end_release = threading.Event()

        class EndSessionDashboard:
            def close(self):
                end_release.wait(0.15)
                end_closed.append("flushed")

        end_coord = _ShutdownCoordinator(EndSessionDashboard(), join_timeout=2.0)
        end_coord.prepare_end_session()
        end_release.set()
        self.assertTrue(end_coord.complete_end_session(timeout=2.0))
        self.assertEqual(end_closed, ["flushed"])


if __name__ == "__main__":
    unittest.main()
