"""S10: saved settings and the scheduler agree on exact KST boundaries."""
from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from awqm.collection_policy import (
    CollectionPolicy, active_base_interval, policy_summary,
    read_saved_collection_policy, save_collection_policy,
)


class SettingsCollectionBoundaries(unittest.TestCase):
    def test_saved_settings_apply_kst_boundaries_and_preserve_overrides(self):
        cases = (
            ("2026-12-16T07:59:00+09:00", "offhours", 120),
            ("2026-12-16T08:00:00+09:00", "business", 60),
            ("2026-12-16T16:59:00+09:00", "business", 60),
            ("2026-12-16T17:00:00+09:00", "offhours", 120),
            ("2026-12-19T12:00:00+09:00", "weekend", 120),
            ("2026-12-17T12:00:00+09:00", "holiday", 120),
        )
        common = {"holidays": ("2026-12-17",), "cadence_profile": "standard"}
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            for overrides in (
                {},
                {"business_interval": 90, "offhours_interval": 180},
                {"business_interval": 90, "offhours_interval": 180,
                 "differentiated": False},
            ):
                expected = save_collection_policy(root, CollectionPolicy(**common, **overrides))
                policy = read_saved_collection_policy(root)
                self.assertEqual(policy, expected)
                for iso, period, standard_seconds in cases:
                    with self.subTest(iso=iso, overrides=overrides):
                        epoch = int(datetime.fromisoformat(iso).timestamp())
                        seconds = (90 if not policy.differentiated else
                                   standard_seconds * 3 // 2 if overrides else standard_seconds)
                        summary = policy_summary(epoch, policy)
                        self.assertEqual(summary["period_kind"], period)
                        self.assertEqual(summary["effective_base_seconds"], seconds)
                        self.assertEqual(active_base_interval(epoch, policy), seconds)
