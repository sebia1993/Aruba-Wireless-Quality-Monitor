"""Observed AOS 8 cause candidates never constitute field attestation."""
from dataclasses import replace
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
import tempfile
import unittest

from awqm.ap_detail_target import binding_from_physical_id
from awqm.cause_rules import evaluate_ap01, evaluate_rf01, evaluate_rf07
from awqm.live_neighbors import COMMAND, LiveNeighbors
from awqm.observed_defaults import neighbors, radios
from awqm.diagnostic_runtime import build_cause_input_provider
from awqm.worker import Reading
from test_incidents import observation, snap
from test_live_neighbors import B1, data, neighbor


class ObservedCausesTests(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        (root / "config").mkdir()
        self.manifest = root / "config/cause-input-validation.json"
        target = SimpleNamespace(id="w1", ip="192.0.2.1")
        self.cfg = SimpleNamespace(root=root, site="site", targets=(target,))
        self.radios = radios(self.cfg, None)
        r = observation(1360, i=45)
        self.radio = replace(r, ap_id=r.radio_id.rsplit(":", 1)[0])
        self.snapshot = snap(1360, tag=self.radios["w1"].tag)
        self.risk = dict(status="PERSISTENT", incident_first_at=1000, incident_id="incident",
                         observed_at=1360, radio_id=r.radio_id)

    def provider(self, **kwargs):
        return build_cause_input_provider(self.cfg, self.radios, observed_defaults=True, **kwargs)

    def resolve(self, provider, now=1360, **kwargs):
        return provider.resolve(self.radio, self.risk, snapshot=self.snapshot, now=now, **kwargs)

    def assert_observation(self, payload, candidate, code):
        self.assertIs(payload["field_validated"], False)
        self.assertTrue(payload["source"].startswith("aos8-observed-"))
        self.assertEqual(candidate["code"], code)
        self.assertEqual(candidate["source"], payload["source"])
        self.assertEqual(candidate["service_impact"], "unverified")

    def test_rf07_requires_complete_neighbor_evidence_and_an_aligned_window(self):
        provider = self.provider()
        missing = self.resolve(provider)["rf07"]
        self.assertIs(missing["field_validated"], False)
        self.assertIs(missing["aos8_observed"], False)
        self.assertEqual(evaluate_rf07(missing, self.risk)["withhold_reason"], "neighbor_evidence_unverified")
        scan = dict(radio_at=1360, observed_at=1360, context="session", rows=[], until=2000, truncated=False)
        views = {self.radio.radio_id: scan}
        scan["truncated"] = True
        truncated = self.resolve(provider, neighbor_views=views)["rf07"]
        self.assertEqual(evaluate_rf07(truncated, self.risk)["withhold_reason"], "neighbor_evidence_incomplete")
        scan["truncated"] = False
        single = self.resolve(self.provider(), neighbor_views=views)["rf07"]
        self.assertEqual(evaluate_rf07(single, self.risk)["code"], "UNKNOWN")

    def test_injected_overlap_cannot_turn_an_empty_scan_into_a_candidate(self):
        provider = self.provider(measurement_source=lambda *_: {"rf07": {"overlap_ratio": 1.0}})
        scan = dict(radio_at=1360, observed_at=1360, context="session", rows=[], until=2000, truncated=False)
        payload = self.resolve(provider, neighbor_views={self.radio.radio_id: scan})["rf07"]
        self.assertIsNone(payload["overlap_ratio"])
        self.assertEqual(evaluate_rf07(payload, self.risk)["code"], "UNKNOWN")

    def scan(self, collector, at, *, empty=False, discovery="active", age=0, connection="session-w2",
             epoch="w1:5GHz:AP:44+", source_connection="session-w1", primary=36):
        rs, snapshots, frames, quality = data(at)
        rs[0] = replace(rs[0], ap_id=rs[0].radio_id.rsplit(":", 1)[0], interference=45, epoch=epoch)
        rs[1] = replace(rs[1], channel=36, epoch="w2:5GHz:AP:36+")
        for idx, radio in enumerate(rs):
            slot = radio.controller
            snapshots[idx] = replace(snapshots[idx], field_tag=self.radios[slot].tag, field_until=at+900,
                                     field_connection=(connection if idx else source_connection))
            bss = frames[slot][1]
            frames[slot] = snapshots[idx], replace(bss, data=[dict(bss.data[0], channel=radio.channel)])
        index = collector.index(rs, snapshots, frames, at)
        row = dict(neighbor(at, discovery=discovery, raw="36+"), primary_channel=primary,
                   last_update_raw=datetime.fromtimestamp(at-age).strftime("%Y-%m-%d %H:%M:%S"))
        reading = Reading(COMMAND, "success", at, [] if empty else [row], generation=1, target=B1)
        collector.ingest(reading, "w1", snapshots[0], index, quality, at)
        views = collector.publish(rs, snapshots, quality, at)
        return rs[0], snapshots[0], views

    def test_observed_neighbor_pair_survives_the_poll_gap_without_extending_live_freshness(self):
        self.cfg.targets += (SimpleNamespace(id="w2", ip="192.0.2.2"),)
        self.radios = radios(self.cfg, None)
        first = 1700000000
        for invalid in (None, {"empty": True}, {"discovery": "passive"}, {"age": 31},
                        {"primary": 40}, {"connection": "old"}, {"source_connection": "old"},
                        {"epoch": "old:5GHz:AP:44+"}):
            with self.subTest(invalid=invalid):
                collector = LiveNeighbors(neighbors(self.cfg, self.radios))
                provider = self.provider(live_neighbors=collector)
                radio, snapshot, _ = self.scan(collector, first, **(invalid or {}))
                self.assertIsNone(collector.validated_rf07_window(radio, snapshot, first))
                self.assertFalse(collector.publish([], [], {}, first+181))
                now = first + 305
                radio, snapshot, views = self.scan(collector, now)
                risk = dict(self.risk, observed_at=now, incident_first_at=first-60)
                payload = provider.resolve(radio, risk, snapshot=snapshot, neighbor_views=views, now=now)["rf07"]
                result = evaluate_rf07(payload, risk)
                if invalid:
                    self.assertEqual(result["code"], "UNKNOWN")
                else:
                    self.assert_observation(payload, result, "RF07")
                    self.assertEqual(collector.validated_rf07_window(radio, snapshot, now), (first, now))
                    self.assertIsNone(collector.validated_rf07_window(radio, snapshot, now+181))
                radio, snapshot, _ = self.scan(collector, now+361)
                self.assertIsNone(collector.validated_rf07_window(radio, snapshot, now+361))

    def test_ap01_uses_bound_d03_deltas_and_rejects_counter_decrease(self):
        binding = binding_from_physical_id(self.radio.ap_id)
        obs = dict(ap_name=self.radio.ap_name, ap_binding=binding, requested_radio=0, connection="session",
                   radio_tag=self.snapshot.field_tag, approved_until=2000, received_at=1360,
                   previous_received_at=1300, previous_counters={"radio_resets": 2}, counters={"radio_resets": 4})
        frame = dict(controller="w1", connection="session", radio_tag=self.snapshot.field_tag,
                     d03={(self.radio.ap_name, binding, 0): obs})
        provider = self.provider()
        payload = self.resolve(provider, detail_frame=frame)["ap01"]
        self.assert_observation(payload, evaluate_ap01(payload, self.risk), "AP01")
        obs["counters"]["radio_resets"] = 1
        decrease = self.resolve(provider, detail_frame=frame)["ap01"]
        self.assertEqual(evaluate_ap01(decrease, self.risk)["withhold_reason"], "epoch_or_source_unverified")

    def test_rf01_stays_qualitative_and_requires_impacted_peers(self):
        peers = [dict(active=True, comparable=True, health_drop_pp=22) for _ in range(2)]
        cohort = dict(start=1300, end=1360, active_traffic=True, cohort_aligned=True,
                      cohort_reason="aligned", indirect_dominant_tx=True, cohort_overlap=1.0,
                      client_token="example", sent_prev=0, sent_curr=200, sent_delta=200,
                      indirect_frame_share=75, peers=peers)
        clients = SimpleNamespace(validated_cause_cohorts=lambda *_: [cohort])
        args = self.resolve(self.provider(live_clients=clients))["rf01"]
        result = evaluate_rf01(args["target"], args["peers"], self.risk)
        self.assert_observation(args["target"], result, "RF01")
        self.assertEqual(result["method"], "indirect")
        self.assertNotIn("airtime_percent", args["target"])
        self.assertEqual(evaluate_rf01(args["target"], [], self.risk)["withhold_reason"], "insufficient_peer_impact")

    def test_new_explicit_opt_out_retracts_and_cannot_hot_enable(self):
        provider = self.provider()
        self.assertIn("rf07", self.resolve(provider))
        self.manifest.write_text('{"version":1,"enabled":false}', encoding="utf8")
        revoked = self.resolve(provider, now=1361)["rf07"]
        self.assertIs(revoked["approval_valid"], False)
        self.assertIsNone(self.provider())
        self.manifest.unlink()
        self.assertEqual(self.resolve(provider, now=1362), {})
