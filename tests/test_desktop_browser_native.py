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


class NativeBrowserTraceTests(unittest.TestCase):
    def test_trace_preserves_selection_actions_and_omits_metadata(self):
        from tools.desktop_browser_validation import traced_selection_script
        script = traced_selection_script(selector._SELECT_TAB)
        without_trace = "\n".join(line for line in script.splitlines()
                                   if "Write-AwqmStage " not in line)
        for call in ("$ui::FromHandle", "$element.Current.ControlType",
                     "$element.Current.Name", "$element.GetCurrentPattern",
                     "$selection.Select()", "$walker.GetFirstChild", "$walker.GetNextSibling"):
            self.assertEqual(without_trace.count(call), selector._SELECT_TAB.count(call))
        self.assertNotIn('WriteLine($handle)', script.split("function Write-AwqmStage", 1)[1].split("}", 1)[0])

    def test_trace_filters_non_categories_and_preserves_interrupted_stage(self):
        from tools.desktop_browser_validation import parse_uia_trace
        trace = parse_uia_trace(b"AWQM_STAGE|assembly_begin|12\n"
                                b"AWQM_STAGE|assembly_ready|822\n"
                                b"sensitive provider error or title\n"
                                b"AWQM_STAGE|unknown|823\n"
                                b"AWQM_STAGE|type_begin|831\n")
        self.assertEqual(trace["stage_count"], 3)
        self.assertEqual(trace["last"][-1], ("type_begin", 831))
        self.assertEqual(trace["slow_calls_ms"], [("assembly_begin", 810)])
        self.assertNotIn("sensitive", str(trace))
