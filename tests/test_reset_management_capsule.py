from pathlib import Path
import sys
import sqlite3
from tempfile import TemporaryDirectory
from unittest import TestCase, skipUnless

from awqm.data_reset_fence import RecoveryRequired
from awqm.reset_management_capsule import render_management_continuity, decode_management_continuity


class ManagementContinuityCapsuleTests(TestCase):
    def setUp(self):
        root=Path(self.enterContext(TemporaryDirectory()))
        self.path=root/"devices.sqlite3"
        self.db=sqlite3.connect(self.path)
        self.addCleanup(self.db.close)
        self.db.executescript("""
          CREATE TABLE profiles(host TEXT, credential BLOB, private_key BLOB);
          INSERT INTO profiles VALUES ('192.0.2.7','plain-fixture-password','fixture-private-key');
          CREATE TABLE management_area_members(area TEXT, slot TEXT, host TEXT);
          INSERT INTO management_area_members VALUES ('manual-note','operator-secret','192.0.2.7');
          CREATE TABLE management_area_windows(area TEXT NOT NULL,slot TEXT NOT NULL,host TEXT NOT NULL,
               lo INTEGER NOT NULL,hi INTEGER NOT NULL,PRIMARY KEY(area,slot,host,lo));
          INSERT INTO management_area_windows VALUES ('internal-fixture-id','fixture-slot','192.0.2.7',100,200);
          INSERT INTO management_area_windows VALUES ('internal-fixture-id','fixture-slot','192.0.2.8',250,300);
        """)

    def test_exact_projection_never_exports_registry_keys_raw_host_or_identifiers(self):
        before=self.path.read_bytes()
        raw=render_management_continuity(self.path)
        self.assertEqual(raw,render_management_continuity(self.path))
        doc=decode_management_continuity(raw)
        self.assertEqual(doc["intervals"],[[1,1,1,100,200],[1,1,2,250,300]])
        self.assertEqual(doc["restore"],"offline_review_only")
        for forbidden in (b"plain-fixture", b"private-key", b"192.0.2", b"manual-note",
                          b"operator-secret", b"internal-fixture-id", b"fixture-slot"):
            self.assertNotIn(forbidden,raw)
        self.assertEqual(self.path.read_bytes(),before)

    def test_schema_view_wrong_type_and_noncanonical_payload_fail(self):
        with self.assertRaises(RecoveryRequired):
            decode_management_continuity(render_management_continuity(self.path)+b"\n")
        self.db.executescript("DROP TABLE management_area_windows; "
                              "CREATE VIEW management_area_windows AS SELECT host FROM profiles;")
        with self.assertRaises(RecoveryRequired):
            render_management_continuity(self.path)
        self.db.executescript("DROP VIEW management_area_windows;")
        self.assertEqual(decode_management_continuity(render_management_continuity(self.path))["intervals"],[])

    def test_backup_only_admission_and_full_disclosure_never_downgrade(self):
        from awqm.data_reset import Mode,preview
        from awqm.full_reset_external_scope import propose_full_external_scope
        from awqm.reset_backup_logical import review_reset_backup_coverage
        from awqm.windows_reset_backup import _approved_sources,_payload,WindowsResetBackupReview
        from pathlib import PureWindowsPath
        root=self.path.parent/"AWQM"/"desktop"
        (root/"data").mkdir(parents=True)
        (root/"secrets").mkdir()
        (root/"devices.sqlite3").write_bytes(self.path.read_bytes())
        (root/"data"/"radio_5m_202612.db").write_bytes(b"synthetic size")
        (root/"secrets"/"control-cred-desktop.json").write_bytes(b"credential fixture")
        history=preview(root,"desktop",Mode.HISTORY)
        coverage=review_reset_backup_coverage(history)
        self.assertEqual(coverage.public()["management_continuity_restore"],"offline_review_only")
        self.assertEqual(tuple(p for p,_ in _approved_sources(history,allow_registry_projection=True)),
                         ("data/radio_5m_202612.db","devices.sqlite3"))
        with self.assertRaises(RecoveryRequired):
            _approved_sources(history)
        review=WindowsResetBackupReview(history.signature,"S-1-5-21-1000",(1,2),
                                       PureWindowsPath("D:/Backup"),(2,3),"a"*32)
        manifest=_payload(review,(2,4),(("devices.sqlite3","0001.continuity.json",(1,5),
                                        123,"d"*64,"e"*64,(2,6)),))
        self.assertNotIn(b"devices.sqlite3",manifest)
        self.assertNotIn(b"d"*64,manifest)
        self.assertIn(b"e"*64,manifest)
        (root/"data"/"core.db").write_bytes(b"unproved general mixed coverage")
        # The later read-only core timing projection can enumerate this
        # exact scope; it must still refuse invalid/non-SQLite evidence at
        # actual rendering and must not admit backed destructive execution.
        from awqm.reset_core_hang_capsule import CORE_HISTORY,render_core_hang_capsule
        mixed=preview(root,"desktop",Mode.HISTORY)
        self.assertIn(CORE_HISTORY,{name for name,_ in _approved_sources(mixed,allow_registry_projection=True)})
        with self.assertRaises(RecoveryRequired):
            render_core_hang_capsule(root/CORE_HISTORY,CORE_HISTORY)
        with self.assertRaises(RecoveryRequired):
            _approved_sources(mixed)
        full=preview(root,"desktop",Mode.FULL)
        proposed=propose_full_external_scope(full)
        self.assertEqual(proposed.full_targets,full.purge_files)
        self.assertEqual(proposed.portable,("data/radio_5m_202612.db",))
        self.assertIn("devices.sqlite3",proposed.local_custody_only)
        self.assertIn("secrets/control-cred-desktop.json",proposed.local_custody_only)
        self.assertIn("data/core.db",proposed.unverified)
        self.assertIs(proposed.public()["can_queue"],False)
        with self.assertRaises(RecoveryRequired):
            _approved_sources(full,allow_registry_projection=True)

    @skipUnless(sys.platform=="win32","requires isolated NTFS Windows snapshot fixture")
    def test_native_management_projection_round_trip_while_registry_remains_private(self):
        from contextlib import nullcontext
        from unittest.mock import patch
        import win32api
        import win32con
        import win32file
        from awqm import windows_reset_backup as backup
        from awqm.data_reset import Mode,preview
        from awqm.windows_reset_prepare import _private_security
        from awqm.windows_security import current_sid

        content=self.path.read_bytes()
        sandbox=self.path.parent/"native private fixtures"
        if (win32file.GetDriveType(sandbox.anchor)!=win32con.DRIVE_FIXED
                or win32api.GetVolumeInformation(sandbox.anchor)[4]!="NTFS"):
            self.skipTest("not a fixed local NTFS test volume")
        win32file.CreateDirectory(str(sandbox),_private_security(current_sid(),descendants=True))
        root=sandbox/"AWQM"/"desktop"
        root.mkdir(parents=True)
        destination=sandbox/"export"
        win32file.CreateDirectory(str(destination),_private_security(current_sid(),descendants=True))
        registry=root/"devices.sqlite3"
        handle=win32file.CreateFile(str(registry),win32con.GENERIC_WRITE,0,_private_security(current_sid()),
                                   win32con.CREATE_NEW,win32con.FILE_ATTRIBUTE_NORMAL,None)
        try:
            self.assertEqual(win32file.WriteFile(handle,content),(0,len(content)))
            win32file.FlushFileBuffers(handle)
        finally:
            handle.Close()
        plan=preview(root,"desktop",Mode.HISTORY)
        allow=lambda:True
        with patch.object(backup,"windows_reset_guard",side_effect=lambda *a,**kw:nullcontext(allow)):
            review=backup.review_windows_desktop_reset_backup(plan,destination,authorized=allow)
            receipt=backup.create_windows_desktop_reset_backup(plan,review,authorized=allow)
            snapshot=destination/("AWQM-reset-"+review.snapshot_id)
            capsule=snapshot/"0001.continuity.json"
            self.assertEqual(decode_management_continuity(capsule.read_bytes())["intervals"],
                             [[1,1,1,100,200],[1,1,2,250,300]])
            self.assertEqual({p.name for p in snapshot.iterdir()},{"snapshot.json","0001.continuity.json"})
            self.assertEqual(backup.verify_windows_desktop_reset_backup(plan,review,receipt,authorized=allow),receipt)
            capsule.write_bytes(capsule.read_bytes()+b"\n")
            with self.assertRaises(RecoveryRequired):
                backup.verify_windows_desktop_reset_backup(plan,review,receipt,authorized=allow)
            self.assertEqual(registry.read_bytes(),content)
            self.assertFalse((root/".awqm-reset-pending.json").exists())
