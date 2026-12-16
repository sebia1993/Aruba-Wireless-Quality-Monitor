"""RF index and the policy ledger must describe the same half-open window."""
import json
import tempfile
import unittest
from types import SimpleNamespace
from urllib.parse import urlsplit

from awqm.diagnostic_view import DiagnosticView
from awqm.incidents import Incidents
from awqm.model import Radio
from awqm.operations_queries import read_query
from awqm.storage import Store


class RFWindowTests(unittest.TestCase):
    def setUp(self):
        folder = self.enterContext(tempfile.TemporaryDirectory())
        self.store = Store(folder, mode="diagnostic")
        self.addCleanup(self.store.close)
        self.now = 2000
        self.ledger = Incidents(self.store, lambda: self.now)
        self.view = DiagnosticView(self.store, lambda: 2000, incidents=self.ledger)

    def observe(self, at, state="DETECTED", ap=1, controller="WLC-1", context="epoch"):
        pid = f"site:02:00:00:00:00:{ap:02x}"
        radio = Radio(pid+":0", pid, f"AP-{ap}", controller, "5GHz", 44, at,
                      20 if state == "RESOLVED" else 90, 5, -94)
        with self.ledger.transaction() as db:
            return self.ledger.observe(db, radio, context, SimpleNamespace(status=state), 50)

    def review(self, ident, at, revision, verdict="supported"):
        self.now = at
        self.ledger.review(ident, revision, str(at), "private-reviewer", verdict, "radio_evidence", "RF04")
        self.now = 2000

    def read(self, end, *, start=1000, current=False, ledger=False, page=1, size=25):
        path = ("/api/incidents?status=" + ("open" if current else "all") if ledger else
                "/api/incidents/cases?kind=rf&section=" + ("current" if current else "history"))
        path += f"&start={start}&end={end}&controller=WLC-1&page={page}&size={size}"
        status, data = read_query(urlsplit(path), self.view, None,
                                  rf_context={"registered_controllers": ("WLC-1", "WLC-2")})
        self.assertEqual(status, 200)
        self.assertNotIn("reason", data)
        self.assertTrue(data.get("complete", True))
        self.assertNotIn("private-reviewer", json.dumps(data))
        self.assertNotIn("02:00:", json.dumps(data))
        return data

    def test_update_and_closure_do_not_erase_or_rewrite_earlier_history(self):
        ident = self.observe(1000)
        self.observe(1060)
        self.observe(1120, "PERSISTENT")
        self.review(ident, 1130, 2)
        self.observe(1180, "RESOLVED")
        for end, state, rev, updated, suspected, ended in (
            (1120, "DETECTED", 1, 1000, 0, None),
            (1180, "PERSISTENT", 2, 1120, 1, None),
            (1181, "RESOLVED", 3, 1180, 1, 1180),
        ):
            with self.subTest(end=end):
                page = self.read(end)
                self.assertEqual((page["total"], page["counts"]["rf"], page["suspected"]), (1, 1, suspected))
                record = page["rows"][0]
                self.assertEqual((record["id"], record["state"], record.get("evidence_rev"),
                                  record["updated"], record["ended"]), (ident, state, rev, updated, ended))
                self.assertEqual(self.read(end, current=True)["total"], int(ended is None))
                self.assertEqual(self.read(end, ledger=True, current=True)["total"], int(ended is None))
                old = self.read(end, ledger=True)["rows"][0]
                self.assertEqual((old["state"], old["revision"], old["ended_at"]), (state, rev, ended))
                self.assertLess(old["evidence"]["observed_at"], end)
                self.assertEqual(record["review_current"], old["review_current"])
                self.assertEqual(bool(record["review"]), end > 1130)
        self.assertEqual(self.ledger.detail(ident)["state"], "RESOLVED")

    def test_overlap_boundaries_controller_filter_and_page_order_match_ledger(self):
        prior = self.observe(900)
        self.observe(1200, "RESOLVED")
        at_start = self.observe(1000, ap=2)
        self.observe(1201, "PERSISTENT", ap=2)
        self.observe(1100, ap=3)  # Exactly at the exclusive upper boundary.
        self.observe(1090, ap=4, controller="WLC-2")
        self.observe(800, ap=5)
        self.observe(999, "RESOLVED", ap=5)
        for n, expected in enumerate(([at_start], [prior], []), 1):
            for ledger in (False, True):
                with self.subTest(page=n, ledger=ledger):
                    result = self.read(1100, ledger=ledger, page=n, size=1)
                    self.assertEqual(result["total"], 2)
                    self.assertEqual([r["incident_id" if ledger else "id"] for r in result["rows"]], expected)
        self.assertEqual(self.read(1201, start=1200)["total"], 2)  # Includes a closure at start.

    def test_context_loss_uses_its_own_event_time_in_both_tables(self):
        first = self.observe(900)
        self.observe(1050, context="next")
        for ledger in (False, True):
            before = self.read(1050, ledger=ledger)["rows"]
            self.assertEqual([r["state"] for r in before], ["DETECTED"])
            rows = self.read(1051, start=1050, ledger=ledger)["rows"]
            self.assertEqual(len(rows), 2)
            lost = next(r for r in rows if r.get("incident_id", r.get("id")) == first)
            self.assertEqual(lost["state"], "CONTEXT_LOST")

    def test_review_tracks_exact_revision_and_never_confirms_service_impact(self):
        ident = self.observe(1000)
        self.review(ident, 1010, 1)
        self.observe(1120, "PERSISTENT")
        self.review(ident, 1160, 2, "inconclusive")
        self.review(ident, 1170, 1)
        for end, revision, reviewed, current, action in (
            (1010, 1, None, False, None),
            (1011, 1, 1, True, "supported"),
            (1160, 2, 1, False, None),
            (1161, 2, 2, True, "inconclusive"),
            (1171, 2, 1, False, None),
        ):
            with self.subTest(end=end):
                result = self.read(end, current=True)
                self.assertEqual((result["total"], result["rf_confirmed"], result["confirmed"]), (1, 0, 0))
                record = result["rows"][0]
                self.assertEqual(record["action"], action)
                self.assertEqual(record.get("evidence_rev"), revision)
                self.assertIs(record["review_current"], current)
                self.assertEqual((record["review"] or {}).get("revision"), reviewed)
                old = self.read(end, ledger=True)["rows"][0]
                self.assertEqual(old["review_current"], current)
                self.assertEqual((old["review"] or {}).get("revision"), reviewed)
        self.assertEqual(len(self.ledger.detail(ident)["reviews"]), 3)

    def test_missing_history_reports_unknown_without_leaking_latest_evidence(self):
        ident = self.observe(1000)
        self.observe(1120, "PERSISTENT")
        with self.ledger.transaction() as db:
            db.execute("DELETE FROM rf_incident_events WHERE incident_id=? AND revision=1", (ident,))
        for ledger in (False, True):
            result = self.read(1100, ledger=ledger)
            self.assertEqual(result["total"], 1)
            record = result["rows"][0]
            self.assertTrue(record["history_unavailable"])
            self.assertEqual(record["state"], "UNCONFIRMED")
            self.assertIsNone(record["review"])
            self.assertNotIn("PERSISTENT", json.dumps(record))
            self.assertLess(record["last_at" if ledger else "updated"], 1100)

    def test_backdated_revision_cannot_carry_a_future_predecessor_or_review(self):
        ident = self.observe(1000)
        self.review(ident, 1010, 1)
        with self.ledger.transaction() as db:
            # A late supplement precedes a backdated sample in revision order.
            for revision, at, state in ((2, 1100, "DETECTED"), (3, 1060, "PERSISTENT")):
                db.execute("INSERT INTO rf_incident_events VALUES(?,?,?,?,?)",
                           (ident, revision, at, state, '{"candidates":[],"marker":"late"}'))
            db.execute("""UPDATE rf_incidents SET last_at=1060,persistent_at=1060,
                          state='PERSISTENT',evidence_rev=3 WHERE incident_id=?""", (ident,))
            db.execute("INSERT INTO rf_incident_reviews VALUES(?,?,?,?,?,?,?,?)",
                       ("early", ident, 3, "reviewer", 1061, "inconclusive", "radio_evidence", "RF04"))
        for ledger in (False, True):
            data = self.read(1100, ledger=ledger)
            record = data["rows"][0]
            self.assertEqual(record["state"], "DETECTED")
            self.assertFalse(record.get("persistent_at") or record.get("suspected"))
            self.assertEqual(record["review"]["revision"], 1)
            self.assertTrue(record["review_current"])
            self.assertNotIn("late", json.dumps(record.get("evidence", {})))
            after = self.read(1101, ledger=ledger)["rows"][0]
            self.assertEqual(after["state"], "PERSISTENT")
            self.assertEqual(after["review"]["revision"], 1)
            self.assertFalse(after["review_current"])

    def test_blocked_backdated_closure_does_not_filter_or_reorder_the_open_page(self):
        ident = self.observe(1000)
        pid = "site:02:00:00:00:00:01"
        radio = Radio(pid+":0", pid, "AP-1", "WLC-1", "5GHz", 44, 1000, 90, 5, -94)
        quality = dict(incident_id=ident, status="DETECTED", observed_at=1000, score=50)
        self.assertTrue(self.ledger.record_normalized_candidates(radio, quality, "epoch", 1100, {"rf01":{}}))
        self.observe(1060, "RESOLVED")
        second = self.observe(1040, ap=2)
        for ledger in (False, True):
            with self.subTest(ledger=ledger):
                first = self.read(1100, ledger=ledger, size=1, current=True)
                self.assertEqual(first["total"], 2)
                key = "incident_id" if ledger else "id"
                self.assertEqual(first["rows"][0][key], second)
                item = self.read(1100, ledger=ledger, page=2, size=1, current=True)["rows"][0]
                self.assertEqual(item[key], ident)
                self.assertEqual(item["state"], "DETECTED")
                self.assertIsNone(item["ended_at" if ledger else "ended"])
                self.assertEqual(item["last_at" if ledger else "updated"], 1000)
                self.assertEqual(self.read(1101, current=True, ledger=ledger)["total"], 1)
        self.assertEqual(self.ledger.list(start=1000, end=1100, status="closed")["total"], 0)
        self.assertEqual(self.ledger.list(start=1000, end=1101, status="closed")["total"], 1)
