"""Phase 1 tests: 2-stage SSH admission, per-device close isolation, algorithm diagnostics, and telemetry."""
from pathlib import Path
import shutil
from tempfile import TemporaryDirectory
import threading
import time
import unittest
from unittest.mock import Mock, patch

import paramiko

from awqm.collection_owner import CollectionBusy
from awqm.collector import PinnedSSH, SSH_CONNECT_TIMEOUT
from awqm.device_monitor import DeviceMonitor
from awqm.device_profiles import DeviceProfile, Profiles, _DeviceSocket, open_session
from awqm.device_web import DeviceWeb
from awqm.internal_diagnostics import (
    record_suppressed_exception,
    reset_suppressed_exceptions,
    suppressed_exception_snapshot,
)
from awqm.local_capture import CaptureStore
from awqm.local_diagnostics import LocalDiagnostics
from awqm.ssh_shell import (
    SSH_ALGORITHM_INCOMPATIBLE,
    SSHAlgorithmIncompatible,
    is_ssh_algorithm_incompatible,
)
from awqm.tray_status import LocalTraySnapshot, TrayInput, derive_tray_presentation
from tools.fixtures.fixture_session import FixtureSession


def _profile(index):
    return DeviceProfile(f"WLC-{index}", f"192.0.2.{index}", "common")


def _until(check, timeout=5.0):
    deadline = time.monotonic() + timeout
    while not check():
        if time.monotonic() >= deadline:
            raise AssertionError("condition did not complete before deadline")
        time.sleep(0.01)


class Phase1SSHHardeningTests(unittest.TestCase):
    def setUp(self):
        reset_suppressed_exceptions()

    def test_stage1_unreachable_timeout_then_stage2_bounded_parallel_under_10s(self):
        """Front unreachable WLC fails Stage 1 fast; healthy WLCs connect in bounded parallel < 10s."""
        hosts = [f"192.0.2.{i}" for i in range(1, 9)]
        lock = threading.Lock()
        active = 0
        peak_stage1 = 0
        peak_stage2 = 0
        stage2_seen = False
        first_order = []

        def connect(profile, password, *, stopped):
            nonlocal active, peak_stage1, peak_stage2, stage2_seen
            with lock:
                first_order.append(profile.id)
                active += 1
                if not stage2_seen:
                    peak_stage1 = max(peak_stage1, active)
                else:
                    peak_stage2 = max(peak_stage2, active)
            try:
                if profile.id == "WLC-1":
                    # Simulate front unreachable WLC timing out fast.
                    time.sleep(0.15)
                    raise TimeoutError("SSH 연결 제한 시간이 지났습니다.")
                if profile.id == "WLC-2":
                    # Stage 1 succeeds on WLC-2, unlocking Stage 2 bounded parallel.
                    time.sleep(0.05)
                    with lock:
                        stage2_seen = True
                    return FixtureSession(2)
                # Stage 2 WLCs overlap concurrently (up to max_concurrent_logins=4).
                time.sleep(0.12)
                return FixtureSession(int(profile.id.split("-")[1]))
            finally:
                with lock:
                    active -= 1

        with TemporaryDirectory() as root:
            store = Profiles(Path(root) / "desktop")
            monitor = DeviceMonitor(connect, interval=60, max_concurrent_logins=4)
            web = DeviceWeb(store, monitor)
            try:
                started = time.monotonic()
                web.dispatch({
                    "action": "configure",
                    "hosts": hosts,
                    "username": "common",
                    "password": "fixture-only",
                    "remember": False,
                })
                web.dispatch({"action":"start_all"})
                _until(
                    # Poll in-memory readiness before taking the login lock for a full SQLite-backed snapshot.
                    lambda: all(monitor.state(f"WLC-{i}")["observed_at"] is not None for i in range(2, 9))
                    and not web.dispatch({"action": "read", "id": "WLC-2", "table": "AP", "page": 0})["testing"],
                    timeout=5.0,
                )
                elapsed = time.monotonic() - started
                self.assertLess(elapsed, 10.0)
                # Stage 1 was strictly serial: WLC-1 first, then WLC-2 alone.
                self.assertEqual(first_order[:2], ["WLC-1", "WLC-2"])
                self.assertEqual(peak_stage1, 1)
                # Stage 2 ran in bounded parallel (> 1 and <= 4).
                self.assertGreaterEqual(peak_stage2, 2)
                self.assertLessEqual(peak_stage2, 4)
            finally:
                web.close()

    def test_wrong_password_halts_immediately_without_parallel_attempts(self):
        attempts = []

        def connect(profile, password, *, stopped):
            attempts.append(profile.id)
            raise paramiko.AuthenticationException("Authentication failed.")

        with TemporaryDirectory() as root:
            store = Profiles(Path(root) / "desktop")
            monitor = DeviceMonitor(connect, max_concurrent_logins=4)
            web = DeviceWeb(store, monitor)
            try:
                web.dispatch({
                    "action": "configure",
                    "hosts": [f"192.0.2.{i}" for i in range(1, 6)],
                    "username": "common",
                    "password": "wrong-fixture-password",
                    "remember": False,
                })
                web.dispatch({"action":"start_all"})
                _until(lambda: not web.dispatch({"action": "read", "id": "WLC-1", "table": "AP", "page": 0})["testing"])
                snapshot = web.dispatch({"action": "read", "id": "WLC-1", "table": "AP", "page": 0})
                self.assertEqual(attempts, ["WLC-1"])
                self.assertEqual(snapshot["slots"][0]["test_status"], "auth_failed")
                self.assertEqual([s["test_status"] for s in snapshot["slots"][1:]], ["skipped"] * 4)
            finally:
                web.close()

    def test_session_and_poll_concurrency_caps_enforced(self):
        gate = threading.Event()
        lock = threading.Lock()
        in_poll = 0
        peak_poll = 0

        class SlowPollSession(FixtureSession):
            def run(self, command, **kwargs):
                nonlocal in_poll, peak_poll
                if command == "show cpuload":
                    with lock:
                        in_poll += 1
                        peak_poll = max(peak_poll, in_poll)
                    time.sleep(0.08)
                    with lock:
                        in_poll -= 1
                return super().run(command, **kwargs)

        monitor = DeviceMonitor(
            lambda p, pw, *, stopped: SlowPollSession(int(p.id.split("-")[1])),
            interval=60,
            max_concurrent_logins=4,
            max_concurrent_polls=2,
            max_sessions=3,
        )
        self.addCleanup(monitor.close)
        self.addCleanup(gate.set)
        f1 = monitor.start(_profile(1), "pw")
        self.assertEqual(f1.result(3), "success")
        f2 = monitor.start(_profile(2), "pw")
        f3 = monitor.start(_profile(3), "pw")
        self.assertEqual(f2.result(3), "success")
        self.assertEqual(f3.result(3), "success")
        _until(lambda: all(monitor.state(f"WLC-{i}")["observed_at"] is not None for i in (1, 2, 3)))
        # 4th simultaneous session hits max_sessions=3 cap cleanly.
        with self.assertRaises(CollectionBusy) as caught:
            monitor.start(_profile(4), "pw")
        self.assertEqual(caught.exception.reason, "session_limit")
        self.assertLessEqual(peak_poll, 2)

    def test_connect_timeout_separated_from_command_timeout(self):
        self.assertGreaterEqual(SSH_CONNECT_TIMEOUT, 5)
        self.assertLessEqual(SSH_CONNECT_TIMEOUT, 10)
        ssh = PinnedSSH("192.0.2.1", "/nonexistent/known_hosts")
        self.assertEqual(ssh.connect_timeout, SSH_CONNECT_TIMEOUT)
        custom = PinnedSSH("192.0.2.1", "/nonexistent/known_hosts", connect_timeout=5)
        self.assertEqual(custom.connect_timeout, 5)
        with self.assertRaises(ValueError):
            PinnedSSH("192.0.2.1", "/nonexistent/known_hosts", connect_timeout=0)

    def test_close_failure_on_one_wlc_isolates_only_that_wlc_while_peer_polls_and_saves(self):
        """Task 1-2: session.close() exception on WLC-1 never stops WLC-2 polling or SQLite storage."""
        wlc2_polls = 0
        wlc1_close_should_fail = True

        class DropAndFailClose(FixtureSession):
            def __init__(self, index):
                super().__init__(index)
                self.cpu_count = 0

            def run(self, command, target=None, **kwargs):
                if command == "show cpuload":
                    self.cpu_count += 1
                    if self.cpu_count >= 2:
                        raise ConnectionResetError("fixture disconnect triggers close")
                if command not in self.responses:
                    return "% Invalid input detected at '^' marker."
                return super().run(command, target=target, **kwargs)

            def close(self):
                if wlc1_close_should_fail:
                    raise OSError("simulated stuck socket close")
                super().close()

        class CountingHealthy(FixtureSession):
            def run(self, command, target=None, **kwargs):
                nonlocal wlc2_polls
                if command == "show ap radio-summary":
                    wlc2_polls += 1
                if command not in self.responses:
                    return "% Invalid input detected at '^' marker."
                return super().run(command, target=target, **kwargs)

        normal_disk = shutil._ntuple_diskusage(100 * 1024**3, 30 * 1024**3, 70 * 1024**3)
        with TemporaryDirectory() as root:
            base = Path(root) / "desktop"
            profiles = Profiles(base)
            diagnostics = LocalDiagnostics(base / "data", profiles=profiles.list, usage=lambda _: normal_disk)
            monitor = DeviceMonitor(
                lambda p, pw, *, stopped: DropAndFailClose(1) if p.id == "WLC-1" else CountingHealthy(2),
                interval=0.05,
                diagnostics=diagnostics,
            )
            web = DeviceWeb(profiles, monitor)
            try:
                web.dispatch({
                    "action": "configure",
                    "hosts": ["192.0.2.1", "192.0.2.2"],
                    "username": "common",
                    "password": "fixture-only",
                    "remember": False,
                })
                web.dispatch({"action":"start_all"})
                # Wait for WLC-1 to disconnect, fail session.close(), and become isolated.
                _until(lambda: monitor.state("WLC-1")["isolated"] is True, timeout=5.0)
                st1 = monitor.state("WLC-1")
                self.assertEqual(st1["status"], "SSH 종료 확인 실패")
                self.assertEqual(st1["isolation_reason"], "close_failed")
                self.assertEqual(st1["error_code"], "close_failed")
                self.assertFalse(st1["running"])
                self.assertIn("WLC-1", monitor.isolated_devices())

                # WLC-2 MUST continue polling AND saving to SQLite after WLC-1 is isolated.
                polls_at_isolation = wlc2_polls
                _until(lambda: wlc2_polls >= polls_at_isolation + 2, timeout=5.0)
                st2 = monitor.state("WLC-2")
                self.assertTrue(st2["running"])
                self.assertFalse(st2["isolated"])
                self.assertIsNotNone(st2["observed_at"])

                # Snapshot exposes isolated state & allows operator retry on WLC-1.
                snap = web.dispatch({"action": "read", "id": "WLC-1", "table": "AP", "page": 0})
                slot1 = next(s for s in snap["slots"] if s["id"] == "WLC-1")
                slot2 = next(s for s in snap["slots"] if s["id"] == "WLC-2")
                self.assertTrue(slot1["isolated"])
                self.assertEqual(slot1["isolation_reason"], "close_failed")
                self.assertTrue(slot1["can_start"])
                self.assertFalse(slot2["isolated"])
                self.assertTrue(slot2["running"])

                # Verify diagnostic SQLite storage actually persisted WLC-2 radio rows without error.
                self.assertFalse(diagnostics.status()["storage_error"])
                radios = diagnostics.view().store.snapshot()["radios"]
                self.assertTrue(any(r.get("controller") == "WLC-2" for r in radios))

                # Operator retry on isolated WLC-1 clears isolation cleanly once close succeeds.
                wlc1_close_should_fail = False
                self.assertEqual(monitor.start(profiles.list()[0], "fixture-only", once=True).result(3), "success")
                _until(lambda: not monitor.state("WLC-1")["running"] and not monitor.state("WLC-1")["isolated"])
                self.assertEqual(monitor.isolated_devices(), {})

                # Suppressed exception telemetry captured the close failure without message leakage.
                telemetry = suppressed_exception_snapshot()
                locs = {e["location"]: e for e in telemetry["entries"]}
                self.assertIn("device_monitor.close_session", locs)
                self.assertEqual(locs["device_monitor.close_session"]["exception_type"], "OSError")
                self.assertNotIn("simulated stuck socket close", str(telemetry))
            finally:
                web.close()

    def test_ssh_algorithm_incompatibility_classified_without_downgrading_paramiko(self):
        """Task 1-3: IncompatiblePeer maps to ssh_algorithm_incompatible across SSH, monitor, web, and tray."""
        self.assertEqual(paramiko.__version__, "5.1.0")
        exc_kex = paramiko.ssh_exception.IncompatiblePeer("Incompatible ssh peer (no acceptable kex algorithm)")
        exc_hk = paramiko.ssh_exception.IncompatiblePeer("Incompatible ssh peer (no acceptable host key)")
        self.assertTrue(is_ssh_algorithm_incompatible(exc_kex))
        self.assertTrue(is_ssh_algorithm_incompatible(exc_hk))
        self.assertFalse(is_ssh_algorithm_incompatible(paramiko.AuthenticationException("Authentication failed.")))

        with TemporaryDirectory() as root:
            known = Path(root) / "known_hosts"
            key = paramiko.RSAKey.generate(2048)
            known.write_text(f"192.0.2.10 {key.get_name()} {key.get_base64()}\n", encoding="ascii")
            ssh = PinnedSSH("192.0.2.10", str(known))
            with (patch("awqm.collector.socket.create_connection", return_value=Mock()),
                  patch.object(paramiko.SSHClient, "connect", side_effect=exc_kex)):
                with self.assertRaises(SSHAlgorithmIncompatible) as caught:
                    ssh.connect("common", "fixture-only")
            self.assertEqual(caught.exception.reason_code, SSH_ALGORITHM_INCOMPATIBLE)

            # End-to-end through open_session -> DeviceMonitor -> DeviceWeb -> tray_status.
            store = Profiles(Path(root) / "desktop")
            attempts = []

            def failing_open(profile, password, *, stopped):
                attempts.append(profile.id)
                with (
                    patch.object(_DeviceSocket, "connect_device", return_value=None),
                    patch.object(paramiko.SSHClient, "connect", side_effect=exc_hk),
                ):
                    return open_session(profile, password, stopped=stopped)

            monitor = DeviceMonitor(failing_open, interval=0.05)
            web = DeviceWeb(store, monitor)
            try:
                web.dispatch({
                    "action": "configure",
                    "hosts": ["192.0.2.10"],
                    "username": "common",
                    "password": "fixture-only",
                    "remember": False,
                })
                web.dispatch({"action":"start_all"})
                _until(lambda: not web.dispatch({"action": "read", "id": "WLC-1", "table": "AP", "page": 0})["testing"])
                snap = web.dispatch({"action": "read", "id": "WLC-1", "table": "AP", "page": 0})
                slot = snap["slots"][0]
                self.assertEqual(slot["status"], "SSH 알고리즘 불일치")
                self.assertEqual(slot["error_code"], SSH_ALGORITHM_INCOMPATIBLE)
                self.assertEqual(slot["test_status"], SSH_ALGORITHM_INCOMPATIBLE)
                self.assertEqual(slot["cli"], "미실행")
                self.assertIn("알고리즘", slot["connection"])
                self.assertFalse(slot["running"])
                self.assertEqual(attempts, ["WLC-1"])  # Non-retryable

                tray = derive_tray_presentation(TrayInput(
                    local=LocalTraySnapshot(
                        monitored_ids=("WLC-1",),
                        devices=({
                            "id": "WLC-1",
                            "running": False,
                            "status": slot["status"],
                        },),
                    ),
                    now=time.time(),
                ))
                self.assertEqual(tray.phase, "ERROR")
                self.assertEqual(tray.reason_code, SSH_ALGORITHM_INCOMPATIBLE)
            finally:
                web.close()

    def test_suppressed_exception_telemetry_is_privacy_safe_and_bounded(self):
        secret = "SUPER-SECRET-PASSWORD-99999"
        record_suppressed_exception("diagnostic_web.request_thread", ValueError(f"bad token {secret}"))
        record_suppressed_exception("diagnostic_web.request_thread", ValueError(f"body {secret}"))

        # Also exercise instrumented local_capture callback suppression.
        store = CaptureStore()
        run = store.begin_recent("WLC-1", 0, "tok-1")
        run.on_discard(lambda: (_ for _ in ()).throw(RuntimeError(f"leak {secret}")))
        store.cancel_run(run)

        snap = suppressed_exception_snapshot()
        self.assertGreaterEqual(snap["total"], 3)
        rendered = str(snap)
        self.assertNotIn(secret, rendered)
        by_loc = {(e["location"], e["exception_type"]): e["count"] for e in snap["entries"]}
        self.assertEqual(by_loc[("diagnostic_web.request_thread", "ValueError")], 2)
        self.assertEqual(by_loc[("local_capture.discard_callback", "RuntimeError")], 1)


if __name__ == "__main__":
    unittest.main()
