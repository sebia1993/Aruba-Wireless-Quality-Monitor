"""Regression tests for connection roles and foreground-safe checkpoints."""
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
from threading import Event
import unittest
from unittest.mock import patch

from awqm.storage import Store


class StorageConnectionRoleTests(unittest.TestCase):
    def setUp(self):
        root = TemporaryDirectory(prefix="awqm-wal-")
        self.addCleanup(root.cleanup)
        self.store = Store(root.name, pooled=True)
        self.addCleanup(self.store.close)
        self.path = Path(root.name) / "core.db"

    def test_reader_is_readonly_never_creates_and_has_independent_cache(self):
        with self.store._read_db(self.path) as reader:
            self.assertEqual(reader.execute("PRAGMA query_only").fetchone(), (1,))
            self.assertEqual(reader.execute("PRAGMA busy_timeout").fetchone(), (5000,))
            self.assertEqual(reader.execute("SELECT value FROM metadata WHERE key='mode'").fetchone(),
                             ("diagnostic",))
            with self.assertRaises(sqlite3.OperationalError):
                reader.execute("INSERT INTO metadata VALUES('readonly','must not write')")
        missing = self.path.with_name("absent.db")
        with self.assertRaises(sqlite3.OperationalError), self.store._read_db(missing):
            self.fail("read connection created a partition")
        self.assertFalse(missing.exists())
        with self.store._db(self.path) as writer:
            self.assertEqual(writer.execute("PRAGMA query_only").fetchone(), (0,))
            self.assertEqual(writer.execute("PRAGMA wal_autocheckpoint").fetchone(), (0,))

    def test_checkpoint_defers_live_writer_and_truncates_only_when_requested(self):
        entered, release = Event(), Event()

        def active_writer():
            with self.store._db(self.path) as writer:
                writer.execute("INSERT INTO metadata VALUES('deferred','yes')")
                entered.set()
                if not release.wait(3):
                    raise AssertionError("writer was not released")

        wal = self.path.with_name("core.db-wal")
        with ThreadPoolExecutor(max_workers=1) as pool:
            pending = pool.submit(active_writer)
            try:
                self.assertTrue(entered.wait(2))
                self.assertTrue(wal.is_file())
                self.assertEqual(self.store.checkpoint_wal(allow_truncate=True)["busy_or_deferred"], 1)
            finally:
                release.set()
            pending.result(2)
        with patch("awqm.storage.WAL_TRUNCATE_BYTES", 1):
            self.assertEqual(self.store.checkpoint_wal()["truncate"], 0)
            self.assertEqual(self.store.checkpoint_wal(allow_truncate=True)["truncate"], 1)
        self.assertEqual(wal.stat().st_size, 0)

    def test_reader_can_keep_snapshot_while_writers_remain_serial(self):
        started, obtained = Event(), Event()
        def second_writer():
            started.set()
            with self.store._db(self.path) as writer:
                obtained.set()
                writer.execute("INSERT INTO metadata VALUES('second','yes')")
        with ThreadPoolExecutor(max_workers=1) as pool:
            with self.store._db(self.path) as first:
                first.execute("INSERT INTO metadata VALUES('first','yes')")
                pending = pool.submit(second_writer)
                self.assertTrue(started.wait(2))
                self.assertFalse(obtained.wait(0.05))
                with self.store._read_db(self.path) as reader:
                    self.assertEqual(reader.execute(
                        "SELECT value FROM metadata WHERE key='first'").fetchone(), None)
            pending.result(2)
        with self.store._read_db(self.path) as reader:
            self.assertEqual(reader.execute(
                "SELECT value FROM metadata WHERE key='second'").fetchone(), ("yes",))
