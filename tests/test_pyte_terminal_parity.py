"""Offline cross-checks; the trusted legacy terminal path remains the default."""
import unittest

from awqm.cli_display import TerminalOutputLimit, TerminalStructureUncertain
from awqm.cli_sanitize import normalize_terminal_body, normalize_terminal_body_pyte


class PyteTerminalParityTests(unittest.TestCase):
    def test_cursor_overwrite_tabs_and_line_indices_match(self):
        raw = "column A\tB\r\nfirst\x1b[3C 9\r\nwrong\r\x1b[2Kgood\r\n\r\nend  \n"
        expected = normalize_terminal_body(raw)
        alternate = normalize_terminal_body_pyte(raw)
        self.assertEqual(alternate.split("\n"), expected.split("\n"))
        self.assertEqual(alternate, "column A        B\nfirst    9\ngood\n\nend  \n")

    def test_an_unverified_layout_cannot_bypass_the_legacy_renderer(self):
        with self.assertRaises(TerminalStructureUncertain):
            normalize_terminal_body_pyte("text\x1b[2Aunsafe")
        with self.assertRaises(TerminalOutputLimit):
            normalize_terminal_body_pyte("x\x1b[120C1", max_chars=16)
        with self.assertRaises(TerminalStructureUncertain):
            normalize_terminal_body_pyte("한글\x1b[3C1")
