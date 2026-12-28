import os
import socket
import sys
import unittest
from contextlib import contextmanager, nullcontext
from tempfile import TemporaryDirectory
from threading import Event
from unittest.mock import Mock, patch

from awqm import desktop_preferences
from awqm.desktop_app import Dashboard, DesktopWindow
from awqm.desktop_browser import DesktopBrowser
from awqm.desktop_panels import widget_text
from awqm.device_monitor import DeviceMonitor
from awqm.device_profiles import Profiles
from awqm.device_web import DeviceWeb
from awqm.tray_status import LocalTraySnapshot, TrayInput, derive_tray_presentation
from tests.test_local_handoff import configure, until
from tests.test_tray_status import _device
from tools.fixtures.fixture_session import FixtureSession


class DesktopQuickControls(unittest.TestCase):
    def test_startup_menu_distinguishes_app_launch_from_collection(self):
        window = DesktopWindow.__new__(DesktopWindow)
        with patch.object(desktop_preferences, "startup_command", return_value='"fixture" --start-in-tray'), \
                patch.object(desktop_preferences, "startup_enabled", return_value=True):
            startup, = window.management_menu_items()
        self.assertIn((window.TRAY_SUMMARY, "Windows 로그인 시 AWQM 실행 · 켜짐", False), startup)
        self.assertIn((window.AUTOSTART, "장비 수집은 직접 시작하세요.", False), startup)
        self.assertIn((window.AUTOSTART_OFF, "Windows 로그인 시 AWQM 실행 끄기", True), startup)

    def test_persisted_fixed_port_never_opens_an_unexpected_listener(self):
        with TemporaryDirectory() as root, patch.dict(os.environ, {"LOCALAPPDATA": root}):
            with socket.socket() as other:
                other.bind(("127.0.0.1", 0))
                other.listen()
                port = other.getsockname()[1]
                Profiles().set_dashboard_port(port)
                with Dashboard() as dashboard, self.assertRaises(OSError):
                    dashboard.select()
                self.assertIsNone(dashboard.devices)
            with Dashboard() as dashboard:
                self.assertEqual(dashboard.select(), f"http://127.0.0.1:{port}/")
                dashboard.profiles.set_dashboard_port(0)
            self.assertEqual(Profiles().dashboard_port(), 0)

    def test_pause_drains_and_resumes_only_previously_monitored_devices(self):
        release, closing = Event(), Event()
        starts = []
        class Session(FixtureSession):
            def close(self):
                closing.set()
                release.wait(3)
                super().close()
        def factory(profile, password, *, stopped):
            starts.append(profile.id)
            return Session(int(profile.id[-1]))
        with TemporaryDirectory() as root:
            monitor = DeviceMonitor(factory, owner_factory=nullcontext, interval=600)
            web = DeviceWeb(Profiles(root), monitor)
            try:
                web.dispatch(configure(2))
                web.dispatch({"action":"retry_collection","id":"WLC-1"})
                until(lambda: web.batch is None)
                web.toggle_collection_pause()
                self.assertTrue(closing.wait(2))
                self.assertTrue(web.tray_snapshot().paused)
                with self.assertRaises(ValueError):
                    web.toggle_collection_pause()
                with self.assertRaises(ValueError):
                    web.dispatch({"action":"start_all"})
                self.assertEqual(starts, ["WLC-1"])
                release.set()
                until(lambda: monitor.ownership_state() == "idle")
                web.toggle_collection_pause()
                until(lambda: web.batch is None)
                self.assertFalse(web.tray_snapshot().paused)
                self.assertEqual(starts, ["WLC-1", "WLC-1"])
            finally:
                release.set()
                web.close()

    def test_browser_reuses_session_tab_and_reopens_after_close(self):
        browser = DesktopBrowser()
        with patch("webbrowser.open", return_value=True) as launch, \
                patch("awqm.desktop_browser.time.monotonic", side_effect=[1, 3, 6, 6]), \
                patch("awqm.desktop_browser.activate_tab", side_effect=[True, False]) as activate, \
                patch.object(browser, "_remember_window"):
            for _ in range(3):
                self.assertTrue(browser.open("http://127.0.0.1:12345/#settings=fixture"))
            self.assertEqual(launch.call_count, 2)
            self.assertEqual(activate.call_count, 2)
            self.assertIn("&awqm_window="+browser.marker, launch.call_args.args[0])
            self.assertNotIn("fixture", str(activate.call_args))

    def test_widget_marks_unmeasured_and_reports_observed_totals(self):
        now = 1_700_000_000.0
        snap = LocalTraySnapshot(registered_count=1, monitored_ids=("fixture",),
                                 devices=(_device("fixture", now),))
        display = widget_text(derive_tray_presentation(TrayInput(local=snap, now=now)), snap)
        self.assertIn("수집 이상 0대", display)
        self.assertIn("활성 AP 관측 3행", display)
        paused = LocalTraySnapshot(registered_count=1, paused=True)
        presentation = derive_tray_presentation(TrayInput(local=paused, now=now))
        self.assertEqual((presentation.phase, presentation.icon_key), ("PAUSED", "idle"))
        self.assertIn("활성 AP 관측 미측정", widget_text(presentation, paused))

    def test_neutral_collection_keeps_only_fresh_ap_inventory(self):
        now = 1_700_000_000.0
        from dataclasses import replace
        from awqm.tray_status import ACTIVE, FRESHNESS_GRACE_SECONDS
        dev = _device("fixture", now)
        base = LocalTraySnapshot(registered_count=1, monitored_ids=("fixture",), devices=(dev,))
        healthy = derive_tray_presentation(TrayInput(local=base, now=now))
        active_round = replace(healthy, phase="STARTING", reason_code="collection_in_progress")
        self.assertIn("활성 AP 관측 3행", widget_text(active_round, base))
        expired = replace(active_round, checked_at=now + 360 + FRESHNESS_GRACE_SECONDS)
        self.assertIn("활성 AP 관측 미측정", widget_text(expired, base))
        nodata = {**dev, "sources": tuple(source for source in dev["sources"] if source["command"]!=ACTIVE)}
        self.assertIn("활성 AP 관측 미측정", widget_text(active_round, replace(base, devices=(nodata,))))
        initial = replace(active_round, reason_code="awaiting_first_observation")
        self.assertIn("활성 AP 관측 미측정", widget_text(initial, base))

    def test_tray_device_selection_is_stable_across_names_and_reordering(self):
        from dataclasses import replace
        from awqm.desktop_panels import NativeDeviceRows
        now=1700000000.
        model=NativeDeviceRows()
        loaded=(_device("WLC-2",now)|{"hostname":"same"},_device("WLC-3",now)|{"hostname":"same"})
        initial=LocalTraySnapshot(registered_count=3, monitored_ids=("WLC-2","WLC-3"),
                        devices=loaded, registered_ids=("WLC-2","WLC-3","WLC-4"))
        self.assertEqual([r.id for r in model.update(initial,now)],["WLC-2","WLC-3","WLC-4"])
        self.assertTrue(model.select("WLC-3"))
        self.assertEqual(model.selected.label,"same")
        changed=dict(loaded[1],hostname="changed")
        updated=replace(initial,devices=(changed,loaded[0]),registered_ids=("WLC-3","WLC-4","WLC-2"))
        self.assertEqual([r.id for r in model.update(updated,now+1)],["WLC-3","WLC-4","WLC-2"])
        self.assertEqual((model.selected.id,model.selected.label),("WLC-3","changed"))
        deleted=replace(updated,devices=loaded[:1],registered_ids=("WLC-4","WLC-2"),monitored_ids=("WLC-2",))
        model.update(deleted,now+2)
        self.assertIsNone(model.selected)
        self.assertFalse(model.select("WLC-3"))
        self.assertIn("현재 목록",model.hint)
        before=model.rows
        self.assertEqual(model.update(LocalTraySnapshot(available=False),now+3),before)
        self.assertEqual(model.update(replace(deleted,closed=True),now+4),())

    @unittest.skipUnless(sys.platform == "win32", "HKCU preference")
    def test_startup_opt_in_never_writes_until_enabled(self):
        import winreg
        handle = Mock()
        @contextmanager
        def key(*args):
            yield handle
        with patch.object(desktop_preferences, "startup_command", return_value='"fixture" --start-in-tray'), \
                patch.object(winreg, "OpenKey", side_effect=key), patch.object(winreg, "CreateKeyEx", side_effect=key), \
                patch.object(winreg, "QueryValueEx", side_effect=FileNotFoundError) as read, \
                patch.object(winreg, "SetValueEx") as write, patch.object(winreg, "DeleteValue") as delete:
            self.assertFalse(desktop_preferences.startup_enabled())
            write.assert_not_called()
            desktop_preferences.set_startup(True)
            write.assert_called_once_with(handle, "AWQM Desktop", 0, winreg.REG_SZ, '"fixture" --start-in-tray')
            read.side_effect = None
            read.return_value = ('"fixture" --start-in-tray', winreg.REG_SZ)
            desktop_preferences.set_startup(False)
            delete.assert_called_once_with(handle, "AWQM Desktop")

    @unittest.skipUnless(sys.platform == "win32", "native desktop controls")
    def test_logon_launch_initializes_listener_without_opening_a_browser(self):
        import win32gui as g
        with TemporaryDirectory() as root, patch.dict(os.environ, {"LOCALAPPDATA":root}), Dashboard() as dashboard:
            window = DesktopWindow(dashboard, installed=False, smoke=True)
            refresh = window.refresh
            def initialized():
                refresh()
                g.PostQuitMessage(0)
            try:
                with patch.object(window,"add_tray",return_value=True), patch.object(window,"refresh",initialized), \
                        patch.object(window.browser,"open",side_effect=AssertionError) as launch:
                    window.run(start_in_tray=True)
                    self.assertTrue(dashboard.local_web_alive())
                    self.assertFalse(g.IsWindowVisible(window.hwnd))
                    launch.assert_not_called()
            finally:
                window.close()

    @unittest.skipUnless(sys.platform == "win32", "native desktop controls")
    def test_native_log_widget_and_fixed_port_settings(self):
        import win32con as c
        import win32gui as g
        with TemporaryDirectory() as root, patch.dict(os.environ, {"LOCALAPPDATA": root}), Dashboard() as dashboard:
            window = DesktopWindow(dashboard, installed=False, smoke=True)
            try:
                window.refresh()
                # Autostart lives in the shared native menu, not a checkbox.
                # Exercise real WM_COMMAND dispatch without touching HKCU.
                checked = {"enabled": False}
                with patch.object(desktop_preferences, "startup_command", return_value='"fixture" --start-in-tray'), \
                        patch.object(desktop_preferences, "startup_enabled", side_effect=lambda: checked["enabled"]), \
                        patch.object(desktop_preferences, "set_startup",
                                     side_effect=lambda value: checked.update(enabled=value)) as write:
                    def enabled_items():
                        return {item: enabled for item, _, enabled in window.management_menu_items()[0]}
                    self.assertTrue(enabled_items()[window.AUTOSTART_ON])
                    self.assertFalse(enabled_items()[window.AUTOSTART_OFF])
                    g.SendMessage(window.hwnd, c.WM_COMMAND, window.AUTOSTART_ON, 0)
                    self.assertTrue(checked["enabled"])
                    self.assertFalse(enabled_items()[window.AUTOSTART_ON])
                    self.assertTrue(enabled_items()[window.AUTOSTART_OFF])
                    self.assertIn("자동 실행 설정을 저장했습니다. 장비 수집은 직접 시작하세요.", g.GetWindowText(window.controls[window.NOTICE]))
                    g.SendMessage(window.hwnd, c.WM_COMMAND, window.AUTOSTART_OFF, 0)
                    self.assertFalse(checked["enabled"])
                    self.assertEqual([call.args for call in write.call_args_list], [(True,), (False,)])
                self.assertTrue(g.IsChild(window.hwnd, window.controls[window.FALLBACK]))
                with patch.object(window, "tray_menu") as popup:
                    g.SendMessage(window.hwnd, c.WM_COMMAND, window.FALLBACK, 0)
                    popup.assert_called_once_with(from_window=True)
                g.SetWindowText(window.controls[window.PORT], "51823")
                g.SendMessage(window.hwnd,c.WM_COMMAND,window.SAVE_PORT,0)
                self.assertEqual(Profiles().dashboard_port(),51823)
                for command in (window.LOG,window.WIDGET):
                    g.SendMessage(window.hwnd,c.WM_COMMAND,command,0)
                log = window.panels.controls["log"]
                self.assertTrue(g.IsWindowVisible(window.panels.windows["log"]))
                self.assertIn("AWQM",g.GetWindowText(log))
                window.panels.recovery([{"seq":1, "code":"COLLECTION_RECOVERY_STARTED","attempt":1,"at":1700000000}])
                self.assertIn("멈춘 수집 재시작 (1회)",g.GetWindowText(log))
                widget = window.panels.windows["widget"]
                self.assertIn("활성 AP 관측 미측정",g.GetWindowText(window.panels.controls["widget"]))
                self.assertTrue(g.GetWindowLong(widget,c.GWL_EXSTYLE) & c.WS_EX_TOPMOST)
                g.SendMessage(g.GetDlgItem(widget,2),c.BM_CLICK,0,0)
                self.assertFalse(g.GetWindowLong(widget,c.GWL_EXSTYLE) & c.WS_EX_TOPMOST)
                g.SetWindowPos(widget,0,34,47,0,0,c.SWP_NOSIZE | c.SWP_NOZORDER)
                self.assertEqual(g.GetWindowRect(widget)[:2],(34,47))
                g.SendMessage(widget,c.WM_CLOSE,0,0)
                self.assertFalse(g.IsWindowVisible(widget))
                self.assertTrue(dashboard.local_web_alive())
            finally:
                window.close()
