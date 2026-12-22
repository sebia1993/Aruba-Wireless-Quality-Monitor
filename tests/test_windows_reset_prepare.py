"""Preparation fixtures use local temp copies, never a production reset scope."""
from contextlib import closing
from hashlib import sha256
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
import sqlite3
import sys
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from awqm.data_reset_fence import RecoveryRequired
from awqm import windows_reset_prepare as prep


class ResetPrepareTests(unittest.TestCase):
    def test_exact_chunked_copy_and_abort_on_short_io_or_revoked_scope(self):
        raw = b"test-only standalone sqlite bytes"
        read = lambda stream, count: (0, stream.read(count))
        write = lambda stream, data: (0, stream.write(data))
        dst = BytesIO()
        with patch.object(prep, "CHUNK", 5):
            self.assertEqual(prep._copy_chunks(BytesIO(raw), dst, len(raw),
                read=read, write=write, authorized=lambda: True), sha256(raw).hexdigest())
            self.assertEqual(dst.getvalue(), raw)
            for bad_read, bad_write, allowed, size in (
                (read, write, lambda: True, len(raw) + 1),
                (read, lambda *_: (0, 0), lambda: True, len(raw)),
                (read, write, lambda: False, len(raw)),
                (read, write, lambda: True, prep.COPY_LIMIT + 1),
            ):
                with self.subTest(size=size, writable=bad_write is write):
                    with self.assertRaises(RecoveryRequired):
                        prep._copy_chunks(BytesIO(raw), BytesIO(), size, read=bad_read,
                                          write=bad_write, authorized=allowed)

    def test_staged_transaction_scrubs_only_copy_and_rolls_back_on_failure(self):
        with TemporaryDirectory() as tmp:
            original = Path(tmp) / "original.sqlite"
            staged = Path(tmp) / "0001.sqlite"
            with closing(sqlite3.connect(original)) as db:
                db.execute("CREATE TABLE history (entry TEXT)")
                db.execute("INSERT INTO history VALUES ('example')")
                db.commit()
            untouched = original.read_bytes()
            for fail in (True, False):
                staged.write_bytes(untouched)
                def scrub(db):
                    self.assertEqual(db.execute("PRAGMA secure_delete").fetchone(), (1,))
                    db.execute("DELETE FROM history")
                    if fail:
                        raise RuntimeError("synthetic failure")
                with self.subTest(fail=fail), patch.dict(prep._STAGES, {"fixture": scrub}):
                    if fail:
                        with self.assertRaisesRegex(RuntimeError, "synthetic"):
                            prep._scrub_copy(staged, "fixture")
                    else:
                        prep._scrub_copy(staged, "fixture")
                    with closing(sqlite3.connect(staged)) as db:
                        self.assertEqual(db.execute("SELECT COUNT(*) FROM history").fetchone(),
                                         (int(fail),))
                    self.assertEqual(original.read_bytes(), untouched)

    def test_staged_sqlite_pin_shares_sqlite_writes_but_never_delete(self):
        handle=Mock()
        files=SimpleNamespace(CreateFile=Mock(return_value=handle),FILE_FLAG_OPEN_REPARSE_POINT=0x200000)
        const=SimpleNamespace(READ_CONTROL=0x20000,FILE_SHARE_READ=1,FILE_SHARE_WRITE=2,OPEN_EXISTING=3)
        rights=SimpleNamespace(FILE_READ_ATTRIBUTES=0x80,FILE_READ_DATA=1)
        stage=Path("fixture.sqlite")
        with (patch.dict(sys.modules,win32con=const,win32file=files,ntsecuritycon=rights),
              patch.object(prep,"_reset_handle_metadata",return_value=SimpleNamespace(identity=(1,2))),
              patch.object(prep,"check_reset_stage_handle_acl") as acl):
            with prep._hold_staged_during_sqlite(stage,(1,2),"owner"):
                files.CreateFile.assert_called_once_with(str(stage),0x20081,3,None,3,0x200000,None)
                handle.Close.assert_not_called()
            self.assertEqual(acl.call_count,2)
            handle.Close.assert_called_once()

    @unittest.skipUnless(sys.platform == "win32", "requires native Windows NTFS")
    def test_native_exclusive_copy_and_staged_sqlite_handle_sharing(self):
        from ntsecuritycon import DELETE
        from pywintypes import error as NativeError
        import win32api
        import win32con
        import win32file

        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            volume_info = win32api.GetVolumeInformation(root.anchor)
            if volume_info[4] != "NTFS" or win32file.GetDriveType(root.anchor) != win32con.DRIVE_FIXED:
                self.skipTest("requires a fixed local NTFS test volume")
            volume = volume_info[1] & 0xFFFFFFFF
            owner = prep.current_sid()
            source = root / "synthetic.sqlite"
            with closing(sqlite3.connect(source)) as db:
                db.execute("CREATE TABLE history (entry TEXT)")
                db.execute("INSERT INTO history VALUES ('native-synthetic')")
                db.commit()
            untouched = source.read_bytes()
            stage = root / ".awqm-reset-stage-fixture"
            win32file.CreateDirectory(str(stage), prep._private_security(owner, descendants=True))
            target = stage / "0001.sqlite"
            with prep._hold_reset_handle(stage, directory=True, volume=volume,
                    acl_owner=owner, move="destination"), prep._hold_reset_handle(
                    source, directory=False, volume=volume, acl_owner=None, read_content=True) as held:
                identity, digest = prep._copy_native(held, target, volume=volume,
                                                    owner=owner, authorized=lambda: True)
                self.assertEqual(digest, sha256(untouched).hexdigest())
                def request_delete():
                    return win32file.CreateFile(str(target),DELETE,
                        win32con.FILE_SHARE_READ|win32con.FILE_SHARE_WRITE|win32con.FILE_SHARE_DELETE,
                        None,win32con.OPEN_EXISTING,win32file.FILE_FLAG_OPEN_REPARSE_POINT,None)
                request_delete().Close()
                with prep._hold_staged_during_sqlite(target, identity, owner), patch.dict(
                        prep._STAGES, {"fixture": lambda db: db.execute("DELETE FROM history")}):
                    with self.assertRaises(NativeError) as denied:
                        request_delete().Close()
                    self.assertEqual(denied.exception.winerror,32)
                    prep._scrub_copy(target, "fixture")
                request_delete().Close()
                self.assertEqual(prep._reset_stage_names(stage, 2), ("0001.sqlite",))
                with closing(sqlite3.connect(target)) as db:
                    self.assertEqual(db.execute("SELECT COUNT(*) FROM history").fetchone(), (0,))
                self.assertEqual(source.read_bytes(), untouched)
