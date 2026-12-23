"""Actual fixed-NTFS V3 candidate lifecycle; synthetic files and private owner only."""
from contextlib import closing
from pathlib import Path
import sqlite3
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from uuid import uuid4
from awqm import collection_owner,data_reset_quiescence as native
from awqm.data_reset import Mode,preview
from awqm.data_reset_fence import RecoveryRequired,require_startup_clear
from awqm.storage import AGG_SCHEMA
from awqm.windows_reset_prepare import _private_security
from awqm.windows_security import current_sid
from awqm.windows_reset_backup import review_windows_desktop_reset_backup,create_windows_desktop_reset_backup
from awqm.reset_backup_logical import review_reset_backup_coverage
from awqm.windows_partial_reset_seal import bind_partial_reset_consent,PartialResetPreparation
from awqm.windows_partial_reset_prearm import arm_partial_reset_candidate
from awqm.windows_partial_reset_coordinator import prepare_partial_reset_custody_candidate,resume_partial_reset_candidate

@unittest.skipUnless(sys.platform=="win32","requires actual fixed NTFS native handles")
class PartialNativeLifecycle(unittest.TestCase):
    def test_full_rollback_with_detached_copy(self):self.lifecycle(Mode.FULL,"rollback")
    def test_full_commit_after_durable_terminal(self):self.lifecycle(Mode.FULL,"commit")
    def test_mixed_history_rollback_with_detached_copy(self):self.lifecycle(Mode.HISTORY,"rollback")
    def test_mixed_history_commit_after_durable_terminal(self):self.lifecycle(Mode.HISTORY,"commit")

    def lifecycle(self,mode,disposition):
        import win32api,win32con,win32file
        from awqm.windows_full_reset import advance_windows_desktop_full_custody,inspect_windows_desktop_full_custody
        base=Path(self.enterContext(TemporaryDirectory())).resolve()
        if (win32file.GetDriveType(base.anchor)!=win32con.DRIVE_FIXED
                or win32api.GetVolumeInformation(base.anchor)[4]!="NTFS"):
            self.skipTest("requires fixed NTFS")
        owner=current_sid()
        sandbox=base/"isolated V3 fixture"
        win32file.CreateDirectory(str(sandbox),_private_security(owner,descendants=True))
        root=sandbox/"AWQM"/"desktop";(root/"data").mkdir(parents=True)
        dest=sandbox/"destination"
        win32file.CreateDirectory(str(dest),_private_security(owner,descendants=True))
        def write(path,data):
            handle=win32file.CreateFile(str(path),win32con.GENERIC_WRITE,0,_private_security(owner),
                win32con.CREATE_NEW,win32con.FILE_ATTRIBUTE_NORMAL,None)
            try:
                self.assertEqual(win32file.WriteFile(handle,data),(0,len(data)))
                win32file.FlushFileBuffers(handle)
            finally:handle.Close()
        seed=sandbox/"aggregate.sqlite"
        with closing(sqlite3.connect(seed)) as db:
            db.execute(AGG_SCHEMA);db.commit()
        aggregate=seed.read_bytes()
        write(root/"data/radio_5m_202612.db",aggregate)
        write(root/"data/association.db",b"SYNTHETIC UNEXPORTED OBSERVATION")
        if mode is Mode.FULL:
            (root/"secrets").mkdir()
            write(root/"secrets/control-cred-desktop.json",b"SYNTHETIC OMITTED SECRET")
        else:
            seed=sandbox/"registry.sqlite"
            with closing(sqlite3.connect(seed)) as db:
                db.execute("CREATE TABLE management_area_windows(area TEXT NOT NULL,slot TEXT NOT NULL,host TEXT NOT NULL,lo INTEGER NOT NULL,hi INTEGER NOT NULL,PRIMARY KEY(area,slot,host,lo))")
                db.execute("INSERT INTO management_area_windows VALUES ('fixture','slot','host',100,200)")
                db.execute("CREATE TABLE preserve_me(value)")
                db.execute("INSERT INTO preserve_me VALUES ('synthetic retained')")
                db.commit()
            write(root/"devices.sqlite3",seed.read_bytes())
            write(root/"data/interests.db",b"retained exactly")
        with patch.object(native,"_native_scope_root",return_value=root),patch.object(native,"_desktop_scm_state",return_value="missing"),patch.object(collection_owner,"NAME",r"Global\AWQM.Test.Partial."+uuid4().hex):
            allow=lambda:True
            plan=preview(root,"desktop",mode)
            paths=plan.purge_files+plan.mixed_databases
            originals={name:(root/name).read_bytes() for name in paths}
            coverage=review_reset_backup_coverage(plan)
            self.assertTrue(coverage.selected and (coverage.credentials or coverage.unsupported))
            reviewed=review_windows_desktop_reset_backup(plan,dest,authorized=allow,partial_coverage=coverage)
            receipt=create_windows_desktop_reset_backup(plan,reviewed,authorized=allow)
            approval=bind_partial_reset_consent(plan,receipt,owner_session="fixture",reset_receipt="r"*32,job="j"*32,
                partial_acknowledged=True,final_confirmed=True)
            armed=arm_partial_reset_candidate(plan,PartialResetPreparation(receipt,approval),authorized=allow)
            intent=armed.intent
            prepare_partial_reset_custody_candidate(plan,intent,authorized=allow)
            if mode is Mode.FULL:
                state=inspect_windows_desktop_full_custody(plan,intent,authorized=allow)
                for _ in range(len(paths) if disposition=="commit" else 1):
                    state=advance_windows_desktop_full_custody(plan,intent,state,rollback=False,authorized=allow)
                self.assertEqual(state.count("held"),len(paths) if disposition=="commit" else 1)
            else:
                for _ in range(len(plan.purge_files) if disposition=="commit" else 1):
                    native.advance_windows_desktop_history_custody(plan,intent,rollback=False,authorized=allow)
                for _ in range(2*len(plan.mixed_databases) if disposition=="commit" else 1):
                    native.advance_windows_desktop_mixed_recovery(plan,intent,rollback=False,authorized=allow)
            if disposition=="commit":
                native.persist_windows_desktop_terminal(plan,intent,disposition="commit",authorized=allow)
            # Fault: disconnect the external copy after a real original move.
            renamed=dest.with_name("detached")
            dest.rename(renamed)
            phase="sealed" if disposition=="rollback" else "terminal"
            if disposition=="commit":
                with self.assertRaises(RecoveryRequired):
                    resume_partial_reset_candidate(operation_id=intent.id,phase=phase,disposition=disposition,authorize=lambda *_:True)
                self.assertTrue((root/".awqm-reset-pending.json").exists())
                renamed.rename(dest)
                renamed=dest
            result=resume_partial_reset_candidate(operation_id=intent.id,phase=phase,disposition=disposition,
                authorize=lambda *args:args==(intent.id,phase,disposition))
            self.assertEqual(result.status,"completed")
            require_startup_clear(root)
            if disposition=="rollback":
                self.assertEqual({name:(root/name).read_bytes() for name in paths},originals)
            else:
                self.assertTrue(all(not (root/name).exists() for name in plan.purge_files))
                if mode is Mode.HISTORY:
                    with closing(sqlite3.connect(root/"devices.sqlite3")) as db:
                        self.assertEqual(db.execute("SELECT count(*) FROM management_area_windows").fetchone(),(0,))
                        self.assertEqual(db.execute("SELECT value FROM preserve_me").fetchone(),("synthetic retained",))
            if mode is Mode.HISTORY:
                self.assertEqual((root/"data/interests.db").read_bytes(),b"retained exactly")
            snapshot=renamed/f"AWQM-reset-{reviewed.snapshot_id}"
            self.assertTrue(snapshot.is_dir())
            self.assertTrue(any(p.suffix==".db" and p.read_bytes()==aggregate for p in snapshot.iterdir()))
