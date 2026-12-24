"""Native owner-bound HISTORY rollback and commit; all data is disposable."""
from contextlib import closing
from pathlib import Path
import sqlite3
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from uuid import uuid4

from awqm import collection_owner, data_reset_quiescence as native, windows_security as security
from awqm.data_reset import Mode, preview
from awqm.data_reset_fence import RecoveryRequired, require_startup_clear
from awqm.desktop_reset_recovery import inspect_finalizing_reset
from awqm.storage import AGG_SCHEMA
from awqm.uninstall_scope import RESET_MARKER
from awqm.windows_history_reset import prepare_windows_desktop_backed_history_custody
from awqm.windows_reset_backup import create_windows_desktop_reset_backup, review_windows_desktop_reset_backup
from awqm.windows_reset_prepare import _private_security
from awqm.windows_reset_plan import resume_original_windows_reset


@unittest.skipUnless(sys.platform == "win32", "requires native NTFS and Windows SID")
class BackedHistoryLifecycle(unittest.TestCase):
    def test_interrupted_move_rollback_and_committed_terminal_cleanup(self):
        import win32api
        import win32con
        import win32file
        base = Path(self.enterContext(TemporaryDirectory())).resolve()
        if (win32file.GetDriveType(base.anchor) != win32con.DRIVE_FIXED
                or win32api.GetVolumeInformation(base.anchor)[4] != "NTFS"):
            self.skipTest("requires fixed NTFS synthetic directory")
        owner = security.current_sid()
        seed = base/"seed.sqlite"
        with closing(sqlite3.connect(seed)) as db:
            db.execute(AGG_SCHEMA)
            db.commit()
        contents = seed.read_bytes()
        for disposition in ("rollback","commit"):
            with self.subTest(disposition=disposition):
                sandbox = base/disposition
                win32file.CreateDirectory(str(sandbox),_private_security(owner,descendants=True))
                root = sandbox/"AWQM"/"desktop"
                (root/"data").mkdir(parents=True)
                source = root/"data"/"radio_5m_202612.db"
                dest = sandbox/"external-backup"
                win32file.CreateDirectory(str(dest),_private_security(owner,descendants=True))
                f = win32file.CreateFile(str(source),win32con.GENERIC_WRITE,0,_private_security(owner),
                    win32con.CREATE_NEW,win32con.FILE_ATTRIBUTE_NORMAL,None)
                try:
                    self.assertEqual(win32file.WriteFile(f,contents),(0,len(contents)))
                    win32file.FlushFileBuffers(f)
                finally:
                    f.Close()

                with patch.object(native,"_native_scope_root",return_value=root), patch.object(
                        native,"_desktop_scm_state",return_value="missing"), patch.object(
                        collection_owner,"NAME",r"Global\AWQM.Test.Owner."+uuid4().hex):
                    allowed = lambda: True
                    plan = preview(root,"desktop",Mode.HISTORY)
                    review = review_windows_desktop_reset_backup(plan,dest,authorized=allowed)
                    receipt = create_windows_desktop_reset_backup(plan,review,authorized=allowed)
                    copy = dest/("AWQM-reset-"+review.snapshot_id)/"0001.db"
                    intent = prepare_windows_desktop_backed_history_custody(plan,receipt,authorized=allowed)
                    self.assertEqual(source.read_bytes(),contents)
                    with self.assertRaises(RecoveryRequired):
                        require_startup_clear(root)
                    def delete_open():
                        return win32file.CreateFile(str(copy),win32con.DELETE,7,None,win32con.OPEN_EXISTING,0,None)
                    delete_open().Close()
                    move = security.move_windows_history_custody_step
                    def guarded_move(*args,**kwargs):
                        with self.assertRaises(Exception) as denied:
                            delete_open().Close()
                        self.assertEqual(getattr(denied.exception,"winerror",None),32)
                        return move(*args,**kwargs)
                    with patch.object(security,"move_windows_history_custody_step",side_effect=guarded_move):
                        self.assertEqual(native.advance_windows_desktop_history_custody(
                            plan,intent,rollback=False,authorized=allowed),("held",))
                    self.assertFalse(source.exists())
                    if disposition == "commit":
                        native.persist_windows_desktop_terminal(plan,intent,disposition="commit",authorized=allowed)
                    self.assertEqual(copy.read_bytes(),contents)
                    detached = dest.with_name("temporarily-offline")
                    dest.rename(detached)
                    with self.assertRaises(RecoveryRequired):
                        inspect_finalizing_reset(allow_backed_history=True)
                    with self.assertRaises(RecoveryRequired):
                        resume_original_windows_reset(authorize=lambda *_: True,operation_id=intent.id,
                            phase="sealed" if disposition=="rollback" else "terminal",disposition=disposition)
                    self.assertTrue((root/RESET_MARKER).exists())
                    self.assertFalse(source.exists())
                    detached.rename(dest)
                    choice = inspect_finalizing_reset(allow_backed_history=True)
                    self.assertEqual(choice.disposition,disposition)
                    result = resume_original_windows_reset(
                        authorize=lambda *args: args == (choice.operation_id,choice.phase,choice.disposition),
                        operation_id=choice.operation_id,phase=choice.phase,disposition=choice.disposition)
                    self.assertEqual(result.status,"completed")
                    require_startup_clear(root)
                    if disposition == "rollback":
                        self.assertEqual(source.read_bytes(),contents)
                    else:
                        self.assertFalse(source.exists())
                    self.assertEqual(copy.read_bytes(),contents)
                    self.assertTrue((root/(".awqm-reset-backup-seal-"+intent.id)).is_file())

    def test_full_backed_partial_move_tamper_and_rollback(self):
        self._full_backed_restart("rollback")

    def test_full_backed_commit_resumes_only_after_durable_terminal(self):
        self._full_backed_restart("commit")

    def _full_backed_restart(self,disposition):
        import json
        import win32api
        import win32con
        import win32file
        from awqm.collection_policy import CollectionPolicy
        from awqm.windows_full_reset import (
            advance_windows_desktop_full_custody, inspect_windows_desktop_full_custody,
            prepare_windows_desktop_backed_full_custody,
        )
        base = Path(self.enterContext(TemporaryDirectory())).resolve()
        if (win32file.GetDriveType(base.anchor) != win32con.DRIVE_FIXED
                or win32api.GetVolumeInformation(base.anchor)[4] != "NTFS"):
            self.skipTest("requires fixed NTFS synthetic directory")
        owner = security.current_sid()
        sandbox = base/"FULL"
        win32file.CreateDirectory(str(sandbox),_private_security(owner,descendants=True))
        root = sandbox/"AWQM"/"desktop"
        dest = sandbox/"backup"
        win32file.CreateDirectory(str(dest),_private_security(owner,descendants=True))
        (root/"data").mkdir(parents=True)
        (root/"config").mkdir()
        seed = base/"synthetic.sqlite"
        with closing(sqlite3.connect(seed)) as db:
            db.execute(AGG_SCHEMA)
            db.commit()
        policy = root/"config"/"collection-policy.json"
        source = root/"data"/"radio_5m_202612.db"
        policy_bytes = json.dumps(CollectionPolicy(business_interval=75).to_dict()).encode()
        source_bytes = seed.read_bytes()
        for path,data in ((policy,policy_bytes),(source,source_bytes)):
            f = win32file.CreateFile(str(path),win32con.GENERIC_WRITE,0,_private_security(owner),
                win32con.CREATE_NEW,win32con.FILE_ATTRIBUTE_NORMAL,None)
            try:
                self.assertEqual(win32file.WriteFile(f,data),(0,len(data)))
                win32file.FlushFileBuffers(f)
            finally:
                f.Close()

        with patch.object(native,"_native_scope_root",return_value=root), patch.object(
                native,"_desktop_scm_state",return_value="missing"), patch.object(
                collection_owner,"NAME",r"Global\AWQM.Test.Owner."+uuid4().hex):
            allowed = lambda: True
            plan = preview(root,"desktop",Mode.FULL)
            review = review_windows_desktop_reset_backup(plan,dest,authorized=allowed)
            receipt = create_windows_desktop_reset_backup(plan,review,authorized=allowed)
            intent = prepare_windows_desktop_backed_full_custody(plan,receipt,authorized=allowed)
            snapshot = dest/("AWQM-reset-"+review.snapshot_id)
            copy = snapshot/"0002.db"
            current = inspect_windows_desktop_full_custody(plan,intent,authorized=allowed)
            self.assertEqual(current,("untouched","untouched"))
            self.assertEqual(advance_windows_desktop_full_custody(plan,intent,current,rollback=False,
                                                                authorized=allowed),("held","untouched"))
            self.assertFalse(policy.exists())
            self.assertEqual(source.read_bytes(),source_bytes)
            copy.write_bytes(b"tampered fixture")
            with self.assertRaises(RecoveryRequired):
                inspect_finalizing_reset(allow_backed_full=True)
            with self.assertRaises(RecoveryRequired):
                resume_original_windows_reset(authorize=lambda *_:True,operation_id=intent.id,phase="sealed",
                                              disposition="rollback")
            self.assertFalse(policy.exists())
            self.assertTrue((root/RESET_MARKER).exists())
            copy.write_bytes(source_bytes)
            with self.assertRaises(RecoveryRequired):
                resume_original_windows_reset(authorize=lambda *_:True,operation_id=intent.id,phase="sealed",
                                              disposition="commit")
            choice = inspect_finalizing_reset(allow_backed_full=True)
            self.assertEqual((choice.phase,choice.disposition),("sealed","rollback"))
            if disposition == "commit":
                current = inspect_windows_desktop_full_custody(plan,intent,authorized=allowed)
                self.assertEqual(advance_windows_desktop_full_custody(plan,intent,current,rollback=False,
                                                                     authorized=allowed),("held","held"))
                native.persist_windows_desktop_terminal(plan,intent,disposition="commit",authorized=allowed)
                choice = inspect_finalizing_reset(allow_backed_full=True)
                self.assertEqual((choice.phase,choice.disposition),("terminal","commit"))
                copy.write_bytes(b"damaged after terminal")
                with self.assertRaises(RecoveryRequired):
                    resume_original_windows_reset(authorize=lambda *_:True,operation_id=intent.id,phase="terminal",
                                                  disposition="commit")
                self.assertTrue((root/RESET_MARKER).exists())
                self.assertEqual(len(tuple(root.glob(".awqm-reset-full-originals-*/*"))),2)
                copy.write_bytes(source_bytes)
            result = resume_original_windows_reset(
                authorize=lambda *args:args == (choice.operation_id,choice.phase,choice.disposition),
                operation_id=choice.operation_id,phase=choice.phase,disposition=choice.disposition)
            self.assertEqual(result.status,"completed")
            require_startup_clear(root)
            if disposition == "rollback":
                self.assertEqual(policy.read_bytes(),policy_bytes)
                self.assertEqual(source.read_bytes(),source_bytes)
            else:
                self.assertFalse(policy.exists())
                self.assertFalse(source.exists())
            self.assertEqual(copy.read_bytes(),source_bytes)
            self.assertTrue((root/(".awqm-reset-backup-seal-"+intent.id)).is_file())
