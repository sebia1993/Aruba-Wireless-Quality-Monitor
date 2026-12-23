"""Registration review input must not provision profiles or modify the account."""
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from awqm.device_profiles import DeviceProfile, Profiles


class RegistrationInput(unittest.TestCase):
    def setUp(self):
        self.temp = TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name) / "desktop"
        self.profiles = Profiles(self.root)
        self.db = self.root / "devices.sqlite3"
        self.secret = "fixture-only-password"

    def test_first_review_creates_no_files_and_canonicalizes_target_order(self):
        value = self.profiles.registration_preview_input(
            "2001:0db8::2, 192.0.2.2\n192.0.2.2", username="fixture",
            password=self.secret, remember=False)
        self.assertEqual(value.hosts, ("2001:db8::2", "192.0.2.2"))
        self.assertEqual(value.username, "fixture")
        self.assertIsNone(value.account_revision)
        self.assertNotIn(self.secret, repr(value))
        self.assertFalse(self.root.exists())

    def test_existing_review_uses_common_account_excludes_saved_and_does_not_write(self):
        self.profiles.configure_shared("fixture", self.secret, False, ["192.0.2.1"])
        before = self.db.read_bytes()
        value = self.profiles.registration_preview_input("192.0.2.1\n192.0.2.3")
        self.assertEqual(value.hosts, ("192.0.2.3",))
        self.assertEqual(value.username, "fixture")
        self.assertEqual(value.password, self.secret)
        self.assertIsInstance(value.account_revision, bytes)
        self.assertFalse(value.remember)
        self.assertEqual(self.db.read_bytes(), before)
        with self.assertRaises(ValueError):
            self.profiles.registration_preview_input("192.0.2.3", username="other",
                                                     password=self.secret, remember=False)

    def test_reentry_of_missing_session_password_is_not_cached_by_review(self):
        self.profiles.configure_shared("fixture", self.secret, False, ["192.0.2.1"])
        self.profiles.forget_session()
        with self.assertRaises(ValueError):
            self.profiles.registration_preview_input("192.0.2.2")
        value = self.profiles.registration_preview_input("192.0.2.2", password=self.secret)
        self.assertEqual(value.password, self.secret)
        self.assertEqual(self.profiles.shared_credentials(), ("fixture", "", False))

    def test_invalid_batch_or_missing_existing_common_account_fails_closed(self):
        for raw in ("bad-token", "192.0.2.1\nbad-token",
                    "\n".join(f"192.0.2.{i}" for i in range(1, 22))):
            with self.subTest(raw=raw), self.assertRaises(ValueError):
                self.profiles.registration_preview_input(raw, username="fixture",
                                                         password=self.secret, remember=False)
        self.profiles.save(DeviceProfile("WLC-1", "192.0.2.1", "fixture"), self.secret, False)
        with self.assertRaises(ValueError):
            self.profiles.registration_preview_input("192.0.2.2", username="fixture",
                                                     password=self.secret, remember=False)
