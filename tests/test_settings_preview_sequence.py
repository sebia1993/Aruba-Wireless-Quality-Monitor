"""Synthetic owner and cancellation tests for the pre-save connection sequence."""
from threading import Event, Thread
import unittest

from awqm.device_profiles import RegistrationInput
from awqm import registration_preview as preview


class PreviewSequence(unittest.TestCase):
    def setUp(self):
        self.book = preview.RegistrationPreviewReceipts()
        self.inputs = RegistrationInput(("192.0.2.1", "192.0.2.2", "192.0.2.3"),
                                        "fixture", "fixture-password", False, b"revision")
        self.pin = "SHA256:" + "A" * 43

    def run_review(self, seq, probe, available=lambda: True):
        return seq.review("tab", 5, self.inputs, probe=probe, available=available)

    def test_auth_refusal_holds_later_attempts_without_losing_earlier_success(self):
        calls = []
        def probe(host, username, secret, *, stop, timeout):
            calls.append(host)
            self.assertEqual(username, self.inputs.username)
            self.assertEqual(secret, self.inputs.password)
            self.assertFalse(stop.is_set())
            self.assertGreater(timeout, 0)
            return ("verified_mm", self.pin) if len(calls) == 1 else ("auth_failed", None)

        seq = preview.RegistrationPreviewSequence(self.book)
        result = self.run_review(seq, probe)
        self.assertEqual(calls, list(self.inputs.hosts[:2]))
        self.assertEqual(result["statuses"], ["verified_mm", "auth_failed", "not_attempted"])
        self.assertNotIn(self.pin, repr(result))

    def test_cancellation_is_owner_bound_and_disallows_an_overlapping_probe(self):
        started, finish = Event(), Event()
        result = []
        def blocked(host, username, secret, *, stop, timeout):
            started.set()
            self.assertTrue(stop.wait(2))
            self.assertTrue(finish.wait(2))
            return "verified_mm", self.pin

        seq = preview.RegistrationPreviewSequence(self.book)
        worker = Thread(target=lambda: result.append(self.run_review(seq, blocked)))
        worker.start()
        try:
            self.assertTrue(started.wait(2))
            self.assertFalse(seq.cancel("wrong-tab"))
            self.assertTrue(seq.cancel("tab"))
            with self.assertRaises(ValueError):
                self.run_review(seq, blocked)
        finally:
            finish.set()
            worker.join(3)
        self.assertFalse(worker.is_alive())
        self.assertEqual(result, [None])

    def test_loss_of_ownership_drops_proof_but_close_failure_holds_rest(self):
        available = True
        def changes(*args, **kw):
            nonlocal available
            available = False
            return "verified_wlc", self.pin

        seq = preview.RegistrationPreviewSequence(self.book)
        self.assertIsNone(self.run_review(seq, changes, lambda: available))
        closed = self.run_review(seq, lambda *a, **k: ("close_failed", None))
        self.assertEqual(closed["statuses"], ["close_failed", "not_attempted", "not_attempted"])

    def test_time_budget_prevents_additional_connections(self):
        now = 1.0
        def probe(*args, **kw):
            nonlocal now
            now += 4
            return "unreachable", None
        seq = preview.RegistrationPreviewSequence(self.book, clock=lambda:now,
                                                   budget=3, attempt_limit=2)
        result = self.run_review(seq, probe)
        self.assertEqual(result["statuses"], ["unreachable", "not_attempted", "not_attempted"])

    def test_accepted_recheck_invalidates_old_result_and_transport_error_holds_rest(self):
        seq = preview.RegistrationPreviewSequence(self.book)
        old = self.run_review(seq, lambda *a, **k: ("verified_wlc", self.pin))
        bindings = dict(owner="tab", revision=5, account_revision=self.inputs.account_revision,
                        hosts=self.inputs.hosts, username=self.inputs.username,
                        password=self.inputs.password, remember=self.inputs.remember)
        attempted = []
        def fails(host, *args, **kwargs):
            attempted.append(host)
            self.assertIsNone(self.book.consume(**bindings, receipt=old["receipt"]))
            raise OSError("synthetic private transport diagnostic")
        current = self.run_review(seq, fails)
        self.assertEqual(attempted, list(self.inputs.hosts[:1]))
        self.assertEqual(current["statuses"], ["close_failed", "not_attempted", "not_attempted"])
        self.assertNotIn("private", repr(current))
