from dataclasses import replace
import unittest

from awqm.ap_detail_target import binding_from_physical_id
from awqm.cause_candidates import (
    AttestedCauseInputProvider, CauseInputApproval, ServiceCauseInputAdapter,
    evaluate_ap01, evaluate_rf08,
)
from awqm.live_radio_stats import counter_boundary_hint
from test_incidents import observation, snap


class Rf08ResetIntervalTests(unittest.TestCase):
    def setUp(self):
        self.approval = CauseInputApproval(
            "w1", "tag", 900, 2000, frozenset(("rf08", "ap01")), {},
            domain_params={"rf08": {"mgmt_counter": "tx_mgmt_frames", "excessive_frames_per_second": 10}},
        )
        self.adapter = ServiceCauseInputAdapter()
        self.provider = AttestedCauseInputProvider({"w1": self.approval}, collector_adapter=self.adapter)

    def observation_pair(self, start, end, old_resets, new_resets):
        radio = observation(end)
        radio = replace(radio, ap_id=radio.radio_id.rsplit(":", 1)[0])
        binding = binding_from_physical_id(radio.ap_id)
        quality = dict(status="PERSISTENT", incident_id="synthetic", incident_first_at=1180,
                       radio_id=radio.radio_id, observed_at=end)
        before = dict(tx_mgmt_frames=(start-1200)*20, radio_resets=old_resets, tx_timeouts=0, rx_crc_errors=0)
        after = dict(tx_mgmt_frames=(end-1200)*20, radio_resets=new_resets, tx_timeouts=0, rx_crc_errors=0)
        row = dict(ap_name=radio.ap_name, ap_binding=binding, requested_radio=0, radio_tag="tag",
                   connection="session", approved_until=2000, previous_received_at=start, received_at=end,
                   previous_counters={k: str(v) for k,v in before.items()}, counters={k: str(v) for k,v in after.items()},
                   counter_boundary_hint=counter_boundary_hint(before, after))
        frame = {"controller": "w1", "connection": "session", "radio_tag": "tag",
                 "d03": {(radio.ap_name, binding, 0): row}}
        return radio, quality, row, frame

    def test_matching_reset_interval_preserves_ap01_and_next_clean_rf08(self):
        for start, end, before, after, expected in (
                (1240, 1300, 1, 1, "RF08"), (1300, 1360, 1, 2, "UNKNOWN"), (1360, 1420, 2, 2, "RF08")):
            with self.subTest(start=start, end=end):
                radio, quality, _, frame = self.observation_pair(start, end, before, after)
                inputs = self.provider.resolve(radio, quality, snapshot=snap(end), detail_frame=frame, now=end)
                rf08 = inputs["rf08"]
                result = evaluate_rf08(rf08["prev"], rf08["curr"], quality)
                self.assertEqual(result["code"], expected)
                if expected == "UNKNOWN":
                    self.assertEqual(result["withhold_reason"], "counter_reset_or_decrease")
                    self.assertEqual(result["contrary_evidence"], ["reported_reset_increase"])
                    ap01 = evaluate_ap01(inputs["ap01"], quality)
                    self.assertEqual(ap01["code"], "AP01")
                    self.assertIn("d03_reset_delta=1", ap01["basis"])

    def test_reset_hint_cannot_invalidate_a_different_bound_measurement_pair(self):
        radio, quality, _, frame = self.observation_pair(1300, 1360, 1, 2)
        for start, end in ((1290, 1360), (1300, 1350)):
            with self.subTest(start=start, end=end):
                _, _, clean, _ = self.observation_pair(start, end, 1, 1)
                raw = self.adapter.collect(radio, quality, snap(1360), clean, None, None, self.approval, 1360)
                provider = AttestedCauseInputProvider({"w1": self.approval}, measurement_source=lambda *args: raw)
                pair = provider.resolve(radio, quality, snapshot=snap(1360), detail_frame=frame, now=1360)["rf08"]
                self.assertEqual(evaluate_rf08(pair["prev"], pair["curr"], quality)["code"], "RF08")
