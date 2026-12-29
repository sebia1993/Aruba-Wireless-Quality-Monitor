"""Desktop start and tray actions must be explicit and bound to the displayed roster."""
from tempfile import TemporaryDirectory
from threading import Event
from time import time
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch

from awqm.desktop_app import DesktopWindow
from awqm.device_profiles import Profiles
from awqm.device_web import DeviceWeb
from awqm.tray_status import LocalTraySnapshot, TrayInput, derive_tray_presentation
from tests.test_local_handoff import configure, until
from tools.desktop_http_fixture import Monitor


class RosterTests(TestCase):
    def create(self, count=3):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        profiles = Profiles(tmp.name)
        self.monitor = Monitor(profiles)
        self.web = DeviceWeb(profiles, self.monitor, core_only=True)
        self.addCleanup(self.web.close)
        config = configure(count)
        self.web.dispatch({**config, "password": "fixture-only-password"})
        self.monitor.provision_existing_trust(config["hosts"])
        return self.web

    def request(self, ids, mode="selected"):
        read = self.web.dispatch({"action":"read", "table":"AP", "page":0, "id":None})
        return {"action":"start_selected", "ids":ids, "mode":mode,
                "revision":read["observation_scope_revision"], "selection_token":read["selection_token"]}

    def run_request(self, request):
        result = self.web.dispatch(request)
        self.assertEqual(result["start_state"], "starting")
        until(lambda: not self.web.startup.pending() and self.web.batch is None)

    def test_existing_22_is_not_truncated_and_21_custom_cannot_partially_start(self):
        web = self.create(22)
        ids = list(web._saved())
        for mode in ("existing", "selected"):
            with self.assertRaises(ValueError):
                web.dispatch(self.request(ids[:-1], mode))
        self.assertFalse(self.monitor.requests)
        self.run_request(self.request(ids, "existing"))
        self.assertEqual(self.monitor.requests, [(i, False) for i in ids])

    def test_old_probe_cannot_connect_to_reused_slot_or_changed_account(self):
        web = self.create(1)
        for action in ("test_one", "preflight_one"):
            read = self.request(["WLC-1"])
            request = dict(action=action, id="WLC-1", selection_token=read["selection_token"])
            before = web._saved()["WLC-1"]
            host = "192.0.2.98" if action=="test_one" else "192.0.2.99"
            web.profiles.configure_shared("other", "new-fixture", False, [host])
            self.assertNotEqual(before.host, web._saved()["WLC-1"].host)
            with self.assertRaisesRegex(ValueError, "다시 선택"):
                web.dispatch(request)
            with self.assertRaises(ValueError):
                web.dispatch(dict(action=action,id="WLC-1"))
        self.assertFalse(self.monitor.requests)

    def test_custom_limit_inclusive_and_duplicate_stale_request_is_rejected(self):
        web = self.create(22)
        ids = list(web._saved())[:20]
        request = self.request(ids)
        self.run_request(request)
        with self.assertRaises(ValueError):
            web.dispatch(request)
        self.assertEqual(self.monitor.requests, [(i, False) for i in ids])

    def test_old_tray_click_cannot_reverse_pause_or_restart_every_registered_device(self):
        web = self.create()
        ids = ["WLC-1", "WLC-3"]
        self.run_request(self.request(ids))
        active = web.tray_snapshot()
        self.assertEqual(DesktopWindow.collection_menu_action(active)[0], "pause")
        web.toggle_collection_pause(expected=active)
        with self.assertRaises(ValueError):
            web.toggle_collection_pause(expected=active)
        web.profiles.append_shared_devices(["192.0.2.10"])
        paused = web.tray_snapshot()
        self.assertEqual(DesktopWindow.collection_menu_action(paused)[0], "resume")
        self.assertEqual(set(paused.paused_ids), set(ids))
        web.profiles.forget_session()
        with self.assertRaises(ValueError):
            web.toggle_collection_pause(expected=paused)
        web.dispatch({"action":"start_with_session_password", "password":"fixture-only-password"})
        until(lambda: web.batch is None)
        with self.assertRaises(ValueError):
            web.toggle_collection_pause(expected=paused)
        self.assertEqual(self.monitor.requests, [(i, False) for i in ids * 2])

    def test_individual_resume_cannot_bypass_global_pause_or_common_login_hold(self):
        web = self.create()
        self.run_request(self.request(["WLC-1"]))
        web.dispatch({"action":"pause_wlc", "id":"WLC-2"})
        resume = {"action":"resume_wlc", "id":"WLC-2"}
        web.toggle_collection_pause()
        for action in ("pause_wlc", "resume_wlc"):
            with self.assertRaises(ValueError):
                web.dispatch({**resume, "action":action})
        self.assertEqual(self.monitor.requests, [("WLC-1", False)])
        self.assertEqual(web.tray_snapshot().paused_ids, ("WLC-1",))
        old = web._selection_guard()
        web.toggle_collection_pause()
        until(lambda: web.batch is None)
        with self.assertRaises(ValueError):
            web.dispatch({**resume, "selection_token":old})
        self.monitor.login_blocked = True
        with patch.object(self.monitor, "reset_login_block") as reset, self.assertRaises(ValueError):
            web.dispatch(resume)
        reset.assert_not_called()
        self.assertTrue(self.monitor.login_blocked)
        self.assertIn("192.0.2.2", web._paused_hosts())
        self.assertEqual(self.monitor.requests, [("WLC-1", False)] * 2)

    def test_new_shared_username_retires_pause_and_requires_new_target_selection(self):
        web = self.create()
        self.run_request(self.request(["WLC-1"]))
        web.toggle_collection_pause()
        paused = web.tray_snapshot()
        stale = self.request(["WLC-1"], "resume")
        web.dispatch({**configure(3), "username":"replacement"})
        current = web.tray_snapshot()
        self.assertFalse(current.paused)
        self.assertEqual(DesktopWindow.collection_menu_action(current)[0], "targets")
        with self.assertRaises(ValueError):
            web.toggle_collection_pause(expected=paused)
        with self.assertRaises(ValueError):
            web.dispatch(stale)
        read = web.dispatch({"action":"read", "table":"AP", "page":0, "id":None})
        self.assertTrue(all(slot["can_start_selected"] for slot in read["slots"]))
        self.assertEqual(self.monitor.requests, [("WLC-1", False)])

    def test_resume_from_browser_cannot_expand_or_reuse_missing_password(self):
        web = self.create()
        self.run_request(self.request(["WLC-1", "WLC-3"]))
        web.toggle_collection_pause()
        web.profiles.forget_session()
        with self.assertRaises(ValueError):
            web.dispatch(self.request(["WLC-2"], "resume"))
        with self.assertRaises(ValueError):
            web.dispatch(self.request(["WLC-1"], "resume"))
        self.run_request({**self.request(["WLC-3"], "resume"), "password":"fixture-only-password"})
        self.assertEqual(self.monitor.requests, [("WLC-1",False), ("WLC-3",False), ("WLC-3",False)])

        current = web.tray_snapshot()
        self.assertEqual(current.paused_ids, ("WLC-1",))
        self.assertEqual(set(web._pause_identities), {"WLC-1"})
        self.assertEqual(current.monitored_ids, ("WLC-3",))
        presentation = derive_tray_presentation(TrayInput(local=current))
        self.assertNotEqual(presentation.phase, "PAUSED")
        self.assertIn("일시정지 1대", presentation.summary)
        web.toggle_collection_pause(expected=current, action="resume")
        until(lambda: web.batch is None)
        self.assertEqual(self.monitor.requests[-1], ("WLC-1", False))
        self.assertEqual(len(self.monitor.requests), 4)
        self.assertFalse(web.tray_snapshot().paused_ids)
        self.assertFalse(web._pause_identities)

    def test_mixed_tray_pause_preserves_held_targets_and_rejects_stale_resume(self):
        web = self.create()
        self.run_request(self.request(["WLC-1","WLC-3"]))
        web.toggle_collection_pause()
        self.run_request(self.request(["WLC-3"],"resume"))
        mixed = web.tray_snapshot()
        web.toggle_collection_pause(expected=mixed,action="pause")
        self.assertEqual(set(web.tray_snapshot().paused_ids), {"WLC-1","WLC-3"})
        self.assertEqual(set(web._pause_identities), {"WLC-1","WLC-3"})
        with self.assertRaises(ValueError):
            web.toggle_collection_pause(expected=mixed,action="resume")
        web.dispatch({"action":"stop_all"})
        self.assertFalse(web.tray_snapshot().paused_ids)
        self.assertFalse(web._pause_identities)
        self.assertEqual(len(self.monitor.requests),3)

    def test_mixed_menu_keeps_pause_and_resume_distinct_and_exit_direct(self):
        current = LocalTraySnapshot(paused=True, paused_ids=("WLC-1",), monitored_ids=("WLC-3",))
        window = DesktopWindow.__new__(DesktopWindow)
        window.hwnd = 22
        window._tray_sync = SimpleNamespace(last_local_snapshot=current)
        window._evaluate_tray = Mock(return_value=SimpleNamespace(summary="fixture"))
        window.management_menu_items = Mock(return_value=([],))
        window.tray_collection_action,window.begin_shutdown = Mock(),Mock()
        menu = Mock()
        menu.GetCursorPos.return_value = (0,0)
        flags = SimpleNamespace(MF_STRING=0,MF_GRAYED=1,MF_POPUP=2,TPM_RETURNCMD=4,
                                TPM_RIGHTBUTTON=8,WM_COMMAND=273,WM_NULL=0)
        with patch.dict("sys.modules",win32gui=menu,win32con=flags):
            for command,action in ((window.PAUSE_ACTIVE,"pause"), (window.PAUSE,"resume")):
                menu.TrackPopupMenu.return_value = command
                window.tray_menu()
                window.tray_collection_action.assert_called_with(action,current)
                labels = {call.args[2]:call.args[3] for call in menu.AppendMenu.call_args_list}
                self.assertIn("수집 중인 1대 일시정지", labels[window.PAUSE_ACTIVE])
                self.assertIn("일시정지한 1대 수집 재개", labels[window.PAUSE])
            menu.PostMessage.reset_mock()
            menu.TrackPopupMenu.return_value = window.CLOSE
            window.tray_menu()
            window.begin_shutdown.assert_called_once_with()
            menu.PostMessage.assert_not_called()

    def test_individual_mm_controls_use_registration_not_ap_membership(self):
        web = self.create(2)
        mm = web._saved()["WLC-2"]
        web.profiles.set_device_role(mm, "mm")
        scope = {"primary": "all", "controller": mm.id, "members": [mm.id]}
        for invalid in (dict(scope, members=["WLC-1", mm.id]),
                        dict(scope, controller="WLC-3", members=["WLC-3"])):
            with self.assertRaises(ValueError):
                web._check_collection_scope(invalid, [invalid["controller"]])
        with self.assertRaises(ValueError):
            web._check_collection_scope(scope, ["WLC-1"])
        self.run_request(dict(self.request([mm.id]), collection_scope=scope))
        self.assertEqual(self.monitor.requests, [(mm.id, False)])
        for action in ("pause_wlc", "resume_wlc", "header_stop_one"):
            data = dict(action=action, id=mm.id, collection_scope=scope,
                        selection_token=web._selection_guard(), header_revision=web.observation_scope_revision)
            if action == "header_stop_one":
                data["confirm_reboot_observation"] = False
            web.dispatch(data)
            until(lambda: not web.startup.pending() and web.batch is None)
        self.assertEqual(self.monitor.requests, [(mm.id, False)] * 2)
        self.assertNotIn(mm.id, web.monitored)

    def test_group_rechecked_before_start_and_after_delayed_preflight(self):
        web = self.create(4)
        scope = {"primary":"rf:west","controller":"","members":["WLC-1","WLC-2"]}
        group = {"group":"west","last_at":int(time()),"members":2,"member_slots":scope["members"]}
        entered, release = Event(), Event()
        probe = web.startup._probe
        def held():
            entered.set()
            release.wait(5)
            return probe()
        with patch("awqm.rf_store.RFStore.current_rosters",return_value=[group]), patch.object(web.startup,"_probe",held):
            with self.assertRaises(ValueError):
                web.dispatch(dict(self.request(["WLC-3"]),collection_scope=scope))
            with self.assertRaises(ValueError):
                web.dispatch({"action":"stop_all","collection_scope":scope})
            request = dict(self.request(["WLC-1"]),collection_scope=scope)
            web.dispatch(request)
            try:
                self.assertTrue(entered.wait(3))
                group["member_slots"]=["WLC-1","WLC-4"]
            finally:
                release.set()
            until(lambda: not web.startup.pending())
            self.assertFalse(self.monitor.requests)
            with self.assertRaises(ValueError):
                web.dispatch(request)
            self.assertFalse(self.monitor.requests)

    def test_credentials_changed_during_preflight_never_reach_monitor(self):
        web = self.create()
        entered, release = Event(), Event()
        probe = web.startup._probe
        def held():
            entered.set()
            release.wait(5)
            return probe()
        with patch.object(web.startup, "_probe", held):
            try:
                web.dispatch(self.request(["WLC-1"]))
                self.assertTrue(entered.wait(2))
                web.profiles.forget_session()
            finally:
                release.set()
            until(lambda: not web.startup.pending())
        self.assertFalse(self.monitor.requests)

    def test_same_address_with_replaced_registration_cannot_reuse_a_stale_selection(self):
        web = self.create()
        old = self.request(["WLC-1"])
        hosts = ["192.0.2.1","192.0.2.2","192.0.2.3"]
        web.profiles.configure_shared("fixture", "fixture-only-password", False, hosts[1:])
        web.profiles.configure_shared("fixture", "fixture-only-password", False, hosts)
        with self.assertRaises(ValueError):
            web.dispatch(old)
        self.assertFalse(self.monitor.requests)

    def test_idle_tray_only_opens_registration_or_target_review(self):
        window = DesktopWindow.__new__(DesktopWindow)
        window._shutting_down = False
        window.open, window.show_settings, window.dashboard = Mock(), Mock(), Mock()
        for count in (0, 2):
            snapshot = LocalTraySnapshot(registered_count=count)
            action, label = DesktopWindow.collection_menu_action(snapshot)
            self.assertTrue(label)
            window.tray_collection_action(action, snapshot)
        window.show_settings.assert_called_once_with()
        window.open.assert_called_once_with(collection_targets=True)
        window.dashboard.devices.toggle_collection_pause.assert_not_called()
        self.assertIsNone(DesktopWindow.collection_menu_action(LocalTraySnapshot(ownership="draining"))[0])
