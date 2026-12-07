import json
import tempfile
import unittest
from unittest.mock import patch

from awqm.aos8 import ControllerSnapshot
from awqm.incidents import Incidents
from awqm.model import Radio
from awqm.quality_ledger import QualityLedger
from awqm.storage import Store


class IncidentAsOfTests(unittest.TestCase):
    def setUp(self):
        root = tempfile.TemporaryDirectory()
        self.addCleanup(root.cleanup)
        self.store = Store(root.name, mode="diagnostic")
        self.quality = QualityLedger(self.store)
        self.now = 2000
        self.incidents = Incidents(self.store, clock=lambda: self.now)

    def observe(self, at, utilization=90, *, suffix="01", connection="session"):
        rid = "site:02:00:00:00:00:" + suffix
        radio = Radio(rid + ":0", rid, "AP-" + suffix, "wlc", "5GHz", 44, at,
                      utilization, 5, -94, source="aos8-cli-unvalidated")
        self.store.save(radio)
        snapshot = ControllerSnapshot("wlc", at, [], [], [], field_tag="grant",
                                      field_until=5000, field_connection=connection)
        return self.quality.evaluate([radio], [snapshot], at, {radio.radio_id: at})[radio.radio_id]["incident_id"]

    def test_future_closure_evidence_and_reviews_are_excluded(self):
        ident = self.observe(1000)
        self.observe(1060)
        self.observe(1120)
        self.now = 1130
        self.incidents.review(ident, 2, "req", "private-reviewer", "supported", "radio_evidence", "RF04")
        self.now = 1140
        self.incidents.review(ident, 1, "older", "private-reviewer", "inconclusive", "other_evidence", "RF04")
        for at in (1180, 1240, 1300):
            self.observe(at, 20)
        self.now = 2000
        self.assertEqual(self.incidents.list_as_of(999)["total"], 0)
        first = self.incidents.list_as_of(1070)["rows"][0]
        self.assertEqual((first["state"], first["revision"], first["last_at"]), ("DETECTED", 1, 1000))
        self.assertIsNone(first["persistent_at"])
        self.assertIsNone(first["ended_at"])
        self.assertIsNone(first["review"])
        when_persistent = self.incidents.list_as_of(1120, status="open")["rows"][0]
        self.assertEqual(when_persistent["evidence"]["risk_status"], "PERSISTENT")
        self.assertEqual(when_persistent["display_state"], "PERSISTENT")
        self.assertFalse(when_persistent["current_observation"])
        self.assertIsNone(when_persistent["review"])
        reviewed = self.incidents.list_as_of(1130)["rows"][0]
        self.assertTrue(reviewed["review_current"])
        self.assertEqual(reviewed["review"]["revision"], 2)
        historical_review = self.incidents.list_as_of(1140)["rows"][0]
        self.assertFalse(historical_review["review_current"])
        self.assertEqual(historical_review["review"]["revision"], 1)
        self.assertNotIn("private-reviewer", json.dumps(historical_review))
        self.assertNotIn("02:00:00", json.dumps(historical_review))
        self.assertEqual(self.incidents.list_as_of(1299, status="closed")["total"], 0)
        closed = self.incidents.list_as_of(1300, status="closed")["rows"][0]
        self.assertEqual((closed["ended_at"], closed["state"]), (1300, "RESOLVED"))
        self.assertEqual(self.incidents.list_as_of(1300, status="open")["total"], 0)

    def test_controller_scope_precedes_count_and_pagination(self):
        first = self.observe(1000)
        second = self.observe(1060, suffix="02")
        with self.store._db(self.store.root / "core.db") as db:
            db.execute("UPDATE rf_incidents SET controller=? WHERE incident_id=?", ("second", second))
        page = self.incidents.list_as_of(1060, size=1, controller="wlc")
        self.assertEqual(page["total"], 1)
        self.assertEqual(page["rows"][0]["incident_id"], first)
        self.assertEqual(self.incidents.list_as_of(1060, controller="absent")["total"], 0)
        self.assertEqual(self.incidents.list_as_of(1060)["total"], 2)

    def test_same_second_ties_and_backdated_revisions(self):
        ident = self.observe(1000)
        with self.store._db(self.store.root / "core.db") as db:
            for revision, at in ((2, 1010), (3, 1010), (4, 1020), (5, 1012)):
                data = json.dumps({"observed_at": 1000, "marker": revision})
                db.execute("INSERT INTO rf_incident_events VALUES(?,?,?,?,?)",
                           (ident, revision, at, "DETECTED", data))
            # Revision five carries revision four, which did not exist at 1015.
            db.execute("INSERT INTO rf_incident_reviews VALUES(?,?,?,?,?,?,?,?)",
                       ("backdated", ident, 5, "reviewer", 1015, "supported", "radio_evidence", "RF04"))
        for at, expected in ((1009, 1), (1010, 3), (1015, 3), (1020, 5)):
            row = self.incidents.list_as_of(at)["rows"][0]
            self.assertEqual(row["revision"], expected)
            self.assertIsNone(row["review"])
            if expected > 1:
                self.assertEqual(row["evidence"]["marker"], expected)
        with self.store._db(self.store.root / "core.db") as db:
            db.execute("DELETE FROM rf_incident_events WHERE incident_id=? AND revision=3", (ident,))
        self.assertEqual(self.incidents.list_as_of(1020)["rows"][0]["revision"], 2)

    def test_context_loss_bounds_pagination_and_missing_events(self):
        initial = self.observe(1000)
        self.observe(1060, connection="new")
        self.observe(1060, suffix="02")
        self.assertEqual(self.incidents.list_as_of(1059, status="closed")["total"], 0)
        old = self.incidents.list_as_of(1060, status="closed")["rows"][0]
        self.assertEqual((old["incident_id"], old["state"], old["ended_at"]), (initial, "CONTEXT_LOST", 1060))
        pages = [self.incidents.list_as_of(1060, page=p, size=1) for p in (1, 2, 3, 4)]
        self.assertTrue(all(p["total"] == 3 and p["as_of"] == 1060 for p in pages))
        ids = [p["rows"][0]["incident_id"] for p in pages[:3]]
        self.assertEqual(ids, sorted(set(ids)))
        self.assertFalse(pages[3]["rows"])
        with self.store._db(self.store.root / "core.db") as db:
            db.execute("DELETE FROM rf_incident_events WHERE incident_id=?", (initial,))
        self.assertEqual(self.incidents.list_as_of(1060, status="closed")["total"], 0)

    def test_inclusive_time_window_and_invalid_parameters(self):
        self.now = 400 * 86400
        earliest = self.now - 365 * 86400
        self.assertEqual(self.incidents.list_as_of(earliest)["as_of"], earliest)
        self.assertEqual(self.incidents.list_as_of(self.now)["as_of"], self.now)
        for bad in (-1, self.now + 1, earliest - 1, True, 1.0):
            with self.assertRaises(ValueError):
                self.incidents.list_as_of(bad)
        for invalid in (dict(page=0), dict(page=True), dict(size=False), dict(size=101), dict(status="invented")):
            with self.assertRaises(ValueError):
                self.incidents.list_as_of(self.now, **invalid)

    def test_independent_reader_sees_only_committed_events_and_enforces_budget(self):
        ident = self.observe(1000)
        with self.store.lock, self.store._db(self.store.root / "core.db") as writer:
            writer.executemany("INSERT INTO rf_incident_events VALUES(?,?,?,?,?)",
                               ((ident, rev, 1000 + rev, "DETECTED", "{}") for rev in range(2, 201)))
            self.assertEqual(self.incidents.list_as_of(2000)["rows"][0]["revision"], 1)
        self.assertEqual(self.incidents.list_as_of(2000)["rows"][0]["revision"], 200)
        with patch("awqm.incidents.SNAPSHOT_QUERY_SECONDS", 0):
            with self.assertRaisesRegex(RuntimeError, "query budget"):
                self.incidents.list_as_of(2000, size=1)
        self.assertEqual(self.incidents.list_as_of(2000)["total"], 1)
