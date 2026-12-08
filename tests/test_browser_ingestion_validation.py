"""Freshness oracle for the developer-only browser/collector trial."""
import unittest

from tools.browser_ingestion_validation import committed_timestamps


class BrowserIngestionTests(unittest.TestCase):
    def test_requires_same_inventory_new_samples_and_completed_storage_transaction(self):
        previous = {"r1": 12, "r2": 15}
        committed = {"r1": 21, "r2": 22}
        rows = [{"radio_id": rid, "controller": wlc, "observed_at": committed[rid]}
                for rid, wlc in (("r1", "c1"), ("r2", "c2"))]
        snapshot = {"radios": rows, "pending_writes": 0}
        self.assertEqual(committed_timestamps(previous, committed, snapshot), {"c1": 21, "c2": 22})
        for published, stored in (
            (previous, snapshot), ({"other": 21, "r2": 22}, snapshot),
            ({"r1": 12, "r2": 22}, snapshot), (committed, dict(snapshot, pending_writes=1)),
            (committed, dict(snapshot, radios=rows[:1])),
            (committed, dict(snapshot, radios=[rows[0], rows[0]])),
            (committed, dict(snapshot, radios=[rows[0], dict(rows[1], observed_at=24)])),
            (committed, dict(snapshot, radios=[rows[0], dict(rows[1], controller="c1")])),
        ):
            with self.subTest(published=published, stored=stored), self.assertRaises(ValueError):
                committed_timestamps(previous, published, stored)

    def test_radio_error_diagnostics_exclude_queries_messages_and_paths(self):
        from tools.browser_ingestion_validation import radio_error
        import sqlite3
        from contextlib import closing
        with closing(sqlite3.connect(":memory:")) as db:
            try:
                db.execute("SELECT * FROM private_table")
            except sqlite3.Error as exc:
                data = radio_error(503,exc)
        self.assertEqual(data,{"status":503,"type":"OperationalError","sqlite_errorcode":1})
        self.assertEqual(radio_error(403,None),{"status":403})
        self.assertEqual(radio_error(400,ValueError("private data")),{"status":400,"type":"ValueError"})
