import sqlite3
import tempfile
import unittest

from awqm.device_profiles import Profiles
from awqm.release_notice import claim, prepare


class DashboardVersionTests(unittest.TestCase):
    def test_new_install_upgrade_repeat_downgrade_and_next_version(self):
        with sqlite3.connect(":memory:") as db:
            prepare(db, False, "1.0.39")
            self.assertEqual(claim(db, "operator", "1.0.39")["changes"], [])
            self.assertEqual(len(claim(db, "operator", "1.0.40")["changes"]), 3)
            self.assertEqual(claim(db, "operator", "1.0.40")["changes"], [])
            self.assertEqual(claim(db, "operator", "1.0.39")["changes"], [])
            self.assertEqual(claim(db, "operator", "1.0.40")["changes"], [])
            self.assertEqual(len(claim(db, "operator", "1.1.0")["changes"]), 3)
            self.assertEqual(len(claim(db, "other", "1.1.0")["changes"]), 3)

    def test_previous_install_without_receipt_is_bootstrapped_once(self):
        with sqlite3.connect(":memory:") as db:
            prepare(db, True, "1.0.40")
            self.assertEqual(len(claim(db, "desktop", "1.0.40")["changes"]), 3)
            prepare(db, True, "1.0.40")
            self.assertEqual(claim(db, "desktop", "1.0.40")["changes"], [])

    def test_desktop_profile_uses_durable_receipt(self):
        with tempfile.TemporaryDirectory() as root:
            self.assertEqual(Profiles(root).dashboard_release_notice()["changes"], [])
            self.assertEqual(Profiles(root).dashboard_release_notice()["changes"], [])
