import unittest
from awqm import management_areas as ma


class ManagementAreas(unittest.TestCase):
    def test_ha_and_down_collection_use_membership_not_state(self):
        a = ma.Roster("mm", "first", frozenset({"a", "b"}))
        b = ma.Roster("mm", "standby", frozenset({"a", "b"}))
        self.assertEqual(ma.resolve({}, [a, b], {"a", "b", "c"}),
                         {"first": frozenset({"a", "b"})})

    def test_mm_wins_and_unseen_registration_not_included(self):
        a = ma.Roster("mm", "first", frozenset({"a", "b"}))
        b = ma.Roster("wlc", "b", frozenset({"b", "c"}))
        self.assertEqual(ma.resolve({}, [a, b], {"a", "b", "c"}),
                         {"first": frozenset({"a", "b"})})

    def test_conflict_and_failed_mm_preserve_existing(self):
        prior = {"first": frozenset({"a", "b"})}
        a = ma.Roster("mm", "first", frozenset({"a", "b"}))
        b = ma.Roster("mm", "standby", frozenset({"a", "c"}))
        self.assertEqual(ma.resolve(prior, [a, b], {"a", "b", "c"}), prior)
        self.assertEqual(ma.resolve(prior, [], {"a", "b", "c"}), prior)

    def test_ha_takeover_retains_id_and_complete_roster_can_omit(self):
        prior = {"first": frozenset({"a", "b"})}
        a = ma.Roster("mm", "standby", frozenset({"a", "c"}))
        self.assertEqual(ma.resolve(prior, [a], {"a", "b", "c"}),
                         {"first": frozenset({"a", "c"})})

    def test_wlc_alone_does_not_rename_or_shrink_mm_area(self):
        prior = {"first": frozenset({"a", "b"})}
        a = ma.Roster("wlc", "a", frozenset({"a"}))
        self.assertEqual(ma.resolve(prior, [a], {"a", "b"}), prior)

    def test_saved_assignments_do_not_follow_reused_device_slot(self):
        import sqlite3
        from contextlib import closing
        with closing(sqlite3.connect(":memory:")) as db:
            registered = {"a": "192.0.2.1", "b": "192.0.2.2"}
            with db:
                ma.write_assignments(db, {"first": frozenset({"a", "b"})}, registered)
            self.assertEqual(ma.read_assignments(db, registered),
                             {"first": frozenset({"a", "b"})})
            changed = {**registered, "b": "192.0.2.3"}
            self.assertEqual(ma.read_assignments(db, changed), {"first": frozenset({"a"})})
            with self.assertRaises(ValueError), db:
                ma.write_assignments(db, {"first": {"a"}, "second": {"a"}}, registered)
            self.assertEqual(ma.read_assignments(db, registered),
                             {"first": frozenset({"a", "b"})})

    def test_profile_observation_persists_across_restart_without_manual_overwrite(self):
        from pathlib import Path
        from tempfile import TemporaryDirectory
        from threading import Event
        from awqm.device_profiles import Profiles
        with TemporaryDirectory() as tmp:
            owner = Profiles(Path(tmp))
            owner.configure_shared("fixture", "fixture", False,
                                   ["192.0.2.1", "192.0.2.2", "192.0.2.3"])
            mm, first, second = owner.list()
            owner.set_device_role(mm, "mm")
            owner.set_wlc_sites({first.id: "Manual"}, owner.wlc_sites()["revision"])
            capture = {"members": (first.host, second.host),
                       "observed_at": 90, "valid_until": 120}
            stopped = Event()
            self.assertTrue(owner.record_management_roster(mm, capture, stopped, now=100))
            restarted = Profiles(Path(tmp))
            by_slot = restarted.management_areas()
            self.assertEqual(by_slot[first.id], by_slot[second.id])
            self.assertEqual(restarted.wlc_sites()["group_names"], {first.id: "Manual"})
            stopped.set()
            self.assertFalse(restarted.record_management_roster(
                mm, {**capture, "members": (first.host,)}, stopped, now=101))
            self.assertFalse(restarted.record_management_roster(mm, capture, Event(), now=120))
            self.assertEqual(restarted.management_areas(), by_slot)

    def test_historical_membership_needs_two_contiguous_proofs_and_same_run(self):
        from pathlib import Path
        from tempfile import TemporaryDirectory
        from threading import Event
        from awqm.device_profiles import Profiles
        with TemporaryDirectory() as tmp:
            profiles = Profiles(Path(tmp))
            profiles.configure_shared("fixture", "fixture", False, ["192.0.2.1", "192.0.2.2"])
            mm, wlc = profiles.list()
            profiles.set_device_role(mm, "mm")
            stopped, marker = Event(), object()
            area = "ma-" + mm.id
            def observe(at, flag=stopped, continuity=marker):
                return profiles.record_management_roster(mm, {"observed_at": at,
                     "valid_until": at + 60, "members": (wlc.host,), "continuity": continuity}, flag, now=at)
            self.assertTrue(observe(100))
            self.assertEqual(profiles.management_area_windows(area, {wlc.id}, 100), ())
            self.assertTrue(observe(140))
            self.assertEqual(profiles.management_area_windows(area, {wlc.id}, 140), ((wlc.id, 100, 140),))
            stopped.set()
            self.assertTrue(observe(150, Event()))
            self.assertTrue(observe(160, Event(), object()))
            self.assertEqual(Profiles(Path(tmp)).management_area_windows(area, {wlc.id}, 160),
                             ((wlc.id, 100, 140),))
