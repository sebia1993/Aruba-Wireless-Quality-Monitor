"""Prevent an emulated DPR from being reported as independent native proof."""
import unittest

from tools.settings_native_dpi_validation import check_scale


class SettingsNativeDPIValidationTests(unittest.TestCase):
    def test_matching_dpi_and_dpr(self):
        for dpi, dpr in ((96, 1), (120, 1.25), (144, 1.5)):
            check_scale(dpi, dpr, dpi)

    def test_different_browser_scale_refused(self):
        with self.assertRaisesRegex(AssertionError, "DPR"):
            check_scale(96, 1.5, None)

    def test_wrong_os_dpi_refused_even_when_browser_matches_actual(self):
        with self.assertRaisesRegex(AssertionError, "required 144"):
            check_scale(120, 1.25, 144)
