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


    def test_recent_hang_action_uses_the_observed_incident_not_selected_device(self):
        from types import SimpleNamespace
        from unittest.mock import Mock, patch

        panel = desktop_panels.DesktopPanels.__new__(desktop_panels.DesktopPanels)
        panel.windows={"widget":11,"log":12}
        panel.controls={"widget-hang":111,"log-hang":112}
        panel.latest_hang=None
        from collections import deque
        panel.hang_log_keys=deque(maxlen=200)
        panel.open_dashboard=Mock()
        panel.record=Mock()
        panel._sync_hang_actions=Mock()
        event=dict(kind="hang_suspect",masked_tray=True,incident_id="b"*32,
                   observed_at=1800000005,symptom_type="radio_bss_loss",
                   expires_at=1800000065,physical_ap_id="PRIVATE")
        with patch.object(desktop_panels.time,"time",return_value=1800000010):
            panel.record_hang_notice(event)
            panel.record_hang_notice(event)
            panel.record_hang_notice(dict(event,incident_id="a"*32,observed_at=1800000000))
            panel.record_hang_notice(dict(event,incident_id="!"+event["incident_id"]))
        self.assertEqual(panel.record.call_count,2)
        self.assertNotIn("PRIVATE",repr(panel.record.call_args_list))
        self.assertIn("Radio/BSSID 관측 소실",panel.record.call_args_list[0].args[0])
        self.assertEqual(panel.record.call_args_list[0].args[1],1800000005)
        c=SimpleNamespace(WM_CLOSE=1,WM_COMMAND=2,BN_CLICKED=0)
        g=SimpleNamespace(DefWindowProc=Mock())
        with patch.dict(sys.modules,{"win32con":c,"win32gui":g}):
            panel.message(11,c.WM_COMMAND,9,112)  # never use the other window's control
            panel.open_dashboard.assert_not_called()
            self.assertEqual(panel.message(12,c.WM_COMMAND,9,112),0)
            self.assertEqual(panel.message(11,c.WM_COMMAND,9,111),0)
        self.assertEqual([call.kwargs for call in panel.open_dashboard.call_args_list],
                         [{"hang_incident":"b"*32}]*2)


    def test_linked_down_evidence_is_newer_only_and_does_not_guess_between_links(self):
        from collections import deque
        from unittest.mock import Mock, patch

        panel=desktop_panels.DesktopPanels.__new__(desktop_panels.DesktopPanels)
        panel.latest_hang=(1800000000,"a"*32)
        panel.hang_log_keys=deque(maxlen=200)
        panel.record=Mock()
        panel._sync_hang_actions=Mock()
        event=dict(kind="ap_stability",incident_id="c"*32,at=1800000005,
                   expires_at=1800000070,hang_refs=(("b"*32,1800000001),),
                   status="PRIVATE")
        with patch.object(desktop_panels.time,"time",return_value=1800000010):
            panel.record_linked_connection_notice(dict(event,hang_refs=event["hang_refs"]+(("a"*32,1800000002),)))
            panel.record_linked_connection_notice(dict(event,expires_at=1800000009))
            panel.record.assert_not_called()
            panel.record_linked_connection_notice(event)
            panel.record_linked_connection_notice(event)
        self.assertEqual(panel.latest_hang,(1800000005,"b"*32))
        panel.record.assert_called_once_with("AP 연결 장애 확인 · 연결된 Hang 근거",1800000005)


    @unittest.skipUnless(sys.platform == "win32", "native Win32 controls")
    def test_real_list_route_reopens_one_window_for_matching_device(self):
        from dataclasses import replace
        from unittest.mock import Mock, patch
        import win32api
        import win32con as c
        import win32gui as g
        from awqm.tray_status import TrayInput, derive_tray_presentation

        now = 1_700_000_000.0
        devices = tuple(_device(slot, now) | {"hostname": "same-name"} for slot in ("WLC-01", "WLC-02"))
        snapshot = LocalTraySnapshot(registered_count=2, registered_ids=("WLC-01", "WLC-02"),
                                     monitored_ids=("WLC-01", "WLC-02"), devices=devices)
        open_dashboard=Mock()
        panel = desktop_panels.DesktopPanels(g.GetDesktopWindow(), win32api.GetModuleHandle(None), open_dashboard)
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
            for kind, ids in (("widget", (1, 2, 3, 4, 9)), ("log", (3, 4, 5, 6, 7, 8, 9))):
                parent = panel.windows[kind]
                _, _, width, height = g.GetClientRect(parent)
                origin_x, origin_y = g.ClientToScreen(parent, (0, 0))
                for cid in ids:
                    child = g.GetDlgItem(parent, cid)
                    left, top, right, bottom = g.GetWindowRect(child)
                    self.assertGreaterEqual(left, origin_x)
                    self.assertGreaterEqual(top, origin_y)
                    self.assertLessEqual(right, origin_x + width)
                    self.assertLessEqual(bottom, origin_y + height)
            for kind in ("log","widget"):
                self.assertFalse(g.IsWindowEnabled(panel.controls[kind+"-hang"]))
            with patch.object(desktop_panels.time,"time",return_value=now):
                panel.record_hang_notice(dict(kind="hang_suspect",masked_tray=True,incident_id="c"*32,
                                              observed_at=int(now),expires_at=int(now)+60,
                                              symptom_type="radio_bss_loss"))
            for kind in ("log","widget"):
                control = panel.controls[kind+"-hang"]
                self.assertTrue(g.IsWindowEnabled(control))
                g.SendMessage(control,c.BM_CLICK,0,0)
            self.assertEqual(open_dashboard.call_count,2)
            open_dashboard.assert_called_with(hang_incident="c"*32)
            self.assertEqual(panel.device_rows.selected.id,"WLC-02")
            toggle = panel.controls["log-toggle"]
            for n in range(20):
                panel.record(f"synthetic-log-{n:02}", at=now)
            self.assertNotIn("synthetic-log-00", g.GetWindowText(panel.controls["log"]))
            g.SetFocus(toggle)
            g.SendMessage(toggle, c.BM_CLICK, 0, 0)
            self.assertEqual(g.GetFocus(), toggle)
            self.assertIn("synthetic-log-00", g.GetWindowText(panel.controls["log"]))
            self.assertEqual(g.GetWindowText(toggle), "접기")
            g.SendMessage(toggle, c.BM_CLICK, 0, 0)
            self.assertNotIn("synthetic-log-00", g.GetWindowText(panel.controls["log"]))
            changed = replace(snapshot, registered_ids=("WLC-02", "WLC-01"),
                              devices=(devices[0], devices[1] | {"hostname":"changed-name"}))
            panel.update(derive_tray_presentation(TrayInput(local=changed, now=now)), changed)
            self.assertEqual(panel.device_rows.selected.id, "WLC-02")
            self.assertIn("changed-name", g.GetWindowText(panel.detail_control))
            self.assertEqual(g.SendMessage(panel.lists["log"], c.LB_GETCURSEL, 0, 0), 0)
            g.SendMessage(log, c.WM_CLOSE, 0, 0)
            self.assertFalse(g.IsWindowVisible(log))
            previous = g.GetWindowText(panel.controls["log"])
            panel.record("hidden-fixture-event",at=now)
            self.assertEqual(g.GetWindowText(panel.controls["log"]),previous)
            choose_second()
            self.assertEqual(panel.windows["log"], log)
            self.assertIn("hidden-fixture-event",g.GetWindowText(panel.controls["log"]))
            self.assertEqual(panel.device_rows.selected.id, "WLC-01")
            self.assertTrue(g.IsWindowVisible(log))
        finally:
            panel.close()


class NativeTrayLogHistory(unittest.TestCase):
    def test_recent_toggle_preserves_bounded_history(self):
        from collections import deque
        from unittest.mock import Mock
        panel = desktop_panels.DesktopPanels.__new__(desktop_panels.DesktopPanels)
        panel.log = deque(maxlen=200)
        panel.controls = {"log": 25}
        panel.show_all_events = False
        panel._update_text = Mock()
        panel._event_log_visible = lambda: True
        for n in range(245):
            panel.record(f"synthetic event {n:03}", 1700000000)
        recent = panel._update_text.call_args.args[1].splitlines()
        self.assertEqual(len(recent), 12)
        self.assertTrue(recent[-1].endswith("244"))
        panel.show_all_events = True
        panel.record("final synthetic event", 1700000000)
        all_rows = panel._update_text.call_args.args[1].splitlines()
        self.assertEqual(len(all_rows), 200)
        self.assertTrue(all_rows[0].endswith("046"))
        self.assertTrue(all_rows[-1].endswith("final synthetic event"))

    def test_hidden_log_retains_events_without_native_text_redraw(self):
        from collections import deque
        from unittest.mock import Mock, patch

        panel=desktop_panels.DesktopPanels.__new__(desktop_panels.DesktopPanels)
        panel.log=deque(maxlen=200)
        panel.windows={"log":11}
        panel._show_events=Mock()
        gui=Mock()
        with patch.dict(sys.modules, {"win32gui":gui}):
            gui.IsWindowVisible.return_value=False
            for n in range(240):
                panel.record(f"fixture-{n}",1700000000)
            panel._show_events.assert_not_called()
            self.assertEqual(len(panel.log),200)
            self.assertTrue(panel.log[-1].endswith("fixture-239"))
            gui.IsWindowVisible.return_value=True
            panel.record("fixture-visible",1700000000)
            panel._show_events.assert_called_once_with()
            self.assertTrue(panel.log[-1].endswith("fixture-visible"))

    def test_legacy_staleness_without_a_scoped_delay_stays_visible(self):
        from unittest.mock import Mock, patch
        from awqm.tray_status import TrayInput, derive_tray_presentation
        now = 1700000000.
        older = _device("WLC-01", now-3600) | {"collection_generation":1, "stale":True}
        snap = LocalTraySnapshot(registered_count=1, monitored_ids=("WLC-01",), devices=(older,), interval=60)
        presentation = derive_tray_presentation(TrayInput(local=snap, now=now))
        self.assertEqual(presentation.reason_code, "command_stale")
        panel = desktop_panels.DesktopPanels.__new__(desktop_panels.DesktopPanels)
        panel.last_sample = None
        panel.last_backup_sample = None
        panel.last_manual_backup_samples = ()
        panel.collection_delays = desktop_panels.CollectionDelayEvents()
        panel.record = Mock()
        with patch.dict(sys.modules, {"win32gui": Mock()}):
            panel.update(presentation, snap)
        panel.record.assert_called_once_with(presentation.tooltip)


    def test_backup_receipt_is_displayed_in_both_native_panels_and_logged_once(self):
        from dataclasses import replace
        from unittest.mock import Mock, patch
        from awqm.tray_status import TrayInput,derive_tray_presentation
        now=1700000000
        base=LocalTraySnapshot(registered_count=1,registered_ids=("WLC-01",))
        panel=desktop_panels.DesktopPanels.__new__(desktop_panels.DesktopPanels)
        panel.last_sample=panel.last_backup_sample=None
        panel.last_manual_backup_samples=()
        panel.collection_delays=desktop_panels.CollectionDelayEvents()
        panel.device_rows=desktop_panels.NativeDeviceRows()
        panel.windows={"widget":1,"log":2}
        panel.controls={"widget":3,"log-summary":8}
        panel._render_rows=Mock()
        panel.record=Mock()
        gui=Mock()
        gui.IsWindowVisible.return_value=True
        gui.GetWindowText.return_value=""
        with patch.dict(sys.modules,{"win32gui":gui}):
            for event_at,label in ((now,"예약 백업 실패 · 백업 공간 부족"),(now+5,"예약 백업 정상화 · 새 백업 검증 완료")):
                snap=replace(base,backup_event_at=event_at,backup_summary=label)
                presentation=derive_tray_presentation(TrayInput(local=snap,now=event_at))
                panel.update(presentation,snap)
                panel.update(presentation,snap)
                self.assertIn(label,panel.widget_caption)
                self.assertIn(label,panel.summary_caption)
                self.assertEqual(sum(call.args==(label,event_at) for call in panel.record.call_args_list),1)
                self.assertTrue(any(call.args[0]==3 and label in call.args[1] for call in gui.SetWindowText.call_args_list))
                self.assertTrue(any(call.args[0]==8 and label in call.args[1] for call in gui.SetWindowText.call_args_list))
            manual="수동 백업 완료 · 검증 완료"
            snap=replace(base,backup_event_at=now+5,backup_summary="예약 백업 실패",manual_backup_events=((now+7,manual),))
            presentation=derive_tray_presentation(TrayInput(local=snap,now=now+7))
            panel.update(presentation,snap);panel.update(presentation,snap)
            self.assertIn(manual,panel.widget_caption);self.assertIn(manual,panel.summary_caption)
            self.assertIn("예약 백업 실패",panel.summary_caption)
            self.assertEqual(sum(call.args==(manual,now+7) for call in panel.record.call_args_list),1)


class TrayRefreshLoadReplay(unittest.TestCase):
    def test_full_roster_repeated_refresh_remains_bounded_and_keeps_device_selection(self):
        from collections import deque
        from dataclasses import replace
        from unittest.mock import Mock

        now = 1_700_000_000
        ids = tuple(f"WLC-{n:02d}" for n in range(1,21))
        panel = desktop_panels.DesktopPanels.__new__(desktop_panels.DesktopPanels)
        panel.log, panel.controls, panel.show_all_events = deque(maxlen=200), {"log":25}, True
        panel._update_text = Mock()
        panel._event_log_visible = lambda: True
        model = desktop_panels.NativeDeviceRows()
        for idx in range(480):
            at = now+idx*60
            order = ids[::-1] if idx % 2 else ids
            devices = tuple(_device(slot,at) | {"hostname":"SAME-LABEL",
                "current_round":{"started_at":at,"current_command":"show ap radio-summary",
                    "complete":idx % 2,"planned":2,"elapsed_seconds":1,
                    "commands":({"command":"show ap radio-summary","state":"collecting"},)}} for slot in ids)
            snapshot = LocalTraySnapshot(registered_count=20,registered_ids=order,monitored_ids=order,devices=devices,interval=60)
            self.assertEqual(tuple(row.id for row in model.update(snapshot,at)),order)
            if not idx:
                self.assertTrue(model.select("WLC-17"))
            if idx % 8 == 0:
                before = model.rows
                self.assertIs(model.update(replace(snapshot,available=False),at),before)
            self.assertEqual(model.selected.id,"WLC-17")
            self.assertEqual(len(model.selected.commands),1)
            panel.record(f"synthetic bounded refresh {idx:03d}",at)
            panel._update_text.reset_mock()
        self.assertEqual(len(panel.log),200)
        self.assertTrue(panel.log[0].endswith("280"))
        self.assertTrue(panel.log[-1].endswith("479"))


class NativeTrayEditViewport(unittest.TestCase):
    def apply(self, before, after, messages, *, follow_end):
        from types import SimpleNamespace
        from unittest.mock import Mock, patch
        constants = SimpleNamespace(**{k:k for k in (
            "EM_GETFIRSTVISIBLELINE","EM_GETSEL","EM_GETLINECOUNT","EM_SETSEL",
            "EM_SCROLLCARET","EM_LINESCROLL","EM_LINEINDEX","EM_LINEFROMCHAR")})
        steps={key:iter(value) for key,value in messages.items()}
        view=SimpleNamespace(GetWindowText=Mock(return_value=before),
                             SendMessage=Mock(side_effect=lambda _,key,*args:next(steps[key],0) if key in steps else 0),
                             SetWindowText=Mock())
        with patch.dict(sys.modules, {"win32con":constants,"win32gui":view}):
            desktop_panels.DesktopPanels._update_text(7,after,follow_end=follow_end)
        return [(c.args[1],*c.args[2:]) for c in view.SendMessage.call_args_list]

    def test_follow_tail_uses_actual_utf16_end_not_deselect_sentinel(self):
        items=self.apply("old","old\r\nnew😀",{"EM_GETLINECOUNT":[1]},follow_end=True)
        self.assertIn(("EM_SETSEL",10,10),items)
        self.assertNotIn(("EM_SETSEL",-1,-1),items)
        self.assertIn(("EM_SCROLLCARET",0,0),items)

    def test_rolling_history_preserves_selected_text_and_that_visible_line(self):
        before,after="gone\r\nkeep😀\r\nnext","keep😀\r\nnext\r\nnew"
        items=self.apply(before,after,{"EM_GETFIRSTVISIBLELINE":[1,1],"EM_GETSEL":[6|(12<<16)],
            "EM_GETLINECOUNT":[12],"EM_LINEINDEX":[6],"EM_LINEFROMCHAR":[0]},follow_end=True)
        self.assertIn(("EM_SETSEL",0,6),items)
        self.assertIn(("EM_LINESCROLL",0,-1),items)

    def test_history_refresh_does_not_drop_selection_even_on_last_screen(self):
        items=self.apply("select\r\nlast","select\r\nlast\r\nnew",
                         {"EM_GETFIRSTVISIBLELINE":[0,0],"EM_GETLINECOUNT":[2],
                          "EM_GETSEL":[6<<16],"EM_LINEINDEX":[0],"EM_LINEFROMCHAR":[0]},follow_end=True)
        self.assertIn(("EM_SETSEL",0,6),items)
        self.assertNotIn(("EM_SCROLLCARET",0,0),items)


class NativeTrayPanelGeometry(unittest.TestCase):
    def test_work_area_on_secondary_small_monitor_contains_both_windows(self):
        for kind in ("widget", "log"):
            for work in ((0, 0, 1280, 720), (-640, 32, 0, 412), (200, 100, 590, 390)):
                x, y, width, height = desktop_panels.panel_frame(kind, work)
                left, top, right, bottom = work
                self.assertGreaterEqual(x, left)
                self.assertGreaterEqual(y, top)
                self.assertLessEqual(x + width, right)
                self.assertLessEqual(y + height, bottom)

    def test_small_clients_keep_event_controls_and_scrolling_panes_inside(self):
        for kind in ("widget", "log"):
            controls = desktop_panels.panel_layout(kind, 344, 246)
            self.assertEqual(set(controls), {1, 2, 3, 4, 9} if kind == "widget"
                             else {3, 4, 5, 6, 7, 8, 9})
            for x, y, width, height in controls.values():
                self.assertGreater(width, 0)
                self.assertGreater(height, 0)
                self.assertLessEqual(x + width, 344)
                self.assertLessEqual(y + height, 246)
            for key in ({1, 2, 9} if kind == "widget" else {7, 9}):
                self.assertGreaterEqual(controls[key][3], 25)
            if kind == "log":
                self.assertGreaterEqual(controls[3][3], 45)
                self.assertGreaterEqual(controls[5][3], 45)
