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


class QualityListFallbackRegression(unittest.TestCase):
    def publication(self, values=(12,4), n=16, proof=True, *, conflict=False):
        from tempfile import TemporaryDirectory
        from awqm.aos8 import ControllerSnapshot, active_details, inventory, merge_radios, radio_summary
        from awqm.diagnostic_view import DiagnosticView
        from awqm.storage import Store
        from test_aos8 import sample

        raw_inv,raw_active,raw_radio,_ = sample()
        inv,active,rf = inventory(raw_inv),active_details(raw_active),radio_summary(raw_radio)
        for row,count in zip(active[0]["radios"],values,strict=True):
            row["clients"] = count
        owner = ("WLC-1","192.0.2.1","synthetic-live",1)
        snapshot = ControllerSnapshot(owner[0],2000,inv,active,rf,None,anchor_at=1998,inventory_at=1970)
        rows,unresolved = merge_radios([snapshot])
        self.assertEqual(unresolved,[])
        self.assertEqual(sorted(r.clients for r in rows),sorted(values))
        self.assertTrue(all(r.client_count_basis=="active_fallback" for r in rows))
        clients = [{"client_mac":f"02:01:02:03:04:{i:02x}","ap_name":active[0]["name"],
                    "bssid":"02:00:00:00:00:11","ssid":"fixture","active":True} for i in range(n)]
        fixture = surge_tests.APClientSurgeSourceTests()
        bound = [Receipt(owner,"inventory" if i==0 else "round",
                         fixture.source(kind,data,ts)) for i,(kind,data,ts) in enumerate((
              ("database_long",inv,1970),("active_details",active,1998),("association",clients,2001)))]
        evidence = scoped_client_evidence(*bound,owner=owner,radio_round="round",radio_at=2000,now=2002,
                    physical_ap=inv[0]["mac"],radios=tuple((r["radio_id"],r["band"],r["clients"])
                                                          for r in active[0]["radios"]))
        root = self.enterContext(TemporaryDirectory())
        store = self.enterContext(Store(root,mode="diagnostic"))
        store.save_batch(rows)
        ids = [r.radio_id for r in rows]
        hashes = store.snapshot(radio_hashes_for=ids)["radio_hashes"]
        published = (("association_conflict", 2, None, 2000) if conflict else
                     (evidence["state"], evidence["expected_radios"], evidence["total_clients"], 2000))
        envelope = {rows[0].ap_id:(owner[0],published,tuple((rid, hashes[rid]) for rid in ids))}
        view = DiagnosticView(store,lambda:2002)
        kwargs = {"desktop_ap_clients":envelope} if proof else {}
        view.publish({},[(rid,2000) for rid in ids],**kwargs)
        return view,evidence

    def test_01_exact_bound_association_recovers_active_12_plus_4_in_list_and_detail(self):
        from awqm.observations_view import ap_detail,summarize_aps
        view,evidence = self.publication()
        self.assertEqual(evidence,{"state":"confirmed","expected_radios":2,"total_clients":16})
        [listing] = summarize_aps(view,source="desktop",band="5GHz")["rows"]
        reading = listing["operator_reading"]
        self.assertEqual(reading["total_clients"],16)
        self.assertEqual(reading["concurrent_clients"],12)
        self.assertEqual(reading["clients_by_band"],{"5GHz":12,"2.4GHz":4})
        detail = ap_detail(view,listing["id"],source="desktop",role="admin")
        self.assertEqual(detail["operator_reading"]["total_clients"],16)

    def test_direct_radio_report_sums_12_and_4_without_claiming_association_proof(self):
        from tempfile import TemporaryDirectory
        from awqm.aos8 import ControllerSnapshot, active_details, inventory, merge_radios, radio_summary
        from awqm.diagnostic_view import DiagnosticView
        from awqm.observations_view import summarize_aps
        from awqm.storage import Store
        from test_aos8 import sample

        inv, active, summary, _ = sample()
        observed = radio_summary(summary)
        for row in observed:
            row.update(clients=12 if row["band"]=="5GHz" else 4,clients_reported=True)
        snapshot = ControllerSnapshot("WLC-1", 2000, inventory(inv), active_details(active),
                                      observed, None, anchor_at=1980, inventory_at=1970)
        rows, unresolved = merge_radios([snapshot])
        self.assertEqual(unresolved,[])
        with TemporaryDirectory() as root, Store(root, mode="diagnostic") as store:
            store.save_batch(rows)
            view = DiagnosticView(store, lambda: 2000)
            view.publish({}, [(r.radio_id,r.observed_at) for r in rows])
            for source in ("desktop","service"):
                [ap] = summarize_aps(view,source=source,band="5GHz")["rows"]
                reading = ap["operator_reading"]
                self.assertEqual(reading["total_clients"],16)
                self.assertEqual(reading["concurrent_clients"],12)
                self.assertEqual(reading["client_total"]["state"],"radio_sum")
                self.assertEqual(reading["clients_by_band"],{"5GHz":12,"2.4GHz":4})

    def test_incident_ap_summary_uses_same_sanitized_count_as_current_ap_list(self):
        from awqm.observations_view import ap_detail,summarize_aps
        view,_ = self.publication()
        [listing] = summarize_aps(view,source="desktop")["rows"]
        summary = ap_detail(view,listing["id"],source="desktop",role="admin",summary_only=True)
        self.assertEqual(summary["operator_reading"]["total_clients"],16)
        self.assertEqual(summary["operator_reading"]["client_total"],
                         listing["operator_reading"]["client_total"])
        self.assertNotIn("02:01:02:03:04",repr(summary))
        with view.lock:
            view.meta["paused"] = True
        paused = ap_detail(view,listing["id"],source="desktop",role="admin",summary_only=True)
        self.assertIsNone(paused["operator_reading"]["total_clients"])

    def test_conflicting_associations_withhold_all_three_current_ap_totals(self):
        from awqm.observations_view import ap_detail, summarize_aps
        view, _ = self.publication(conflict=True)
        [listing] = summarize_aps(view, source="desktop", band="5GHz")["rows"]
        projections = [listing, ap_detail(view, listing["id"], source="desktop", role="admin"),
                       ap_detail(view, listing["id"], source="desktop", role="admin", summary_only=True)]
        for projection in projections:
            reading = projection["operator_reading"]
            self.assertIsNone(reading["total_clients"])
            self.assertEqual(reading["client_total"]["state"], "withheld")
            self.assertEqual(reading["client_total"]["reason"], "association_conflict")
            self.assertEqual(reading["clients_by_band"], {})
            self.assertNotIn("02:01:02:03:04", repr(projection))

    def test_confirmed_zero_and_unproven_fallback_are_not_the_same(self):
        from awqm.observations_view import summarize_aps
        view,proof = self.publication(values=(0,0),n=0)
        self.assertEqual(proof["state"],"confirmed")
        [zero] = summarize_aps(view,source="desktop")["rows"]
        self.assertEqual(zero["operator_reading"]["total_clients"],0)
        view,_ = self.publication(proof=False)
        [unproven] = summarize_aps(view,source="desktop")["rows"]
        self.assertIsNone(unproven["operator_reading"]["total_clients"])

    def test_confirmed_association_disagreement_is_withheld_not_treated_as_missing(self):
        from awqm.observations_view import summarize_aps
        view,evidence = self.publication(n=15)
        self.assertEqual(evidence["state"],"mismatch")
        [listing] = summarize_aps(view,source="desktop")["rows"]
        reading = listing["operator_reading"]
        self.assertIsNone(reading["total_clients"])
        self.assertEqual(reading["client_total"]["reason"],"association_mismatch")
