from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch

from awqm.local_diagnostics import LocalDiagnostics
from awqm.operations_capacity import Capacity
from awqm.storage import (ObservationDiskProtection, Store, collection_disk_level,
                          disk_level, disk_level_with_recovery)
from awqm.storage_threshold import collection_notice, mark_collection_notice_shown
from tests.test_device_monitor import profile


GB = 10**9


class StorageThresholdTests(TestCase):
    def test_collection_levels_independent_of_volume_and_of_backup_reserve(self):
        for total in (100 * GB, 1000 * GB):
            for free, level in ((0, "critical"), (5*GB, "critical"), (5*GB+1, "limited"),
                                (10*GB, "limited"), (10*GB+1, "warning"), (20*GB, "warning"),
                                (20*GB+1, "normal")):
                with self.subTest(total=total, free=free):
                    self.assertEqual(collection_disk_level(free, total), level)
                    self.assertEqual(disk_level_with_recovery("normal", free, total), level)
                    self.assertEqual(disk_level_with_recovery("critical", free, total),
                                     "critical" if free <= 10*GB else level)
        for free, total in ((25, 0), (-1, 1), (True, 10), (2**64, 2**64)):
            self.assertEqual(collection_disk_level(free, total), "unknown")
            self.assertEqual(disk_level_with_recovery("normal", free, total), "critical")
        self.assertEqual(disk_level(40*GB, 1000*GB), "critical")
        self.assertEqual(collection_disk_level(40*GB, 1000*GB), "normal")

    def test_existing_setting_is_preserved_and_only_acknowledged_after_display(self):
        for percent in (3, 7, 5):
            root = Path(self.enterContext(TemporaryDirectory()))
            preference = root / "config/storage-stop-percent"
            preference.parent.mkdir()
            self.assertIsNone(collection_notice(root))
            body = f"{percent} " + "a"*32 + "\n"
            preference.write_bytes(body.encode())
            for _ in range(2):
                self.assertEqual(collection_notice(root), "a"*32)
            for authorized, revision in ((False, "a"*32), (True, "b"*32)):
                with self.assertRaises(ValueError):
                    mark_collection_notice_shown(root, revision, authorized=lambda:authorized)
            self.assertEqual(collection_notice(root), "a"*32)
            mark_collection_notice_shown(root, "a"*32, authorized=lambda:True)
            self.assertIsNone(collection_notice(root))
            self.assertEqual(preference.read_bytes(), body.encode())

    def test_damaged_preference_never_prevents_launch_or_writes(self):
        root = Path(self.enterContext(TemporaryDirectory()))
        preference = root / "config/storage-stop-percent"
        preference.parent.mkdir()
        preference.write_bytes(b"invalid")
        self.assertIsNone(collection_notice(root))
        available = [40*GB]
        def usage(_):
            return SimpleNamespace(free=available[0], total=1000*GB)
        diag = LocalDiagnostics(root/"data", profiles=lambda:[profile()], usage=usage)
        self.addCleanup(diag.close_writer)
        diag.open_writer(profile())
        self.assertEqual(preference.read_bytes(), b"invalid")
        store = diag._runtime.engine.store
        self.assertIsInstance(store, Store)
        report = Capacity(diag.root, backup_root=root/"backup", usage=usage)
        volumes = report.report(None, show_path=True)["volumes"]
        self.assertEqual(volumes["collection"]["stop_below_bytes"], 5*GB)
        self.assertEqual(volumes["collection"]["resume_above_bytes"], 10*GB)
        self.assertEqual(volumes["collection"]["state"], "normal")
        self.assertEqual(volumes["backup"]["state"], "critical")
        with patch("awqm.storage.shutil.disk_usage", side_effect=usage):
            for free in (40*GB, 5*GB+1):
                available[0] = free
                self.assertTrue(store.observation_writes_allowed())
                diag.check_ready()
            for free in (5*GB, 10*GB):
                available[0] = free
                self.assertFalse(store.observation_writes_allowed())
                with self.assertRaises(ObservationDiskProtection):
                    diag.check_ready()
            available[0] = 10*GB+1
            self.assertTrue(store.observation_writes_allowed())
            with patch.object(diag, "_recover_after_disk", side_effect=OSError()):
                with self.assertRaises(ObservationDiskProtection):
                    diag.check_ready()
            self.assertEqual(diag.status()["storage_error"], "disk_protection")
            diag.check_ready()
            self.assertIsNone(diag.status()["storage_error"])
