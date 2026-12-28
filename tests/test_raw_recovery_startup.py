"""Startup recovery is a separate, explicit native owner decision."""
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock, patch
from types import SimpleNamespace

from awqm.manual_history_plan import PlanRejected
from awqm.manual_history_raw_candidate import _FENCE


class RawRecoveryStartupTests(TestCase):
    def setUp(self):
        self.root=Path(self.enterContext(TemporaryDirectory())).resolve()
        self.marker=self.root/_FENCE
        self.marker.mkdir()
        self.sid="S-1-5-21-1"
        self.intent=SimpleNamespace(targets=(SimpleNamespace(day="20261031"),
                                             SimpleNamespace(day="20261101")),
                                    backup_id=(1,2),backup_digest="a"*64)
        self.backup=self.root/"backup"/("manual-"+"b"*32)
        self.discovery=self.enterContext(patch("awqm.windows_raw_coordinator.discover_protected_raw_recovery",
            return_value=(self.intent,self.backup,"delete_mode_verified")))
        self.recover=self.enterContext(patch("awqm.windows_raw_coordinator.recover_protected_windows_raw_candidate"))
        self.observe=self.enterContext(patch("awqm.manual_history_backup_choice._observe",
            return_value=SimpleNamespace(folder=self.backup,identity=(1,2),manifest=(None,"a"*64),
                                         created="2026-11-02T01:02:03+00:00")))
        self.enterContext(patch("awqm.manual_history_raw_candidate.encode_raw_phase"))
        self.enterContext(patch("awqm.windows_security.current_sid",return_value=self.sid))
        self.service=self.enterContext(patch("awqm.desktop_app.service_state",return_value="missing"))
        self.ask=Mock(side_effect=[True,True])
        self.tell=Mock()

    def run_recovery(self):
        from awqm.raw_recovery_startup import review_startup_raw_recovery
        with patch("awqm.raw_recovery_startup.sys.platform","win32"):
            return review_startup_raw_recovery(self.root,ask=self.ask,tell=self.tell)

    def test_no_marker_starts_without_discovery_or_prompt(self):
        self.marker.rmdir()
        self.assertTrue(self.run_recovery())
        self.ask.assert_not_called()
        self.discovery.assert_not_called()
        self.recover.assert_not_called()

    def test_cancel_either_prompt_and_changed_saved_point_or_service_never_recovers(self):
        for choices in ([False],[True,False]):
            self.ask.side_effect=choices
            self.assertFalse(self.run_recovery())
            self.recover.assert_not_called()
            self.assertTrue(self.marker.is_dir())
        self.ask.side_effect=[True,True]
        self.discovery.side_effect=[(self.intent,self.backup,"delete_mode_verified"),
                                    (self.intent,self.backup,"committed")]
        self.assertFalse(self.run_recovery())
        self.recover.assert_not_called()
        self.discovery.side_effect=None
        for registration in ("running", "stopped", "unknown"):
            with self.subTest(registration=registration):
                self.service.return_value=registration
                self.ask.side_effect=[True,True]
                self.assertFalse(self.run_recovery())
                self.recover.assert_not_called()
                self.assertTrue(self.marker.is_dir())

    def test_exact_recovery_review_dates_saved_point_owner_and_explicit_new_approval(self):
        def approved(intent,**kw):
            self.assertEqual(intent,self.intent)
            self.assertEqual(kw["backup"],self.backup)
            self.assertIs(kw["approved"],True)
            self.assertEqual(kw["expected_sid"],self.sid)
            self.assertTrue(kw["quiescent"]())
            self.assertTrue(kw["owner"]())
            self.marker.rmdir()
            return "rolled_back"
        self.recover.side_effect=approved
        self.assertTrue(self.run_recovery())
        self.assertEqual(self.ask.call_count,2)
        text=self.ask.call_args.args[0]
        self.assertIn("2026-10-31",text)
        self.assertIn("2026-11-01",text)
        self.assertIn("2026-11-02 10:02:03",text)
        self.assertNotIn(str(self.root),text)
        self.assertNotIn(self.sid,text)
        self.assertIn("삭제를 다시 실행하지",text)
        self.assertEqual(self.discovery.call_count,2)
        self.recover.assert_called_once()
        self.assertIsNone(self.recover.call_args.kwargs["owner"]())
        self.assertIn("반영되지",self.tell.call_args.args[0])

    def test_claimed_success_without_clearing_marker_does_not_start(self):
        self.recover.return_value="committed"
        self.assertFalse(self.run_recovery())
        self.assertTrue(self.marker.is_dir())
        self.assertIn("확인할 수 없",self.tell.call_args.args[0])

    def test_run_desktop_cancel_never_constructs_dashboard_or_writer(self):
        from awqm.desktop_app import run_desktop
        from contextlib import ExitStack
        import sys
        modules={name:Mock() for name in ("win32api","win32con","win32event","win32gui","win32process")}
        modules["win32api"].GetLastError.return_value=0
        mutex=modules["win32event"].CreateMutex.return_value
        with (patch.dict(sys.modules,modules),patch("awqm.desktop_app.hide_own_console"),
              patch("awqm.device_profiles.Profiles",return_value=SimpleNamespace(root=self.root)),
              patch("awqm.raw_recovery_startup.native_startup_raw_recovery",return_value=False) as recovery,
              patch("awqm.desktop_app.legacy_installation_notice",return_value=None),
              patch("awqm.desktop_app.install_runtime_crash_guards") as crash_guard,
              patch("awqm.desktop_app.Dashboard") as dashboard,
              patch("awqm.desktop_app.DesktopWindow") as window):
            run_desktop(False)
            self.assertEqual(recovery.call_args.args,(self.root,))
            dashboard.assert_not_called()
            window.assert_not_called()
            crash_guard.assert_not_called()
        mutex.Close.assert_called_once()
