"""Batch preflight verifies inputs; no connection, secret, or roster mutation."""
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from awqm.device_profiles import Profiles
from tools.desktop_http_fixture import server


class DeviceBatchPreviewTests(unittest.TestCase):
    def test_new_device_preview_cannot_create_profile_database(self):
        with TemporaryDirectory() as base:
            root = Path(base) / "not-created"
            profiles = Profiles(root)
            result = profiles.preview_device_batch("192.0.2.1\t 2001:db8::2")
            self.assertEqual(result["new_count"], 2)
            self.assertTrue(result["ready"])
            self.assertFalse((root / "devices.sqlite3").exists())

    def test_profile_identity_dedup_and_format_errors_are_separate(self):
        with TemporaryDirectory() as base:
            p = Profiles(Path(base))
            p.configure_shared("fixture", "fixture-only", False, ["192.0.2.1"])
            path = Path(base) / "devices.sqlite3"
            before = path.read_bytes()
            result = p.preview_device_batch(
                "\n192.0.2.1,192.0.2.2\t 2001:0DB8::2\n2001:db8::2 not-an-ip")
            self.assertEqual(result["new_count"], 2)
            self.assertEqual(result["registered_count"], 1)
            self.assertEqual(result["duplicate_count"], 1)
            self.assertEqual(result["invalid_count"], 1)
            self.assertEqual(result["entries"][-1], {"row": 3, "column": 2, "state": "invalid"})
            self.assertFalse(result["ready"])
            self.assertEqual(path.read_bytes(), before)
            self.assertEqual(len(p.list()), 1)

    def test_excel_empty_cells_keep_invalid_cell_positions_in_preview_and_first_review(self):
        with TemporaryDirectory() as base:
            root = Path(base) / "unregistered"
            profiles = Profiles(root)
            raw = "\tbad-cell\r\n192.0.2.2\t\r\n\t192.0.2.3"
            preview = profiles.preview_device_batch(raw)
            self.assertEqual((preview["new_count"], preview["invalid_count"]), (2, 1))
            self.assertEqual(preview["entries"][0], {"row": 1, "column": 2, "state": "invalid"})
            self.assertEqual([r["column"] for r in preview["entries"]], [2, 1, 2])
            with self.assertRaisesRegex(ValueError, "1행 2번째") as error:
                profiles.registration_preview_input(raw, username="fixture",
                                                   password="fixture-only", remember=False)
            self.assertNotIn("bad-cell", str(error.exception))
            self.assertFalse((root / "devices.sqlite3").exists())

    def test_boundary_is_distinct_new_count_and_never_truncates(self):
        with TemporaryDirectory() as base:
            p = Profiles(Path(base))
            twenty = [f"192.0.2.{i}" for i in range(1, 21)]
            self.assertTrue(p.preview_device_batch(" ".join(twenty + [twenty[0]]))["ready"])
            over = p.preview_device_batch(" ".join(twenty + ["192.0.2.21"]))
            self.assertEqual(over["new_count"], 21)
            self.assertTrue(over["over_limit"])
            self.assertFalse(over["ready"])

    def test_settings_command_confirms_revision_and_does_not_touch_collector(self):
        with TemporaryDirectory() as base, server(Path(base)) as (_, _, devices):
            devices.dispatch({"action": "configure", "username": "fixture", "password": "fixture-only",
                              "remember": False, "hosts": ["192.0.2.1"]})
            rev = devices.observation_scope_revision
            command = {"action": "preview_device_batch", "raw": "192.0.2.1\n192.0.2.2",
                       "revision": rev}
            result = devices.dispatch(command)
            self.assertEqual((result["new_count"], len(devices.profiles.list())), (1, 1))
            self.assertEqual(devices.observation_scope_revision, rev)
            self.assertFalse(devices.monitor.requests)
            with self.assertRaises(ValueError):
                devices.dispatch({**command, "revision": rev - 1})
            with self.assertRaises(ValueError):
                devices.dispatch({**command, "password": "unexpected"})
