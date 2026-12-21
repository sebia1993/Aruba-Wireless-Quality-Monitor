import sys
import unittest

from awqm import desktop_panels
from awqm.tray_status import LocalTraySnapshot
from tests.test_tray_status import _device


class NativeTrayLiveView(unittest.TestCase):
    def test_shows_same_device_command_and_attempts_without_arbitrary_text(self):
        now = 1_700_000_000.0
        row_data = _device("WLC-02", now) | {
            "collection_role": "wlc",
            "current_round": {
                "started_at": now,
                "current_command": "show ap radio-summary",
                "complete": 1, "planned": 2, "elapsed_seconds": 12.25,
                "commands": (
                    {"command":"show ap radio-summary","state":"collecting","elapsed_seconds":12.25},
                    {"command":"show ap active details","state":"transport_error","elapsed_seconds":1.0,"reason":"private_password"},
                    {"command":"show ap active password=SECRET","state":"parsed"},
                ),
            },
        }
        snapshot = LocalTraySnapshot(registered_ids=("WLC-02",), monitored_ids=("WLC-02",),
                                     registered_count=1, devices=(row_data,))
        model = desktop_panels.NativeDeviceRows()
        row, = model.update(snapshot, now)
        self.assertTrue(hasattr(row, "summary"), "the native row has no rendering for command progress")
        self.assertIn("무선 품질 · show ap radio-summary · 1/2 · 12초", row.summary())
        detail = row.detail()
        self.assertIn("07:13:20 KST", detail)
        self.assertIn("show ap active details · 통신 실패 · 1초", detail)
        self.assertNotIn("SECRET", detail)
        self.assertNotIn("private_password", detail)

    def test_empty_plan_is_not_invented_as_complete(self):
        now = 1_700_000_000.0
        model = desktop_panels.NativeDeviceRows()
        row, = model.update(LocalTraySnapshot(registered_ids=("WLC-01",), registered_count=1), now)
        self.assertTrue(hasattr(row, "summary"))
        self.assertNotIn("0/0", row.summary())
        self.assertNotIn("100%", row.summary())
        self.assertIn("대기", row.detail())


class NativeTrayCommands(unittest.TestCase):
    def test_click_in_mini_uses_its_rendered_id_and_opens_same_log(self):
        import sys
        from types import SimpleNamespace
        from unittest.mock import Mock, patch

        panel = desktop_panels.DesktopPanels.__new__(desktop_panels.DesktopPanels)
        panel.windows = {"widget": 11, "log": 12}
        panel.lists = {"widget": 111, "log": 112}
        panel.list_ids = {"widget": ("WLC-02", "WLC-01"), "log": ("WLC-01", "WLC-02")}
        panel.device_rows = Mock()
        panel.device_rows.select.return_value = True
        panel.show = Mock()
        panel._render_rows = Mock()
        c = SimpleNamespace(WM_CLOSE=1, WM_COMMAND=2, LBN_SELCHANGE=1, LB_GETCURSEL=3)
        g = SimpleNamespace(SendMessage=Mock(return_value=0), DefWindowProc=Mock(), SetFocus=Mock())
        with patch.dict(sys.modules, {"win32con": c, "win32gui": g}):
            self.assertEqual(panel.message(11, c.WM_COMMAND, (c.LBN_SELCHANGE << 16) | 4, 111), 0)
        panel.device_rows.select.assert_called_once_with("WLC-02")
        panel.show.assert_called_once_with("log")
        panel._render_rows.assert_called_once_with("log", reveal=True)


    @unittest.skipUnless(sys.platform == "win32", "native Win32 controls")
    def test_real_list_route_reopens_one_window_for_matching_device(self):
        from dataclasses import replace
        import win32api
        import win32con as c
        import win32gui as g
        from awqm.tray_status import TrayInput, derive_tray_presentation

        now = 1_700_000_000.0
        devices = tuple(_device(slot, now) | {"hostname": "same-name"} for slot in ("WLC-01", "WLC-02"))
        snapshot = LocalTraySnapshot(registered_count=2, registered_ids=("WLC-01", "WLC-02"),
                                     monitored_ids=("WLC-01", "WLC-02"), devices=devices)
        panel = desktop_panels.DesktopPanels(g.GetDesktopWindow(), win32api.GetModuleHandle(None), lambda: None)
        try:
            panel.update(derive_tray_presentation(TrayInput(local=snapshot, now=now)), snapshot)
            panel.show("widget")
            widget = panel.windows["widget"]
            mini = panel.lists["widget"]
            self.assertEqual(g.SendMessage(mini, c.LB_GETCOUNT, 0, 0), 2)

            def choose_second():
                g.SendMessage(mini, c.LB_SETCURSEL, 1, 0)
                g.SendMessage(widget, c.WM_COMMAND, (c.LBN_SELCHANGE << 16) | 4, mini)

            choose_second()
            log = panel.windows["log"]
            self.assertEqual(panel.device_rows.selected.id, "WLC-02")
            self.assertTrue(g.IsWindowVisible(log))
            changed = replace(snapshot, registered_ids=("WLC-02", "WLC-01"),
                              devices=(devices[0], devices[1] | {"hostname":"changed-name"}))
            panel.update(derive_tray_presentation(TrayInput(local=changed, now=now)), changed)
            self.assertEqual(panel.device_rows.selected.id, "WLC-02")
            self.assertIn("changed-name", g.GetWindowText(panel.detail_control))
            self.assertEqual(g.SendMessage(panel.lists["log"], c.LB_GETCURSEL, 0, 0), 0)
            g.SendMessage(log, c.WM_CLOSE, 0, 0)
            self.assertFalse(g.IsWindowVisible(log))
            choose_second()
            self.assertEqual(panel.windows["log"], log)
            self.assertEqual(panel.device_rows.selected.id, "WLC-01")
            self.assertTrue(g.IsWindowVisible(log))
        finally:
            panel.close()
