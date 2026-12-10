"""Operator delta is an adjacent, committed observation, not a browser poll."""
import tempfile
import unittest
from pathlib import Path

from awqm.diagnostic_view import DiagnosticView
from awqm.model import Radio
from awqm.observations_view import ap_detail, summarize_aps
from awqm.radio_observation_status import RADIO_COMMAND
from awqm.storage import Store
from awqm.worker import ControllerWorker


class OperatorRFDeltaTests(unittest.TestCase):
    def setUp(self):
        root = self.enterContext(tempfile.TemporaryDirectory())
        self.store = Store(Path(root), mode="diagnostic")
        self.now = 2000
        self.view = DiagnosticView(self.store, lambda: self.now)
        self.ap = "site:02:00:00:00:00:01"

    def publish(self, stamp, prior, values, *, status="success", generation=1,
                interval=60, unidentified=0, controller="WLC-1", duplicate=False, instance="fixture"):
        self.now = stamp
        rows = []
        for slot, (util, clients, channel) in values.items():
            rows.append(Radio(f"{self.ap}:{slot}", self.ap, "Synthetic AP",
                              controller, "5GHz", channel, stamp, util, 2, -98,
                              clients, source="aos8-cli-unvalidated"))
        if not duplicate:
            self.store.save_batch(rows)
        self.view.publish({"radio_observation": {"controllers": {controller: {
            "strict_fresh": True, "identified_count": len(rows),
            "unidentified_count": unidentified, "raw_service_count": len(rows) + unidentified,
            "db_status": "committed", "last_db_commit_at": stamp,
            "pipeline": {"connected": True, "generation": generation, "radio_worker_instance": instance,
                         "commands": {
                RADIO_COMMAND: {"status": status, "last_success_at": stamp,
                                "last_success_generation": generation,
                                "previous_success_at": prior, "sample_interval": interval,
                                "scheduled_interval": interval}}}}}}},
            [(r.radio_id, stamp) for r in rows])

    def deltas(self):
        return [r.get("operator_delta") for r in self.view.page()["rows"]]

    def ap_delta(self):
        return summarize_aps(self.view, source="service", band="5GHz")["rows"][0]["operator_reading"].get("delta")

    def test_thresholds_exact_zero_and_repeated_publication(self):
        self.publish(2000, None, {0: (0, 30, 44), 1: (35, 9, 48)})
        self.assertEqual(self.deltas(), [None, None])
        self.publish(2060, 2000, {0: (50, 15, 44), 1: (40, 0, 48)})
        self.assertEqual(self.deltas(), [{"utilization": 50, "clients": -15}, None])
        self.assertEqual(self.ap_delta(), {"utilization": 15, "clients": -15})
        self.publish(2060, 2000, {0: (50, 15, 44), 1: (40, 0, 48)}, duplicate=True)
        self.assertEqual(self.ap_delta(), {"utilization": 15, "clients": -15})
        self.now += 21
        self.assertEqual(self.deltas(), [None, None])
        self.assertIsNone(self.ap_delta())

    def test_unknown_and_channel_change_dont_become_zero_or_change(self):
        self.publish(2000, None, {0: (99, None, 44), 1: (20, 0, 48)})
        self.publish(2060, 2000, {0: (0, 30, 48), 1: (None, 10, 48)})
        data = {r["id"]: r.get("operator_delta") for r in self.view.page()["rows"]}
        self.assertIsNone(data[self.view.token(self.ap + ":0")])
        self.assertEqual(data[self.view.token(self.ap + ":1")], {"clients": 10})
        self.assertIsNone(self.ap_delta())

    def test_gaps_failures_and_generation_break_comparison(self):
        self.publish(2000, None, {0: (20, 0, 44)})
        self.publish(2060, 2040, {0: (80, 11, 44)})
        self.assertEqual(self.deltas(), [None])
        self.publish(2120, 2060, {0: (10, 0, 44)}, status="partial")
        self.publish(2180, 2120, {0: (80, 11, 44)})
        self.assertEqual(self.deltas(), [None])
        self.publish(2240, 2180, {0: (10, 0, 44)}, generation=2)
        self.assertEqual(self.deltas(), [None])
        self.publish(2360, 2240, {0: (80, 11, 44)}, generation=2)
        self.assertEqual(self.deltas(), [None])
        self.publish(2420, 2360, {0: (20, 0, 44)}, generation=2, unidentified=1)
        self.assertEqual(self.deltas(), [None])
        self.publish(2480, 2420, {0: (80, 11, 44)}, generation=2)
        self.assertEqual(self.deltas(), [None])

    def test_removed_radio_withholds_ap_delta_but_not_other_radio(self):
        self.publish(2000, None, {0: (50, 11, 44), 1: (95, 30, 48)})
        self.publish(2060, 2000, {0: (0, 0, 44)})
        self.assertIn({"utilization": -50, "clients": -11}, self.deltas())
        self.assertIsNone(self.ap_delta())

    def test_reset_both_on_new_worker_and_keep_internal_baselines_out_of_api(self):
        self.publish(2000, None, {0: (0, 0, 44)})
        self.publish(2060, 2000, {0: (10, 10, 44)}, instance="restart")
        self.assertEqual(self.deltas(), [None])
        self.publish(2120, 2060, {0: (0, 0, 44)}, instance="restart")
        self.assertEqual(self.deltas(), [{"utilization": -10, "clients": -10}])
        ap = summarize_aps(self.view, source="service")["rows"][0]
        for args in ({"maintenance": ap["maintenance_id"]}, {"controller": "OTHER-WLC"}):
            self.assertFalse(any(r.get("operator_delta") for r in self.view.page(**args)["rows"]))
        self.assertNotIn("delta", summarize_aps(self.view, source="service", maintenance=ap["maintenance_id"])["rows"][0]["operator_reading"])
        for radio in ap_detail(self.view, ap["id"], source="service", role="operator")["radios"]:
            self.assertNotIn("_operator_baseline", radio)
            self.assertNotIn("radio_worker_instance", radio)

    def test_worker_previous_success_is_not_the_last_success_before_failure(self):
        worker = ControllerWorker("WLC-1", lambda: None, lambda: self.now, lambda: self.now)
        worker.generation = 1
        def record(at, status="success"):
            worker._record(RADIO_COMMAND, status, [], observed_at=at)
            return worker.radio_pipeline_snapshot["commands"][RADIO_COMMAND]["previous_success_at"]
        self.assertIsNone(record(2000))
        self.assertEqual(record(2060), 2000)
        self.assertIsNone(record(2120, "parse_error"))
        self.assertIsNone(record(2180))
        worker.generation = 2
        self.assertIsNone(record(2240))
        self.assertEqual(record(2300), 2240)

    def test_controller_switch_and_unknown_cadence_seed_only(self):
        self.publish(2000, None, {0: (20, 0, 44)})
        self.publish(2060, 2000, {0: (90, 15, 44)}, controller="WLC-2")
        self.assertEqual(self.deltas(), [None])
        self.publish(2120, 2060, {0: (10, 0, 44)}, controller="WLC-2", interval=None)
        self.assertEqual(self.deltas(), [None])
        self.publish(2180, 2120, {0: (90, 15, 44)}, controller="WLC-2")
        self.assertEqual(self.deltas(), [None])
        self.publish(2240, 2180, {0: (10, 0, 44)}, controller="WLC-2")
        self.assertEqual(self.deltas(), [{"utilization": -80, "clients": -15}])
