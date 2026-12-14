import unittest

from awqm.ap_owner_transition import APOwnerTransition


class APOwnerTransitionTests(unittest.TestCase):
    wired = "00:11:22:33:44:55"
    a = ("WLC-A", "WLC-B")
    b = ("WLC-B", "WLC-A")
    context = ("synthetic-cluster", "collector-generation")

    def record(self, track, at, owners, *, context=None, width=10):
        track.record(self.context if context is None else context, at-width, at, owners)

    def test_reciprocal_owner_change_is_retained_only_for_24_hours(self):
        track = APOwnerTransition()
        self.record(track, 30, {self.wired: self.a})
        self.record(track, 60, {self.wired: self.b})
        self.assertEqual(track.recent(self.wired, 60), ("WLC-A", "WLC-B", 60))
        for at in range(120, 86_460, 60):
            self.record(track, at, {self.wired: self.b})
        self.assertIsNotNone(track.recent(self.wired, 86_459))
        self.record(track, 86_460, {self.wired: self.b})
        self.assertIsNone(track.recent(self.wired, 86_460))

    def test_conflict_gap_replay_and_context_changes_never_infer_move(self):
        for label in ("partial", "missing", "gap", "context", "overlap", "nonreciprocal"):
            with self.subTest(label=label):
                track = APOwnerTransition()
                self.record(track, 30, {self.wired: self.a})
                if label == "missing":
                    self.record(track, 50, {})
                if label == "partial":
                    self.record(track, 50, None)
                owners = ("WLC-B", "WLC-C") if label == "nonreciprocal" else self.b
                end = 800 if label == "gap" else 75
                self.record(track, end, {self.wired: owners},
                            context=("new generation",) if label == "context" else self.context,
                            width=47 if label == "overlap" else 10)
                self.assertIsNone(track.recent(self.wired, end))

    def test_stale_or_lost_evidence_hides_existing_move_without_replay(self):
        track = APOwnerTransition()
        self.record(track, 30, {self.wired: self.a})
        self.record(track, 60, {self.wired: self.b})
        self.assertIsNone(track.recent(self.wired, 721))
        self.record(track, 80, None)
        self.record(track, 60, {self.wired: self.b})
        self.record(track, 100, {self.wired: self.b})
        self.assertIsNone(track.recent(self.wired, 100))

    def test_idempotent_same_frame_does_not_clear_a_verified_event(self):
        track = APOwnerTransition()
        self.record(track, 30, {self.wired: self.a})
        self.record(track, 60, {self.wired: self.b})
        self.record(track, 60, {self.wired: self.b})
        self.assertEqual(track.recent(self.wired, 60), ("WLC-A", "WLC-B", 60))
        self.record(track, 60, {self.wired: self.a})
        self.assertIsNone(track.recent(self.wired, 60))


class OwnerFrameTests(unittest.TestCase):
    mac = "02:11:22:33:44:55"
    targets = {"WLC-A": "192.0.2.1", "WLC-B": "192.0.2.2"}

    @staticmethod
    def diagnostic(contract, length):
        return {
            "parser_contract": contract, "primary_footer_count": 1, "declared_row_count": length,
            "structure": {"stage2": {"batch_complete": True,
                                     "parsed_record_count": length, "dropped_row_count": 0}},
        }

    def frame(self, primary="WLC-A", stamp=100):
        standby = next(slot for slot in self.targets if slot != primary)
        records = {}
        for slot in self.targets:
            inventory = [{
                "mac": self.mac, "name": "AP-FIXTURE", "ip": "192.0.2.40", "status": "Up 2d",
                "model": "AP-535", "switch_ip": self.targets[primary], "standby_ip": self.targets[standby],
            }]
            active = [{
                "name": "AP-FIXTURE", "ip": "192.0.2.40", "roles": ["A" if slot == primary else "SA"],
                "radios": [{"radio_id": 0}] if slot == primary else [],
            }]
            records[slot] = self.OwnerFrame(
                generation="synthetic-"+slot, inventory_at=stamp-8, active_at=stamp-1,
                inventory=inventory, active=active,
                inventory_diagnostics=self.diagnostic("aos8_database_long_v2", 1),
                active_diagnostics=self.diagnostic("aos8_active_details_v2", 1),
            )
        return records

    def setUp(self):
        from awqm.ap_owner_transition import OwnerFrame, corroborate_owner_frame
        self.OwnerFrame = OwnerFrame
        self.corroborate = corroborate_owner_frame

    def test_collects_one_cohort_and_verifies_reciprocal_move(self):
        tracker = APOwnerTransition()
        for role, stamp in (("WLC-A", 100), ("WLC-B", 340)):
            frame = self.corroborate(self.targets, self.frame(role, stamp), stamp)
            self.assertIsNotNone(frame)
            tracker.record(*frame)
        self.assertEqual(tracker.recent(self.mac, 340), ("WLC-A", "WLC-B", 339))

    def test_partial_absent_or_slow_members_are_not_a_complete_frame(self):
        from dataclasses import replace
        for variant in ("missing", "without_footer", "misaligned", "duplicate_target"):
            frames, targets = self.frame(), dict(self.targets)
            if variant == "missing":
                frames.pop("WLC-B")
            elif variant == "without_footer":
                frames["WLC-B"] = replace(frames["WLC-B"], active_diagnostics={})
            elif variant == "misaligned":
                frames["WLC-B"] = replace(frames["WLC-B"], inventory_at=-600)
            else:
                targets["WLC-B"] = targets["WLC-A"]
            with self.subTest(variant=variant):
                self.assertIsNone(self.corroborate(targets, frames, 100))

    def test_dual_primary_cross_cohort_missing_standby_and_non_service_are_not_owners(self):
        for variant in ("dual_primary", "cross_cohort", "missing_standby", "wips",
                        "monitor_only", "different_name", "different_ip", "duplicate"):
            with self.subTest(variant=variant):
                frames = self.frame()
                left, right = frames["WLC-A"], frames["WLC-B"]
                if variant == "dual_primary":
                    right.active[0]["roles"] = ["A"]
                elif variant == "cross_cohort":
                    right.inventory[0]["standby_ip"] = "192.0.2.5"
                elif variant == "missing_standby":
                    right.active[0]["roles"] = ["U"]
                elif variant == "wips":
                    right.inventory[0]["model"] = "AP-505"
                elif variant == "monitor_only":
                    left.active[0]["radios"] = []
                elif variant == "different_name":
                    right.inventory[0]["name"] = "OTHER"
                elif variant == "different_ip":
                    right.active[0]["ip"] = "192.0.2.77"
                else:
                    right.active.append(dict(right.active[0]))
                    right.active_diagnostics.update(self.diagnostic("aos8_active_details_v2", 2))
                self.assertEqual(self.corroborate(self.targets, frames, 100)[3], {})

    def test_real_parsers_preserve_counted_inventory_and_active_roles(self):
        from awqm.aos8 import active_details, inventory
        from awqm.cli_response import offline_context
        from tools.fixtures.fixture_session import table

        frames = {}
        for index, (slot, role) in enumerate((("WLC-A", "A"), ("WLC-B", "SA"))):
            ic = offline_context("show ap database long")
            ac = offline_context("show ap active details")
            inv = inventory(table("AP Database",
                ["Name", "AP Type", "IP Address", "Status", "Switch IP", "Standby IP", "Wired MAC Address"],
                [["LAB-PARSER", "535", "192.0.2.40", "Up 1d", "192.0.2.1", "192.0.2.2", self.mac]],
                "Total APs:1"), context=ic)
            act = active_details(table("Active AP Table",
                ["Name", "IP Address", "Cluster Role", "Radio 0 Band Ch/EIRP/MaxEIRP/Clients"],
                [["LAB-PARSER", "192.0.2.40", role, "AP:5GHz-HE:44+/18/24/0"]], "Num APs:1"), context=ac)
            frames[slot] = self.OwnerFrame("fixture"+str(index), 90+index, 95+index, inv, act,
                                         ic.diagnostics.to_dict(), ac.diagnostics.to_dict())
        self.assertEqual(self.corroborate(self.targets, frames, 100)[3], {self.mac: ("WLC-A", "WLC-B")})


    def test_staggered_live_epochs_keep_baseline_until_all_members_advance(self):
        from dataclasses import replace
        from awqm.ap_owner_transition import APOwnerCohort

        cohort = APOwnerCohort(self.targets)
        old = self.frame("WLC-A", 300)
        old["WLC-A"] = replace(old["WLC-A"], inventory_at=40, active_at=280)
        old["WLC-B"] = replace(old["WLC-B"], inventory_at=110, active_at=298)
        cohort.observe(old, 300)
        new = self.frame("WLC-B", 440)
        new["WLC-A"] = replace(new["WLC-A"], inventory_at=280, active_at=335)
        new["WLC-B"] = replace(new["WLC-B"], inventory_at=350, active_at=420)
        cohort.observe({"WLC-A": old["WLC-A"], "WLC-B": new["WLC-B"]}, 425)
        self.assertIsNone(cohort.recent(self.mac, 425))
        cohort.observe(new, 440)
        self.assertEqual(cohort.recent(self.mac, 440), ("WLC-A", "WLC-B", 420))
        cohort.observe(new, 441)
        self.assertEqual(cohort.recent(self.mac, 441), ("WLC-A", "WLC-B", 420))
        self.assertIsNone(cohort.recent(self.mac, 516))  # oldest Active has expired

    def test_known_loss_or_reauthentication_cannot_create_delayed_transition(self):
        from dataclasses import replace
        from awqm.ap_owner_transition import APOwnerCohort

        for intermediate in ("loss", "new generation"):
            cohort = APOwnerCohort(self.targets)
            old = self.frame("WLC-A", 100)
            cohort.observe(old, 100)
            if intermediate == "loss":
                cohort.observe({"WLC-A": old["WLC-A"]}, 130)
            new = self.frame("WLC-B", 240)
            if intermediate == "new generation":
                new["WLC-A"] = replace(new["WLC-A"], generation="reauthenticated")
            cohort.observe(new, 240)
            self.assertIsNone(cohort.recent(self.mac, 240))

    def test_four_member_cohort_stays_independent_of_two_member_cohort(self):
        from dataclasses import replace
        from awqm.ap_owner_transition import APOwnerCohort

        four_targets = {**self.targets, "WLC-C": "192.0.2.3", "WLC-D": "192.0.2.4"}
        four = APOwnerCohort(four_targets)
        two_targets = {"WLC-E": "192.0.2.5", "WLC-F": "192.0.2.6"}
        two = APOwnerCohort(two_targets)
        for role, now in (("WLC-A", 100), ("WLC-B", 240)):
            four_frames = self.frame(role, now)
            silent = replace(four_frames["WLC-A"], inventory=[], active=[],
                             inventory_diagnostics=self.diagnostic("aos8_database_long_v2", 0),
                             active_diagnostics=self.diagnostic("aos8_active_details_v2", 0))
            four_frames.update({"WLC-C": replace(silent, generation="slot-c"),
                                "WLC-D": replace(silent, generation="slot-d")})
            four.observe(four_frames, now)
            # An unrelated peer claim or unavailable cohort does not prevent
            # the first cohort's validated swap or inherit its indication.
            two.observe({"WLC-E": silent}, now)
        self.assertEqual(four.recent(self.mac, 240), ("WLC-A", "WLC-B", 239))
        self.assertIsNone(two.recent(self.mac, 240))

    def test_registry_separates_contention_from_confirmed_loss(self):
        from awqm.ap_owner_transition import APOwnerRegistry, OWNER_FRAME_BUSY
        for loss in (False, True):
            registry = APOwnerRegistry()
            groups = (tuple(self.targets),)
            old = self.frame(stamp=100)
            registry.update(self.targets, groups, old.get, 100)
            interim = {"WLC-A": OWNER_FRAME_BUSY, "WLC-B": None if loss else old["WLC-B"]}
            self.assertEqual(registry.update(self.targets, groups, interim.get, 125), ())
            new = self.frame("WLC-B", 240)
            result = registry.update(self.targets, groups, new.get, 240)
            expected = () if loss else ((self.mac, "WLC-A", "WLC-B", 239),)
            self.assertEqual(result, expected)
            self.assertEqual(registry.update(self.targets, (), new.get, 241), ())
            self.assertEqual(registry.update(self.targets, groups, new.get, 242), ())

    def test_registry_caches_table_reference_and_suppresses_stale_frames(self):
        from dataclasses import replace
        from unittest.mock import patch
        from awqm.ap_owner_transition import APOwnerRegistry, APOwnerCohort
        registry = APOwnerRegistry()
        groups = (tuple(self.targets),)
        old = self.frame(stamp=100)
        registry.update(self.targets, groups, old.get, 100)
        new = self.frame("WLC-B", 240)
        expected = ((self.mac, "WLC-A", "WLC-B", 239),)
        self.assertEqual(registry.update(self.targets, groups, new.get, 240), expected)
        # A different wrapper around unchanged immutable readings is ordinary.
        with patch.object(APOwnerCohort, "observe", side_effect=AssertionError("reparsed")):
            self.assertEqual(registry.update(self.targets, groups,
                                            lambda slot: replace(new[slot]), 241), expected)
            self.assertEqual(registry.update(self.targets, groups, new.get, 390), ())

    def test_engine_pulse_publishes_only_private_reference_and_clears_on_pause(self):
        import json
        import tempfile
        from unittest.mock import Mock
        from awqm.cluster import ClusterMonitor
        from awqm.engine import Engine
        from awqm.storage import Store
        from awqm.worker import ControllerWorker

        now = [100]
        def clock():
            return now[0]

        def no_transport():
            self.fail("passive reference attempted transport")

        monitor = ClusterMonitor(self.targets)
        monitor.verified_ap_owner_groups = Mock(return_value=(tuple(self.targets),))
        workers = [ControllerWorker(name, no_transport, clock, clock, enable_cluster=True)
                   for name in self.targets]
        with tempfile.TemporaryDirectory() as root:
            engine = Engine(workers, Store(root, mode="diagnostic"), clock=clock, wall=clock,
                            cluster_monitor=monitor)
            try:
                for role, stamp in (("WLC-A", 100), ("WLC-B", 240)):
                    now[0] = stamp
                    frames = self.frame(role, stamp)
                    for worker in workers:
                        worker.ap_owner_frame = Mock(return_value=frames[worker.controller])
                    result = engine.pulse(external_frames={})
                    self.assertNotIn(self.mac, json.dumps(result))
                self.assertEqual(engine._ap_owner_references,
                                 ((self.mac, "WLC-A", "WLC-B", 239),))
                engine.paused = True
                engine.pulse(external_frames={})
                self.assertEqual(engine._ap_owner_references, ())
                engine.paused = False
                engine.pulse(external_frames={})
                self.assertEqual(engine._ap_owner_references, ())
            finally:
                engine.close()

    def test_registry_rejects_mac_claim_in_two_current_cohorts(self):
        from awqm.ap_owner_transition import APOwnerRegistry
        registry = APOwnerRegistry()
        first = tuple(self.targets)
        other = OwnerFrameTests()
        other.setUp()
        other.targets = {"WLC-E": "192.0.2.5", "WLC-F": "192.0.2.6"}
        targets = {**self.targets, **other.targets}
        groups = (first, tuple(other.targets))
        registry.update(targets, groups,
                        {**self.frame(), **other.frame("WLC-E")}.get, 100)
        result = registry.update(targets, groups,
                                 {**self.frame("WLC-B", 240), **other.frame("WLC-E", 240)}.get, 240)
        self.assertEqual(result, ())
