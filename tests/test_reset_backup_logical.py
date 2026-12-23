"""Synthetic exact scoped reset backup exports; never open an operator profile."""
from contextlib import closing
import json
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import unittest

from awqm.collection_policy import CollectionPolicy
from awqm.data_reset import Mode, preview, StalePlan
from awqm.data_reset_fence import RecoveryRequired
from awqm.reset_backup_logical import (
    ResetBackupConsents, review_reset_backup_coverage, render_collection_policy,
)
from awqm.storage import AGG_SCHEMA


class LogicalResetBackupTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory())) / "AWQM" / "desktop"
        (self.root / "data").mkdir(parents=True)
        (self.root / "config").mkdir()
        (self.root / "secrets").mkdir()
        with closing(sqlite3.connect(self.root / "data/radio_5m_202612.db")) as db:
            db.execute(AGG_SCHEMA)
            db.commit()
        (self.root / "config/collection-policy.json").write_text(
            json.dumps(CollectionPolicy().to_dict()))
        (self.root / "secrets/control-cred-desktop.json").write_text("do not export")
        (self.root / "data/ap-focus.db").write_text("manual operator data")

    def test_coverage_declares_inclusions_and_distinct_exclusions(self):
        full = review_reset_backup_coverage(preview(self.root, "desktop", Mode.FULL))
        self.assertEqual(full.public(), {"included_radio": 1, "included_collection_policy": 1,
            "excluded_credentials": 1, "excluded_unsupported": 1, "kept_by_reset": 0})
        history = review_reset_backup_coverage(preview(self.root, "desktop", Mode.HISTORY))
        self.assertEqual(history.public(), {"included_radio": 1, "included_collection_policy": 0,
            "excluded_credentials": 0, "excluded_unsupported": 0, "kept_by_reset": 2,
            "review_only_projections":1, "included_focus_observations": 1, "focus_observations_restore": "offline_review_only",
            "focus_observations_exclude_notes": True})

    def test_policy_export_parses_exact_fields_and_uses_existing_restore_format(self):
        from awqm.portable_settings_backup import decode_device_policy_bundle
        original = CollectionPolicy(business_interval=75, holidays=("2026-12-25",)).to_dict()
        raw = render_collection_policy(json.dumps(original).encode())
        self.assertEqual(decode_device_policy_bundle(raw)["sections"]["collection_policy"], original)
        for candidate in [
            b'{"version":1,"version":1}',
            json.dumps({**original, "password": "fixture-secret"}).encode(),
            json.dumps({**original, "policy_version": "fixture-secret"}).encode(),
        ]:
            with self.assertRaises(RecoveryRequired):
                render_collection_policy(candidate)

    def test_consent_is_owner_destination_plan_coverage_bound_and_single_use(self):
        plan = preview(self.root, "desktop", Mode.FULL)
        coverage = review_reset_backup_coverage(plan)
        clock = [1]
        queue = ResetBackupConsents(clock=lambda: clock[0], ttl=5)
        with self.assertRaises(StalePlan):
            queue.issue("session1", plan, coverage, (1,2), acknowledged=False)
        key = queue.issue("session1", plan, coverage, (1,2), acknowledged=True)
        for session, identity in (("wrong", (1,2)), ("session1", (1,3))):
            with self.assertRaises(StalePlan):
                queue.consume(session, key, plan, coverage, identity)
        self.assertEqual(queue.consume("session1", key, plan, coverage, (1,2)), coverage)
        with self.assertRaises(StalePlan):
            queue.consume("session1", key, plan, coverage, (1,2))
        key = queue.issue("session1", plan, coverage, (1,2), acknowledged=True)
        clock[0] += 5
        with self.assertRaises(StalePlan):
            queue.consume("session1", key, plan, coverage, (1,2))

    def test_dispatch_requires_exact_full_supported_coverage_and_consent_once(self):
        from unittest.mock import patch
        from awqm.windows_reset_backup import (
            WindowsResetBackupReview, create_consented_windows_desktop_reset_backup,
        )
        plan = preview(self.root, "desktop", Mode.FULL)
        coverage = review_reset_backup_coverage(plan)
        review = WindowsResetBackupReview(plan.signature, "S-1-5-21-11", (1, 1),
                                        self.root.parent.parent / "outside", (1, 2), "f" * 32)
        queue = ResetBackupConsents()
        key = queue.issue("session1", plan, coverage, (1, 2), acknowledged=True)
        with patch("awqm.windows_reset_backup.create_windows_desktop_reset_backup") as create:
            with self.assertRaises(RecoveryRequired):
                create_consented_windows_desktop_reset_backup(plan, review, coverage, queue,
                    owner_session="session1", token=key, authorized=lambda: True)
            create.assert_not_called()
            # Use an exact no-exclusions plan, not an approval that hides omissions.
            (self.root / "secrets/control-cred-desktop.json").unlink()
            (self.root / "data/ap-focus.db").unlink()
            plan = preview(self.root, "desktop", Mode.FULL)
            coverage = review_reset_backup_coverage(plan)
            from dataclasses import replace
            review = replace(review, plan_signature=plan.signature)
            key = queue.issue("session1", plan, coverage, (1, 2), acknowledged=True)
            with self.assertRaises(StalePlan):
                create_consented_windows_desktop_reset_backup(plan, review, coverage, queue,
                    owner_session="different", token=key, authorized=lambda: True)
            result = create_consented_windows_desktop_reset_backup(plan, review, coverage, queue,
                owner_session="session1", token=key, authorized=lambda: True)
            self.assertIs(result, create.return_value)
            with self.assertRaises(StalePlan):
                create_consented_windows_desktop_reset_backup(plan, review, coverage, queue,
                    owner_session="session1", token=key, authorized=lambda: True)
            create.assert_called_once()
