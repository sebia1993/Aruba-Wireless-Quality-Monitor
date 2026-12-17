import unittest

from awqm.ap_client_count_evidence import Receipt, scoped_client_evidence
import test_ap_client_surge as surge_tests

MAC = surge_tests.MAC


class APClientCountEvidenceTests(unittest.TestCase):
    def setUp(self):
        self.fixture = surge_tests.APClientSurgeSourceTests()
        self.owner = ("WLC-1", self.fixture.host, "session-1", 1)
        self.radio_rows = ((1, "5GHz", 2),)

    def evidence(self, *, n=2, claimed=None, transform=None, radio_rows=None, owner=None, round_id="batch-2", radio_at=701):
        sources = self.fixture.fixtures(n, 700, claimed=claimed)
        packets = tuple(Receipt(self.owner, "inventory" if i == 0 else "batch-2", source)
                        for i, source in enumerate(sources))
        if transform is not None:
            packets = transform(packets)
        return scoped_client_evidence(*packets, owner=owner or self.owner, radio_round=round_id,
                                      now=702, physical_ap=MAC, radio_at=radio_at,
                                      radios=self.radio_rows if radio_rows is None else radio_rows)

    def test_counts_only_prove_a_match_or_explicit_mismatch(self):
        self.assertEqual(self.evidence(), {"state": "confirmed", "expected_radios": 1, "total_clients": 2})
        self.assertEqual(self.evidence(n=3), {"state": "unavailable", "expected_radios": 1, "total_clients": None})
        self.assertEqual(self.evidence(n=3, claimed=2),
                         {"state": "mismatch", "expected_radios": 1, "total_clients": None})
        self.assertEqual(self.evidence(n=0, radio_rows=((1, "5GHz", 0),)),
                         {"state": "confirmed", "expected_radios": 1, "total_clients": 0})

    def test_conflict_and_stale_or_unbound_proof_cannot_confirm(self):
        def change(index, **fields):
            return lambda packets: tuple(p._replace(**fields) if i == index else p for i, p in enumerate(packets))

        wrong_round = self.evidence(round_id="other")
        wrong_generation = self.evidence(transform=change(2, owner=(*self.owner[:3], 2)))
        wrong_inventory = self.evidence(transform=change(0, owner=("WLC-2", *self.owner[1:])))
        for result in (wrong_round, wrong_generation, wrong_inventory, self.evidence(radio_rows=((2, "5GHz", 2),)),
                       self.evidence(radio_at=500), self.evidence(radio_at=703)):
            self.assertEqual(result["state"], "unavailable")
            self.assertIsNone(result["total_clients"])

        def ambiguous(packets):
            inv, active, assoc = packets
            rows = [*assoc.source.rows, dict(assoc.source.rows[0], ssid="different")]
            return inv, active, assoc._replace(source=self.fixture.source("association", rows, 700))
        self.assertEqual(self.evidence(transform=ambiguous)["state"], "unavailable")

    def test_duplicate_identical_association_is_counted_once(self):
        def repeated(packets):
            inv, active, assoc = packets
            rows = [*assoc.source.rows, dict(assoc.source.rows[0])]
            return inv, active, assoc._replace(source=self.fixture.source("association", rows, 700))
        self.assertEqual(self.evidence(transform=repeated),
                         {"state": "confirmed", "expected_radios": 1, "total_clients": 2})

    def test_active_fallback_is_not_a_current_summary_count_after_storage(self):
        from tempfile import TemporaryDirectory
        from awqm.aos8 import ControllerSnapshot, active_details, inventory, merge_radios, radio_summary
        from awqm.diagnostic_view import DiagnosticView
        from awqm.observations_view import summarize_aps
        from awqm.storage import Store
        from test_aos8 import sample

        inv, active, summary, _ = sample()
        observed = radio_summary(summary)
        observed[0]["clients_reported"] = False
        observed[1].update(clients=5, clients_reported=True)
        snapshot = ControllerSnapshot("WLC-1", 2000, inventory(inv), active_details(active),
                                      observed, None, anchor_at=1980, inventory_at=1970)
        rows, unresolved = merge_radios([snapshot])
        self.assertFalse(unresolved)
        self.assertEqual(len(rows), 2)
        self.assertIsNotNone(rows[0].clients)  # legacy individual Radio read is preserved
        with TemporaryDirectory() as root, Store(root, mode="diagnostic") as store:
            store.save_batch(rows)
            view = DiagnosticView(store, lambda: 2000)
            view.publish({}, [(r.radio_id, r.observed_at) for r in rows])
            reading = summarize_aps(view, source="service")["rows"][0]["operator_reading"]
        self.assertIsNone(reading["total_clients"])
        self.assertEqual(reading["partial_clients"], 5)
        self.assertEqual(reading["client_total"]["state"], "partial")
        self.assertIsNone(reading["client_total"]["expected_radios"])
        self.assertEqual(len(reading["band_readings"]), 2)
        self.assertNotIn("client_reference", reading)

    def test_negative_provenance_survives_atomic_recovery_without_changing_payload_shape(self):
        import json
        import sqlite3
        from contextlib import closing
        from dataclasses import replace
        from pathlib import Path
        from tempfile import TemporaryDirectory
        from unittest.mock import patch

        from awqm.model import Radio
        from awqm.storage import Store

        row = Radio("fixture:02:00:00:00:00:01:0", "fixture:02:00:00:00:00:01",
                    "LAB", "WLC-1", "5GHz", 36, 2000, 35, 4, -96, 12,
                    source="aos8-cli-unvalidated", client_count_basis="active_fallback")
        with TemporaryDirectory() as root:
            with Store(root, mode="diagnostic") as store:
                with patch.object(store, "recover", side_effect=RuntimeError("simulated interruption")):
                    with self.assertRaisesRegex(RuntimeError, "simulated interruption"):
                        store.save(row)
            with closing(sqlite3.connect(Path(root) / "core.db")) as db:
                pending = json.loads(db.execute("SELECT payload FROM pending").fetchone()[0])
                self.assertNotIn("client_count_basis", pending)
            with Store(root, mode="diagnostic") as store:
                recovered = store.snapshot()["radios"][0]
                self.assertEqual((recovered["clients"], recovered["utilization"]), (12, 35))
                self.assertEqual(recovered["client_count_basis"], "active_fallback")
                # Same Radio id and timestamp without matching bytes cannot
                # reuse the sidecar and also cannot turn into a verified total.
                with closing(sqlite3.connect(Path(root) / "core.db")) as db, db:
                    db.execute("UPDATE radio_client_provenance_v1 SET payload_hash='not-this-observation'")
                self.assertEqual(store.snapshot()["radios"][0]["client_count_basis"], "provenance_unavailable")
                later = replace(row, observed_at=2001, clients=5, client_count_basis="radio_summary")
                store.save(later)
                self.assertEqual(store.snapshot()["radios"][0]["clients"], 5)
                self.assertIsNone(store.snapshot()["radios"][0]["client_count_basis"])
            with closing(sqlite3.connect(Path(root) / "core.db")) as db:
                payload = json.loads(db.execute("SELECT payload FROM latest").fetchone()[0])
                self.assertNotIn("client_count_basis", payload)
                self.assertEqual(db.execute("SELECT count(*) FROM radio_client_provenance_v1").fetchone()[0], 0)
