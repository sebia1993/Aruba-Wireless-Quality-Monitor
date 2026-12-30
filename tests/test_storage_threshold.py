import sys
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


class DesktopDiskStopPersistenceTests(TestCase):
    """The stopped writer, not an idle preview, owns an on-disk hold."""

    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory())) / "data"
        self.space = SimpleNamespace(total=1000 * GB, free=40 * GB)
        self.enterContext(patch("awqm.storage.shutil.disk_usage", return_value=self.space))

    def desktop(self):
        diag = LocalDiagnostics(self.root, profiles=lambda: [profile()], usage=lambda _: self.space)
        self.addCleanup(diag.close_writer)
        return diag

    def stop_low(self):
        first = self.desktop()
        first.open_writer(profile())
        self.space.free = 4 * GB
        with self.assertRaises(ObservationDiskProtection):
            first.check_ready()
        first.close_writer()

    def test_stop_survives_restart_until_recovery(self):
        self.stop_low()
        for free in (7 * GB, 10 * GB):
            self.space.free = free
            again = self.desktop()
            self.assertEqual(again.status()["storage_error"], "disk_protection")
            with self.assertRaises(ObservationDiskProtection):
                again.open_writer(profile())
            self.assertIsNone(again._runtime)
            self.assertIsNone(again._disk_resume_receipt())
        self.space.free = 10 * GB + 1
        recovered = self.desktop()
        recovered.open_writer(profile())
        self.assertIsNone(recovered.status()["storage_error"])
        self.assertFalse(recovered.disk_protection_latched())
        recovered.close_writer()
        self.space.free = 7 * GB
        self.desktop().open_writer(profile())

    def test_first_low_probe_has_no_writer_hold_with_or_without_restart(self):
        for restart in (False, True):
            with self.subTest(restart=restart):
                first = self.desktop()
                for free in (4 * GB, 5 * GB):
                    self.space.free = free
                    with self.assertRaises(ObservationDiskProtection):
                        first.open_writer(profile())
                    self.assertFalse(first.disk_protection_latched())
                    self.assertIsNone(first._runtime)
                self.space.free = 7 * GB
                retry = self.desktop() if restart else first
                retry.open_writer(profile())
                self.assertEqual(retry.status()['disk_level'], 'limited')
                retry.close_writer()

    def test_full_state_volume_keeps_actual_writer_hold_even_without_marker(self):
        first = self.desktop()
        first.open_writer(profile())
        self.space.free = 4 * GB
        with patch.object(first._disk_stop, 'mark', side_effect=OSError('full')):
            with self.assertRaises(ObservationDiskProtection):
                first.check_ready()
            first.close_writer()
        self.assertFalse(first._disk_stop.held())
        self.assertTrue(first.disk_protection_latched())
        self.space.free = 10 * GB
        with self.assertRaises(ObservationDiskProtection):
            first.open_writer(profile())
        self.space.free += 1
        first.open_writer(profile())
        self.assertFalse(first.disk_protection_latched())

    def test_failed_admission_and_space_drop_during_open_keep_the_hold(self):
        self.stop_low()
        self.space.free = 12 * GB
        retry = self.desktop()
        with patch.object(retry, "_build_runtime", side_effect=OSError("fixture I/O")):
            from awqm.local_diagnostics import DesktopStorageUnavailable
            with self.assertRaises(DesktopStorageUnavailable):
                retry.open_writer(profile())
        self.assertTrue(self.desktop().disk_protection_latched())
        retry = self.desktop()
        original = retry._build_runtime

        def build(*args):
            runtime = original(*args)
            self.space.free = 7 * GB
            return runtime

        with patch.object(retry, "_build_runtime", side_effect=build):
            with self.assertRaises(ObservationDiskProtection):
                retry.open_writer(profile())
        self.assertIsNone(retry._runtime)
        with self.assertRaises(ObservationDiskProtection):
            self.desktop().open_writer(profile())

    def test_new_process_honors_stop_and_leaves_pending_intact_until_recovery(self):
        import sqlite3
        import subprocess
        from contextlib import closing
        import sys
        from tests.test_storage_lifecycle import row

        first = self.desktop()
        first.open_writer(profile())
        store = first._runtime.engine.store
        with store._db(self.root / "core.db") as db:
            db.execute("INSERT INTO pending VALUES (?,?,?,?)", store._encode(row(u=81)))
        self.space.free = 4 * GB
        with self.assertRaises(ObservationDiskProtection):
            first.check_ready()
        with self.assertRaisesRegex(RuntimeError, "shutdown_pending_writes"):
            first.close_writer()
        child = """
from pathlib import Path
from types import SimpleNamespace
from tests.test_device_monitor import profile
from awqm.local_diagnostics import LocalDiagnostics
from awqm.storage import ObservationDiskProtection
import sys
for free in (7_000_000_000, 10_000_000_000):
    usage = lambda _: SimpleNamespace(total=10**12, free=free)
    diag = LocalDiagnostics(Path(sys.argv[1]), profiles=lambda: [profile()], usage=usage)
    try:
        diag.open_writer(profile())
    except ObservationDiskProtection:
        continue
    else:
        raise AssertionError("opened a protected writer")
    finally:
        diag.close_writer()
"""
        proc = subprocess.run([sys.executable, "-B", "-c", child, str(self.root)],
                              timeout=30, capture_output=True)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        recovered = self.desktop()
        self.space.free = 10 * GB + 1
        with closing(sqlite3.connect(self.root / "core.db")) as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM pending").fetchone()[0], 1)
            self.assertEqual(db.execute("SELECT COUNT(*) FROM latest").fetchone()[0], 0)
        recovered.open_writer(profile())
        live = recovered._runtime.engine.store
        self.assertEqual(live.pending_count(), 0)
        self.assertEqual([v["utilization"] for v in live.snapshot()["radios"]], [81])
        self.assertFalse(recovered.disk_protection_latched())

    def test_in_process_recovery_clears_marker_only_after_write_probe(self):
        first = self.desktop()
        first.open_writer(profile())
        self.space.free = 4 * GB
        with self.assertRaises(ObservationDiskProtection):
            first.check_ready()
        self.assertTrue(first._disk_stop.held())
        self.space.free = 11 * GB
        with patch.object(first, "_recover_after_disk", side_effect=OSError("fixture write unavailable")):
            with self.assertRaises(ObservationDiskProtection):
                first.check_ready()
        self.assertTrue(first._disk_stop.held())
        first.check_ready()
        self.assertFalse(first._disk_stop.held())

    def test_other_data_location_does_not_inherit_the_hold(self):
        from awqm.storage_threshold import CollectionDiskStop
        self.stop_low()
        marker = CollectionDiskStop(self.root.parent, self.root)
        self.assertTrue(marker.held())
        self.assertEqual(marker.name, CollectionDiskStop(self.root.parent, self.root.resolve()).name)
        if sys.platform == "win32":
            import win32api
            # The short spelling can be unchanged on volumes with aliases disabled.
            short = Path(win32api.GetShortPathName(str(self.root.resolve())))
            self.assertTrue(CollectionDiskStop(short.parent, short).held())
        other = CollectionDiskStop(self.root.parent, self.root.parent / "other")
        self.assertFalse(other.held())

    def test_unsafe_or_damaged_marker_is_not_removed_and_refuses_writer_only(self):
        from awqm.local_diagnostics import DesktopStorageUnavailable
        self.stop_low()
        self.space.free = 40 * GB
        marker = self.root.parent / self.desktop()._disk_stop.name
        marker.write_bytes(b"bad")
        retry = self.desktop()
        self.assertIsNotNone(retry.view())
        with self.assertRaises(DesktopStorageUnavailable):
            retry.open_writer(profile())
        self.assertEqual(marker.read_bytes(), b"bad")
        self.assertIsNone(retry._runtime)
