from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from awqm.desktop_reset_restart import DesktopExecutable, DesktopResetRestart
from awqm.uninstall_scope import RESET_MARKER


class DesktopResetRestartTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory())).resolve()
        self.exe = DesktopExecutable(self.root / "AWQM.exe", (1, 2, 3, 4))
        self.sid = "S-1-5-21-1"
        self.owner = self.enterContext(patch("awqm.windows_security.current_sid", return_value=self.sid))
        self.scope = self.enterContext(patch("awqm.data_reset_quiescence._native_scope_root", return_value=self.root))
        self.current_image = self.enterContext(patch("awqm.desktop_reset_restart.capture_desktop_executable",
                                                   return_value=self.exe))
        self.spawn = self.enterContext(patch("awqm.desktop_reset_restart.Popen"))
        self.restart = DesktopResetRestart(self.root, self.sid, self.exe)

    def test_verified_completion_launches_exact_image_once_without_arguments(self):
        for status in (None, "not_started", "unconfirmed", "already_completed"):
            self.assertFalse(self.restart.launch_completed(status))
        self.spawn.assert_not_called()
        self.assertTrue(self.restart.launch_completed("completed"))
        self.assertFalse(self.restart.launch_completed("completed"))
        self.spawn.assert_called_once()
        self.assertEqual(self.spawn.call_args.args, ([str(self.exe.path)],))
        kwargs = self.spawn.call_args.kwargs
        self.assertEqual(kwargs["executable"], str(self.exe.path))
        self.assertFalse(kwargs["shell"])
        self.assertTrue(kwargs["close_fds"])
        self.assertEqual(kwargs["env"]["PYINSTALLER_RESET_ENVIRONMENT"], "1")

    def test_marker_disallows_restart_and_is_not_removed(self):
        marker = self.root / RESET_MARKER
        marker.write_bytes(b"temporary fenced fixture")
        self.assertFalse(self.restart.launch_completed("completed"))
        self.assertTrue(marker.exists())
        self.spawn.assert_not_called()

    def test_changed_owner_scope_or_image_never_relaunches(self):
        for binding, changed, original in (
                (self.owner,"S-1-5-21-2",self.sid), (self.scope,self.root / "other",self.root),
                (self.current_image,DesktopExecutable(self.exe.path,(1, 4, 3, 4)),self.exe)):
            binding.return_value = changed
            restart = DesktopResetRestart(self.root, self.sid, self.exe)
            self.assertFalse(restart.launch_completed("completed"))
            binding.return_value = original
        self.spawn.assert_not_called()

    def test_spawn_failure_does_not_retry_automatically(self):
        self.spawn.side_effect = OSError("simulated")
        self.assertFalse(self.restart.launch_completed("completed"))
        self.assertFalse(self.restart.launch_completed("completed"))
        self.spawn.assert_called_once()
