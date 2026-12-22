"""Native Windows scope/path pinning fixture, no operating profile or mutation."""
from contextlib import closing
from pathlib import Path
import sqlite3
import sys
from tempfile import TemporaryDirectory
from unittest import TestCase, skipUnless

from awqm.manual_history_plan import PlanRejected
from awqm.windows_manual_history_lease import _member_names, _native_session


class WindowsHistoryLeaseTest(TestCase):
    def test_only_monthly_aggregate_paths_are_admitted(self):
        self.assertEqual(_member_names(("radio_1h_202611.db","radio_5m_202611.db")),
                         ("radio_1h_202611.db","radio_5m_202611.db"))
        for names in (("core.db",),("radio_20261111.db",),("../radio_5m_202611.db",),
                      ("radio_1h_202613.db",),("radio_1h_202611.db-wal",),
                      ("radio_1h_202611.db","radio_1h_202611.db")):
            with self.assertRaises(PlanRejected):
                _member_names(names)

    def test_anchor_requests_share_participating_access_without_delete(self):
        from types import SimpleNamespace
        from unittest.mock import Mock, patch
        from awqm.windows_manual_history_lease import _pin
        handle=Mock()
        files=SimpleNamespace(CreateFile=Mock(return_value=handle),FILE_FLAG_OPEN_REPARSE_POINT=0x200000)
        constants=SimpleNamespace(READ_CONTROL=0x20000,FILE_SHARE_READ=1,FILE_SHARE_WRITE=2,
                                  OPEN_EXISTING=3,FILE_FLAG_BACKUP_SEMANTICS=0x02000000)
        rights=SimpleNamespace(FILE_READ_DATA=1,FILE_LIST_DIRECTORY=1,FILE_READ_ATTRIBUTES=0x80)
        with (patch.dict(sys.modules,win32file=files,win32con=constants,ntsecuritycon=rights),
              patch("awqm.windows_manual_history_lease._handle_id",return_value=(1,2)),
              patch("awqm.windows_manual_history_lease._handle_acl") as acl):
            for directory,sid in ((True,None),(True,"owner"),(False,None),(False,"owner")):
                with self.subTest(directory=directory,sid=sid), _pin(Path("fixture"), directory=directory,
                        volume=1,owner=sid):
                    _,access,share,_,_,flags,_=files.CreateFile.call_args.args
                    self.assertEqual(access,0x81|(0x20000 if sid else 0))
                    self.assertEqual(share,3)  # no FILE_SHARE_DELETE, even for ancestors
                    self.assertEqual(flags,0x200000|(0x02000000 if directory else 0))
            self.assertEqual(acl.call_count,2)

    @skipUnless(sys.platform=="win32","requires native NTFS handles")
    def test_native_pin_prevents_rename_and_revocation_rejects_open(self):
        from awqm.storage import AGG_SCHEMA
        import win32api
        import win32file
        import win32con

        with TemporaryDirectory() as work:
            root=Path(work).resolve()
            if (win32file.GetDriveType(root.anchor)!=win32con.DRIVE_FIXED
                    or win32api.GetVolumeInformation(root.anchor)[4]!="NTFS"):
                self.skipTest("fixed NTFS fixture required")
            file=root/"radio_1h_202611.db"
            with closing(sqlite3.connect(file)) as db:
                db.execute(AGG_SCHEMA)
                db.commit()
            initial=file.read_bytes()
            active=[True]
            from ntsecuritycon import DELETE
            from pywintypes import error as NativeError
            def open_for_delete(path, *, directory=False):
                return win32file.CreateFile(str(path),DELETE,
                    win32con.FILE_SHARE_READ|win32con.FILE_SHARE_WRITE|win32con.FILE_SHARE_DELETE,
                    None,win32con.OPEN_EXISTING,
                    win32file.FILE_FLAG_OPEN_REPARSE_POINT|(
                        win32con.FILE_FLAG_BACKUP_SEMANTICS if directory else 0),None)
            # Establish this operator/fixture could rename if the anchor is
            # not held; an ACL denial must not falsely prove share exclusion.
            open_for_delete(file).Close()
            open_for_delete(root,directory=True).Close()
            with _native_session(root,(file.name,),lambda:active[0],acl_owner=None) as pinned:
                self.assertTrue(pinned.active())
                for pinned_object,directory in ((file,False),(root,True)):
                    with self.assertRaises(NativeError) as blocked:
                        handle=open_for_delete(pinned_object,directory=directory)
                        handle.Close()
                    self.assertEqual(blocked.exception.winerror,32)
                with self.assertRaises(OSError):
                    file.rename(root/"other")
                self.assertTrue(pinned.active())
                with pinned.connect(root,file.name,day="20261111") as db:
                    self.assertEqual(db.execute("SELECT COUNT(*) FROM radio_aggregate").fetchone(),(0,))
                journal=file.with_name(file.name+"-journal")
                journal.write_bytes(b"synthetic journal")
                with self.assertRaises(PlanRejected), pinned.connect(root,file.name,day="20261111"):
                    self.fail("unexpected SQLite connection")
                journal.unlink()
                active[0]=False
                self.assertFalse(pinned.active())
                with self.assertRaises(PlanRejected), pinned.connect(root,file.name,day="20261111"):
                    self.fail("revoked SQLite connection")
            open_for_delete(file).Close()
            open_for_delete(root,directory=True).Close()
            file.rename(root/"other").rename(file)
            self.assertEqual(file.read_bytes(),initial)

    def test_windows_production_boundary_refuses_host_scope_mismatch_before_global_lease(self):
        from unittest.mock import patch
        from awqm.windows_manual_history_lease import windows_desktop_aggregate_lease
        with TemporaryDirectory() as work:
            base=Path(work).resolve()
            state=base/"AWQM"/"desktop"
            data=state/"data"
            data.mkdir(parents=True)
            other=base/"other"
            other.mkdir()
            with (patch("awqm.windows_manual_history_lease.sys.platform","win32"),
                  patch("awqm.windows_manual_history_lease.current_sid",return_value="S-1-5-21-1"),
                  patch("awqm.windows_manual_history_lease._native_desktop_state",return_value=other),
                  patch("awqm.windows_manual_history_lease.local_collection_lease") as lease):
                with self.assertRaises(PlanRejected), windows_desktop_aggregate_lease(
                        state,data,"S-1-5-21-1",file_names=("radio_1h_202611.db",),
                        authorized=lambda:True,quiescent=lambda:True):
                    self.fail("other scope was granted a writer")
                lease.assert_not_called()

    def test_no_writer_return_when_current_file_identity_moves(self):
        import tempfile
        from unittest.mock import patch
        from awqm.windows_manual_history_lease import _PinnedWriters
        with tempfile.TemporaryDirectory() as work:
            root=Path(work).resolve()
            target=root/"radio_5m_202611.db"
            target.write_bytes(b"fixture file")
            win_id=(1, 2)
            stat=target.stat()
            held=_PinnedWriters(root,((target,False,None,win_id,(stat.st_dev,stat.st_ino)),),1,lambda:True)
            with patch("awqm.windows_manual_history_lease._handle_id", return_value=win_id):
                self.assertTrue(held.active())
                target.rename(root/"replacement-source")
                target.write_bytes(b"fixture file")
                self.assertFalse(held.active())
                with self.assertRaises(PlanRejected), held.connect(root,target.name,day="20261111"):
                    self.fail("changed object was opened")
                self.assertEqual(target.read_bytes(),b"fixture file")
