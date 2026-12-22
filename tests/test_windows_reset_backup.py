"""Synthetic tests for the bounded optional reset snapshot substrate."""
from dataclasses import replace
from pathlib import Path
from contextlib import closing, contextmanager
import sqlite3
import sys
from unittest import skipUnless
from unittest.mock import patch
from tempfile import TemporaryDirectory
from unittest import TestCase

from awqm.data_reset import Mode, preview
from awqm.data_reset_fence import RecoveryRequired
from awqm.windows_reset_backup import (
    _approved_sources, _check_closed_aggregate, _stream_exact, verify_windows_desktop_reset_backup,
)

class ResetBackupPolicy(TestCase):
    def setUp(self):
        work = self.enterContext(TemporaryDirectory())
        self.root = Path(work) / "AWQM" / "desktop"
        self.root.mkdir(parents=True)
        (self.root / "data").mkdir()
        (self.root / "config").mkdir()
        (self.root / "secrets").mkdir()

    def put(self, relative, data=b"fixture"):
        (self.root / relative).write_bytes(data)

    def test_only_exclusively_supported_exact_preview_is_eligible(self):
        self.put("data/radio_5m_202612.db")
        for mode in (Mode.HISTORY, Mode.FULL):
            plan = preview(self.root, "desktop", mode)
            self.assertEqual(_approved_sources(plan), (("data/radio_5m_202612.db", 7),))
            with self.assertRaises(RecoveryRequired):
                _approved_sources(replace(plan, scope="service"))

    def test_companion_mixed_and_sensitive_targets_are_not_silently_omitted(self):
        self.put("data/radio_5m_202612.db")
        for relative, mode in (
            ("data/radio_5m_202612.db-wal", Mode.HISTORY),
            ("data/core.db", Mode.HISTORY),
            ("secrets/control-cred-desktop.json", Mode.FULL),
            ("config/collection.json", Mode.FULL),
            ("data/radio_20261222.db", Mode.HISTORY),
        ):
            with self.subTest(relative=relative):
                self.put(relative)
                with self.assertRaises(RecoveryRequired):
                    _approved_sources(preview(self.root, "desktop", mode))
                (self.root / relative).unlink()

    def test_stream_rejects_short_reads_writes_and_revocation(self):
        for read, write, allowed in (
            (lambda n: (0, b"x"), lambda data: (0, len(data)), lambda: True),
            (lambda n: (0, b"x"*n), lambda data: (0, 1), lambda: True),
            (lambda n: (0, b"x"*n), lambda data: (0, len(data)), lambda: False),
        ):
            with self.assertRaises(RecoveryRequired):
                _stream_exact(4, read, write, allowed)

    def test_wrong_receipt_cannot_enter_native_verification(self):
        self.put("data/radio_5m_202612.db")
        with self.assertRaises(RecoveryRequired):
            verify_windows_desktop_reset_backup(
                preview(self.root, "desktop", Mode.FULL), None, None, authorized=lambda: True)

    def test_integrity_probe_accepts_known_schema_and_refuses_extra_table_or_bad_file(self):
        from awqm.storage import AGG_SCHEMA
        supported = self.root / "data/radio_5m_202612.db"
        with closing(sqlite3.connect(supported)) as db:
            db.execute(AGG_SCHEMA)
            db.commit()
        _check_closed_aggregate(supported)
        with closing(sqlite3.connect(supported)) as db:
            db.execute("CREATE TABLE foreign_payload (value TEXT)")
            db.commit()
        with self.assertRaises(RecoveryRequired):
            _check_closed_aggregate(supported)
        supported.write_bytes(b"not sqlite")
        with self.assertRaises(RecoveryRequired):
            _check_closed_aggregate(supported)

    @skipUnless(sys.platform == "win32", "requires native fixed NTFS backup destination")
    def test_native_snapshot_exact_readback_exclusive_and_mismatch(self):
        import win32api
        import win32con
        import win32file
        from awqm import windows_reset_backup as backup
        from awqm.storage import AGG_SCHEMA
        from awqm.windows_security import current_sid
        from awqm.windows_reset_prepare import _private_security

        if (win32file.GetDriveType(self.root.anchor) != win32con.DRIVE_FIXED
                or win32api.GetVolumeInformation(self.root.anchor)[4] != "NTFS"):
            self.skipTest("not a fixed NTFS native fixture")
        destination = self.root.parent.parent / "private destination"
        win32file.CreateDirectory(str(destination), _private_security(current_sid(), descendants=True))
        dbfile = self.root / "data/radio_5m_202612.db"
        with closing(sqlite3.connect(dbfile)) as db:
            db.execute(AGG_SCHEMA)
            db.commit()
        original = dbfile.read_bytes()

        @contextmanager
        def fixture_guard(plan, *, authorized):
            self.assertEqual(plan.root, self.root)
            self.assertTrue(authorized())
            yield lambda: self.assertTrue(authorized())

        with patch.object(backup, "windows_reset_guard", fixture_guard):
            for mode in (Mode.HISTORY, Mode.FULL):
                with self.subTest(mode=mode):
                    plan = preview(self.root, "desktop", mode)
                    with self.assertRaises(RecoveryRequired):
                        backup.review_windows_desktop_reset_backup(plan, self.root,
                                                                   authorized=lambda: True)
                    approved = backup.review_windows_desktop_reset_backup(plan, destination,
                                                                          authorized=lambda: True)
                    self.assertEqual(list(destination.glob(f"*{approved.snapshot_id}")), [])
                    receipt = backup.create_windows_desktop_reset_backup(plan, approved, authorized=lambda: True)
                    snapshot = destination / f"AWQM-reset-{approved.snapshot_id}"
                    self.assertEqual(dbfile.read_bytes(), original)
                    self.assertEqual((snapshot / "0001.db").read_bytes(), original)
                    self.assertFalse((self.root / ".awqm-reset-pending.json").exists())
                    self.assertEqual(verify_windows_desktop_reset_backup(
                        plan, approved, receipt, authorized=lambda: True), receipt)
                    with self.assertRaises(RecoveryRequired):
                        backup.create_windows_desktop_reset_backup(plan, approved, authorized=lambda: True)
                    (snapshot / "foreign").write_bytes(b"unrecognized extra")
                    with self.assertRaises(RecoveryRequired):
                        verify_windows_desktop_reset_backup(plan, approved, receipt, authorized=lambda: True)
                    self.assertEqual(dbfile.read_bytes(), original)
                    self.assertEqual((snapshot / "0001.db").read_bytes(), original)
