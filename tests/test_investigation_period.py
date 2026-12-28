"""Physical AP continuity and measurement-time policy on synthetic, isolated data."""
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from urllib.parse import urlencode, urlsplit

from awqm.diagnostic_view import DiagnosticView
from awqm.manual_investigation import run_manual_investigation
from awqm.model import Radio
from awqm.operations_queries import read_query
from awqm.rf_quality_policy import (HistoricalRFPolicy, RFQualityPolicy, RF_POLICY_FILE, investigation_policy,
                                    load_rf_quality_policy, record_initial_rf_policy, save_rf_quality_policy)
from awqm.rf_store import RFStore
from awqm.storage import Store, day_for
from test_rf_cluster_analysis import A, B
import test_rf_store


class PeriodTests(TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.store = Store(self.root / "data", mode="diagnostic")
        self.addCleanup(self.store.close)
        self.now = 5000
        self.view = DiagnosticView(self.store, lambda: self.now)
        self.pid = "site:02:00:00:00:00:01"
        self.radio = Radio(self.pid+":0", self.pid, "AP-305", "A2", "5GHz", 44, self.now,
                           32, 0, -95, 4, source="aos8-cli-unvalidated")

    def publish(self, *samples):
        self.store.save_batch([*samples, self.radio])
        self.view.publish({"registered_controllers": list(A+B)}, [(self.radio.radio_id, self.now)])

    def test_confirmed_group_follows_radio_without_leaking_other_group_or_unproven_times(self):
        rf = RFStore(self.store)
        test_rf_store.StoreRFTests()._session(rf, 4900)
        group = next(r["group"] for r in rf.current_rosters() if set(r["member_slots"]) == set(A))
        self.publish(replace(self.radio, observed_at=4850, utilization=100, controller="A1"),
                     replace(self.radio, observed_at=4910, utilization=88, controller="A1"),
                     replace(self.radio, observed_at=4920, utilization=100, controller="B1"),
                     replace(self.radio, observed_at=4930, utilization=99, ap_id="site:02:00:00:00:00:05"),
                     replace(self.radio, observed_at=4950, utilization=89, interference=37))
        save_rf_quality_policy(self.root, RFQualityPolicy(util_danger=85), now=4800)
        save_rf_quality_policy(self.root, RFQualityPolicy(util_danger=90), now=4950)

        def read(**target):
            q = dict(start=4800, end=4980, report_at=4940, rf_group=group, **target)
            code, report = read_query(urlsplit("/api/incidents/manual-investigation?"+urlencode(q)),
                                      self.view, lambda *_: None, source="desktop", manual_available=False,
                                      rf_context={"registered_controllers": A+B},
                                      ap_rf_list_reference=lambda: (load_rf_quality_policy(self.root), "saved"))
            self.assertEqual(code, 200)
            return report["findings"]

        rows = read(target_kind="wlc", target_id="A2", batch=1, all_wlcs=1)
        self.assertEqual(len(rows), 1)
        row = rows[0]
        self.assertEqual((row["status"], row["samples"], row["period_controllers"]), ("danger", 2, ["A1", "A2"]))
        self.assertEqual([(s["offset"],s["controller"],s["at"]) for s in row["report_samples"]],
                         [("before", "A1", 4910), ("after", "A2", 4950)])
        self.assertTrue(row["identity_mismatch"])
        self.assertEqual(row["metric_peaks"]["utilization"]["value"], 89)
        self.assertEqual(row["metric_peaks"]["utilization"]["level"], "watch")
        self.assertEqual(row["metric_alerts"]["utilization"]["at"], 4910)
        self.assertEqual(row["metric_alerts"]["interference"]["at"], 4950)
        self.assertEqual(row["metric_alerts"]["utilization"]["level"], "danger")
        self.assertEqual(read(target_kind="wlc", target_id="A1", batch=1, all_wlcs=1), [])
        detail = read(target_kind="ap", target_id=row["physical_ap_id"])[0]
        self.assertEqual(detail["report_samples"], row["report_samples"])
        self.assertEqual(detail["metric_alerts"], row["metric_alerts"])

    def test_no_saved_policy_preserves_zero_and_never_infers_current_grade(self):
        self.publish(replace(self.radio, observed_at=4900, utilization=0, noise=-90))
        params = dict(target_kind="wlc", target_id="A2", start=4800, end=4950)
        row = run_manual_investigation(self.view, **params)["findings"][0]
        self.assertEqual(row["max_utilization"], 0)
        self.assertEqual(row["status"], "policy_unconfirmed")
        self.assertEqual(row["normal_samples"], 0)
        self.assertEqual(row["candidates"], [])
        self.assertFalse((self.root/RF_POLICY_FILE).exists())
        record_initial_rf_policy(self.root, self.store, now=4990)
        record_initial_rf_policy(self.root, self.store, now=5000)
        self.assertFalse((self.root/RF_POLICY_FILE).exists())
        saved = investigation_policy(self.store, (load_rf_quality_policy(self.root), "standard"))
        self.assertEqual(saved.updated_at, 4990)
        self.assertEqual(run_manual_investigation(self.view, policy=saved, **params)["findings"][0]["status"],
                         "policy_unconfirmed")
        self.assertEqual(run_manual_investigation(self.view, policy=saved, **(params | {"end": 4890}))
                         ["findings"][0]["status"], "unmeasured")

    def test_policy_start_legacy_history_trimming_and_exact_boundaries(self):
        save_rf_quality_policy(self.root, RFQualityPolicy(), now=4900)
        new = save_rf_quality_policy(self.root, RFQualityPolicy(util_danger=85), now=4950)
        newest = save_rf_quality_policy(self.root, RFQualityPolicy(util_danger=90), now=4980)
        timeline = HistoricalRFPolicy(newest)
        self.assertIsNone(timeline.at(4899))
        self.assertEqual(timeline.at(4900, 50).util_danger, 75)
        self.assertIsNone(timeline.at(4900, 51))
        self.assertEqual(timeline.at(4950).util_danger, 85)
        self.assertEqual(timeline.at(4980).util_danger, 90)
        legacy = [{k:v for k,v in row.items() if k!="effective_from"} for row in newest.history]
        old = HistoricalRFPolicy(replace(newest, history=legacy))
        self.assertIsNone(old.at(4940))
        self.assertEqual(old.at(4950).util_danger, new.util_danger)
        self.assertIsNone(HistoricalRFPolicy(replace(newest, history=legacy[1:])).at(4970))

    def test_first_edit_preserves_the_proven_start_of_unconfigured_collection(self):
        record_initial_rf_policy(self.root, self.store, now=4900)
        save_rf_quality_policy(self.root, RFQualityPolicy(util_danger=85), now=4950)
        changed = save_rf_quality_policy(self.root, RFQualityPolicy(util_danger=88), now=4970)
        timeline = HistoricalRFPolicy(investigation_policy(self.store, (changed, "saved")))
        self.assertIsNone(timeline.at(4899))
        self.assertEqual(timeline.at(4900).util_danger, 75)
        self.assertEqual(timeline.at(4950).util_danger, 85)
        self.assertEqual(timeline.at(4970).util_danger, 88)

    def test_rollup_has_interval_no_wlc_and_no_guess_across_policy_change(self):
        day = 86400
        self.now += 2*day
        self.radio = replace(self.radio, observed_at=self.now)
        self.publish(replace(self.radio, observed_at=day+4810, utilization=90),
                     replace(self.radio, observed_at=day+4820, utilization=70))
        self.store.aggregate_day(day_for(day+4810), now=self.now)
        save_rf_quality_policy(self.root, RFQualityPolicy(util_danger=85), now=day+3000)
        new = save_rf_quality_policy(self.root, RFQualityPolicy(util_danger=90), now=day+4900)
        for resolution, width in (("5m", 300), ("1h", 3600)):
            report = run_manual_investigation(self.view, target_kind="wlc", target_id="A2",
                                              start=day+3600, end=day+7200, resolution=resolution, policy=new)
            row = report["findings"][0]
            peak = row["metric_peaks"]["utilization"]
            self.assertEqual(peak["end"] - peak["at"], width)
            self.assertIsNone(peak["controller"])
            self.assertIsNone(peak["level"])
            self.assertEqual(row["status"], "policy_unconfirmed")
            self.assertEqual(row["period_controllers"], [])
            self.assertEqual(row["candidates"], [])
