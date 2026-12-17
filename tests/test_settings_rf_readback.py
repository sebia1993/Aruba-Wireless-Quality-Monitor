import unittest
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from awqm.radio_attention import evaluate_radio_observation_attention
from awqm.rf_quality_policy import RFQualityPolicy, save_rf_quality_policy
from awqm.v15_api import V15Services


class SettingsRFReadbackTests(unittest.TestCase):
    def test_compare_and_patch_preserves_unrelated_fields_and_actual_readback(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            svc = V15Services(root, clock=lambda: 100)
            custom = RFQualityPolicy(zone_watch_pct=7, sustained_min_samples=4,
                                     long_sustained_seconds=800, repeated_episodes_threshold=5)
            save_rf_quality_policy(root, custom, now=99)
            initial = svc.rf_policy_snapshot()
            # A baseline policy_version does not include every control; the editor receipt must.
            save_rf_quality_policy(root, replace(custom, long_sustained_seconds=850), now=99)
            body = {"expected_revision": initial["revision"], "threshold_changes": {"util_watch": 55}}
            self.assertEqual(svc.update_rf_policy(body)["error"], "stale_rf_policy")
            self.assertEqual(svc.rf_policy().util_watch, 50)
            body["expected_revision"] = svc.rf_policy_snapshot()["revision"]
            expected = svc.rf_policy()
            with patch("awqm.v15_api.save_rf_quality_policy", return_value=replace(expected, util_watch=55)):
                self.assertEqual(svc.update_rf_policy(body)["error"], "rf_policy_readback_unconfirmed")
            saved = svc.update_rf_policy(body, actor="synthetic-admin")
            self.assertEqual(saved, svc.rf_policy_snapshot())
            self.assertEqual(svc.rf_policy().util_watch, 55)
            self.assertEqual(svc.rf_policy().zone_watch_pct, 7)
            self.assertEqual(svc.rf_policy().sustained_min_samples, 4)
            self.assertEqual(svc.rf_policy().long_sustained_seconds, 850)
            self.assertEqual(svc.rf_policy().repeated_episodes_threshold, 5)
            self.assertEqual(svc.rf_policy().history[-1]["actor"], "synthetic-admin")
            for invalid in (None, True, "0", -1):
                with self.assertRaises(ValueError):
                    svc.update_rf_policy({"expected_revision": saved["revision"],
                                          "threshold_changes": {"util_watch": invalid}})
            self.assertEqual(svc.rf_policy_snapshot(), saved)

    def test_exact_reference_boundaries_and_measured_zero(self):
        for utilization, interference, noise, expected in (
            (75, 0, -95, "danger"),
            (10, 0, -80, "watch"),
            (10, 0, -79, "danger"),
            (0, 0, -79, "measurement_check_needed"),
            (0, None, -79, "danger"),
            (0, 0, None, "incomplete"),
        ):
            with self.subTest(utilization=utilization, interference=interference, noise=noise):
                result = evaluate_radio_observation_attention(
                    {"utilization": utilization, "interference": interference,
                     "noise": noise, "observed_at": 1000}, eligible=True)
                self.assertEqual(result["status"], expected)
