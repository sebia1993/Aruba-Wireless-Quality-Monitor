import json
import sqlite3
import threading
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from awqm.service_runtime import service_lifetime
from awqm.storage import Store


class DatabaseIntegrityStartupTests(unittest.TestCase):
    def test_invalid_database_is_reported_and_kept_byte_for_byte(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            db = root / "core.db"
            original = b"not an SQLite database" * 150
            db.write_bytes(original)
            with self.assertRaisesRegex(ValueError, "진단 DB 무결성"):
                Store(root)
            self.assertEqual(db.read_bytes(), original)
            self.assertEqual([path.name for path in root.iterdir()], ["core.db"])

    def test_failed_integrity_check_stops_before_write_and_surfaces_safe_status(self):
        with TemporaryDirectory() as tmp:
            directory = Path(tmp)
            root = directory / "data"
            Store(root).close()
            db = root / "core.db"
            before = db.read_bytes()
            status = directory / "status.json"
            stop = threading.Event()
            with patch("awqm.storage._quick_check", return_value=[("private page details",)], create=True):
                with self.assertRaisesRegex(ValueError, "진단 DB 무결성"):
                    with service_lifetime(stop, status, lambda: 123):
                        Store(root)
            self.assertTrue(stop.is_set())
            info = json.loads(status.read_text(encoding="utf-8"))
            self.assertEqual(info["state"], "failed")
            self.assertEqual(info["storage_error"], "database_integrity_failed")
            self.assertNotIn("private", str(info))
            self.assertEqual(db.read_bytes(), before)

    def test_busy_is_not_mislabeled_or_reset(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            Store(root).close()
            db = root / "core.db"
            before = db.read_bytes()
            error = sqlite3.OperationalError("simulated transient lock")
            error.sqlite_errorcode = sqlite3.SQLITE_BUSY
            with patch("awqm.storage._quick_check", side_effect=error, create=True):
                with self.assertRaises(sqlite3.OperationalError) as raised:
                    Store(root)
            self.assertIs(raised.exception, error)
            self.assertEqual(db.read_bytes(), before)
