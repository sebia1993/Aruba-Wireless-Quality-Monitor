"""Desktop storage startup failures must be recoverable or actionable, without bypassing checks."""
from contextlib import closing, contextmanager
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from awqm.device_profiles import DeviceProfile
from awqm.local_diagnostics import DesktopStorageUnavailable, LocalDiagnostics, _LocalStore
from awqm.storage import Store


class DesktopWriterRecoveryTests(unittest.TestCase):
    def setUp(self):
        self.data = Path(self.enterContext(TemporaryDirectory())) / "data"
        self.core = self.data / "core.db"
        self.device = DeviceProfile("WLC-1", "192.0.2.1", "reader")
        self.diag = LocalDiagnostics(self.data, profiles=lambda: [self.device], core_only=True,
                                     usage=lambda _: SimpleNamespace(total=500*10**9, free=100*10**9))
        self.addCleanup(self.diag.close_writer)

    def test_lock_released_after_sqlite_busy_recovers_within_one_start(self):
        with Store(self.data) as store:
            with store._db(self.core) as db:
                db.execute("INSERT INTO metadata VALUES ('previous', 'keep')")
        # The first write really fails with SQLITE_BUSY. Release the other
        # connection only after SQLite gives up, independent of machine speed.
        with closing(sqlite3.connect(self.core)) as writer:
            writer.execute("BEGIN IMMEDIATE")
            original = _LocalStore._db

            @contextmanager
            def locked(store, path, **kwargs):
                try:
                    with original(store, path, **kwargs) as db:
                        if writer.in_transaction:
                            db.execute("PRAGMA busy_timeout=0")
                        yield db
                except sqlite3.OperationalError as exc:
                    if exc.sqlite_errorcode == sqlite3.SQLITE_BUSY:
                        writer.rollback()
                    raise

            with patch.object(_LocalStore, "_db", locked):
                self.diag.open_writer(self.device)
            self.assertFalse(writer.in_transaction)
            self.assertEqual(writer.execute("SELECT value FROM metadata WHERE key='previous'").fetchone(), ("keep",))
        self.assertTrue(self.diag.status()["writer_active"])
        self.assertFalse(self.diag.history_storage()["suspended"])

    def _seed_large_core(self):
        with Store(self.data) as store:
            with store._db(self.core) as db:
                db.execute("CREATE TABLE preserved AS WITH RECURSIVE n(i) AS "
                           "(VALUES(1) UNION ALL SELECT i+1 FROM n WHERE i<3000) SELECT i FROM n")

    def test_healthy_slow_integrity_scan_can_finish_before_collection(self):
        self._seed_large_core()
        # Simulate a healthy DB whose scan takes 8 seconds on a slow disk.
        with patch("awqm.storage.monotonic", side_effect=lambda clock=iter([0]): next(clock, 8)):
            self.diag.open_writer(self.device)
        self.assertTrue(self.diag.status()["writer_active"])
        with closing(sqlite3.connect(self.core)) as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM preserved").fetchone(), (3000,))

    def test_integrity_timeout_is_not_corruption_or_a_successful_start(self):
        self._seed_large_core()
        before = self.core.read_bytes()
        with patch("awqm.storage.monotonic", side_effect=lambda clock=iter([0]): next(clock, 120)):
            with self.assertRaises(DesktopStorageUnavailable) as failure:
                self.diag.open_writer(self.device)
        self.assertEqual(failure.exception.reason, "storage_check_timeout")
        self.assertFalse(self.diag.status()["writer_active"])
        self.assertEqual(self.core.read_bytes(), before)
        self.assertEqual(self.diag.history_storage()["failure"]["reason"], "storage_check_timeout")

    def test_failed_pending_replay_is_not_a_configuration_error(self):
        with Store(self.data) as store:
            with store._db(self.core) as db:
                db.execute("INSERT INTO pending VALUES ('legacy',1,'{','19700101')")
        with self.assertRaises(DesktopStorageUnavailable) as failure:
            self.diag.open_writer(self.device)
        self.assertEqual(failure.exception.reason, "storage_recovery_conflict")
        with closing(sqlite3.connect(self.core)) as db:
            self.assertEqual(db.execute("SELECT payload FROM pending").fetchall(), [("{",)])

    def test_non_lock_errors_stop_without_retry_and_report_only_safe_details(self):
        for code, reason in [(sqlite3.SQLITE_IOERR, "storage_io_error"),
                             (sqlite3.SQLITE_CANTOPEN, "storage_open_failed"),
                             (sqlite3.SQLITE_READONLY, "storage_permission_denied"),
                             (sqlite3.SQLITE_FULL, "disk_protection")]:
            with self.subTest(code=code):
                problem = sqlite3.OperationalError("secret-user-and-private-path")
                problem.sqlite_errorcode = code
                with patch("awqm.local_diagnostics.build_diagnostic_runtime", side_effect=problem) as build:
                    with self.assertRaises(DesktopStorageUnavailable) as failure:
                        self.diag.open_writer(self.device)
                self.assertEqual(build.call_count, 1)
                self.assertEqual(failure.exception.reason, reason)
                storage = self.diag.collector_health()["history_storage"]
                self.assertEqual(storage["failure"], {"reason": reason, "error": str(failure.exception)})
                self.assertNotIn("secret-user", str(storage))

    def test_failed_constructor_releases_read_handle_before_next_start(self):
        self._seed_large_core()
        handles = []
        original = Store._open_conn

        def record(store, path, **options):
            db = original(store, path, **options)
            if options.get("read_only"):
                handles.append(db)
            return db

        with patch.object(_LocalStore, "_open_conn", record), \
                patch.object(_LocalStore, "_db", side_effect=sqlite3.OperationalError("first write failed")):
            try:
                _LocalStore(self.data, pooled=True)
            except sqlite3.OperationalError:
                self.assertEqual(len(handles), 1)
                with self.assertRaises(sqlite3.ProgrammingError):
                    handles[0].execute("SELECT 1")
            else:
                self.fail("failed initialization was accepted")

    def test_stale_cluster_alias_identifies_policy_and_keeps_existing_db(self):
        self._seed_large_core()
        before = self.core.read_bytes()
        config = self.data.parent / "config"
        config.mkdir()
        path = config / "cluster-aliases.json"
        path.write_text('{"version":1,"aliases":{"WLC-2":"192.0.2.77"}}', encoding="utf-8")
        with self.assertRaises(DesktopStorageUnavailable) as failure:
            self.diag.open_writer(self.device)
        self.assertEqual(failure.exception.reason, "storage_cluster_aliases_invalid")
        self.assertNotIn("192.0.2.77", str(failure.exception))
        self.assertEqual(self.core.read_bytes(), before)

    def test_invalid_optional_maintenance_state_shows_warning_without_stopping_history(self):
        self._seed_large_core()
        state = self.data / "maintenance.json"
        state.write_bytes(b'{"invalid":')
        self.diag.open_writer(self.device)
        health = self.diag.history_storage()
        self.assertFalse(health["suspended"])
        self.assertEqual(health["warning"]["reason"], "maintenance_state_invalid")
        self.assertTrue(self.diag.status()["writer_active"])
        self.diag.close_writer()
        self.assertEqual(state.read_bytes(), b'{"invalid":')
