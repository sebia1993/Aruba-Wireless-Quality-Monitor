"""Exercise one approved AP client read on a real parser and a synthetic SSH stream."""
from contextlib import ExitStack
from dataclasses import replace
import json
import threading
import unittest
from unittest.mock import patch

from awqm.cli_response import CliReply, ReceiveEvidence
from awqm.desktop_client_table import _parse
from awqm.desktop_clients import dispatch
from awqm.diagnostic import COMMANDS
from awqm.hang_roles import MD
from test_desktop_ap_focus import D01, DesktopFixture
from tools.fixtures.fixture_session import table


class OneShotTests(DesktopFixture, unittest.TestCase):
    def setUp(self):
        self.configure(self.enterContext(ExitStack()))
        self.raw = self.shell
        # The fixture originates on this exact management endpoint.
        inventory = "show ap database long"
        self.raw.responses[inventory] = self.raw.responses[inventory].replace("198.51.100.1 ", "192.0.2.1    ")
        self.gate = self.web.monitor.role_gate
        self.gate.probe = lambda *_: (MD, "verified")
        self.shell = self.gate.admit(self.raw, self.gate.prepare(self.profile.id, self.profile.host))
        self.live = True
        self.start()

    def call(self, action="status", *, token=None, owner="local-session"):
        return self.diag.client_table(action, token or self.token, owner=owner, valid=lambda:self.live)

    def test_scoped_dispatch_cancels_without_an_ap_publication_and_invalidates_on_scope_revision(self):
        def action(kind, **fields):
            return dispatch(self.web, dict(action=kind, ap_token=self.token, **fields),
                            owner="local-session", authorized=lambda: self.live)

        self.assertEqual(action("status", controller="WLC-2")["status"], "blocked")
        self.assertEqual(action("request")["status"], "pending")
        with patch("awqm.desktop_clients._published_aps", side_effect=AssertionError("no active AP")):
            self.assertEqual(action("cancel", controller="WLC-2"),
                             dict(status="cancelled", reason="cancelled", command_count=0))
        self.round(5)
        self.assertEqual(action("request")["status"], "pending")
        self.web.observation_scope_revision += 1
        self.round(5)
        self.assertFalse(self.details())
        self.assertEqual(action("status")["reason"], "expired")
        self.assertEqual(action("request")["status"], "pending")
        self.round(5)
        result = action("status")
        self.assertEqual(self.details(), [self.raw.ap])
        self.assertEqual((result["status"], result["command_count"]), ("success", 1))
        self.assertEqual(result["rows"][0]["masked_mac"], "**:**:**:**:00:01")
        self.assertNotIn("02:00:00:01:00:01", json.dumps(result))

    def test_table_tracks_its_own_controller_during_partial_resume(self):
        def action(kind):
            return dispatch(self.web, dict(action=kind, ap_token=self.token, controller=self.profile.id),
                            owner="local-session", authorized=lambda: self.live)

        other = replace(self.profile, id="WLC-2", host="192.0.2.2")
        self.web._paused_targets = (other,)
        self.assertEqual(action("request")["status"], "pending")
        self.round(5)
        self.assertEqual(action("status")["status"], "success")
        self.assertEqual(self.details(), [self.raw.ap])
        self.web._paused_targets = (other, self.profile)
        self.assertEqual(action("status"), dict(status="blocked", reason="paused"))

    def test_pause_of_table_owner_aborts_pending_read(self):
        def action(kind):
            return dispatch(self.web, dict(action=kind, ap_token=self.token),
                            owner="local-session", authorized=lambda: self.live)

        self.assertEqual(action("request")["status"], "pending")
        self.web._paused_targets = (self.profile,)
        self.round(5)
        self.assertFalse(self.details())
        self.assertEqual(action("request"), dict(status="blocked", reason="paused"))

    def test_read_has_zero_cli_request_reuses_slot_one_client_table_no_support_commands(self):
        calls = list(self.raw.calls)
        self.assertEqual(self.call()["status"], "ready")
        first = self.call("request")
        self.assertEqual((first["status"], first["reason"], first["command_count"]), ("pending", "awaiting_round", 0))
        for _ in range(2):
            self.assertEqual(self.call("request"), first)
            self.assertEqual(self.call(), first)
        self.assertEqual(self.call("request", owner="other-session")["reason"], "busy")
        self.assertEqual(self.raw.calls, calls)
        self.round(30, commands=COMMANDS[:3])
        self.assertEqual(self.details(), [])
        self.assertEqual(self.call()["status"], "pending")
        before = len(self.raw.calls)
        self.round(61)
        emitted = self.raw.calls[before:]
        self.assertEqual(self.details(), [self.raw.ap])
        self.assertEqual([c for c, _ in emitted if c.startswith("show ap debug")], [D01])
        self.assertNotIn("show version", [c for c, _ in emitted])
        reply = self.call()
        self.assertEqual((reply["status"], reply["command_count"], reply["observed_at"]), ("success", 1, self.now))
        self.assertEqual(reply["rows"][0], dict(masked_mac="**:**:**:**:00:01", health=90,
                                                tx_rate=600, rx_rate=54, ack_snr=35, phy=None))
        self.assertNotIn("02:00:00:01:00:01", json.dumps(reply))
        self.assertNotIn("02:ff:00", json.dumps(reply))
        self.assertEqual(self.call("request"), reply)
        self.assertEqual(self.call(owner="other-session")["rows"], [])
        self.assertEqual(self.details(), [self.raw.ap])
        self.assertNotIn(D01, self.worker.detail_latest)
        for path in self.diag.root.rglob("*"):
            if path.is_file():
                try:
                    contents = path.read_bytes()
                except PermissionError as error:
                    # Keep the privacy assertion strict; identify the blocked
                    # fixture file without printing its contents or profile path.
                    raise AssertionError(
                        f"synthetic persistence scan could not read {path.name}; "
                        f"errno={error.errno}, winerror={getattr(error,'winerror',None)}"
                    ) from None
                self.assertNotIn(b"02:00:00:01:00:01", contents, path.name)
        self.now = reply["expires_at"]
        self.assertEqual(self.call()["reason"], "expired")

    def test_core_only_missing_live_approvals_and_arbitrary_mac_or_name_cannot_authorize(self):
        self.diag.core_only = True
        self.assertEqual(self.call("request")["reason"], "core_only")
        self.diag.core_only = False
        for token in ("02:00:00:01:00:01", self.raw.ap, "a"*32):
            self.assertEqual(self.call("request", token=token)["status"], "blocked")
        (self.config / "client-validation.json").unlink()
        self.assertEqual(self.call("request")["reason"], "approval_required")
        self.assertEqual(self.details(), [])

    def test_registration_role_and_session_receipt_required(self):
        self.web.profiles.set_device_role(self.profile, "mm")
        self.assertEqual(self.call("request")["reason"], "role_unverified")
        self.web.profiles.set_device_role(self.profile, "wlc")
        self.assertEqual(self.call("request")["status"], "pending")
        self.gate.revoke_session(self.profile.id)
        self.assertEqual(self.call()["reason"], "role_unverified")
        self.assertEqual(self.call()["rows"], [])
        self.assertFalse(self.details())

    def test_threshold_budget_and_competing_worker(self):
        guard = self.worker.schedule.protection
        for value in (None, 70, 99):
            guard.cpu(value, self.worker.clock())
            self.assertEqual(self.call("request")["reason"], "cpu_protection")
        for _ in range(3):
            guard.cpu(10, self.worker.clock())
        with self.worker.lock:
            self.assertEqual(self.call("request")["reason"], "busy")
        t = self.worker.clock()
        guard.account(t-11, t, True)
        self.assertEqual(self.call("request")["reason"], "budget_deferred")
        self.assertFalse(self.details())

    def test_cpu_rise_after_request_cancels_instead_of_resuming(self):
        self.assertEqual(self.call("request")["status"], "pending")
        self.raw.responses["show cpuload"] = "user 50%, system 20%, idle 30%"
        self.round(30)
        self.assertEqual(self.call()["reason"], "cpu_protection")
        self.raw.responses["show cpuload"] = "user 10%, system 10%, idle 80%"
        self.round(30)
        self.assertEqual(self.details(), [])

    def test_owner_handoff_cancel_expiry_and_revocation(self):
        self.call("request")
        self.assertEqual(self.call("cancel")["status"], "cancelled")
        self.round(5)
        self.call("request")
        self.diag.clear_client_tables("local-session")
        self.round(5)
        self.call("request")
        self.live = False
        self.round(5)
        self.live = True
        self.call("request")
        self.round(181)
        self.assertEqual(self.call()["reason"], "expired")
        self.assertEqual(self.details(), [])

    def test_manual_policy_removed_between_click_and_dispatch(self):
        self.call("request")
        (self.config / "manual-detail.json").write_text('{"version":1,"enabled":false}', encoding="utf-8")
        self.round(61)
        self.assertEqual(self.call()["reason"], "approval_required")
        self.assertFalse(self.details())

    def test_resolved_target_moves_to_different_owner(self):
        self.call("request")
        key = "show ap database long"
        self.raw.responses[key] = self.raw.responses[key].replace("192.0.2.1 ", "192.0.2.9 ")
        self.round(61)
        self.assertEqual(self.call()["status"], "cancelled")
        self.assertEqual(self.details(), [])

    def test_rejected_reply_is_not_retried(self):
        original = self.raw.run_response

        def denied(name, **options):
            reply = original(name, **options)
            return replace(reply, text="Permission denied") if name == D01 else reply

        self.call("request")
        with patch.object(self.raw, "run_response", denied):
            self.round(60)
        self.assertEqual((self.call()["reason"], self.call()["command_count"]), ("permission_denied", 1))
        self.round(61)
        self.assertEqual(self.details(), [self.raw.ap])
        self.assertEqual(self.call("request")["reason"], "permission_denied")

    def test_invalid_table_is_reported_without_a_second_read(self):
        original = self.raw.run_response

        def invalid(name, **options):
            reply = original(name, **options)
            return replace(reply, text="unmapped synthetic table") if name == D01 else reply

        self.call("request")
        with patch.object(self.raw, "run_response", invalid):
            self.round(60)
        self.assertEqual((self.call()["reason"], self.call()["command_count"]), ("parse_error", 1))
        self.assertEqual(self.call()["rows"], [])
        self.round(61)
        self.assertEqual(self.details(), [self.raw.ap])

    def test_pending_is_blocked_by_existing_focus_and_stopped_slot(self):
        host = self.diag.focus_host
        binding = host.active_receipt(self.token)
        self.assertEqual(host.designate_bound(binding)[0], 202)
        self.assertEqual(self.call("request")["reason"], "busy")
        host.disconnect(self.profile.id)
        self.assertEqual(self.call("request")["status"], "pending")
        self.stop.set()
        self.assertEqual(self.call()["reason"], "paused")
        self.assertFalse(self.details())

    def test_session_cancel_while_wire_inflight_drops_the_late_result(self):
        entered = threading.Event()
        release = threading.Event()
        original = self.raw.run_response

        def delay(name, **options):
            if name == D01:
                entered.set()
                release.wait(4)
            return original(name, **options)

        self.call("request")
        with patch.object(self.raw, "run_response", delay):
            thread = threading.Thread(target=self.round)
            thread.start()
            try:
                self.assertTrue(entered.wait(3))
                self.assertEqual(self.call("request")["status"], "running")
                self.diag.clear_client_tables("local-session")
            finally:
                release.set()
                thread.join(4)
        self.assertFalse(thread.is_alive())
        self.assertEqual(self.call()["rows"], [])
        self.assertEqual(self.details(), [self.raw.ap])

    def test_phy_allowlist_and_partial_or_untrusted_replies(self):
        fields = ["MAC", "ESSID", "BSSID", "Assoc_State", "Tx_Pkts", "Rx_Pkts", "PHY"]
        values = ["02:00:00:01:00:01", "private", "02:ff:00:01:00:01", "Associated", 2, 3]
        ev = ReceiveEvidence(D01, source="ssh", sequence=5, prompt_status="matched", echo_status="matched")
        for phy, expected in (("HE80", "HE80"), ("secret", None)):
            legend = "UAPSD:" + self.raw.responses[D01].split("UAPSD:", 1)[1]
            text = table("Client Table", fields, [[*values, phy]], legend)
            reason, rows, truncated = _parse(CliReply(text, ev))
            self.assertIsNone(reason)
            self.assertEqual(rows[0]["phy"], expected)
            self.assertIsNone(rows[0]["health"])
            self.assertNotIn("private", str(rows))
            self.assertFalse(truncated)
        self.assertEqual(_parse(CliReply("Invalid input", ev))[0], "unsupported")
        self.assertEqual(_parse(CliReply("", replace(ev, prompt_status="lost")))[0], "parse_error")
