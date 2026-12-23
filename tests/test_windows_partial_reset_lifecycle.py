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

    def test_native_recovery_prompt_full_pre_custody(self):self.lifecycle(Mode.FULL,"disarm",prompt=True)
    def test_native_recovery_prompt_history_pre_custody(self):self.lifecycle(Mode.HISTORY,"disarm",prompt=True)
    def test_native_recovery_prompt_full_sealed_rollback(self):self.lifecycle(Mode.FULL,"rollback",prompt=True)
    def test_native_recovery_prompt_history_sealed_rollback(self):self.lifecycle(Mode.HISTORY,"rollback",prompt=True)
    def test_native_recovery_prompt_full_terminal_commit(self):self.lifecycle(Mode.FULL,"commit",prompt=True)
    def test_native_recovery_prompt_history_terminal_commit(self):self.lifecycle(Mode.HISTORY,"commit",prompt=True)
    def test_native_recovery_prompt_full_closeout_commit(self):self.lifecycle(Mode.FULL,"commit",prompt=True,closeout=True)
    def test_native_recovery_prompt_history_closeout_commit(self):self.lifecycle(Mode.HISTORY,"commit",prompt=True,closeout=True)

    def _native_prompt(self,root,intent,phase,disposition):
        """Actual Win32 UI and native data, no mocked modal or action callback."""
        import os,time,threading
        import win32gui as g,win32con as c,win32process
        from awqm.desktop_reset_recovery import offer_native_reset_recovery,inspect_finalizing_reset
        outcome={"commit":"기존 초기화 완료 처리","rollback":"기존 원복 완료 처리","disarm":"초기화 예약 해제 · 원본 유지"}[disposition]
        stage={"pre_custody":"원본 이동 전 예약 해제","sealed":"보관된 원본 원복","terminal":"검증된 정리","closeout":"최종 정리"}[phase]
        mode="수집 이력 초기화" if intent.mode is Mode.HISTORY else "전체 초기화"
        expected=(intent.id,mode,stage,outcome)
        candidate=inspect_finalizing_reset(allow_partial=True)
        self.assertEqual((candidate.operation_id,candidate.phase,candidate.disposition,candidate.partial),(intent.id,phase,disposition,True))
        marker=root/".awqm-reset-pending.json"; original=marker.read_bytes()
        def invoke(approve):
            observed=[]
            def driver():
                end=time.monotonic()+20
                while time.monotonic()<end:
                    hwnd=g.FindWindow("#32770","AWQM 초기화 복구")
                    if hwnd and g.IsWindowVisible(hwnd) and win32process.GetWindowThreadProcessId(hwnd)[1]==os.getpid():
                        texts=[]
                        g.EnumChildWindows(hwnd,lambda h,_: texts.append(g.GetWindowText(h)) or True,None)
                        matching=sum(all(token in text for token in expected) for text in texts)==1
                        # On a malformed/warning dialog never affirm. Dismiss
                        # exact own-process No/OK only, reporting a failed test.
                        ids=(c.IDYES,) if approve and matching else (c.IDNO,c.IDOK)
                        button=0
                        for button_id in ids:
                            try:button=g.GetDlgItem(hwnd,button_id)
                            except Exception:button=0
                            if button:break
                        if button and win32process.GetWindowThreadProcessId(button)[1]==os.getpid():
                            observed.append(matching)
                            g.PostMessage(button,0x00F5,0,0) # BM_CLICK
                            return
                    time.sleep(.05)
                observed.append(False)
            t=threading.Thread(target=driver,daemon=True);t.start()
            result=offer_native_reset_recovery();t.join(2)
            self.assertEqual(observed,[True],"exact modal evidence missing")
            return result
        with patch("awqm.desktop_reset_handoff.PARTIAL_RESET_RECOVERY_NATIVE_QUALIFIED",True):
            self.assertFalse(offer_native_reset_recovery(background=True))
            self.assertEqual(marker.read_bytes(),original)
            self.assertFalse(invoke(False))
            self.assertEqual(marker.read_bytes(),original)
            self.assertTrue(invoke(True))
        self.assertFalse(marker.exists())

    def lifecycle(self,mode,disposition,*,prompt=False,closeout=False):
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
            if disposition=="disarm":
                self.assertTrue(prompt)
                self._native_prompt(root,intent,"pre_custody","disarm")
                require_startup_clear(root)
                self.assertEqual({name:(root/name).read_bytes() for name in paths},originals)
                self.assertTrue((dest/f"AWQM-reset-{reviewed.snapshot_id}").is_dir())
                return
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
            if closeout:
                if mode is Mode.FULL:
                    from awqm.windows_full_reset import _cleanup
                    _cleanup(plan,intent,disposition,allow,len(paths),0)
                else:
                    from awqm.windows_history_reset import _cleanup
                    _cleanup(plan,intent,disposition,allow,len(plan.purge_files),len(plan.mixed_databases))
            # Fault: disconnect the external copy after a real original move.
            renamed=dest.with_name("detached")
            dest.rename(renamed)
            phase="sealed" if disposition=="rollback" else "closeout" if closeout else "terminal"
            if disposition=="commit":
                with self.assertRaises(RecoveryRequired):
                    resume_partial_reset_candidate(operation_id=intent.id,phase=phase,disposition=disposition,authorize=lambda *_:True)
                self.assertTrue((root/".awqm-reset-pending.json").exists())
                renamed.rename(dest)
                renamed=dest
            if prompt:
                self._native_prompt(root,intent,phase,disposition)
            else:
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
