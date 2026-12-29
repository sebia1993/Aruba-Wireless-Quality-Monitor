"""Explicit exit, lost notifications, storage contention and process identity."""
from contextlib import nullcontext
import errno
from pathlib import Path
import sqlite3
import subprocess
import sys
from tempfile import TemporaryDirectory
from threading import Event
from time import monotonic
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from awqm import desktop_exit
from awqm.desktop_app import Dashboard, DesktopWindow, _ShutdownCoordinator, startup_error_message
from awqm.device_monitor import DeviceMonitor
from awqm.device_web import DeviceWeb
from awqm.storage import Store
from tests.test_storage_lifecycle import row


class DesktopExitTests(unittest.TestCase):
    def setUp(self):
        self.gui = Mock()
        self.gui.IsWindow.return_value = True
        self.enterContext(patch.dict(sys.modules, {"win32gui": self.gui, "win32con": Mock()}))

    def window(self, dashboard):
        w = object.__new__(DesktopWindow)
        w.dashboard = dashboard
        w.hwnd = 33
        w._loop_running = True
        w._shutting_down = w.smoke = w._confirming_exit = False
        w._tray_sync = w.tray_icon = w.panels = None
        w._status_reader = w._status_data = None
        w._shutdown = _ShutdownCoordinator(dashboard, join_timeout=.01)
        w.browser = SimpleNamespace(closed=Event())
        w._render_shutdown = Mock()
        w._sync_tray = Mock()
        return w

    def test_lost_post_and_broken_view_cannot_hide_cleanup_result(self):
        for fail in (False, True):
            with self.subTest(fail=fail):
                dashboard = Dashboard()
                entered, release = Event(), Event()
                def drain():
                    entered.set()
                    release.wait(3)
                    if fail:
                        raise OSError("synthetic listener failure")
                dashboard.resources.callback(drain)
                dashboard.devices = Mock()
                dashboard.resources.callback(dashboard._close_devices)
                w = self.window(dashboard)
                self.gui.PostMessage.side_effect = OSError("notification lost")
                self.gui.DestroyWindow.reset_mock()
                w._render_shutdown.side_effect = OSError("synthetic UI failure")
                w.begin_shutdown()
                try:
                    self.assertTrue(entered.wait(1))
                    worker = w._shutdown.thread
                    self.assertEqual(dashboard.lifecycle(), "shutdown_requested")
                    w._render_shutdown.side_effect = None
                    w.begin_shutdown()
                    self.assertIs(w._shutdown.thread, worker)
                    self.assertFalse(w._shutdown.completed)
                    self.gui.DestroyWindow.assert_not_called()
                    dashboard.devices.tray_snapshot.assert_not_called()
                finally:
                    release.set()
                    w._shutdown.thread.join(3)
                w.tick()
                dashboard.devices.close.assert_called_once()
                dashboard.devices.request_shutdown.assert_called_once()
                self.assertEqual(dashboard.lifecycle(), "shutdown_failed" if fail else "shutdown_complete")
                if fail:
                    self.gui.DestroyWindow.assert_not_called()
                    w._render_shutdown.assert_called_with("failed")
                else:
                    self.gui.DestroyWindow.assert_called_once_with(33)

    def test_blocked_status_read_and_cancel_do_not_block_exit_or_force(self):
        dashboard = Dashboard()
        entered, release = Event(), Event()
        devices = dashboard.devices = Mock()
        def read():
            entered.set()
            release.wait(4)
            return []
        devices.poll_alerts.side_effect = read
        dashboard.resources.callback(lambda: release.wait(4))
        w = self.window(dashboard)
        try:
            start = monotonic()
            w.tick()
            self.assertTrue(entered.wait(1))
            w.tick()
            devices.poll_alerts.assert_called_once()
            w.begin_shutdown()
            self.assertLess(monotonic() - start, 1.5)
            w._shutdown.thread.join(.05)
            w.tick()
            w._render_shutdown.assert_called_with("delayed")
            with patch.object(desktop_exit, "confirm_loss", return_value=False), patch.object(desktop_exit, "force_current") as force:
                w._confirm_force_exit()
                force.assert_not_called()
            self.gui.DestroyWindow.assert_not_called()
        finally:
            release.set()
            w._status_reader.join(2)
            w._shutdown.thread.join(2)
        w.tick()
        self.gui.DestroyWindow.assert_called_once()

    def test_no_new_login_while_a_save_is_draining(self):
        factory = Mock()
        mon = DeviceMonitor(factory)
        self.addCleanup(mon.close)
        web = object.__new__(DeviceWeb)
        web._ap_stop, web.monitor = Event(), mon
        web.closed = web.handoff_pending = False
        web._paused_targets = ()
        self.assertTrue(web._registration_available())
        web.request_shutdown()
        self.assertFalse(web._registration_available())
        with self.assertRaises(InterruptedError):
            mon._connect(None, None, Event(), 0)
        with self.assertRaises(RuntimeError):
            mon.start(None, "fixture")
        factory.assert_not_called()

    def test_worker_start_failure_is_visible_without_retrying_cleanup(self):
        w = self.window(Dashboard())
        with patch("threading.Thread.start", side_effect=RuntimeError("unavailable")):
            w.begin_shutdown()
            w.tick()
        w._render_shutdown.assert_called_with("failed")
        self.assertTrue(w._shutdown.failed)
        self.gui.DestroyWindow.assert_not_called()

    def test_port_guidance_only_for_bind_error(self):
        error = sqlite3.OperationalError("private")
        error.sqlite_errorcode = sqlite3.SQLITE_FULL
        outer = RuntimeError("wrapped")
        outer.__cause__ = error
        for failure in (outer, OSError(errno.ENOSPC, "private")):
            self.assertIn("저장 공간이 부족", startup_error_message(failure))
            self.assertNotIn("포트", startup_error_message(failure))
        self.assertIn("포트", startup_error_message(OSError(errno.EADDRINUSE, "")))
        self.assertNotIn("포트", startup_error_message(PermissionError()))

    def test_process_recheck_consent_and_race(self):
        for initial, answer, after in [(False, True, True), (True, False, True), (True, True, False), (True, True, True)]:
            terminate = Mock()
            with patch.object(desktop_exit, "_acquire", return_value=nullcontext(True)):
                result = desktop_exit._confirm_target(Mock(side_effect=[initial, after]), lambda: answer, None, terminate)
            self.assertEqual(result, initial and answer and after)
            self.assertEqual(terminate.call_count, int(result))
        with patch.object(desktop_exit, "_acquire", return_value=nullcontext(False)):
            with self.assertRaises(RuntimeError):
                desktop_exit._confirm_target(lambda: True, lambda: True, None, self.fail)
        with self.assertRaises(PermissionError):
            desktop_exit._confirm_target(Mock(side_effect=PermissionError()), self.fail, None, self.fail)

    def test_relaunch_with_no_window_uses_only_the_published_desktop(self):
        from struct import pack
        pid = 424242
        process, api, events = Mock(), Mock(), Mock()
        shared = bytearray(pack("<I", pid))
        handle = api.OpenProcess.return_value
        self.gui.FindWindow.return_value = 0
        events.WaitForSingleObject.side_effect = lambda h, ms: 258 if ms == 0 else 0
        with (patch.dict(sys.modules, {"win32process": process, "win32api": api, "win32event": events}),
              patch.object(sys, "frozen", True, create=True),
              patch.object(desktop_exit, "_mapping", side_effect=lambda _: nullcontext(shared)),
              patch.object(desktop_exit, "_acquire", return_value=nullcontext(True)),
              patch.object(desktop_exit, "_matches", return_value=True) as identity,
              patch.object(desktop_exit, "confirm_loss", return_value=False) as confirm):
            desktop_exit.offer_recovery("owner", pid + 1)
            api.OpenProcess.assert_not_called()
            desktop_exit.offer_recovery("owner")
            process.TerminateProcess.assert_not_called()
            confirm.return_value = True
            identity.return_value = False
            desktop_exit.offer_recovery("owner")
            process.TerminateProcess.assert_not_called()
            identity.return_value = True
            self.gui.FindWindow.return_value = 33
            process.GetWindowThreadProcessId.return_value = (1, pid)
            with patch.object(desktop_exit, "responsive", return_value=True):
                desktop_exit.offer_recovery("owner", pid, original_window=33)
                desktop_exit.offer_recovery("owner")
            process.TerminateProcess.assert_not_called()
            self.gui.FindWindow.return_value = 0
            desktop_exit.offer_recovery("owner")
            identity.assert_called_with(handle, "owner")
            process.TerminateProcess.assert_called_once_with(handle, 105)
            self.assertEqual(api.OpenProcess.call_args.args[-1], pid)
            self.assertEqual(handle.Close.call_count, 5)

    def test_recovery_closes_without_an_extra_prompt_only_after_confirmed_exit(self):
        from struct import pack
        process, api, events = Mock(), Mock(), Mock()
        handle = api.OpenProcess.return_value
        self.gui.FindWindow.return_value = 0
        with (patch.dict(sys.modules, {"win32process": process, "win32api": api, "win32event": events}),
              patch.object(sys, "frozen", True, create=True),
              patch.object(desktop_exit, "_mapping", side_effect=lambda _: nullcontext(pack("<I", 424242))),
              patch.object(desktop_exit, "_acquire", return_value=nullcontext(True)),
              patch.object(desktop_exit, "_matches", return_value=True),
              patch.object(desktop_exit, "confirm_loss", return_value=True) as consent,
              patch("awqm.internal_diagnostics.record_suppressed_exception")):
            events.WaitForSingleObject.side_effect = [258, 258, 0]
            desktop_exit.offer_recovery("owner")
            consent.assert_called_once_with(0)
            process.TerminateProcess.assert_called_once_with(handle, 105)
            events.WaitForSingleObject.assert_called_with(handle, 10000)
            self.gui.MessageBox.assert_not_called()
            handle.Close.assert_called_once_with()
            events.WaitForSingleObject.side_effect = [258, 258, 258]
            desktop_exit.offer_recovery("owner")
            self.gui.MessageBox.assert_called_once()
            self.assertIn("종료 결과를 확인할 수 없습니다", self.gui.MessageBox.call_args.args[1])

    def test_native_force_requires_active_delay_and_never_replaces_clean_exit(self):
        state = SimpleNamespace(failed=False, timed_out=False, completed=False)
        remove = Mock()
        with (patch.object(desktop_exit, "_active", Mock()),
              patch.object(desktop_exit, "_acquire", return_value=nullcontext(True)),
              patch.object(desktop_exit.os, "_exit") as exit_now):
            desktop_exit.force_current(state, remove)
            exit_now.assert_not_called()
            state.timed_out = True
            state.completed = True
            desktop_exit.force_current(state, remove)
            exit_now.assert_not_called()
            state.completed = False
            desktop_exit.force_current(state, remove)
            exit_now.assert_called_once_with(105)
            remove.assert_called_once()

    def test_real_pending_record_after_abrupt_child_exit_replays_exactly_once(self):
        # Only the child exits. Commit a real pending row and omit orderly close.
        with TemporaryDirectory() as tmp:
            child = """
from awqm.storage import Store
from tests.test_storage_lifecycle import row
from pathlib import Path
import os,sys
store=Store(Path(sys.argv[1]))
store.__enter__()
with store._db(store.root/'core.db') as db:
    db.execute("INSERT INTO pending VALUES (?,?,?,?)",store._encode(row(u=13)))
os._exit(105)
"""
            proc = subprocess.run([sys.executable, "-c", child, tmp], timeout=30, capture_output=True)
            self.assertEqual(proc.returncode, 105, proc.stderr)
            root = Path(tmp)
            db = sqlite3.connect(root / "core.db", timeout=0)
            try:
                db.execute("BEGIN IMMEDIATE")
                self.assertEqual(db.execute("SELECT COUNT(*) FROM pending").fetchone(), (1,))
            finally:
                db.close()
            for _ in range(2):
                with Store(root) as recovered:
                    self.assertEqual(recovered.pending_count(), 0)
                    self.assertEqual(recovered.recover(), 0)
                    self.assertEqual(len(recovered.snapshot()["radios"]), 1)
                    self.assertFalse(recovered.save(row(u=13)))
