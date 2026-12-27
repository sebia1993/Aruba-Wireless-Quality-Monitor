"""Parameter-only analysis against synthetic registered controllers and live collectors."""
from dataclasses import replace
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest

from awqm.ap_detail_target import binding_from_physical_id
from awqm import cause_attestation
from awqm.cause_provider import AttestedCauseInputProvider
from awqm.cause_rules import evaluate_ap02, evaluate_rf02, evaluate_rf08
from awqm.observed_defaults import radios
from test_incidents import observation, snap


class AnalysisSettingsTests(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        (root / "config").mkdir()
        self.settings = root / "config/analysis-settings.json"
        self.cfg = SimpleNamespace(root=root, site="site", targets=(
            SimpleNamespace(id="w1", ip="192.0.2.1"), SimpleNamespace(id="w2", ip="192.0.2.2")))
        self.radios = radios(self.cfg, None)
        r = observation(1360)
        self.r = replace(r, ap_id=r.radio_id.rsplit(":", 1)[0])
        self.s = snap(1360, tag=self.radios["w1"].tag)
        self.risk = dict(status="PERSISTENT", incident_first_at=1000, incident_id="incident",
                         observed_at=1360, radio_id=r.radio_id)
        self.binding = binding_from_physical_id(self.r.ap_id)
        self.mapping = dict(ap_name=self.r.ap_name, wired_mac="02:00:00:00:00:01",
                            ports=[0], expected_speed_mbps=1000)
        self.options = dict(rf02=dict(low_rate_mbps=12),
                            rf08=dict(mgmt_counter="tx_mgmt_frames", excessive_frames_per_second=50),
                            ap02=dict(uplink_ports=[self.mapping]))

    def policies(self):
        return cause_attestation.observed_cause_policies(self.cfg, self.radios)

    def write(self, options):
        self.settings.write_text(json.dumps(dict(version=1, controllers={"w1": options})), encoding="utf-8")

    def test_five_minute_wall_rollback_does_not_clear_or_extend_an_incident(self):
        from awqm.analysis import State, advance
        from awqm.model import Radio
        bad = Radio("r", "a", "demo", "fixture", "5GHz", 44, 1000, 90, 20, -90, epoch="stays")
        state = State()
        for timestamp in (1000, 1030, 1060):
            state = advance(state, replace(bad, observed_at=timestamp))
        self.assertTrue(state.open_incident)
        backwards = replace(bad, observed_at=760, utilization=10, interference=0)
        self.assertIs(advance(state, backwards), state)
        self.assertIs(advance(state, replace(backwards, observed_at=1060)), state)
        next_state = advance(state, replace(backwards, observed_at=1090))
        self.assertEqual(next_state.status, "RECOVERING")
        self.assertEqual(next_state.good, 1)

    def test_scoping_without_approval_or_invented_calibration(self):
        default = self.policies()
        self.assertEqual(default["w1"].domains, {"ap01", "rf01_indirect", "rf07"})
        self.write(self.options)
        loaded = self.policies()
        self.assertEqual(loaded["w1"].domains, default["w1"].domains | set(self.options))
        self.assertEqual(loaded["w2"], default["w2"])
        self.assertTrue(loaded["w1"].tag.startswith("auto:"))
        self.assertEqual(loaded["w1"].expected_uplink_speeds[(self.r.ap_name, self.binding, 0)], 1000)
        self.write({"rf02": self.options["rf02"]})
        self.assertEqual(self.policies()["w1"].domains, default["w1"].domains | {"rf02"})
        self.settings.with_name("cause-input-validation.json").write_text(
            '{"version":1,"enabled":false}', encoding="utf-8")
        self.assertEqual(self.policies(), {})

    def test_rejects_ambiguous_mappings_permissions_and_unknown_parameters(self):
        for invalid in ({"checks": {}}, {"authorized": True}, {"rf01_measured": {}},
                        {"rf02": {"low_rate_mbps": True}}, {"rf02": {"low_rate_mbps": 0}},
                        {"rf08": {"excessive_frames_per_second": 5}},
                        {"rf08": dict(self.options["rf08"], mgmt_counter="tx_timeouts")},
                        {"rf08": dict(self.options["rf08"], excessive_frames_per_second=float("inf"))},
                        {"ap02": {"uplink_ports": [dict(self.mapping, ports=[0, 0])]}},
                        {"ap02": {"uplink_ports": [dict(self.mapping, wired_mac="bad")]}}):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                self.write(invalid)
                self.policies()
        self.settings.write_text('{"version":1,"controllers":{"w1":{},"w1":{}}}', encoding="utf-8")
        with self.assertRaises(ValueError):
            self.policies()

    def test_parameterized_candidates_preserve_live_evidence_and_provenance(self):
        self.write(self.options)
        peers = [dict(active=True, comparable=True, health_drop_pp=22) for _ in range(2)]
        cohort = dict(start=1300, end=1360, active_traffic=True, cohort_aligned=True,
                      cohort_reason="aligned", indirect_dominant_tx=True, cohort_overlap=1.0,
                      client_token="example", sent_prev=0, sent_curr=200, sent_delta=200,
                      recent_phy_rates=[6, 6], rf02_aligned_activity_ok=True,
                      indirect_frame_share=75, peers=peers)
        clients = SimpleNamespace(validated_cause_cohorts=lambda *_: [cohort])
        adapter = cause_attestation.ServiceCauseInputAdapter(live_clients=clients)
        provider = AttestedCauseInputProvider(self.policies(), collector_adapter=adapter,
                                             manifest_cfg=self.cfg, radio_approvals=self.radios)
        base = dict(ap_name=self.r.ap_name, ap_binding=self.binding, connection="session",
                    radio_tag=self.s.field_tag, approved_until=2000, received_at=1360, previous_received_at=1300)
        stats = dict(base, requested_radio=0, previous_counters={"tx_mgmt_frames": 10},
                     counters={"tx_mgmt_frames": 6010})
        port = dict(port=0, admin="enabled", oper="up", speed_mbps=100)
        ports = dict(base, previous_ports=[port], ports=[port])
        frame = dict(controller="w1", connection="session", radio_tag=self.s.field_tag,
                     d03={(self.r.ap_name, self.binding, 0): stats}, d07={(self.r.ap_name, self.binding): ports})
        def resolve(now=1360):
            return provider.resolve(self.r, self.risk, snapshot=self.s, now=now, detail_frame=frame)
        payload = resolve()
        low, mgmt, uplink = payload["rf02"], payload["rf08"], payload["ap02"]
        self.assertFalse(uplink["physical_uplink_verified"])
        self.assertTrue(uplink["physical_uplink_mapped"])
        for code, item, result in (
            ("RF02", low["target"], evaluate_rf02(low["target"], low["peers"], self.risk)),
            ("RF08", mgmt["curr"], evaluate_rf08(mgmt["prev"], mgmt["curr"], self.risk)),
            ("AP02", uplink, evaluate_ap02(uplink, self.risk)),
        ):
            self.assertTrue(item["aos8_observed"])
            self.assertFalse(item["field_validated"])
            self.assertEqual(result["code"], code)
            self.assertEqual(result["source"], item["source"])
            self.assertTrue(result["source"].startswith("aos8-observed-"))
            self.assertEqual(result["service_impact"], "unverified")
        self.assertEqual(evaluate_rf02(dict(low["target"], evidence_method="measured"),
                                       low["peers"], self.risk)["code"], "UNKNOWN")
        self.assertEqual(evaluate_rf08(mgmt["prev"], dict(mgmt["curr"], aos8_observed=False),
                                       self.risk)["code"], "UNKNOWN")
        self.assertEqual(evaluate_ap02(dict(uplink, physical_uplink_mapped=False), self.risk)["code"], "UNKNOWN")
        stats["counter_boundary_hint"] = "reported_decrease"
        mgmt = resolve()["rf08"]
        self.assertEqual(evaluate_rf08(mgmt["prev"], mgmt["curr"], self.risk)["withhold_reason"],
                         "counter_reset_or_decrease")
        self.settings.unlink()
        resolve(1361)
        self.assertEqual(provider.approvals["w1"].domains, {"ap01", "rf01_indirect", "rf07"})

    def test_runtime_reloads_only_narrower_parameters_and_honors_explicit_disable(self):
        from awqm.diagnostic_runtime import build_cause_input_provider

        self.write(self.options)
        provider = build_cause_input_provider(self.cfg, self.radios, observed_defaults=True)
        self.assertEqual(provider.approvals["w1"].domain_params["rf02"]["low_rate_mbps"], 12)
        provider.check_manifest_revocation(1360)
        self.write(dict(self.options, rf02={"low_rate_mbps": 7.5}))
        provider.check_manifest_revocation(1361)
        self.assertNotIn("rf02", provider.approvals["w1"].domains)
        self.assertIn("rf08", provider.approvals["w1"].domains)
        self.write(self.options)
        provider.check_manifest_revocation(1362)
        self.assertNotIn("rf02", provider.approvals["w1"].domains)
        self.settings.with_name("cause-input-validation.json").write_text(
            '{"version":1,"enabled":false}', encoding="utf-8")
        self.assertIsNone(build_cause_input_provider(self.cfg, self.radios, observed_defaults=True))
