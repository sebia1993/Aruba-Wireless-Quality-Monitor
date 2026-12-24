"""The collector can take over a vetted transport without a second login."""
from contextlib import contextmanager
from threading import Event
from time import monotonic
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from awqm.device_monitor import CollectionBusy, DeviceMonitor
from awqm.device_profiles import DeviceProfile
from awqm.registration_preview import _AttemptStop

PIN = "SHA256:" + "A" * 43
HOST = "192.0.2.1"


class ReviewedShell:
    host_key_fingerprint = PIN

    def __init__(self):
        self.closed = Event()

    def close(self):
        self.closed.set()


class Gate:
    def prepare(self, slot, host, *, resource_only):
        assert (slot, host, resource_only) == ("WLC-1", HOST, False)
        return SimpleNamespace(keys=(PIN,))

    def admit(self, session, ticket):
        return session

    def status(self, slot, host):
        return {"role": "md", "reason": "verified"}


class Adoption(unittest.TestCase):
    def fixture(self):
        calls = []
        @contextmanager
        def lease():
            calls.append("open")
            try:
                yield
            finally:
                calls.append("released")
        def login(*_, **__):
            calls.append("unexpected-login")
            raise RuntimeError("new login")
        watch = DeviceMonitor(session_factory=login, owner_factory=lease,
                              role_gate=Gate(), max_sessions=1)
        self.addCleanup(watch.close)
        profile = DeviceProfile("WLC-1", HOST, "fixture")
        stop, report, hold = watch.open_registration_session_hold((HOST,), owner="local", seconds=10)
        self.addCleanup(hold.close)
        shell = ReviewedShell()
        signal = _AttemptStop(Event(), monotonic()+10)
        self.assertTrue(hold.retain_live(HOST, PIN, "verified_wlc", shell, signal))
        hold.probe_finished()
        return watch, profile, stop, report, hold, shell, signal, calls

    def test_collection_uses_same_vetted_shell_without_a_login_after_refusal(self):
        watch, profile, _, report, hold, shell, signal, calls = self.fixture()
        report("auth_failed")
        adopted = hold.take("local", ((HOST, PIN, "verified_wlc"),))[HOST]
        polling = Event()
        def poll(profile, session, stop, *_args, **_kwargs):
            self.assertIs(session, adopted)
            polling.set()
            stop.wait(2)
            return {}
        with patch.object(watch, "_poll", side_effect=poll), patch(
                "awqm.device_monitor.lookup_hostname", return_value=("fixture", "ok")):
            future = watch.start_reviewed(profile, "synthetic", adopted)
            hold.close()
            self.assertEqual(future.result(timeout=2), "success")
            self.assertTrue(polling.wait(2))
            self.assertFalse(signal.is_set())
            self.assertEqual(calls, ["open"])
            watch.stop(profile.id)
            self.assertTrue(shell.closed.wait(2))
            with watch._changed:
                self.assertTrue(watch._changed.wait_for(lambda: not watch._slots, timeout=2))
        self.assertEqual(calls, ["open", "released"])
        self.assertFalse(watch.begin_reviewed_login_verification())

    def test_cancelled_pending_handoff_drains_without_entering_collection(self):
        from threading import Thread as RealThread
        watch, profile, _, _, hold, shell, signal, calls = self.fixture()
        adopted = hold.take("local", ((HOST, PIN, "verified_wlc"),))[HOST]
        workers = []
        class DeferredThread:
            def __init__(self, *args, **kwargs):
                workers.append(RealThread(*args, **kwargs))
            def start(self):
                pass
        with patch("awqm.device_monitor.Thread", DeferredThread), patch.object(
                watch, "_poll", side_effect=AssertionError("unexpected collection")):
            future = watch.start_reviewed(profile, "synthetic", adopted)
            watch.stop(profile.id)
            hold.close()
            workers[0].start()
            workers[0].join(2)
        self.assertTrue(shell.closed.is_set())
        self.assertTrue(signal.is_set())
        self.assertEqual(future.result(timeout=2), "cancelled")
        self.assertEqual(calls, ["open", "released"])

    def test_changed_trust_before_worker_reads_closes_without_polling(self):
        watch, profile, _, _, hold, shell, _, calls = self.fixture()
        adopted = hold.take("local", ((HOST, PIN, "verified_wlc"),))[HOST]
        with patch.object(watch.role_gate, "prepare", return_value=SimpleNamespace(keys=("SHA256:" + "B" * 43,))), patch.object(
                watch, "_poll", side_effect=AssertionError("unexpected collection")) as poll:
            result = watch.start_reviewed(profile, "synthetic", adopted)
            hold.close()
            self.assertEqual(result.result(timeout=2), "role_held")
            poll.assert_not_called()
        self.assertTrue(shell.closed.wait(2))
        self.assertNotIn("unexpected-login", calls)

    def test_wrong_target_cannot_move_a_taken_shell(self):
        watch, _, _, _, hold, shell, _, calls = self.fixture()
        adopted = hold.take("local", ((HOST, PIN, "verified_wlc"),))[HOST]
        with self.assertRaises(CollectionBusy):
            watch.start_reviewed(DeviceProfile("WLC-2", "192.0.2.2", "fixture"), "synthetic", adopted)
        adopted.close()
        hold.close()
        self.assertTrue(shell.closed.is_set())
        self.assertEqual(calls, ["open", "released"])
