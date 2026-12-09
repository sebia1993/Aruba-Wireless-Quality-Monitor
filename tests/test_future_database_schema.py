import sqlite3
import unittest
from types import SimpleNamespace
from pathlib import Path
from tempfile import TemporaryDirectory

from awqm.storage import Store


class FutureDatabaseSchemaTests(unittest.TestCase):
    def test_future_version_core_is_refused_before_changing_journal_or_schema(self):
        with TemporaryDirectory() as tmp:
            db = Path(tmp) / "core.db"
            with sqlite3.connect(db) as connection:
                connection.execute("PRAGMA user_version=999")
                connection.execute("CREATE TABLE future(value TEXT)")
                connection.execute("INSERT INTO future VALUES ('retained')")
            connection.close()
            before = db.read_bytes()
            with self.assertRaisesRegex(ValueError, "최신 AWQM.exe"):
                Store(tmp, pooled=True)
            self.assertEqual(db.read_bytes(), before)
            self.assertEqual([p.name for p in Path(tmp).iterdir()], ["core.db"])

    def test_future_version_partition_is_refused_for_reads_and_writes(self):
        with TemporaryDirectory() as tmp:
            store = Store(tmp, recover=False)
            self.addCleanup(store.close)
            db = Path(tmp) / "radio_20300101.db"
            with sqlite3.connect(db) as connection:
                connection.execute("PRAGMA user_version=999")
            connection.close()
            before = db.read_bytes()
            for open_db in (store._db, store._read_db):
                with self.subTest(role=open_db.__name__):
                    with self.assertRaisesRegex(ValueError, "최신 AWQM.exe"):
                        with open_db(db):
                            self.fail("future schema reached caller")
            self.assertEqual(db.read_bytes(), before)

    def test_desktop_reports_actionable_error_and_never_starts_writer(self):
        from awqm.local_diagnostics import LocalDiagnostics

        with TemporaryDirectory() as tmp:
            root = Path(tmp) / "data"
            root.mkdir()
            db = root / "core.db"
            with sqlite3.connect(db) as connection:
                connection.execute("PRAGMA user_version=999")
            connection.close()
            before = db.read_bytes()
            profile = SimpleNamespace(id="synthetic", host="127.0.0.1", username="test")
            usage = lambda _: SimpleNamespace(free=70_000_000_000, total=100_000_000_000)
            diagnostics = LocalDiagnostics(root, profiles=lambda: [profile], usage=usage, core_only=True)
            self.assertEqual(diagnostics.status()["storage_error"], "future_database_schema")
            with self.assertRaisesRegex(RuntimeError, "최신 AWQM.exe"):
                diagnostics.open_writer(profile)
            self.assertFalse(diagnostics.status()["writer_active"])
            self.assertEqual(db.read_bytes(), before)

    def test_existing_unversioned_database_remains_supported(self):
        with TemporaryDirectory() as tmp:
            db = Path(tmp) / "core.db"
            with sqlite3.connect(db) as connection:
                connection.execute("CREATE TABLE legacy(value TEXT)")
                connection.execute("INSERT INTO legacy VALUES ('retained')")
            connection.close()
            with Store(tmp, recover=False) as store:
                with store._read_db(db) as connection:
                    self.assertEqual(connection.execute("SELECT value FROM legacy").fetchone(), ("retained",))
