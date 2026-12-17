from pathlib import Path
import tempfile
import unittest

from awqm.device_profiles import Profiles


class RosterImpactTest(unittest.TestCase):
    def test_canonical_comparison_keeps_profiles_and_account_unchanged(self):
        with tempfile.TemporaryDirectory() as directory:
            profiles = Profiles(directory)
            profiles.configure_shared("synthetic", "fixture-only", False,
                                      ["192.0.2.4", "2001:db8::8"])
            store = Path(directory) / "devices.sqlite3"
            before = store.read_bytes()
            impact = profiles.replacement_impact(
                ["2001:0db8:0:0:0:0:0:8", "192.0.2.6"], "synthetic")
            self.assertEqual(impact["counts"], {
                "existing": 2, "retained": 1, "added": 1, "removed": 1,
                "lost_groups": 0, "lost_exceptions": 0})
            self.assertEqual(impact["removed_slots"], {"WLC-1"})
            self.assertEqual(store.read_bytes(), before)
            self.assertNotIn("fixture-only", str(impact))

    def test_duplicate_or_invalid_draft_writes_nothing(self):
        with tempfile.TemporaryDirectory() as directory:
            profiles = Profiles(directory)
            profiles.configure_shared("synthetic", "fixture-only", False, ["192.0.2.4"])
            store = Path(directory) / "devices.sqlite3"
            before = store.read_bytes()
            for draft in (["2001:db8::8", "2001:0db8::8"], ["not-an-ip"]):
                with self.assertRaises(ValueError):
                    profiles.replacement_impact(draft, "synthetic")
            self.assertEqual(store.read_bytes(), before)

    def test_counts_whole_group_and_only_affected_exception_records(self):
        with tempfile.TemporaryDirectory() as directory:
            profiles = Profiles(directory)
            hosts = ["192.0.2.1", "192.0.2.2", "192.0.2.3", "192.0.2.4"]
            profiles.configure_shared("synthetic", "fixture-only", False, hosts)
            groups = [
                {"id": "group-a", "name": "합성 A", "type": "cluster", "members": [
                    {"controller": "WLC-1", "role": ""}, {"controller": "WLC-2", "role": ""}]},
                {"id": "group-b", "name": "합성 B", "type": "cluster", "members": [
                    {"controller": "WLC-3", "role": ""}, {"controller": "WLC-4", "role": ""}]}
            ]
            profiles.set_display_groups(groups, profiles.display_groups()["revision"])
            for profile, label in zip(profiles.list(), ("lost", "retained", "new-shared")):
                candidate, revision = profiles.exception_candidate(profile, label, "fixture-only")
                profiles.save_verified_exception(profile, candidate, "fixture-only", False, revision)
            store = Path(directory) / "devices.sqlite3"
            before = store.read_bytes()
            impact = profiles.replacement_impact(hosts[1:], "new-shared")
            self.assertEqual(impact["counts"]["lost_groups"], 1)
            self.assertEqual(impact["counts"]["lost_exceptions"], 2)
            self.assertEqual(impact["removed_slots"], {"WLC-1"})
            self.assertEqual(store.read_bytes(), before)
            self.assertEqual(len(profiles.exception_metadata()), 3)
            self.assertEqual(len(profiles.display_groups()["groups"]), 2)
