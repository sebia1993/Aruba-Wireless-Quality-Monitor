"""The monitor must count all reserved candidate sessions before new logins."""
from contextlib import contextmanager
import unittest

from awqm.device_monitor import CollectionBusy, DeviceMonitor
from awqm.device_profiles import DeviceProfile


class RegistrationCapacity(unittest.TestCase):
    def monitor(self, limit=3):
        lifecycle = []
        @contextmanager
        def lease():
            lifecycle.append("held")
            try:
                yield
            finally:
                lifecycle.append("released")
        def forbidden(*args, **kwargs):
            self.fail("capacity test opened a transport")
        monitor = DeviceMonitor(session_factory=forbidden, owner_factory=lease, max_sessions=limit)
        self.addCleanup(monitor.close)
        return monitor, lifecycle

    def test_entire_reservation_counts_even_for_a_different_host(self):
        watch, lifecycle = self.monitor()
        addresses = ("192.0.2.1", "192.0.2.2", "192.0.2.3")
        with watch.registration_review_window(addresses, reserved_sessions=3) as (stop, report):
            self.assertEqual(lifecycle, ["held"])
            self.assertFalse(stop.is_set())
            with self.assertRaises(CollectionBusy) as full:
                watch.start(DeviceProfile("WLC-9", "192.0.2.9", "fixture"), "synthetic")
            self.assertEqual(full.exception.reason, "session_limit")
            with self.assertRaises(CollectionBusy):
                watch.start(DeviceProfile("WLC-9", addresses[0], "fixture"), "synthetic")
        self.assertEqual(lifecycle, ["held", "released"])

    def test_insufficient_capacity_does_not_acquire_machine_owner(self):
        watch, lifecycle = self.monitor(1)
        with self.assertRaises(CollectionBusy) as full:
            with watch.registration_review_window(("192.0.2.1", "192.0.2.2"), reserved_sessions=2):
                self.fail("more review sessions than available capacity")
        self.assertEqual(full.exception.reason, "session_limit")
        self.assertEqual(lifecycle, [])
        with watch.registration_review_window(("192.0.2.1", "192.0.2.2")):
            self.assertEqual(lifecycle, ["held"])  # serial review remains unchanged
        self.assertEqual(lifecycle, ["held", "released"])

    def test_rejected_login_keeps_hold_without_an_active_registration(self):
        watch, _ = self.monitor()
        with watch.registration_review_window(("192.0.2.1",), reserved_sessions=1) as (_, report):
            report("auth_failed")
        self.assertFalse(watch.begin_reviewed_login_verification())
        with self.assertRaises(CollectionBusy):
            with watch.registration_review_window(("192.0.2.3",)):
                self.fail("shared AAA hold unexpectedly cleared")

    def test_session_hold_closes_before_releasing_machine_owner(self):
        watch, lifecycle = self.monitor()
        pin = "SHA256:" + "A" * 43

        class Reviewed:
            host_key_fingerprint = pin

            def close(self):
                lifecycle.append("closed")

        host = "192.0.2.1"
        with watch.registration_session_hold(
                (host,), owner="fixture", seconds=90) as (stop, report, hold):
            self.assertTrue(hold.retain(host, pin, "verified_wlc", Reviewed()))
            stop.set()  # Equivalent to cancelling all Desktop collection.
            self.assertIsNone(hold.take("fixture", ((host, pin, "verified_wlc"),)))
            self.assertEqual(lifecycle, ["held"])
        self.assertEqual(lifecycle, ["held", "closed", "released"])

    def test_session_hold_keeps_machine_owner_if_a_close_is_unconfirmed(self):
        watch, lifecycle = self.monitor()
        pin = "SHA256:" + "A" * 43

        class Reviewed:
            host_key_fingerprint = pin

            def close(self):
                lifecycle.append("close failed")
                raise OSError("synthetic")

        host = "192.0.2.1"
        with watch.registration_session_hold(
                (host,), owner="fixture", seconds=90) as (_, __, hold):
            self.assertTrue(hold.retain(host, pin, "verified_wlc", Reviewed()))
        self.assertEqual(lifecycle, ["held", "close failed"])
        with self.assertRaises(CollectionBusy) as busy:
            with watch.registration_review_window(("192.0.2.9",)):
                self.fail("another review admitted after an unconfirmed close")
        self.assertEqual(busy.exception.reason, "close_unconfirmed")

    def test_aaa_hold_does_not_grant_new_login_or_expand_the_reserved_scope(self):
        watch, lifecycle = self.monitor()
        pin = "SHA256:" + "A" * 43

        class Reviewed:
            host_key_fingerprint = pin

            def close(self):
                lifecycle.append("closed")

        host = "192.0.2.1"
        session = Reviewed()
        with watch.registration_session_hold(
                (host,), owner="fixture", seconds=90) as (_, report, hold):
            self.assertFalse(hold.retain("192.0.2.9", pin, "verified_wlc", session))
            self.assertTrue(hold.retain(host, pin, "verified_wlc", session))
            report("auth_failed")
            taken = hold.take("fixture", ((host, pin, "verified_wlc"),))
            self.assertEqual(taken, {host: session})
            # The test consumes the handle without adopting a real collector.
            taken[host].close()
        self.assertEqual(lifecycle, ["held", "closed", "released"])
        self.assertFalse(watch.begin_reviewed_login_verification())

    def test_deferred_review_release_waits_for_probe_and_last_held_connection(self):
        watch, lifecycle = self.monitor()
        host = "192.0.2.1"
        pin = "SHA256:" + "A" * 43

        class Reviewed:
            host_key_fingerprint = pin
            def close(self):
                lifecycle.append("closed")

        stop, _, hold = watch.open_registration_session_hold((host,), owner="fixture", seconds=90)
        try:
            self.assertTrue(hold.retain(host,pin,"verified_wlc",Reviewed()))
            hold.close()  # Timer/cancellation races with an in-flight probe.
            self.assertEqual(lifecycle, ["held","closed"])
            self.assertTrue(stop.is_set())
            with self.assertRaises(CollectionBusy):
                with watch.registration_review_window(("192.0.2.9",)):
                    self.fail("reservation disappeared before request drain")
        finally:
            hold.probe_finished()
            hold.close()
        self.assertEqual(lifecycle, ["held","closed","released"])

    def test_deferred_review_keeps_machine_lease_after_request_until_receipt_disposal(self):
        watch, lifecycle = self.monitor()
        stop, report, hold = watch.open_registration_session_hold(
            ("192.0.2.1",), owner="fixture", seconds=90)
        hold.probe_finished()
        try:
            self.assertEqual(lifecycle, ["held"])
            self.assertFalse(stop.is_set())
            report("auth_failed")
        finally:
            hold.close()
        self.assertEqual(lifecycle, ["held","released"])
        self.assertFalse(watch.begin_reviewed_login_verification())

    def test_late_timeout_does_not_release_a_claimed_handoff(self):
        watch,lifecycle = self.monitor()
        host, pin = "192.0.2.1", "SHA256:" + "A" * 43
        class Reviewed:
            host_key_fingerprint = pin
            def close(self):
                lifecycle.append("closed")
        stop, _, hold = watch.open_registration_session_hold((host,), owner="fixture", seconds=90)
        session = Reviewed()
        try:
            self.assertTrue(hold.retain(host,pin,"verified_wlc",session))
            hold.probe_finished()
            self.assertEqual(hold.take("fixture",((host,pin,"verified_wlc"),)), {host:session})
            hold._expire()  # Timer fired just after a correct confirmation claimed the handle.
            self.assertFalse(stop.is_set())
            self.assertEqual(lifecycle,["held"])
            session.close()  # Synthetic caller discharges its custody before lease release.
        finally:
            hold.probe_finished()
            hold.close()
        self.assertEqual(lifecycle, ["held","closed","released"])

    def test_explicit_auth_refusal_is_not_forgotten_when_probe_is_cancelled(self):
        watch, _ = self.monitor()
        stop, report, hold = watch.open_registration_session_hold(
            ("192.0.2.1",), owner="fixture", seconds=90)
        try:
            hold.close()
            self.assertTrue(stop.is_set())
            report("auth_failed")
        finally:
            hold.probe_finished()
            hold.close()
        self.assertFalse(watch.begin_reviewed_login_verification())
