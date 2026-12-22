"""Portable orchestration and isolated native NTFS HISTORY integration."""
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
import sqlite3
import sys
import unittest

from awqm import data_reset_quiescence as gate
from awqm import windows_history_reset as reset
from awqm.data_reset import Mode,ResetPlan,preview
from awqm.data_reset_fence import RecoveryRequired,require_startup_clear
from awqm.data_reset_journal import PendingReset


class WindowsHistoryResetOrchestration(unittest.TestCase):
    def setUp(self):
        self.plan=ResetPlan(Path(r"C:\Fixture\AWQM\desktop"),"desktop",Mode.HISTORY,
            ("data/association.db",),(),"a"*64,(),0,False,0,0)
        self.intent=PendingReset("b"*32,"desktop",Mode.HISTORY,(7,10),"a"*64,1,False,True)
        self.allow=lambda:True

    def test_backup_rejected_before_preparing_and_retry_is_bounded(self):
        with patch.object(gate,"prepare_windows_desktop_reset_intent") as arm:
            with self.assertRaises(RecoveryRequired):
                reset.run_windows_desktop_history_reset(self.plan,backup=True,authorized=self.allow)
            arm.assert_not_called()
        with patch.object(gate,"advance_windows_desktop_history_custody",return_value=("untouched",)) as move, \
             patch.object(gate,"persist_windows_desktop_terminal") as seal:
            with self.assertRaises(reset.WindowsHistoryResetInterrupted) as caught:
                reset.resume_windows_desktop_history_reset(self.plan,self.intent,phase="sealed",
                    disposition="commit",authorized=self.allow)
            self.assertEqual(caught.exception.phase,"sealed")
            self.assertEqual(move.call_count,2)
            seal.assert_not_called()

    def test_resumed_directory_phase_never_reopens_file_cleanup(self):
        with patch.object(gate,"classify_windows_desktop_terminal_cleanup",return_value="directories"), \
             patch.object(gate,"advance_windows_desktop_terminal_cleanup") as files, \
             patch.object(gate,"advance_windows_desktop_terminal_directory_cleanup",side_effect=[("private",7),None]), \
             patch.object(gate,"persist_windows_desktop_terminal_closeout") as closeout, \
             patch.object(gate,"windows_closeout_marker_present",return_value=True), \
             patch.object(gate,"advance_windows_desktop_terminal_control_cleanup",side_effect=["proof",None]), \
             patch.object(gate,"finish_windows_desktop_terminal_closeout",return_value="completed"):
            result=reset.resume_windows_desktop_history_reset(self.plan,self.intent,phase="terminal",
                disposition="commit",authorized=self.allow)
            self.assertEqual(result.status,"completed")
            files.assert_not_called()
            closeout.assert_called_once()


@unittest.skipUnless(sys.platform=="win32","requires native Windows NTFS")
class NativeWindowsHistoryReset(unittest.TestCase):
    def test_mixed_and_whole_history_finish_preserving_other_rows(self):
        import win32file,win32con
        from awqm.windows_reset_prepare import _private_security
        from awqm.windows_security import current_sid

        folder=Path(self.enterContext(TemporaryDirectory())).resolve()
        root=folder/"AWQM"/"desktop"
        (root/"data").mkdir(parents=True)
        source=folder/"source.sqlite"
        with closing(sqlite3.connect(source)) as db:
            db.execute("CREATE TABLE management_area_windows (area,slot,host,lo,hi)")
            db.execute("INSERT INTO management_area_windows VALUES (1,2,3,4,5)")
            db.execute("CREATE TABLE preserve_me (value)")
            db.execute("INSERT INTO preserve_me VALUES ('fixture')")
            db.commit()
        for path,data in ((root/"devices.sqlite3",source.read_bytes()),
                          (root/"data"/"association.db",b"synthetic history")):
            handle=win32file.CreateFile(str(path),win32con.GENERIC_WRITE,0,_private_security(current_sid()),
                win32con.CREATE_NEW,win32con.FILE_ATTRIBUTE_NORMAL,None)
            try:
                self.assertEqual(win32file.WriteFile(handle,data),(0,len(data)))
                win32file.FlushFileBuffers(handle)
            finally:handle.Close()
        retained=root/"data"/"interests.db"
        retained.write_bytes(b"retained")
        plan=preview(root,"desktop",Mode.HISTORY)
        allow=lambda:True
        with patch.object(gate,"_native_scope_root",return_value=root), \
             patch.object(gate,"_desktop_scm_state",return_value="stopped"):
            result=reset.run_windows_desktop_history_reset(plan,backup=False,authorized=allow)
            self.assertEqual(result.status,"completed")
            self.assertEqual(reset.resume_windows_desktop_history_reset(plan,result.intent,phase="closeout",
                disposition="commit",authorized=allow).status,"already_completed")
        require_startup_clear(root)
        self.assertFalse((root/"data"/"association.db").exists())
        self.assertEqual(retained.read_bytes(),b"retained")
        plan_leaf=".awqm-reset-original-plan-"+result.intent.id
        self.assertEqual(sorted(p.name for p in root.glob(".awqm-reset-*")),
                         [".awqm-reset-closeout-"+result.intent.id,plan_leaf])
        # The extra control is intentional: restart/recovery verifies the
        # original review. It is not a pending marker or an unretired file.
        from awqm.windows_reset_plan import decode_windows_reset_plan
        from awqm.windows_security import _hold_windows_reset_evidence
        owner=current_sid()
        with _hold_windows_reset_evidence(root,plan_leaf,result.intent.root_identity,owner) as raw:
            self.assertEqual(decode_windows_reset_plan(raw,root,result.intent,owner),plan)
        with closing(sqlite3.connect(root/"devices.sqlite3")) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM management_area_windows").fetchone(),(0,))
            self.assertEqual(db.execute("SELECT value FROM preserve_me").fetchone(),("fixture",))
