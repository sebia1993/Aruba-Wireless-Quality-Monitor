"""A WLC's planned-maintenance clock cannot affect a different WLC."""
import unittest

from awqm.collection_success import CollectionSuccessWindow
from awqm.controller_maintenance import ControllerMaintenance


class ControllerMaintenanceTests(unittest.TestCase):
    def test_fixed_durations_have_exclusive_deadline_and_do_not_auto_extend(self):
        clock = ControllerMaintenance()
        clock.set("1h", 120)
        self.assertFalse(clock.active_at(119))
        self.assertTrue(clock.active_at(120))
        self.assertEqual(clock.remaining_at(120.25), 3600)
        self.assertTrue(clock.active_at(3719.99))
        self.assertFalse(clock.active_at(3720))
        self.assertEqual(clock.remaining_at(3720), 0)
        clock.set("4h", 3800)
        self.assertEqual(clock.remaining_at(3800), 14400)
        self.assertTrue(clock.active_at(18199))
        self.assertFalse(clock.active_at(18200))

    def test_non_integral_monotonic_start_never_reports_more_than_chosen(self):
        t = ControllerMaintenance()
        for stamp in (762.1234, 999999.1221, 1e9+.123):
            t.set("1h", stamp)
            self.assertEqual(t.remaining_at(stamp), 3600)
            self.assertEqual(t.remaining_at(stamp + 3600), 0)

    def test_early_end_stale_updates_invalid_input_and_controller_isolation(self):
        first, second = ControllerMaintenance(), ControllerMaintenance()
        first.set("4h", 10)
        self.assertTrue(first.active_at(11))
        self.assertFalse(second.active_at(11))
        self.assertFalse(first.set("off", 9))
        self.assertTrue(first.active_at(11))
        for choice, stamp in (("2h", 12), ("4h", float("inf")), ("off", True)):
            with self.subTest(choice=choice, stamp=stamp), self.assertRaises(ValueError):
                first.set(choice, stamp)
        self.assertTrue(first.set("off", 12))
        self.assertFalse(first.active_at(12))
        self.assertFalse(first.active_at(float("nan")))
        self.assertFalse(first.active_at(True))
        self.assertEqual(first.remaining_at(13), 0)

    def test_success_rate_uses_attempt_start_mute_without_losing_other_outcomes(self):
        plan, rate = ControllerMaintenance(), CollectionSuccessWindow()
        before = plan.active_at(9)
        plan.set("1h", 10)
        inside = plan.active_at(11)
        plan.set("off", 13)
        rate.record(9, "parsed", planned_maintenance=before)
        rate.record(11, "transport_error", planned_maintenance=inside)
        rate.record(12, "parsed", planned_maintenance=inside)
        rate.record(13, "parse_error", planned_maintenance=plan.active_at(13))
        self.assertEqual(rate.snapshot(14), {"successes": 1, "attempts": 2, "window_seconds": 3600})
        self.assertIsNone(rate.snapshot(3613))

    def test_only_explicit_boolean_true_marks_attempt_as_planned(self):
        rate = CollectionSuccessWindow()
        rate.record(10, "parsed", planned_maintenance=True)
        self.assertIsNone(rate.snapshot(11))  # unavailable, not zero percent
        rate.record(11, "parsed", planned_maintenance="1h")
        self.assertEqual(rate.snapshot(12)["attempts"], 1)

    def test_undo_binds_owner_and_restores_exact_original_expiry(self):
        plan, other = ControllerMaintenance(), ControllerMaintenance()
        plan.set("1h",100)
        token=plan.set_with_undo("off",200,"session-a")
        self.assertFalse(other.undo(token,201,"session-a"))
        self.assertFalse(plan.undo(token,201,"session-b"))
        self.assertEqual(plan.remaining_at(201),0)
        self.assertTrue(plan.undo(token,202,"session-a"))
        self.assertFalse(plan.set("off",201))
        self.assertEqual(plan.remaining_at(202),3498)
        self.assertEqual(plan.remaining_at(3700),0)
        self.assertFalse(plan.undo(token,203,"session-a"))

    def test_undo_conflict_deadline_and_audit_failure_never_change_state(self):
        plan=ControllerMaintenance()
        plan.set("1h",100)
        first=plan.set_with_undo("off",200,"session-a")
        second=plan.set_with_undo("4h",201,"session-a")
        self.assertFalse(plan.undo(first,202,"session-a"))
        self.assertFalse(plan.undo(second,206,"session-a"))  # exact deadline
        before=plan.remaining_at(206)
        third=plan.set_with_undo("off",207,"session-a")
        def unavailable():
            raise OSError("audit unavailable")
        with self.assertRaises(OSError):
            plan.undo(third,208,"session-a",before_restore=unavailable)
        self.assertEqual(plan.remaining_at(208),0)
        self.assertTrue(plan.undo(third,209,"session-a"))
        self.assertEqual(plan.remaining_at(209),before-3)

    def test_expired_previous_mute_is_not_recreated(self):
        plan=ControllerMaintenance()
        plan.set("1h",100)
        token=plan.set_with_undo("off",3699,"session-a")
        self.assertFalse(plan.undo(token,3700,"session-a"))
        self.assertFalse(plan.active_at(3700))
        self.assertFalse(plan.undo("가"*32,3700,"session-a"))
