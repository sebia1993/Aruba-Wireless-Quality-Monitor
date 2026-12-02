from contextlib import closing
import json
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import unittest

from awqm.diagnostic import run_trial
from awqm.storage import Store
from tools.fixtures.fixture_session import FixtureSession
from tools.collect_once_validation import verify_stored_observations


class InstalledCollectionOracleTests(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.data = Path(temporary.name) / "합성 점검 #1"
        store = Store(self.data, mode="diagnostic")
        run_trial([("WLC-1", "127.0.0.27")], lambda host: FixtureSession(2), store,
                  wall=lambda: 1_700_000_000)
        self.raw, = self.data.glob("radio_*.db")

    def test_latest_and_history_match_independent_radio_values(self):
        verify_stored_observations(self.data)

    def test_rejects_wrong_field_units_in_either_database(self):
        for filename, table, field in ((self.raw, "radio_raw", "noise"),
                                       (self.data / "core.db", "latest", "utilization")):
            with self.subTest(table=table), closing(sqlite3.connect(filename)) as db:
                rid, original = db.execute(f"SELECT radio_id,payload FROM {table} LIMIT 1").fetchone()
                value = json.loads(original)
                value[field] /= 100
                db.execute(f"UPDATE {table} SET payload=? WHERE radio_id=?", (json.dumps(value), rid))
                db.commit()
                with self.assertRaisesRegex(RuntimeError, "fixture"):
                    verify_stored_observations(self.data)
                db.execute(f"UPDATE {table} SET payload=? WHERE radio_id=?", (original, rid))
                db.commit()

    def test_missing_database_is_not_created_by_validation(self):
        missing = self.data / "absent"
        with self.assertRaises(RuntimeError):
            verify_stored_observations(missing)
        self.assertFalse(missing.exists())

    def test_oracle_compares_entire_previous_rows_including_state(self):
        original = verify_stored_observations(self.data)
        with closing(sqlite3.connect(self.data / "core.db")) as db:
            db.execute("UPDATE latest SET state='{}'")
            db.commit()
        self.assertNotEqual(verify_stored_observations(self.data), original)
