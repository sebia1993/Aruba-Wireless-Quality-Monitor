import threading
import time
import unittest
from unittest.mock import patch

import paramiko

from awqm.cli_response import ParseDiagnostics
from awqm.device_monitor import DeviceMonitor
from awqm.ssh_shell import ShellError
from awqm.device_profiles import HostKeyMismatch
from test_device_monitor import Session, profile, until


class Dropped(Session):
    def run(self, command, **kwargs):
        if command == "show cpuload" and command in self.calls:
            raise ConnectionResetError("fixture lost transport")
        return super().run(command, **kwargs)


class DeviceReconnectTests(unittest.TestCase):
    def monitor(self, factory, *, delays=(.02, .04)):
        backoff = patch("awqm.device_monitor.BACKOFF", delays, create=True)
        backoff.start()
        self.addCleanup(backoff.stop)
        monitor = DeviceMonitor(factory, interval=.015)
        self.addCleanup(monitor.close)
        return monitor

    def test_initial_unreachable_retries_then_reuses_one_healthy_session(self):
        good = Session()
        attempts = []

        def factory(device, password, *, stopped):
            attempts.append(time.monotonic())
            if len(attempts) < 4:
                raise ConnectionRefusedError()
            return good

        monitor = self.monitor(factory)
        self.assertEqual(monitor.start(profile(), "synthetic").result(1), "unreachable")
        until(lambda: good.calls.count("show ap radio-summary") >= 2)
        self.assertEqual(len(attempts), 4)
        for i, lower in enumerate((.018, .038, .038)):
            self.assertGreaterEqual(attempts[i+1] - attempts[i], lower)

    def test_dropped_session_closes_before_replacement_and_name_refresh(self):
        old, new = Dropped(), Session()
        new.responses["show hostname"] = "hostname is renamed"
        sessions = []
        observations = []

        def factory(device, password, *, stopped):
            if sessions:
                self.assertTrue(old.closed)
            session = new if sessions else old
            sessions.append(session)
            return session

        monitor = self.monitor(factory)
        monitor.on_connection_result = lambda key, result: observations.append((result, monitor.state(key).get("hostname")))
        monitor.start(profile(), "synthetic")
        until(lambda: new.calls.count("show ap radio-summary") >= 2)
        self.assertEqual(sessions, [old, new])
        self.assertIn(("success", "renamed"), observations)

    def test_wire_limit_reconnects_only_after_close_without_retrying_isolated_command(self):
        class Limited(Session):
            def run(self, command, **kwargs):
                if command == "show ap radio-summary":
                    self.calls.append(command)
                    diag = ParseDiagnostics(command_key=command, reason_code="CAPTURE_INCOMPLETE",
                                            prompt_status="lost", source_kind="ssh")
                    diag.structure = {"collection_status": "byte_limit"}
                    raise ShellError("synthetic output limit", diagnostics=diag)
                return super().run(command, **kwargs)
        old, replacement = Limited(), Session()
        sessions = []
        def factory(device, password, *, stopped):
            if sessions:
                self.assertTrue(old.closed)
            session = replacement if sessions else old
            sessions.append(session)
            return session
        monitor = self.monitor(factory)
        monitor.start(profile(), "synthetic").result(1)
        until(lambda: "show ap active details" in replacement.calls)
        self.assertTrue(monitor.request_poll("WLC-1"))
        until(lambda: replacement.calls.count("show cpuload") >= 2)
        self.assertEqual(sessions, [old, replacement])
        self.assertEqual(old.calls.count("show ap radio-summary"), 1)
        self.assertNotIn("show ap radio-summary", replacement.calls)

    def test_close_and_stop_cancel_backoff_without_another_authentication(self):
        attempts = []
        def factory(device, password, *, stopped):
            attempts.append(device.id)
            raise TimeoutError()
        monitor = self.monitor(factory, delays=(60,))
        monitor.start(profile(), "synthetic")
        until(lambda: monitor.state("WLC-1").get("retry_at"))
        monitor.stop("WLC-1")
        until(lambda: monitor.ownership_state() == "idle")
        self.assertIsNone(monitor.state("WLC-1").get("retry_at"))
        self.assertEqual(attempts, ["WLC-1"])

    def test_shared_rejection_serializes_auth_and_blocks_pending_until_operator_retry(self):
        entered, release = threading.Event(), threading.Event()
        attempts = []
        def factory(device, password, *, stopped):
            attempts.append(device.id)
            if device.id == "WLC-1":
                entered.set()
                release.wait(2)
                raise paramiko.AuthenticationException("rejected")
            return Session()
        monitor = self.monitor(factory)
        self.addCleanup(release.set)
        first = monitor.start(profile(), "synthetic")
        self.assertTrue(entered.wait(1))
        queued = monitor.start(profile(2), "synthetic")
        release.set()
        self.assertEqual(first.result(1), "auth_failed")
        self.assertEqual(queued.result(1), "auth_blocked")
        self.assertEqual(attempts, ["WLC-1"])
        monitor.reset_login_block()
        self.assertEqual(monitor.start(profile(2), "corrected", once=True).result(1), "success")
        self.assertEqual(attempts, ["WLC-1", "WLC-2"])

    def test_key_mismatch_during_reconnect_invalidates_only_this_device(self):
        calls = []
        def factory(device, password, *, stopped):
            if device.id in calls:
                calls.append(device.id)
                raise HostKeyMismatch()
            calls.append(device.id)
            return Dropped() if device.id == "WLC-1" else Session(2)
        monitor = self.monitor(factory)
        # Seed recent captures for both WLC-1 and WLC-2; key_changed on WLC-1 must invalidate only WLC-1.
        for owner in ("WLC-1", "WLC-2"):
            r = monitor.captures.begin_recent(owner, monitor.captures.identity_epoch(owner), f"seed-{owner}")
            r.receive("show cpuload", raw=b"CPU-RAW", normalized="CPU-RAW", status="complete", page_transitions=0, prompt_seen=True)
            r.finish("show cpuload", "CPU-RAW", {"blocks": []}, {"command_key": "show cpuload"}, status="parsed")
            monitor.captures.publish_recent(r)
        epoch1 = monitor.captures.identity_epoch("WLC-1")
        epoch2 = monitor.captures.identity_epoch("WLC-2")
        monitor.start(profile(), "synthetic")
        monitor.start(profile(2), "synthetic")
        until(lambda: monitor.state("WLC-1")["status"] == "SSH 키 불일치")
        self.assertIsNone(monitor.state("WLC-1").get("hostname"))
        self.assertFalse(monitor.state("WLC-1")["tables"])
        self.assertTrue(monitor.state("WLC-2")["running"])
        self.assertEqual(calls.count("WLC-2"), 1)
        self.assertGreater(monitor.captures.identity_epoch("WLC-1"), epoch1)
        self.assertIsNone(monitor.captures.recent_metadata("WLC-1", "show cpuload"))
        self.assertEqual(monitor.captures.identity_epoch("WLC-2"), epoch2)
        self.assertIsNotNone(monitor.captures.recent_metadata("WLC-2", "show cpuload"))
    def test_background_rejection_cancels_other_backoffs_without_touching_healthy_session(self):
        recover = threading.Event()
        attempts = []
        def factory(device, password, *, stopped):
            attempts.append(device.id)
            if device.id == "WLC-2":
                raise TimeoutError()
            if device.id == "WLC-3":
                recover.wait(1)
                raise paramiko.AuthenticationException("rejected")
            return Session()
        monitor = self.monitor(factory, delays=(60,))
        self.addCleanup(recover.set)
        monitor.start(profile(), "synthetic").result(1)
        self.assertEqual(monitor.start(profile(2), "synthetic").result(1), "unreachable")
        denied = monitor.start(profile(3), "synthetic")
        recover.set()
        self.assertEqual(denied.result(1), "auth_failed")
        until(lambda: not monitor.state("WLC-2")["running"])
        self.assertTrue(monitor.state("WLC-1")["running"])
        self.assertEqual(attempts, ["WLC-1", "WLC-2", "WLC-3"])

    def test_stop_or_service_handoff_during_retry_keeps_process_guard_until_socket_closes(self):
        connected, release = threading.Event(), threading.Event()
        class SlowClose(Session):
            def close(self):
                connected.set()
                release.wait(2)
                super().close()

        opened = []
        def factory(device, password, *, stopped):
            opened.append(device.id)
            if len(opened) == 1:
                raise TimeoutError()
            return SlowClose()
        monitor = self.monitor(factory)
        self.addCleanup(release.set)
        monitor.start(profile(), "synthetic")
        until(lambda: monitor.state("WLC-1")["observed_at"] is not None)
        monitor.stop_all()
        self.assertTrue(connected.wait(1))
        self.assertEqual(monitor.ownership_state(), "draining")
        release.set()
        until(lambda: monitor.ownership_state() == "idle")
        self.assertEqual(len(opened), 2)
    def test_transport_loss_during_authentication_does_not_latch_the_shared_account(self):
        for reason in ("Authentication failed: transport shut down or saw EOF", "Authentication timeout."):
            with self.subTest(reason=reason):
                attempts = []
                def factory(device, password, *, stopped):
                    attempts.append(device.id)
                    if len(attempts) == 1:
                        raise paramiko.AuthenticationException(reason)
                    return Session()
                monitor = self.monitor(factory)
                self.assertEqual(monitor.start(profile(), "synthetic").result(1), "unreachable")
                until(lambda: monitor.state("WLC-1")["observed_at"])
                self.assertEqual(attempts, ["WLC-1", "WLC-1"])
                monitor.close()

    def test_healthy_peer_can_reconnect_after_explicit_shared_account_reset(self):
        drop = threading.Event()
        class ControlledDrop(Session):
            def run(self, command, **kwargs):
                if command == "show cpuload" and drop.is_set():
                    raise ConnectionResetError()
                return super().run(command, **kwargs)

        good, restored = ControlledDrop(), Session()
        attempts = []
        def factory(device, password, *, stopped):
            attempts.append(device.id)
            if device.id == "WLC-2":
                raise paramiko.AuthenticationException("rejected")
            return good if attempts.count("WLC-1") == 1 else restored

        monitor = self.monitor(factory)
        monitor.start(profile(), "synthetic").result(1)
        self.assertEqual(monitor.start(profile(2), "synthetic").result(1), "auth_failed")
        monitor.reset_login_block()
        drop.set()
        until(lambda: "show ap radio-summary" in restored.calls)
        self.assertEqual(attempts, ["WLC-1", "WLC-2", "WLC-1"])

    def test_hostname_stream_limit_and_decoding_errors_stop_without_retry(self):
        from awqm.ssh_shell import ShellError
        for issue in (ShellError("CLI response size limit"), UnicodeDecodeError("utf-8", b"\xff", 0, 1, "invalid")):
            with self.subTest(issue=type(issue).__name__):
                class Broken(Session):
                    def run(self, command, **kwargs):
                        if command == "show hostname":
                            raise issue
                        return super().run(command, **kwargs)
                sessions = []
                def factory(device, password, *, stopped):
                    session = Broken()
                    sessions.append(session)
                    return session
                monitor = self.monitor(factory, delays=(60,))
                self.assertEqual(monitor.start(profile(), "synthetic").result(1), "failed")
                self.assertFalse(monitor.state("WLC-1")["running"])
                self.assertEqual(monitor.state("WLC-1")["hostname_status"], "stream_error")
                self.assertEqual(len(sessions), 1)
                self.assertTrue(sessions[0].closed)

    def test_socket_drop_during_shell_open_keeps_stage_and_retries_once(self):
        from awqm.device_profiles import _DeviceSSH, open_session
        from awqm.ssh_shell import ShellSession
        sessions = []
        def factory(device, password, *, stopped):
            sessions.append(device.id)
            if len(sessions) == 1:
                with patch.object(_DeviceSSH, "connect"), patch.object(ShellSession, "open", side_effect=EOFError()):
                    return open_session(device, password, stopped=stopped)
            return Session()
        monitor = self.monitor(factory, delays=(.1,))
        self.assertEqual(monitor.start(profile(), "synthetic").result(1), "failed")
        state = monitor.state("WLC-1")
        self.assertIn("CLI 열기", state["cli"])
        self.assertIsNotNone(state.get("retry_at"))
        until(lambda: monitor.state("WLC-1")["observed_at"])
        self.assertEqual(len(sessions), 2)
