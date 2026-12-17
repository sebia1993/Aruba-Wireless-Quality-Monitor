import socket
import sys
import unittest
from contextlib import ExitStack
from tempfile import TemporaryDirectory
from urllib.request import ProxyHandler, build_opener
from urllib.error import HTTPError
from unittest.mock import patch

from awqm.desktop_endpoint import POLICY_KEY, SERVICE_KEY, approved_endpoint, dashboard_url
from awqm.desktop_app import Dashboard, desktop_smoke, verify_manager


class DesktopStartupTests(unittest.TestCase):
    def test_gui_detaches_only_a_console_owned_exclusively_by_this_process(self):
        import ctypes
        import os
        from unittest.mock import MagicMock
        from awqm.desktop_app import hide_own_console

        for count in (0, 1, 2):
            def processes(pids, size):
                pids[0] = os.getpid()
                return count

            dll = MagicMock()
            dll.kernel32.GetConsoleProcessList.side_effect = processes
            dll.kernel32.GetConsoleWindow.return_value = 123
            with self.subTest(count=count), patch.object(sys, "frozen", True, create=True), \
                    patch.object(ctypes, "windll", dll, create=True):
                hide_own_console()
                self.assertEqual(dll.user32.ShowWindow.call_count, int(count == 1))
                self.assertEqual(dll.kernel32.FreeConsole.call_count, int(count == 1))

    def test_user_writable_manager_tree_cannot_be_launched_for_elevation(self):
        from pathlib import Path
        from tempfile import TemporaryDirectory
        with TemporaryDirectory() as tmp:
            directory = Path(tmp) / "Program Files" / "AWQM"
            directory.mkdir(parents=True)
            app = directory / "AWQM.exe"
            app.write_bytes(b"test executable")
            dll = directory / "library.dll"
            dll.write_bytes(b"test runtime")
            def check(path, *, trust_current_owner):
                self.assertFalse(trust_current_owner)
                if path.samefile(dll):
                    raise ValueError("untrusted DLL ACL")
            with patch("awqm.desktop_app.installed_program", return_value=app), patch("awqm.windows_security.check_program_acl", side_effect=check):
                with self.assertRaisesRegex(ValueError, "untrusted DLL"):
                    verify_manager(app)

    @unittest.skipUnless(sys.platform == "win32", "Windows machine settings")
    def test_site_policy_takes_precedence_on_an_operator_pc(self):
        with patch("awqm.desktop_endpoint.registry_endpoint", return_value="https://operations.example/") as read:
            self.assertEqual(approved_endpoint("missing"), "https://operations.example/")
        read.assert_called_once_with(POLICY_KEY)

    @unittest.skipUnless(sys.platform == "win32", "Windows machine settings")
    def test_local_endpoint_only_opens_for_a_running_service(self):
        def registry(path):
            return "https://local.example:8443/" if path == SERVICE_KEY else None
        with patch("awqm.desktop_endpoint.registry_endpoint", side_effect=registry):
            self.assertIsNone(approved_endpoint("stopped"))
            self.assertEqual(approved_endpoint("running"), "https://local.example:8443/")
        with patch("awqm.desktop_endpoint.registry_endpoint", side_effect=ValueError):
            self.assertIsNone(approved_endpoint("running"))

    def test_only_an_https_origin_is_accepted(self):
        self.assertEqual(dashboard_url("https://Awqm.Example:8443/"), "https://awqm.example:8443/")
        self.assertEqual(dashboard_url("https://awqm.example"), "https://awqm.example/")
        for value in ("http://host", "https://name@host", "https://host?x", "https://host/#x",
                      "https://host/other", "https://host:0/", "https://bad\\host/",
                      "https://host/\n", "//host", "https://host:99999", "https://host/?"):
            with self.subTest(value=value), self.assertRaises(ValueError):
                dashboard_url(value)

    def test_local_dashboard_owns_its_port_and_never_serves_sample_data(self):
        with ExitStack() as resources:
            root = resources.enter_context(TemporaryDirectory())
            resources.enter_context(patch.dict("os.environ", {"LOCALAPPDATA": root}))
            blocker = resources.enter_context(socket.socket())
            blocker.bind(("127.0.0.1", 0))
            blocker.listen()
            first = resources.enter_context(Dashboard())
            other = resources.enter_context(Dashboard())
            url = first.select(None)
            self.assertEqual(first.select(None), url)
            self.assertNotEqual(other.select(None), url)
            self.assertNotEqual(blocker.getsockname()[1], first.local_port)
            opener = build_opener(ProxyHandler({}))
            for path in ("", "devices"):
                with opener.open(url + path, timeout=3) as response:
                    self.assertIn('id="hosts"', response.read().decode("utf-8"))
            for path in ("api/snapshot", "api/demo/jobs", "api/history", "api/history.html", "api/history.csv", "app.js"):
                with self.subTest(path=path), self.assertRaises(HTTPError) as caught:
                    opener.open(url + path, timeout=3)
                self.assertEqual(caught.exception.code, 404)
                caught.exception.close()
            self.assertEqual(first.select("https://awqm.example:8443/"), url)
            port = first.local_port
        with socket.socket() as check:
            self.assertNotEqual(check.connect_ex(("127.0.0.1", port)), 0)

    def test_pinned_service_dashboard_never_binds_a_local_fallback(self):
        with Dashboard() as dash, patch("awqm.desktop_app.desktop_server", side_effect=AssertionError):
            url = "https://awqm.example:8443/"
            self.assertEqual(dash.select(url), url)
            self.assertIsNone(dash.select(None))
            self.assertIsNone(dash.select("https://other.example/"))
            self.assertIsNone(dash.local_devices())
            self.assertEqual(dash.select(url), url)
            self.assertIsNone(dash.local_port)

    def test_hidden_desktop_smoke_accepts_compact_layout_not_removed_open_button(self):
        from unittest.mock import MagicMock
        from awqm.desktop_app import DesktopWindow

        window = MagicMock(spec=DesktopWindow)
        window.hwnd = 1000
        window.url = "http://127.0.0.1:8180/"
        ids = ("ADDRESS", "COPY_ADDRESS", "PORT", "SAVE_PORT", "VERSION",
               "UPDATE", "NOTICE", "HIDE", "FALLBACK")
        window.controls = {getattr(DesktopWindow, name): i for i, name in enumerate(ids, 1)}
        for name in (*ids, "OPEN"):
            setattr(window, name, getattr(DesktopWindow, name))
        gui = MagicMock()
        gui.IsWindow.side_effect = lambda handle: handle == window.hwnd or handle in window.controls.values()
        gui.IsChild.side_effect = lambda parent, child: parent == window.hwnd and child in window.controls.values()
        gui.IsWindowEnabled.return_value = True
        gui.IsWindowVisible.return_value = False
        opener = MagicMock()
        opener.open.return_value.__enter__.return_value.read.return_value = b'<main id="settings"></main>'
        with patch.dict(sys.modules, {"win32gui": gui}), patch("awqm.desktop_app.Dashboard"), \
                patch("awqm.desktop_app.DesktopWindow", return_value=window), \
                patch("urllib.request.build_opener", return_value=opener):
            self.assertEqual(desktop_smoke(), {"native_controls": True, "loopback_dashboard": True})
            opener.open.assert_called_once_with(window.url, timeout=5)
            window.close.assert_called_once()
            gui.IsWindowVisible.return_value = True
            with self.assertRaisesRegex(RuntimeError, "Hidden desktop controls"):
                desktop_smoke()
            gui.IsWindowVisible.return_value = False
            window.controls.pop(window.FALLBACK)
            with self.assertRaisesRegex(RuntimeError, "Hidden desktop controls"):
                desktop_smoke()

    @unittest.skipUnless(sys.platform == "win32", "Windows controls")
    def test_real_hidden_desktop_never_opens_a_browser_or_manages_services(self):
        with TemporaryDirectory() as root, patch.dict("os.environ", {"LOCALAPPDATA": root}), \
                patch("webbrowser.open", side_effect=AssertionError), \
                patch("awqm.desktop_app.DesktopWindow.manage", side_effect=AssertionError):
            result = desktop_smoke()
        self.assertTrue(result["native_controls"] and result["loopback_dashboard"])

    def test_desktop_identifiers_and_dashboard_close_idempotency(self):
        from awqm.desktop_app import DesktopWindow, TITLE, WINDOW_CLASS
        self.assertEqual(TITLE, "Aruba Wireless Quality Monitor")
        self.assertEqual(WINDOW_CLASS, "AWQM.Desktop")
        self.assertEqual(DesktopWindow.CLOSE, 105)

        with TemporaryDirectory() as root, patch.dict("os.environ", {"LOCALAPPDATA": root}):
            dash = Dashboard()
            self.assertTrue(dash.local_web_alive())
            dash.select(None)
            self.assertTrue(dash.local_web_alive())
            self.assertIsNotNone(dash.server_thread)
            self.assertTrue(dash.server_thread.is_alive())
            dash.close()
            dash.close()  # Idempotent second close must not raise.
            self.assertFalse(dash.local_web_alive())

    def test_tray_sync_backoff_recovery_window_preservation_and_stale_degradation(self):
        import threading
        from types import SimpleNamespace
        from awqm.desktop_app import _TraySyncController
        from awqm.tray_icon import TrayIcon
        from awqm.tray_status import BASIC_COMMANDS, COMMAND_LABELS, COMMAND_PERIODS, CPU, LocalTraySnapshot
        from tests.test_tray_icon import FakeTrayBackend

        clock = {"mono": 100.0, "wall": 1_700_000_000.0}
        backend = FakeTrayBackend()
        tray = TrayIcon(hwnd=101, callback_message=0x802A, backend=backend)

        scm_gate = threading.Event()
        scm_calls = []

        def slow_scm():
            scm_calls.append(clock["mono"])
            scm_gate.wait(2)
            return "running"

        ctrl = _TraySyncController(
            tray,
            scm_query=slow_scm,
            monotonic=lambda: clock["mono"],
            wall=lambda: clock["wall"],
        )

        # Build a dashboard stub with healthy local snapshot, then unavailable lock contention.
        healthy_sources = tuple(
            {
                "command": cmd,
                "label": COMMAND_LABELS[cmd],
                "status": "parsed",
                "rows": None if cmd == CPU else 2,
                "reason_code": None,
                "last_success_at": clock["wall"] - 5,
                "last_attempt_at": clock["wall"] - 5,
                "next_due_at": clock["wall"] - 5 + 60 * COMMAND_PERIODS[cmd],
            }
            for cmd in BASIC_COMMANDS
        )
        healthy_snap = LocalTraySnapshot(
            available=True,
            registered_count=1,
            monitored_ids=("WLC-1",),
            devices=({
                "id": "WLC-1",
                "running": True,
                "stale": False,
                "status": "조회 완료",
                "connection": "SSH 인증 성공",
                "cli": "조회 완료",
                "observation": "정상 관측",
                "observed_at": clock["wall"] - 5,
                "current_command": None,
                "retry_at": None,
                "next_poll_at": clock["wall"] + 55,
                "sources": healthy_sources,
            },),
        )
        snap_box = {"current": healthy_snap}
        dash = SimpleNamespace(
            devices=SimpleNamespace(tray_snapshot=lambda *, blocking=True: snap_box["current"]),
            local_port=12345,
            local_web_error=None,
            local_web_alive=lambda: True,
        )

        # Backoff schedule: 1 -> 2 -> 5 -> 10 -> 30 -> 30, without stealing focus once shown.
        backend.fail_add = True
        pres = ctrl.evaluate(dash, live_url=None, service_status="missing", app_stopping=False, local_web_failed=False)
        self.assertEqual(pres.phase, "OK")
        self.assertFalse(ctrl.initial_register(pres))
        ctrl.fallback_window_shown = True
        visible = {"shown": True}
        access_calls = []

        def ensure(*, activate=False):
            visible["shown"] = True
            access_calls.append(activate)

        expected_delays = [1.0, 2.0, 5.0, 10.0, 30.0, 30.0]
        for expected in expected_delays:
            self.assertAlmostEqual(ctrl.next_retry_at - clock["mono"], expected)
            # Tick before deadline does not call add again.
            calls_before = len(backend.calls)
            clock["mono"] += expected - 0.1
            ctrl.sync(pres, smoke=False, shutting_down=False, is_window_visible=lambda: visible["shown"], ensure_window_accessible=ensure)
            self.assertEqual(len(backend.calls), calls_before)
            # Tick at deadline retries once and does NOT steal focus when window is already visible.
            clock["mono"] += 0.1
            ctrl.sync(pres, smoke=False, shutting_down=False, is_window_visible=lambda: visible["shown"], ensure_window_accessible=ensure)
            self.assertEqual(len(backend.calls), calls_before + 1)
            self.assertEqual(access_calls, [])

        # Background recovery succeeds WITHOUT hiding the user's open management window.
        backend.fail_add = False
        clock["mono"] += 30.0
        ctrl.sync(pres, smoke=False, shutting_down=False, is_window_visible=lambda: visible["shown"], ensure_window_accessible=ensure)
        self.assertTrue(tray.registered)
        self.assertTrue(visible["shown"])
        self.assertIsNone(ctrl.next_retry_at)

        # T17: transient lock contention (<5s) retains OK; >=5s degrades to WARNING (snapshot_unavailable).
        snap_box["current"] = LocalTraySnapshot(available=False)
        clock["mono"] += 1.0
        clock["wall"] += 1.0
        p1 = ctrl.evaluate(dash, live_url=None, service_status="missing", app_stopping=False, local_web_failed=False)
        self.assertEqual(p1.phase, "OK")
        clock["mono"] += 4.9
        clock["wall"] += 4.9
        p2 = ctrl.evaluate(dash, live_url=None, service_status="missing", app_stopping=False, local_web_failed=False)
        self.assertEqual(p2.phase, "OK")
        clock["mono"] += 0.2
        clock["wall"] += 0.2
        p3 = ctrl.evaluate(dash, live_url=None, service_status="missing", app_stopping=False, local_web_failed=False)
        self.assertEqual((p3.phase, p3.icon_key, p3.reason_code), ("WARNING", "warning", "snapshot_unavailable"))

        # Modify failure while hidden shows window once and schedules retry.
        visible["shown"] = False
        backend.fail_modify = True
        ctrl.sync(p3, smoke=False, shutting_down=False, is_window_visible=lambda: visible["shown"], ensure_window_accessible=ensure)
        self.assertFalse(tray.registered)
        self.assertTrue(visible["shown"])
        self.assertEqual(access_calls, [True])

        # TaskbarCreated re-adds with latest presentation and preserves window visibility.
        backend.fail_modify = False
        self.assertTrue(ctrl.handle_taskbar_created(
            p3, smoke=False, shutting_down=False, is_window_visible=lambda: visible["shown"], ensure_window_accessible=ensure
        ))
        self.assertTrue(tray.registered)
        self.assertTrue(visible["shown"])

        # Async SCM cache never piles up overlapping queries while one is in-flight.
        ctrl.poll_scm_async(smoke=False, shutting_down=False)
        clock["mono"] += 10.0
        ctrl.poll_scm_async(smoke=False, shutting_down=False)
        ctrl.poll_scm_async(smoke=False, shutting_down=False)
        scm_gate.set()
        for _ in range(100):
            state, changed = ctrl.poll_scm_async(smoke=False, shutting_down=False)
            if changed:
                self.assertEqual(state, "running")
                break
            threading.Event().wait(0.01)
        self.assertEqual(len(scm_calls), 1)
        tray.close()
