import sys
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase, skipUnless
from unittest.mock import patch

from awqm.data_reset import Mode, StalePlan
from awqm.windows_uninstall_reset import Choice, WindowsUninstallReset


class WindowsUninstallResetTests(TestCase):
    def setUp(self):
        workspace = TemporaryDirectory()
        self.addCleanup(workspace.cleanup)
        self.root = Path(workspace.name) / "AWQM" / "desktop"
        (self.root / "data").mkdir(parents=True)
        self.source = self.root / "data" / "association.db"
        self.source.write_bytes(b"synthetic")
        for name, value in (("_is_windows", True), ("_native_scope_root", self.root),
                            ("current_sid", "S-1-5-21-1"),
                            ("_desktop_scm_state", "missing")):
            fake = patch("awqm.windows_uninstall_reset." + name, return_value=value)
            setattr(self, name, fake.start())
            self.addCleanup(fake.stop)
        self.live=True
        self.session = WindowsUninstallReset(authority=lambda:self.live)

    def test_without_held_native_transport_no_reset_plan_is_admitted(self):
        with self.assertRaises(StalePlan):
            WindowsUninstallReset().preview(Choice.B)
        self.assertTrue(self.source.exists())

    def test_revoked_transport_never_re_admits_old_review(self):
        review=self.session.preview(Choice.B)
        self.live=False
        with patch("awqm.windows_uninstall_reset.run_windows_desktop_history_reset") as run:
            with self.assertRaises(StalePlan):
                self.session.execute(review,choice=Choice.B,approved=True)
            self.live=True
            with self.assertRaises(StalePlan):
                self.session.execute(review,choice=Choice.B,approved=True)
            run.assert_not_called()
        self.assertTrue(self.source.exists())

    def test_transport_loss_during_common_executor_blocks_program_removal_even_if_scope_matches(self):
        review=self.session.preview(Choice.B)
        def execute(plan,*,backup,authorized):
            self.assertTrue(authorized())
            self.live=False
            self.assertFalse(authorized())
            self.live=True
            self.assertFalse(authorized())
            return SimpleNamespace(status="completed")
        with patch("awqm.windows_uninstall_reset.run_windows_desktop_history_reset",side_effect=execute):
            self.assertEqual(self.session.execute(review,choice=Choice.B,approved=True),"unconfirmed")

    def test_b_and_c_route_to_exact_common_engine(self):
        for choice, mode, runner in ((Choice.B, Mode.HISTORY, "run_windows_desktop_history_reset"),
                                     (Choice.C, Mode.FULL, "run_windows_desktop_full_reset")):
            with self.subTest(choice=choice), patch("awqm.windows_uninstall_reset." + runner) as run:
                def execute(plan, *, backup, authorized):
                    self.assertEqual((plan.root, plan.scope, plan.mode, backup),
                                     (self.root, "desktop", mode, False))
                    self.assertIs(authorized(), True)
                    self._desktop_scm_state.return_value = "running"
                    self.assertIs(authorized(), False)
                    self._desktop_scm_state.return_value = "missing"
                    return SimpleNamespace(status="completed")
                run.side_effect = execute
                preview = self.session.preview(choice)
                self.assertNotIn(str(self.root), repr(preview))
                with self.assertRaises(StalePlan):
                    self.session.execute(preview, choice=choice, approved=False)
                self.assertEqual(self.session.execute(preview, choice=choice, approved=True), "completed")
                with self.assertRaises(StalePlan):
                    self.session.execute(preview, choice=choice, approved=True)
                run.assert_called_once()
                self.assertTrue(self.source.exists())

    def test_other_scope_or_changed_inventory_never_reaches_engine(self):
        preview = self.session.preview(Choice.B)
        with patch("awqm.windows_uninstall_reset.run_windows_desktop_history_reset") as run:
            for fake, mismatch in ((self.current_sid, "S-1-5-21-2"),
                                   (self._native_scope_root, self.root.parent),
                                   (self._desktop_scm_state, "stopped")):
                prior = fake.return_value
                fake.return_value = mismatch
                with self.assertRaises(StalePlan):
                    self.session.execute(preview, choice=Choice.B, approved=True)
                fake.return_value = prior
            self.source.write_bytes(b"changed synthetic")
            with self.assertRaises(StalePlan):
                self.session.execute(preview, choice=Choice.B, approved=True)
            run.assert_not_called()

    def test_choice_a_is_never_a_reset_and_reconstructed_token_is_rejected(self):
        preview = self.session.preview(Choice.C)
        for forged, choice in ((preview, Choice.A), (preview, Choice.B),
                               (replace(preview), Choice.C)):
            with self.assertRaises(StalePlan):
                self.session.execute(forged, choice=choice, approved=True)
        with self.assertRaises(StalePlan):
            self.session.preview(Choice.A)

    def test_cancel_expiry_and_signalled_recovery_never_authorize_again(self):
        now = [100]
        session = WindowsUninstallReset(clock=lambda: now[0],authority=lambda:True)
        cancelled = session.preview(Choice.B)
        session.cancel()
        expired = session.preview(Choice.B)
        now[0] += 180
        with patch("awqm.windows_uninstall_reset.run_windows_desktop_history_reset") as run:
            for pretence in (cancelled, expired):
                with self.assertRaises(StalePlan):
                    session.execute(pretence, choice=Choice.B, approved=True)
            run.assert_not_called()
            consumed = session.preview(Choice.B)
            from awqm.data_reset_fence import RecoveryRequired
            run.side_effect = RecoveryRequired()
            with self.assertRaises(RecoveryRequired):
                session.execute(consumed, choice=Choice.B, approved=True)
            with self.assertRaises(StalePlan):
                session.execute(consumed, choice=Choice.B, approved=True)
            run.assert_called_once()


@skipUnless(sys.platform == "win32", "requires fixed native Windows NTFS")
class NativeWindowsUninstallResetTests(TestCase):
    def test_b_c_use_native_executor_and_keep_external_files(self):
        import win32api
        import win32con
        import win32file
        from awqm import data_reset_quiescence as gates
        from awqm.data_reset_fence import require_startup_clear
        from awqm.windows_security import current_sid
        from awqm.windows_reset_prepare import _private_security

        for choice in (Choice.B, Choice.C):
            with self.subTest(choice=choice), TemporaryDirectory() as temp:
                folder = Path(temp).resolve()
                if (win32file.GetDriveType(folder.anchor) != win32con.DRIVE_FIXED
                        or win32api.GetVolumeInformation(folder.anchor)[4] != "NTFS"):
                    self.skipTest("not a fixed local NTFS test volume")
                root = folder / "AWQM" / "desktop"
                (root / "data").mkdir(parents=True)
                (root / "config").mkdir()
                history = root / "data" / "association.db"
                settings = root / "config" / "collection.json"
                for path in (history, settings):
                    handle = win32file.CreateFile(str(path), win32con.GENERIC_WRITE, 0,
                        _private_security(current_sid()), win32con.CREATE_NEW,
                        win32con.FILE_ATTRIBUTE_NORMAL, None)
                    try:
                        self.assertEqual(win32file.WriteFile(handle, b"fixture"), (0, 7))
                        win32file.FlushFileBuffers(handle)
                    finally:
                        handle.Close()
                outside = folder / "operator-export.txt"
                outside.write_bytes(b"outside")
                with patch.object(gates, "_native_scope_root", return_value=root), \
                     patch.object(gates, "_desktop_scm_state", return_value="missing"), \
                     patch("awqm.windows_uninstall_reset._native_scope_root", return_value=root), \
                     patch("awqm.windows_uninstall_reset._desktop_scm_state", return_value="missing"):
                    # This fixture qualifies only the native engine, not transport.
                    session = WindowsUninstallReset(authority=lambda:True)
                    review = session.preview(choice)
                    self.assertEqual(session.execute(review, choice=choice, approved=True), "completed")
                require_startup_clear(root)
                self.assertFalse(history.exists())
                self.assertEqual(settings.exists(), choice is Choice.B)
                self.assertEqual(outside.read_bytes(), b"outside")
