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

class WindowsRawHistoryLeaseTest(TestCase):
    def test_raw_membership_is_core_and_exact_unique_days_only(self):
        from awqm.windows_manual_history_lease import _raw_member_names
        self.assertEqual(_raw_member_names(("20261201","20261130")),
                         ("core.db","radio_20261130.db","radio_20261201.db"))
        for days in ((),("20261131",),("20261130","20261130"),("202611",),
                     ("../20261130",),("20261130.db",),["20261130"],("20261130",)*10):
            with self.subTest(days=days),self.assertRaises(PlanRejected):
                _raw_member_names(days)

    def test_raw_lease_rejects_wrong_native_scope_before_owner_or_file_access(self):
        from unittest.mock import patch
        from awqm.windows_manual_history_lease import windows_desktop_raw_lease
        with TemporaryDirectory() as tmp:
            base=Path(tmp).resolve()
            state=base/"AWQM"/"desktop"; data=state/"data"; data.mkdir(parents=True)
            other=base/"other"; other.mkdir()
            module="awqm.windows_manual_history_lease."
            with (patch(module+"sys.platform","win32"),patch(module+"current_sid",return_value="fixture-sid"),
                  patch(module+"_native_desktop_state",return_value=other),
                  patch(module+"local_collection_lease") as lease,
                  patch(module+"_native_raw_session") as raw):
                with self.assertRaises(PlanRejected), windows_desktop_raw_lease(
                        state,data,"fixture-sid",days=("20261130",),authorized=lambda:True,
                        quiescent=lambda:True):
                    self.fail("another profile received raw lease")
                lease.assert_not_called();raw.assert_not_called()

    def test_raw_guard_holds_exact_owner_global_control_and_current_scope(self):
        from contextlib import contextmanager
        from types import SimpleNamespace
        from unittest.mock import patch
        from awqm.windows_manual_history_lease import windows_desktop_raw_lease
        with TemporaryDirectory() as tmp:
            base=Path(tmp).resolve()
            state=base/"AWQM"/"desktop"; data=state/"data"; data.mkdir(parents=True)
            other=base/"other"; other.mkdir()
            active={"sid":"fixture-sid","idle":True,"approved":True,"revision":0,
                    "collection":data,"service":"missing"}
            events=[]
            @contextmanager
            def owner():
                events.append("owner in")
                try:yield
                finally:events.append("owner out")
            @contextmanager
            def control(root,*,strict_global):
                self.assertEqual(root,state); self.assertIs(strict_global,True)
                events.append("control in")
                try:yield
                finally:events.append("control out")
            @contextmanager
            def raw(root,days,allowed,*,acl_owner):
                self.assertEqual((root,days,acl_owner),(data,("20261130",),"fixture-sid"))
                self.assertTrue(allowed())
                events.append("raw in")
                try:yield allowed
                finally:events.append("raw out")
            module="awqm.windows_manual_history_lease."
            with (patch(module+"sys.platform","win32"),patch(module+"current_sid",side_effect=lambda:active["sid"]),
                  patch(module+"_native_desktop_state",return_value=state),
                  patch(module+"local_collection_lease",side_effect=owner),
                  patch(module+"settings_restore_guard",side_effect=control),
                  patch(module+"_native_raw_session",side_effect=raw),
                  patch(module+"resolve_runtime_storage_locations",side_effect=lambda *a,**kw:
                        SimpleNamespace(revision=active["revision"],collection=active["collection"])),
                  patch("awqm.desktop_app.service_state",side_effect=lambda:active["service"])):
                with windows_desktop_raw_lease(state,data,"fixture-sid",days=("20261130",),
                        authorized=lambda:active["approved"],quiescent=lambda:active["idle"]) as held:
                    self.assertTrue(held())
                    for key,value in (("sid","foreign"),("idle",False),("approved",False),
                                      ("revision",1),("collection",other),("service","registered")):
                        prior=active[key];active[key]=value
                        self.assertFalse(held(),key)
                        active[key]=prior
                        self.assertTrue(held(),key)
            self.assertEqual(events,["owner in","control in","raw in","raw out","control out","owner out"])

    @skipUnless(sys.platform=="win32","requires native NTFS handles")
    def test_real_raw_core_and_two_shards_are_pinned_across_writer_and_revocation(self):
        from ntsecuritycon import DELETE
        from pywintypes import error as NativeError
        import win32api,win32file,win32con
        from awqm.windows_manual_history_lease import _native_raw_session
        with TemporaryDirectory() as tmp:
            root=Path(tmp).resolve()
            if (win32file.GetDriveType(root.anchor)!=win32con.DRIVE_FIXED
                    or win32api.GetVolumeInformation(root.anchor)[4]!="NTFS"):
                self.skipTest("fixed NTFS fixture required")
            days=("20261130","20261201")
            files=(root/"core.db",*(root/f"radio_{day}.db" for day in days))
            for p in files:
                with closing(sqlite3.connect(p)) as c,c:
                    c.execute("CREATE TABLE fixture(value INTEGER)")
                    c.execute("INSERT INTO fixture VALUES(1)")
            def deletion_handle(path):
                return win32file.CreateFile(str(path),DELETE,
                    win32con.FILE_SHARE_READ|win32con.FILE_SHARE_WRITE|win32con.FILE_SHARE_DELETE,
                    None,win32con.OPEN_EXISTING,win32file.FILE_FLAG_OPEN_REPARSE_POINT,None)
            for p in files:deletion_handle(p).Close()
            active=[True]
            with _native_raw_session(root,days,lambda:active[0],acl_owner=None) as held:
                self.assertTrue(held())
                self.assertTrue(callable(held))
                for p in files:
                    with self.assertRaises(NativeError) as blocked:
                        deletion_handle(p).Close()
                    self.assertEqual(blocked.exception.winerror,32)
                # The same-process synthetic SQLite writer may update each exact
                # slot; this verifies only shares, never operator deletion.
                with closing(sqlite3.connect(files[0])) as db,db:
                    db.execute("ATTACH DATABASE ? AS day1",(str(files[1]),))
                    db.execute("ATTACH DATABASE ? AS day2",(str(files[2]),))
                    for name in ("main","day1","day2"):
                        db.execute(f"UPDATE {name}.fixture SET value=2")
                self.assertTrue(held())
                active[0]=False
                self.assertFalse(held())
            self.assertFalse(held())
            for p in files:
                deletion_handle(p).Close()
                with closing(sqlite3.connect(p)) as db:
                    self.assertEqual(db.execute("SELECT value FROM fixture").fetchone(),(2,))


class AggregateControlEvidenceTests(TestCase):
    def test_aggregate_admission_keeps_initialized_control_wal_byte_exact(self):
        from hashlib import sha256
        from contextlib import nullcontext,contextmanager
        from types import SimpleNamespace
        from unittest.mock import patch
        from awqm.control_ledger import ControlLedger
        from awqm.windows_manual_history_lease import windows_desktop_aggregate_lease
        with TemporaryDirectory() as tmp:
            root=Path(tmp).resolve()
            state=root/"AWQM"/"desktop"
            data=state/"data";data.mkdir(parents=True)
            ControlLedger(state)
            control=state/"control"
            (control/".control.lock").unlink(missing_ok=True)
            before={p.name:sha256(p.read_bytes()).hexdigest() for p in control.iterdir()}
            @contextmanager
            def native(collection,names,allowed,*,acl_owner):
                self.assertTrue(allowed())
                self.assertEqual({p.name:sha256(p.read_bytes()).hexdigest() for p in control.iterdir()},before)
                yield SimpleNamespace(active=allowed)
            module="awqm.windows_manual_history_lease."
            with (patch(module+"sys.platform","win32"),patch(module+"current_sid",return_value="fixture-sid"),
                  patch(module+"_native_desktop_state",return_value=state),
                  patch(module+"local_collection_lease",return_value=nullcontext()),
                  patch("awqm.control_ledger.cross_session_mutex",return_value=nullcontext()) as mutex,
                  patch(module+"_native_session",side_effect=native),
                  patch(module+"resolve_runtime_storage_locations",return_value=SimpleNamespace(revision=0,collection=data)),
                  patch("awqm.desktop_app.service_state",return_value="missing")):
                with windows_desktop_aggregate_lease(state,data,"fixture-sid",file_names=("radio_1h_202611.db",),
                        authorized=lambda:True,quiescent=lambda:True) as held:
                    self.assertTrue(held.active())
                mutex.assert_called_once_with(state,strict_global=True)
            self.assertEqual({p.name:sha256(p.read_bytes()).hexdigest() for p in control.iterdir()},before)
