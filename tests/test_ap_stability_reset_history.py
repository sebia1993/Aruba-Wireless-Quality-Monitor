"""History reset partitions checked against the real AP Stability store."""
from contextlib import closing, contextmanager
import json
import sqlite3
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from awqm.storage import Store
from awqm import data_reset_history as reset
from awqm.ap_stability_api import mutate
from awqm.uninstall_scope import ScopeUnsafe


class APStabilityResetHistory(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.store = Store(Path(temp.name) / "data")
        self.addCleanup(self.store.close)
        self.stability = self.store.stability

    @contextmanager
    def offline(self):
        with closing(sqlite3.connect(self.store.root / "core.db")) as db, db:
            db.execute("PRAGMA foreign_keys=ON")
            db.execute("BEGIN IMMEDIATE")
            from awqm.ap_stability_store import Transaction
            yield Transaction(db)

    def seed(self):
        self.stability.configure({"enabled": True}, version=0, now=100,
                                 actor="operator", reason="watch enabled", request_id="config")
        with self.stability.write() as tx:
            for name in ("identity", "watermarks", "coverage", "observations", "evidence", "peers"):
                tx.put(name, name, {"at": 125, "uid": "fixture", "sample": "old"})
            tx.put("events", "automatic", {"at": 120, "uid": "fixture", "kind": "STATE_DOWN"})
            tx.put("events", "action", {"at": 125, "uid": "fixture", "incident": "case",
                       "kind": "INSPECTION", "actor": "operator", "reason": "checked", "raw": "old"})
            tx.put("inspections", "check", {"at": 125, "uid": "fixture", "incident": "case",
                       "state": "done", "actor": "operator", "note": "keep this", "linked": ["case"]})
            tx.put("inspections", "automatic", {"at": 125, "uid": "fixture", "state": "open",
                                                "actor": "", "note": "", "reason": ""})
            tx.put("incidents", "case", {"at": 125, "uid": "fixture", "kind": "COMMON_INFRA_OUTAGE",
                       "actor": "operator", "reason": "confirmed manually", "sources": {"old": "raw"}})
            tx.put("maintenance", "window", {"at": 125, "uid": "fixture", "end": 200,
                                            "actor": "operator", "reason": "approved window"})
            tx.put("jobs", "operator", {"at": 125, "uid": "fixture", "mode": "manual", "state": "complete",
                                       "actor": "operator", "results": [{"ref": "old raw"}]})
            tx.put("jobs", "system", {"at": 125, "uid": "fixture", "mode": "auto", "state": "failed"})
            tx.put("notifications", "old", {"at": 125, "uid": "fixture", "state": "pending"})
            tx.put("retention_runs", "past", {"at": 125, "state": "completed"})
            from hashlib import sha256
            key = "http-" + sha256(b"operator\0old_fixture_req_1234").hexdigest()[:32]
            tx.put("receipts", key, {"at": 125, "uid": "fixture", "digest": "request-digest",
                                     "result": {"summary": "old evidence"}})
            tx.put("receipts", "crash:synthetic", {"at": 125, "uid": "fixture", "crash": True})

    def test_preserves_operator_history_without_active_observations_or_old_replays(self):
        self.seed()
        with self.offline() as tx:
            reset.clear_ap_stability_history(tx.db)
            reset.clear_ap_stability_history(tx.db)
        with self.stability.read() as tx:
            for name in ("identity", "watermarks", "coverage", "observations", "events", "incidents",
                         "inspections", "evidence", "notifications", "jobs", "peers"):
                self.assertEqual(tx.rows(name), [], name)
            self.assertEqual(tx.settings()["version"], 1)
            self.assertEqual(tx.get("maintenance", "window")["end"], 200)
            self.assertEqual(tx.rows("audit")[0]["reason"], "watch enabled")
            self.assertEqual(tx.get("retention_runs", "past")["state"], "completed")
            self.assertEqual(len(tx.rows("receipts")), 1)
            archive = {(kind, key): json.loads(payload) for kind, key, payload in tx.db.execute(
                "SELECT kind, ident, payload FROM reset_ap_stability_archive")}
            self.assertEqual(len(archive), 5)
            self.assertEqual(archive["inspections", "check"]["note"], "keep this")
            self.assertEqual(archive["incidents", "case"]["reason"], "confirmed manually")
            self.assertNotIn("sources", archive["incidents", "case"])
            self.assertNotIn("results", archive["jobs", "operator"])
            self.assertNotIn("raw", archive["events", "action"])
        with self.assertRaisesRegex(RuntimeError, "history reset"):
            mutate(self.stability, {"action": "diagnose", "reason": "old",
                                   "request_id": "old_fixture_req_1234"},
                   admin=True, actor="operator", now=140)

    def test_unknown_receipt_or_active_job_blocks_without_mutations(self):
        self.seed()
        with self.offline() as tx:
            tx.put("jobs", "operator", dict(tx.get("jobs", "operator"), state="held"))
            with self.assertRaises(ScopeUnsafe):
                reset.clear_ap_stability_history(tx.db)
            self.assertTrue(tx.rows("events"))
            tx.put("jobs", "operator", dict(tx.get("jobs", "operator"), state="cancelled"))
            tx.put("receipts", "unknown", {"at": 126})
            with self.assertRaises(ScopeUnsafe):
                reset.clear_ap_stability_history(tx.db)
            self.assertTrue(tx.rows("events"))

    def test_trigger_rejected_and_caller_can_roll_back(self):
        self.seed()
        with self.offline() as tx:
            tx.db.execute("CREATE TEMP TRIGGER unsafe AFTER DELETE ON main.ap_stability_events "
                          "BEGIN DELETE FROM ap_stability_maintenance; END")
            with self.assertRaises(ScopeUnsafe):
                reset.clear_ap_stability_history(tx.db)
            self.assertTrue(tx.rows("maintenance"))
            tx.db.execute("DROP TRIGGER temp.unsafe")
            reset.clear_ap_stability_history(tx.db)
            self.assertFalse(tx.rows("events"))
            tx.db.rollback()
        with self.stability.read() as tx:
            self.assertEqual(len(tx.rows("events")), 2)
            self.assertIsNone(tx.db.execute("SELECT 1 FROM sqlite_schema "
                "WHERE name='reset_ap_stability_archive'").fetchone())

    def test_uninitialized_ledger_is_not_created_by_reset(self):
        with self.offline() as tx:
            reset.clear_ap_stability_history(tx.db)
            self.assertIsNone(tx.db.execute("SELECT 1 FROM sqlite_schema "
                "WHERE name GLOB '*ap_stability*'").fetchone())
