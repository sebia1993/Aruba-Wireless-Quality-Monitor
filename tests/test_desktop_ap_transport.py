"""Synthetic desktop-slot tests. No network, credentials, or persisted captures."""
from dataclasses import replace
from threading import Event
import unittest
from unittest.mock import Mock

from awqm.ap_detail_cycle import Packet
from awqm.ap_detail_evidence import AP
from awqm.ap_detail_receipts import ReadScope
from awqm.cli_response import CliReply, ParseContext, ReceiveEvidence
from awqm.desktop_ap_receipts import ClientSnapshot
from awqm.desktop_ap_transport import read_focus
from awqm.worker import ControllerWorker, PARSERS
from tools.fixtures.fixture_session import fixtures


ASSOC = "show ap association"
BSS = "show ap bss-table"
RADIO = "show ap radio-summary"
DETAIL = "show ap debug client-table"


class FocusTransportTests(unittest.TestCase):
    def setUp(self):
        self.now = 500
        self.current = True
        self.calls = []
        self.name, self.raw = fixtures(1)
        self.scope = ReadScope(AP("group", "physical"), self.name, "slot", "epoch", "binding")
        self.worker = ControllerWorker("slot", None, clock=lambda: self.now, wall=lambda: self.now,
                                       enable_bss=True, live_detail=True)
        self.worker.generation = 2
        self.shell = self.worker.session = Mock(stopped=Event(), run_response=self.respond)
        self.protection = self.worker.schedule.protection
        self.protection.cpu(20, self.now)
        self.mapper = Mock()
        self.mapper.packet.return_value = Packet(501, (), None, (), False, frozenset(), (0, 0))
        self.after_send = lambda reply: reply
        for name in (ASSOC, BSS, RADIO):
            self.cache(name)

    def reply(self, name):
        return CliReply(self.raw[name], ReceiveEvidence(name, source="ssh", sequence=8 + len(self.calls),
                                                       echo_status="matched", prompt_status="matched"))

    def cache(self, name, age=0):
        reply = self.reply(name)
        ctx = ParseContext.from_reply(reply)
        rows = PARSERS[name](reply.text, context=ctx)
        self.worker._record(name, "success", rows, diagnostics=ctx.diagnostics, observed_at=self.now-age)

    def respond(self, name, *, target, timeout, idle_timeout):
        self.calls.append((name, target, timeout, idle_timeout))
        self.now += 1
        return self.after_send(self.reply(name))

    def read(self, *, deadline=530, scope=None):
        return read_focus(self.worker, self.shell, scope or self.scope, valid=lambda: self.current,
                          deadline=deadline, mapper=self.mapper, direction=None, radio_ids={("5GHz", 44): "r"})

    def test_reuses_current_complete_identity_and_borrows_only_the_slot(self):
        self.cache(ASSOC, age=2)
        self.assertIs(self.read(), self.mapper.packet.return_value)
        self.assertEqual(self.calls, [(DETAIL, self.name, 10, 10)])
        (scope, received), kwargs = self.mapper.packet.call_args
        self.assertIsInstance(received, ClientSnapshot)
        self.assertEqual((scope, received.scope, len(received.rows), received.sequence, received.received_at),
                         (self.scope, self.scope, 8, 9, 501))
        self.assertFalse(hasattr(received, "reply"))
        self.assertEqual(kwargs["identity_at"], 498)
        for key, name in (("associations", ASSOC), ("bsses", BSS), ("radios", RADIO)):
            self.assertEqual(kwargs[key], self.worker.latest[name].data)
        self.assertEqual(kwargs["radio_ids"], {("5GHz", 44): "r"})
        self.assertIsNone(kwargs["direction"])
        self.assertEqual(self.protection.budget(self.now, 60, True), 1)
        self.assertFalse(self.worker.detail_latest)
        self.assertNotIn(DETAIL, self.worker.latest)

    def test_old_or_incomplete_identity_refreshes_under_shared_budget_without_overwriting_base(self):
        self.cache(ASSOC, age=11)
        self.worker.latest[BSS].data.pop()
        self.protection.account(496, 500, True)
        self.read(deadline=505)
        self.assertEqual(self.calls, [(ASSOC, None, 5, 5), (BSS, None, 4, 4), (DETAIL, self.name, 3, 3)])
        kwargs = self.mapper.packet.call_args.kwargs
        self.assertEqual((kwargs["identity_at"], len(kwargs["bsses"])), (501, 4))
        self.assertEqual(self.worker.latest[ASSOC].observed_at, 489)
        self.assertEqual(len(self.worker.latest[BSS].data), 3)
        self.assertEqual(self.protection.budget(self.now, 60, True), 7)

    def test_stale_generation_and_failed_latest_attempt_are_never_reused(self):
        self.worker.generation += 1
        self.cache(RADIO)
        self.cache(BSS)
        self.worker._record(BSS, "parse_error")
        self.read()
        self.assertEqual([call[0] for call in self.calls], [ASSOC, BSS, DETAIL])

    def test_no_wire_read_with_changed_scope_protection_pause_or_exhausted_budgets(self):
        for change in (
            lambda: setattr(self.worker, "session", None),
            lambda: setattr(self.worker, "maintenance_requested", True),
            lambda: setattr(self.worker.schedule, "paused", True),
            lambda: setattr(self, "current", False),
            lambda: self.shell.stopped.set(),
            lambda: self.protection.cpu(70, self.now),
            lambda: self.protection.account(490, 500, True),
            lambda: self.protection.account(350, 500),
            lambda: self.worker.detail_disabled.add(DETAIL),
            lambda: self.cache(RADIO, age=91),
            lambda: setattr(self, "scope", replace(self.scope, name="unsafe\nname")),
            lambda: setattr(self, "scope", replace(self.scope, controller="other")),
        ):
            with self.subTest(change=change):
                self.setUp()
                change()
                with self.assertRaises((OSError, ValueError, RuntimeError)):
                    self.read()
                self.assertFalse(self.calls)
        self.setUp()
        with self.assertRaises(TimeoutError):
            self.read(deadline=500.5)
        self.assertFalse(self.calls)

    def test_revocation_or_stop_after_dispatch_discards_output_and_charges_elapsed_time(self):
        for change in (lambda: setattr(self, "current", False), lambda: self.shell.stopped.set(),
                       lambda: setattr(self.worker, "generation", 3), lambda: self.protection.cpu(72, self.now)):
            with self.subTest(change=change):
                self.setUp()
                self.cache(ASSOC, age=15)
                self.after_send = lambda reply: change() or reply
                with self.assertRaises((OSError, RuntimeError)):
                    self.read()
                self.assertEqual([x[0] for x in self.calls], [ASSOC])
                self.mapper.packet.assert_not_called()
                self.assertEqual(self.protection.budget(self.now, 60, True), 1)

    def test_invalid_boundaries_and_truncated_detail_do_not_reach_mapper(self):
        for change in ({"source": "legacy"}, {"prompt_status": "lost"}, {"command_key": BSS},
                       {"sequence": None}, {"echo_status": "mismatch"}):
            with self.subTest(change=change):
                self.after_send = lambda reply: replace(reply, evidence=replace(reply.evidence, **change))
                with self.assertRaises(ValueError):
                    self.read()
        self.after_send = lambda reply: replace(reply, text=reply.text.split("UAPSD:")[0])
        with self.assertRaises(ValueError):
            self.read()
        self.mapper.packet.assert_not_called()

    def test_exhausted_budget_after_supporting_read_stops_before_detail(self):
        self.cache(ASSOC, age=15)
        self.protection.account(491, 500, True)
        with self.assertRaises(TimeoutError):
            self.read()
        self.assertEqual(self.calls, [(ASSOC, None, 1, 1)])
        self.assertEqual(self.protection.budget(self.now, 60, True), 10)
        self.mapper.packet.assert_not_called()

    def test_late_response_is_discarded_even_if_the_shell_returns_a_table(self):
        with self.assertRaises(TimeoutError):
            self.read(deadline=501)
        self.assertEqual(self.calls, [(DETAIL, self.name, 1, 1)])
        self.mapper.packet.assert_not_called()

    def test_denial_is_not_retried_and_never_mutates_the_routine_schedule(self):
        self.cache(BSS, age=70)
        self.raw[BSS] = "Permission denied"
        for _ in range(2):
            with self.assertRaises(PermissionError):
                self.read()
        self.assertEqual(self.calls, [(BSS, None, 10, 10)])
        self.assertNotIn(BSS, self.worker.disabled)
        self.mapper.packet.assert_not_called()

    def test_wire_error_is_sanitized_and_accounted(self):
        def disconnect(reply):
            raise EOFError("private response")
        self.after_send = disconnect
        with self.assertRaises(ConnectionError) as error:
            self.read()
        self.assertNotIn("private", str(error.exception))
        self.assertEqual(self.protection.budget(self.now, 60, True), 1)
        self.mapper.packet.assert_not_called()
