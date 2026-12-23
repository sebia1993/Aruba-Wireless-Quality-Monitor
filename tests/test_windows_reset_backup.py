"""Synthetic tests for the bounded optional reset snapshot substrate."""
from dataclasses import replace
from pathlib import Path
from contextlib import closing, contextmanager
import json
import sqlite3
import sys
from unittest import skipUnless
from unittest.mock import patch
from tempfile import TemporaryDirectory
from unittest import TestCase

from awqm.collection_policy import CollectionPolicy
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
        # Have native ACL checks inspect realistic current-user-only fixture
        # files rather than whatever DACL the hosted TEMP directory inherited.
        sandbox = Path(self.enterContext(TemporaryDirectory())).resolve() / "private fixture"
        win32file.CreateDirectory(str(sandbox), _private_security(current_sid(), descendants=True))
        self.root=sandbox/"AWQM"/"desktop"
        (self.root/"data").mkdir(parents=True)
        (self.root/"config").mkdir()
        destination=sandbox/"private destination"
        win32file.CreateDirectory(str(destination), _private_security(current_sid(), descendants=True))
        def write_owner_protected(path, contents, *, new_only=True):
            # A hosted elevated token may default new files to an admin-group
            # owner, even beneath an owner-protected inheriting directory.
            # Explicit native source ownership is a real admission requirement.
            handle=win32file.CreateFile(str(path),win32con.GENERIC_WRITE,0,
                _private_security(current_sid()),win32con.CREATE_NEW if new_only else win32con.TRUNCATE_EXISTING,
                win32con.FILE_ATTRIBUTE_NORMAL,None)
            try:
                self.assertEqual(win32file.WriteFile(handle,contents),(0,len(contents)))
                win32file.FlushFileBuffers(handle)
            finally:
                handle.Close()

        dbfile = self.root / "data/radio_5m_202612.db"
        seed=sandbox/"synthetic-source.sqlite"
        with closing(sqlite3.connect(seed)) as db:
            db.execute(AGG_SCHEMA)
            db.commit()
        original=seed.read_bytes()
        write_owner_protected(dbfile,original)

        @contextmanager
        def fixture_phase():
            # The real product must sanitize native failures. On this exact
            # success-path fixture report stage and native error code only;
            # never copy path text into CI output.
            try:
                yield
            except Exception as exc:
                from traceback import extract_tb
                stages=" / ".join(frame.name for frame in extract_tb(exc.__traceback__)[-6:])
                self.fail(f"native backup fixture failed: {type(exc).__name__} "
                          f"code={getattr(exc,'winerror',None)} stage={stages}")

        @contextmanager
        def fixture_guard(plan, *, authorized):
            self.assertEqual(plan.root, self.root)
            self.assertTrue(authorized())
            yield lambda: self.assertTrue(authorized())

        with patch.object(backup, "windows_reset_guard", fixture_guard):
            for mode in (Mode.HISTORY, Mode.FULL):
                with self.subTest(mode=mode):
                    policy = CollectionPolicy(business_interval=75)
                    policy_path = self.root / "config/collection-policy.json"
                    policy_raw = json.dumps(policy.to_dict()).encode()
                    write_owner_protected(policy_path,policy_raw,new_only=not policy_path.exists())
                    plan = preview(self.root, "desktop", mode)
                    with self.assertRaises(RecoveryRequired):
                        backup.review_windows_desktop_reset_backup(plan, self.root,
                                                                   authorized=lambda: True)
                    approved = backup.review_windows_desktop_reset_backup(plan, destination,
                                                                          authorized=lambda: True)
                    self.assertEqual(list(destination.glob(f"*{approved.snapshot_id}")), [])
                    with patch.object(backup,"_native_errors",fixture_phase):
                        receipt = backup.create_windows_desktop_reset_backup(plan, approved, authorized=lambda: True)
                    snapshot = destination / f"AWQM-reset-{approved.snapshot_id}"
                    self.assertEqual(dbfile.read_bytes(), original)
                    index = 2 if mode is Mode.FULL else 1
                    self.assertEqual((snapshot / f"{index:04d}.db").read_bytes(), original)
                    self.assertEqual(policy_path.read_bytes(), policy_raw)
                    if mode is Mode.FULL:
                        from awqm.portable_settings_backup import decode_device_policy_bundle
                        restored = decode_device_policy_bundle((snapshot / "0001.policy.json").read_bytes())
                        self.assertEqual(restored["sections"]["collection_policy"], policy.to_dict())
                    else:
                        self.assertFalse((snapshot / "0001.policy.json").exists())
                    self.assertFalse((self.root / ".awqm-reset-pending.json").exists())
                    self.assertEqual(verify_windows_desktop_reset_backup(
                        plan, approved, receipt, authorized=lambda: True), receipt)
                    with self.assertRaises(RecoveryRequired):
                        backup.create_windows_desktop_reset_backup(plan, approved, authorized=lambda: True)
                    (snapshot / "foreign").write_bytes(b"unrecognized extra")
                    with self.assertRaises(RecoveryRequired):
                        verify_windows_desktop_reset_backup(plan, approved, receipt, authorized=lambda: True)
                    self.assertEqual(dbfile.read_bytes(), original)
                    self.assertEqual((snapshot / f"{index:04d}.db").read_bytes(), original)

            # Mixed FULL deliberately verifies only the portable subset.
            # Use the same handle-protected native readback, never reset.
            from awqm.reset_backup_logical import review_reset_backup_coverage
            (self.root/'secrets').mkdir()
            secret=self.root/'secrets/control-cred-desktop.json'
            write_owner_protected(secret,b'SYNTHETIC-SECRET-DO-NOT-EXPORT')
            unsupported=self.root/'data/core.db'
            write_owner_protected(unsupported,b'SYNTHETIC-UNSUPPORTED-DO-NOT-EXPORT')
            plan=preview(self.root,'desktop',Mode.FULL)
            coverage=review_reset_backup_coverage(plan)
            self.assertTrue(coverage.credentials and coverage.unsupported)
            with self.assertRaises(RecoveryRequired):
                backup.review_windows_desktop_reset_backup(plan,destination,authorized=lambda: True)
            approved=backup.review_windows_desktop_reset_backup(plan,destination,authorized=lambda: True,
                partial_coverage=coverage)
            with patch.object(backup,"_native_errors",fixture_phase):
                receipt=backup.create_windows_desktop_reset_backup(plan,approved,authorized=lambda: True)
            snapshot=destination/f"AWQM-reset-{approved.snapshot_id}"
            self.assertEqual(tuple(row[0] for row in receipt.rows),coverage.selected)
            self.assertEqual({p.name for p in snapshot.iterdir()},{"0001.policy.json","0002.db","snapshot.json"})
            manifest=json.loads((snapshot/"snapshot.json").read_bytes())
            self.assertEqual(manifest["scope"],"partial-backup-only")
            self.assertEqual(manifest["coverage"],coverage.public())
            for member in snapshot.iterdir():
                self.assertNotIn(b"SYNTHETIC-SECRET-DO-NOT-EXPORT",member.read_bytes())
                self.assertNotIn(b"SYNTHETIC-UNSUPPORTED-DO-NOT-EXPORT",member.read_bytes())
            self.assertEqual(verify_windows_desktop_reset_backup(plan,approved,receipt,authorized=lambda: True),receipt)
            self.assertEqual(secret.read_bytes(),b'SYNTHETIC-SECRET-DO-NOT-EXPORT')
            self.assertEqual(unsupported.read_bytes(),b'SYNTHETIC-UNSUPPORTED-DO-NOT-EXPORT')
            self.assertFalse((self.root/".awqm-reset-pending.json").exists())
