import unittest

from tools.tray_validation import verify_measured_dpi, verify_tab_order


class TrayValidationScopeTests(unittest.TestCase):
    def test_dpi_measurement_cannot_be_relabelled(self):
        for dpi in (96, 120, 144):
            self.assertEqual(verify_measured_dpi(dpi, dpi), dpi)
        with self.assertRaisesRegex(RuntimeError, "expected 144"):
            verify_measured_dpi(96, 144)
        with self.assertRaisesRegex(RuntimeError, "could not measure"):
            verify_measured_dpi(0, None)

    def test_native_tab_cycle_must_match_in_both_directions(self):
        expected = (1, 2, 3)
        forward = {1: 2, 2: 3, 3: 1}
        back = {1: 3, 2: 1, 3: 2}
        verify_tab_order(expected, lambda child, reverse: (back if reverse else forward)[child])
        with self.assertRaisesRegex(RuntimeError, "reverse"):
            verify_tab_order(expected, lambda child, reverse: forward[child])
