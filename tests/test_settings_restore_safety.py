"""N-T-08 foundations: conservative legacy restore and partial-write recovery."""
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from awqm.portable_settings_backup import encode_device_policy_bundle
from awqm.v15_api import V15Services


class SettingsRestoreSafetyTests(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        root = Path(directory.name)
        self.services = V15Services(root, data_dir=root / "data", owner="desktop")
        self.addCleanup(self.services.close_observation_stores)

    def test_merge_does_not_overwrite_conflicting_operating_policy(self):
        before = self.services.collection_policy().to_dict()
        candidate = dict(before, business_interval=before["business_interval"] + 30)
        raw = encode_device_policy_bundle(collection_policy=candidate)
        self.assertEqual(self.services.preview_policy_bundle(raw)["counts"]["conflict"], 1)
        result = self.services.apply_policy_bundle(raw, selected_sections=["collection_policy"])
        self.assertNotIn("collection_policy", result["applied"])
        self.assertEqual(self.services.collection_policy().to_dict(), before)

    def test_mid_area_write_failure_restores_edited_and_new_rows(self):
        store = self.services.area_store
        keys = [f"default:02:00:00:00:00:0{i}" for i in range(1, 4)]
        store.set_assignment(physical_ap_id=keys[0], site="default", building="본관",
                             floor="3F", zone="A", source="manual", actor="fixture", ap_name="AP-1")
        before = self.services._current_policy_state()["areas"]
        raw = encode_device_policy_bundle(areas=[
            dict(physical_ap_id=key, site="default", building="별관", floor="1F", zone="B",
                 source="manual", ap_name=f"AP-{i}") for i, key in enumerate(keys, 1)
        ])
        original = store.set_assignment
        def fail_third(**kwargs):
            if kwargs["physical_ap_id"] == keys[2]:
                raise OSError("synthetic disk error")
            return original(**kwargs)
        with patch.object(store, "set_assignment", side_effect=fail_third):
            with self.assertRaisesRegex(OSError, "synthetic disk error"):
                self.services.apply_policy_bundle(raw, mode="replace", selected_sections=["areas"])
        self.assertEqual(self.services._current_policy_state()["areas"], before)
