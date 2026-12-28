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
                interval=60, unidentified=0, controller="WLC-1", duplicate=False, instance="fixture", additional=()):
        self.now = stamp
        rows = []
        for slot, (util, clients, channel) in values.items():
            rows.append(Radio(f"{self.ap}:{slot}", self.ap, "Synthetic AP",
                              controller, "5GHz", channel, stamp, util, 2, -98,
                              clients, source="aos8-cli-unvalidated"))
        rows.extend(Radio(f"{ap}:0", ap, name, controller, "5GHz", 44, stamp, util, 2, -98, clients,
                          source="aos8-cli-unvalidated") for ap, name, util, clients in additional)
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

    def test_metric_sort_direction_keeps_unknown_last_before_paging(self):
        self.publish(2000, None, {0: (20, 0, 44)}, additional=[
            ("site:02:00:00:00:00:02", "Zulu AP", 80, 10),
            ("site:02:00:00:00:00:03", "AAA unknown", 10, None),
        ])
        for query in (lambda **opts: summarize_aps(self.view, source="service", **opts), self.view.page):
            def name(sort, page=1):
                return query(sort=sort, size=1, page=page)["rows"][0]["ap_name"]
            self.assertEqual(name("clients"), "Zulu AP")
            self.assertEqual(name("clients_asc"), "Synthetic AP")
            self.assertEqual(name("clients_asc", 2), "Zulu AP")
            self.assertEqual(name("clients_asc", 3), "AAA unknown")
            self.assertEqual(name("severity"), "Zulu AP")
            self.assertEqual(name("utilization_asc"), "AAA unknown")
            self.assertEqual(name("interference_asc", 3), "Zulu AP")
            with self.assertRaises(ValueError):
                name("severity_asc")
            self.now+=21
            self.assertEqual(name("clients_asc"), "AAA unknown")
            self.now-=21

    def test_recent_ap_changes_rank_before_paging_and_keep_default(self):
        ap2 = "site:02:00:00:00:00:02"
        self.publish(2000, None, {0: (20, 4, 44)}, additional=[(ap2, "Zulu AP", 20, 1)])
        self.publish(2060, 2000, {0: (20, 4, 44)}, additional=[(ap2, "Zulu AP", 20, 0)])
        params = dict(source="service", size=1, controller="WLC-1", band="5GHz")
        self.assertEqual(summarize_aps(self.view, sort="severity", **params)["rows"][0]["ap_name"], "Synthetic AP")
        recent = summarize_aps(self.view, sort="recent_change", **params)["rows"][0]
        self.assertEqual(recent["ap_name"], "Zulu AP")
        self.assertEqual(recent["operator_reading"]["recent_change_at"], 2060)
        self.assertEqual(summarize_aps(self.view, sort="recent_change", page=2, **params)["rows"][0]["ap_name"],
                         "Synthetic AP")
        self.assertEqual(summarize_aps(self.view, sort="recent_change", maintenance=recent["maintenance_id"],
                                       **params)["rows"][0]["ap_name"], "Zulu AP")
        self.now += 21
        self.assertTrue(all("recent_change_at" not in ap["operator_reading"] for ap in
                            summarize_aps(self.view, sort="recent_change", source="service")["rows"]))

    def test_recent_ap_change_needs_complete_stable_adjacent_cohort(self):
        def changed(**options):
            return summarize_aps(self.view, source="service", sort="recent_change",
                                 **options)["rows"][0]["operator_reading"].get("recent_change_at")

        self.publish(2000, None, {0: (20, 0, 44), 1: (20, 2, 48)})
        self.assertIsNone(changed())
        self.publish(2060, 2000, {0: (80, 0, 44), 1: (20, 2, 48)})
        self.assertEqual(changed(), 2060)  # RF reference level, not physical Up/Down.
        self.publish(2120, 2060, {0: (80, 1, 44)})
        self.assertIsNone(changed())
        self.publish(2180, 2120, {0: (80, None, 44)})
        self.assertIsNone(changed())
        self.publish(2240, 2180, {0: (80, 0, 44)})
        self.assertIsNone(changed())
        self.publish(2300, 2220, {0: (20, 0, 44)})
        self.assertIsNone(changed())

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
        self.assertFalse(any(r.get("operator_delta") for r in self.view.page(controller="OTHER-WLC")["rows"]))
        self.assertEqual(self.view.page(maintenance=ap["maintenance_id"])["rows"], self.view.page()["rows"])
        self.assertIn("delta", summarize_aps(self.view, source="service", maintenance=ap["maintenance_id"])["rows"][0]["operator_reading"])
        for radio in ap_detail(self.view, ap["id"], source="service", role="operator")["radios"]:
            self.assertNotIn("_operator_baseline", radio)
            self.assertNotIn("radio_worker_instance", radio)

    def test_sustained_threshold_is_measured_not_board_time_or_gap(self):
        def read():
            return self.view.page()["rows"][0].get("operator_threshold_duration")
        self.publish(2000, None, {0: (55, 2, 44)})
        self.assertIsNone(read())
        self.publish(2060, 2000, {0: (63, 2, 44)})
        self.assertEqual(read(), {"metric": "utilization", "level": "watch", "seconds": 60})
        self.now = 2075
        self.assertEqual(read()["seconds"], 60)
        self.publish(2120, 2060, {0: (78, 2, 44)})
        self.assertIsNone(read(), "first danger sample is not a sustained danger")
        self.publish(2180, 2120, {0: (79, 2, 44)})
        self.assertEqual(read(), {"metric": "utilization", "level": "danger", "seconds": 60})
        self.publish(2240, 2180, {0: (79, 2, 48)})
        self.assertIsNone(read(), "channel change ends continuity")
        self.publish(2300, 2240, {0: (79, 2, 48)}, status="partial")
        self.assertIsNone(read(), "failed/incomplete collection cannot carry duration")
        self.publish(2360, 2300, {0: (79, 2, 48)})
        self.assertIsNone(read())
        self.publish(2420, 2360, {0: (79, 2, 48)})
        self.assertEqual(read()["seconds"], 60)
        self.now = 2441
        self.assertIsNone(read(), "stale publication is not a live duration")

    def test_new_issue_requires_verified_transition_not_restart_or_escalation(self):
        def issue():
            return self.view.page()["rows"][0].get("operator_new_issue")
        def ap_issue(**options):
            return summarize_aps(self.view, source="service", **options)["rows"][0]["operator_reading"].get("new_issue")
        self.publish(2000, None, {0: (80, 2, 44)})
        self.assertIsNone(issue())
        self.publish(2060, 2000, {0: (20, 2, 44)})
        self.assertIsNone(issue())
        self.publish(2120, 2060, {0: (60, 2, 44)})
        self.assertEqual(issue(), {"first_abnormal_at": 2120})
        self.assertEqual(ap_issue(), issue())
        self.publish(2180, 2120, {0: (90, 2, 44)})
        self.assertEqual(issue(), {"first_abnormal_at": 2120})
        ap = summarize_aps(self.view, source="service")["rows"][0]
        self.assertEqual(ap_issue(maintenance=ap["maintenance_id"]), issue())
        self.now += 21
        self.assertIsNone(issue())
        self.publish(2240, 2180, {0: (None, 2, 44)})
        self.publish(2300, 2240, {0: (90, 2, 44)})
        self.assertIsNone(issue())
        self.publish(2360, 2300, {0: (20, 2, 44)})
        self.publish(2420, 2360, {0: (90, 2, 48)})
        self.assertIsNone(issue())

    def test_new_issue_expires_at_one_hour_even_with_fresh_observations(self):
        self.publish(2000, None, {0: (20, 2, 44)})
        for at in range(2060, 5661, 60):
            self.publish(at, at-60, {0: (70, 2, 44)})
        self.assertIsNone(self.view.page()["rows"][0].get("operator_new_issue"))
        self.publish(5720, 5660, {0: (20, 2, 44)})
        self.publish(5780, 5720, {0: (70, 2, 44)})
        self.assertEqual(self.view.page()["rows"][0].get("operator_new_issue"), {"first_abnormal_at": 5780})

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

    def test_three_distinct_observations_separate_from_adjacent_delta(self):
        def read():
            return self.view.page()["rows"][0].get("operator_trend")
        self.publish(2000, None, {0: (10, 6, 44)})
        self.publish(2060, 2000, {0: (22, 6, 44)})
        self.assertEqual(self.deltas(), [{"utilization": 12}])
        self.assertIsNone(read())
        self.publish(2060, 2000, {0: (22, 6, 44)}, duplicate=True)
        self.assertIsNone(read())
        self.publish(2120, 2060, {0: (25, 6, 44)})
        self.assertEqual(read(), {"utilization": "up", "clients": "flat"})
        ap = summarize_aps(self.view, source="service", band="5GHz")["rows"][0]
        self.assertEqual(ap["operator_reading"]["trend"], read())
        self.assertIn("trend", summarize_aps(
            self.view, source="service", maintenance=ap["maintenance_id"])["rows"][0]["operator_reading"])
        for row in ap_detail(self.view, ap["id"], source="service", role="operator")["radios"]:
            self.assertNotIn("_operator_trend_basis", row)
        self.now += 21
        self.assertIsNone(read())

    def test_prior_normal_reference_prefers_last_in_range_and_accepts_small_zero_drop(self):
        self.publish(2000, None, {0: (24, 4, 44)})
        self.publish(2060, 2000, {0: (80, 5, 44)})
        self.publish(2120, 2060, {0: (70, 0, 44)})
        expected = {"utilization": {"value": 24, "observed_at": 2000},
                    "clients": {"value": 5, "observed_at": 2060}}
        self.assertEqual(self.view.page()["rows"][0].get("operator_prior_normal"), expected)
        ap = summarize_aps(self.view, source="service", band="5GHz")["rows"][0]
        self.assertEqual(ap["operator_reading"].get("prior_normal"), expected)
        self.assertIn("prior_normal", summarize_aps(
            self.view, source="service", maintenance=ap["maintenance_id"])["rows"][0]["operator_reading"])
        self.now += 21
        self.assertNotIn("operator_prior_normal", self.view.page()["rows"][0])

    def test_prior_normal_reference_rejects_missing_current_or_incompatible_scope(self):
        self.publish(2000, None, {0: (10, 5, 44), 1: (25, 1, 48)})
        self.publish(2060, 2000, {0: (None, 0, 44)})
        self.assertEqual(self.view.page()["rows"][0].get("operator_prior_normal"),
                         {"clients": {"value": 5, "observed_at": 2000}})
        ap = summarize_aps(self.view, source="service")["rows"][0]
        self.assertNotIn("prior_normal", ap["operator_reading"])
        self.publish(2120, 2060, {0: (0, 20, 48)})
        self.assertNotIn("operator_prior_normal", self.view.page()["rows"][0])
        self.publish(2180, 2120, {0: (0, 20, 48)}, status="partial")
        self.publish(2240, 2180, {0: (0, 0, 48)})
        self.assertNotIn("operator_prior_normal", self.view.page()["rows"][0])

    def test_trend_rejects_reversals_missing_metrics_and_changed_cohort(self):
        self.publish(2000, None, {0: (10, 8, 44), 1: (30, 2, 48)})
        self.publish(2060, 2000, {0: (30, 4, 44), 1: (40, 3, 48)})
        self.publish(2120, 2060, {0: (15, 0, 44)})
        row = self.view.page()["rows"][0]
        self.assertEqual(row.get("operator_trend"), {"clients": "down"})
        self.assertNotIn("trend", summarize_aps(self.view, source="service")["rows"][0]["operator_reading"])
        self.publish(2180, 2120, {0: (None, 0, 44)})
        self.publish(2240, 2180, {0: (25, 0, 44)})
        self.assertEqual(self.view.page()["rows"][0].get("operator_trend"), {"clients": "flat"})
        self.publish(2300, 2240, {0: (30, 1, 48)})
        self.assertIsNone(self.view.page()["rows"][0].get("operator_trend"))
        self.publish(2360, 2300, {0: (38, 2, 48)}, status="partial")
        self.publish(2420, 2360, {0: (40, 3, 48)})
        self.assertIsNone(self.view.page()["rows"][0].get("operator_trend"))
