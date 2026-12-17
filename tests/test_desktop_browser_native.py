"""Native selector boundary checks without requiring Windows in unit discovery."""
import os
from pathlib import Path
import subprocess
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from awqm import desktop_browser as selector


class NativeBrowserSelectionTests(unittest.TestCase):
    def activate(self, selected):
        gui = Mock()
        gui.GetWindowText.return_value = "another tab"
        gui.IsWindow.return_value = True
        gui.IsIconic.return_value = False
        windows = {10: 100, 11: 100, 20: 200}
        modules = dict(pywintypes=SimpleNamespace(error=OSError),
                       win32con=SimpleNamespace(SW_RESTORE=9), win32gui=gui)
        with patch.dict("sys.modules", modules), patch.dict(os.environ, {"SystemRoot": str(Path("windows"))}), \
                patch.object(selector, "_browser_windows", return_value=windows), \
                patch.object(subprocess, "CREATE_NO_WINDOW", 0, create=True), \
                patch.object(subprocess, "run", return_value=SimpleNamespace(returncode=0, stdout=selected)) as run:
            result = selector.activate_tab("[AWQM-fixture]", (10, 100))
        self.assertEqual(run.call_args.kwargs["env"]["AWQM_BROWSER_WINDOWS"], "10,11")
        return result, gui

    def test_result_cannot_foreground_a_window_outside_the_candidate_owner(self):
        result, gui = self.activate(b"20")
        self.assertFalse(result)
        gui.SetForegroundWindow.assert_not_called()

    def test_result_can_foreground_a_window_for_the_same_browser_pid(self):
        result, gui = self.activate(b"11")
        self.assertTrue(result)
        gui.SetForegroundWindow.assert_called_once_with(11)
