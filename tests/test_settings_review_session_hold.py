"""Lifecycle proof for authenticated registration sessions (all transports fake)."""
import unittest

from awqm.registration_review_hold import ReviewSessionHold

PINS = ("SHA256:" + "A" * 43, "SHA256:" + "E" * 43)
ONE = ("192.0.2.11", PINS[0], "verified_mm")
TWO = ("192.0.2.12", PINS[1], "verified_wlc")


class Transport:
    def __init__(self, pin, fail=False):
        self.host_key_fingerprint = pin
        self.closed = 0
        self.fail = fail

    def close(self):
        self.closed += 1
        if self.fail:
            raise OSError("fixture close failed")


class Timer:
    def __init__(self, delay, callback):
        self.callback = callback
        self.started = self.cancelled = False

    def start(self):
        self.started = True

    def cancel(self):
        self.cancelled = True


class ReviewHold(unittest.TestCase):
    def setUp(self):
        self.clock = 10
        self.failures = []
        self.timers = []

    def hold(self, capacity=2):
        def timer(seconds, cb):
            value = Timer(seconds, cb)
            self.timers.append(value)
            return value
        return ReviewSessionHold("fixture-owner", seconds=90, capacity=capacity,
                                 close_unconfirmed=self.failures.append,
                                 clock=lambda: self.clock, timer_factory=timer)

    def test_only_exact_owner_and_bound_post_commit_targets_take_once(self):
        held = self.hold()
        one, two = (Transport(pin) for pin in PINS)
        self.assertTrue(held.retain(*ONE, one))
        self.assertTrue(held.retain(*TWO, two))
        self.assertIsNone(held.take("other", (ONE, TWO)))
        self.assertIsNone(held.take("fixture-owner", (ONE,)))
        self.assertEqual(held.take("fixture-owner", (TWO, ONE)),
                         {ONE[0]: one, TWO[0]: two})
        self.assertIsNone(held.take("fixture-owner", (ONE, TWO)))
        self.assertTrue(self.timers[0].cancelled)
        self.timers[0].callback()  # a late timer must not close an adopted session
        self.assertEqual((one.closed, two.closed), (0, 0))

    def test_expiry_and_close_failure_without_waiting_for_browser(self):
        held = self.hold()
        one, two = (Transport(pin, fail=pin == PINS[0]) for pin in PINS)
        self.assertTrue(held.retain(*ONE, one))
        self.assertTrue(held.retain(*TWO, two))
        self.clock = 101
        self.timers[0].callback()
        held.close()
        self.assertEqual((one.closed, two.closed), (1, 1))
        self.assertEqual(self.failures, [one])
        self.assertIsNone(held.take("fixture-owner", (ONE, TWO)))

    def test_capacity_roles_and_conflicting_pin_fail_closed(self):
        held = self.hold(1)
        one, two = (Transport(pin) for pin in PINS)
        self.assertFalse(held.retain(ONE[0], ONE[1], "role_unknown", one))
        self.assertFalse(held.retain(*ONE, two))
        self.assertTrue(held.retain(*ONE, one))
        self.assertFalse(held.retain(*TWO, two))
        held.close()
        self.assertEqual((one.closed, two.closed), (1, 0))

    def test_cancel_waits_for_expiry_close_and_owner_failure_report(self):
        from threading import Event, Thread
        entered, may_finish, cancelled = Event(), Event(), Event()

        class Stalled(Transport):
            def close(self):
                entered.set()
                if not may_finish.wait(2):
                    raise AssertionError("fixture was not released")
                super().close()

        held = self.hold()
        self.assertTrue(held.retain(*ONE, Stalled(PINS[0], fail=True)))
        expiry = Thread(target=self.timers[0].callback, daemon=True)
        expiry.start()
        self.assertTrue(entered.wait(2))
        def cancel():
            held.close()
            cancelled.set()
        thread = Thread(target=cancel, daemon=True)
        thread.start()
        try:
            self.assertFalse(cancelled.wait(0.1), "cancel released owner mid-close")
        finally:
            may_finish.set()
            expiry.join(2)
            thread.join(2)
        self.assertTrue(cancelled.is_set())
        self.assertEqual(len(self.failures), 1)
