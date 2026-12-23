"""Synthetic admin UI tests; no actual Windows dialogs or SCM changes."""
import unittest
from unittest.mock import patch
from types import SimpleNamespace
from awqm.data_reset import Mode
from awqm import service_reset_admission as admission
from awqm import service_reset_host_backend as backend
from awqm.windows_uninstall_prompt import Outcome
from awqm.windows_uninstall_reset import Choice
from awqm import windows_service_reset_dialog as ui
import test_service_reset_transaction as fixture


class ServiceDialogTests(unittest.TestCase):
    setUp=fixture.ServiceTransactionTests.setUp
    proof=fixture.ServiceTransactionTests.proof

    def exercise(self,*,operation=admission.Operation.RESET,mode=Mode.HISTORY,admin=True,
                 choice=True,confirm=True,qualified=True,state=None):
        proof=self.proof(mode)
        if operation is admission.Operation.UNINSTALL:
            # real native proof is separately tested; this fixture uses the
            # host preview as a trusted mock and checks the actual UI scope.
            from dataclasses import replace
            observed=proof.custody
            review=replace(observed.review,operation=operation)
            from awqm.service_reset_custody import ServiceScopeCustody
            from awqm.service_reset_seal import RegistrationProof
            from awqm.service_reset_transaction import build_transaction_proof,_configured_refs
            from awqm.service_config import load_config
            from awqm.data_reset import _identity
            cfg=load_config(self.root)
            proof=build_transaction_proof(ServiceScopeCustody(review,observed.directory_proofs,observed.file_proofs),
                RegistrationProof("AWQM",self.sid,"missing","7"*64),stat_root=_identity(self.root)[:2],
                service_refs=_configured_refs(cfg),intent_id='8'*32)
        anchor=SimpleNamespace(sid=self.owner)
        notices=[]
        with patch.object(ui,'_admin_anchor',return_value=anchor if admin else None), \
             patch.object(ui,'_discover_recovery',return_value=None), \
             patch.object(ui,'_scm_state',return_value=state or ("stopped" if operation is admission.Operation.RESET else "missing")), \
             patch.object(ui,'_select_mode',return_value=mode if choice else None), \
             patch.object(ui,'_select_backup',return_value="none"), \
             patch.object(ui,'_ask',return_value=confirm) as ask, \
             patch.object(ui,'_notice',side_effect=lambda title,message:notices.append(message)), \
             patch.multiple(backend,UNINSTALL_NO_BACKUP_QUALIFIED=qualified,REGISTERED_RESET_NO_BACKUP_QUALIFIED=qualified), \
             patch.object(backend,'review_host_admin_service_transaction',return_value=proof) as preview, \
             patch.object(backend,'execute_approved_service_transaction',return_value=backend.HostServiceOutcome(
                 'completed',proof.intent.id,operation is admission.Operation.RESET and mode is Mode.FULL)) as execute:
            result=(ui.run_manager_data_reset() if operation is admission.Operation.RESET else
                    ui.run_elevated_service_uninstall_choice(Choice.B if mode is Mode.HISTORY else Choice.C,
                                                              transport=lambda:True))
        return result,preview,ask,execute,notices

    def test_unauthorized_never_previews_or_executes(self):
        result,preview,ask,execute,_=self.exercise(admin=False)
        self.assertEqual(result,Outcome.NOT_AVAILABLE)
        preview.assert_not_called();ask.assert_not_called();execute.assert_not_called()

    def test_cancel_selection_and_final_confirmation_do_not_execute(self):
        result,preview,ask,execute,_=self.exercise(choice=False)
        self.assertEqual(result,Outcome.CANCELLED);preview.assert_not_called();execute.assert_not_called()
        result,preview,ask,execute,_=self.exercise(confirm=False)
        self.assertEqual(result,Outcome.CANCELLED);preview.assert_called_once();execute.assert_not_called()

    def test_exact_reset_scope_and_full_reconfigure_notice(self):
        result,preview,ask,execute,notices=self.exercise(mode=Mode.FULL)
        self.assertEqual(result,Outcome.VERIFIED_COMPLETE)
        self.assertEqual(preview.call_args.args,(admission.Operation.RESET,Mode.FULL))
        self.assertIn('%ProgramData%',ask.call_args.args[1])
        self.assertTrue(any('재설정' in note for note in notices))
        execute.assert_called_once()

    def test_uninstall_seam_exact_distinct_scope(self):
        result,preview,ask,execute,_=self.exercise(operation=admission.Operation.UNINSTALL)
        self.assertEqual(result,Outcome.VERIFIED_COMPLETE)
        self.assertEqual(preview.call_args.args,(admission.Operation.UNINSTALL,Mode.HISTORY))
        execute.assert_called_once()

    def test_registered_service_blocks_uninstall_and_running_blocks_reset(self):
        for op,state in ((admission.Operation.UNINSTALL,'stopped'),(admission.Operation.RESET,'running')):
            result,preview,ask,execute,_=self.exercise(operation=op,state=state)
            self.assertEqual(result,Outcome.BLOCKED)
            preview.assert_not_called();ask.assert_not_called();execute.assert_not_called()

    def test_manager_accepts_only_interactive_data_reset_no_caller_selection(self):
        from awqm import manager
        import sys
        with patch.object(sys,'platform','win32'),patch.object(sys,'argv',['manager','data-reset']), \
             patch.object(ui,'run_manager_data_reset',return_value=Outcome.CANCELLED) as run:
            manager.main()
            run.assert_called_once_with()
        for argument in ('history','--mode','--path','--approved','--recover'):
            with patch.object(sys,'platform','win32'),patch.object(sys,'argv',['manager','data-reset',argument]), \
                 patch.object(ui,'run_manager_data_reset') as run:
                with self.assertRaises(SystemExit):
                    manager.main()
                run.assert_not_called()

    def test_recovery_disposition_is_chosen_explicitly_and_rechecked(self):
        proof=self.proof()
        anchor=SimpleNamespace(sid=self.owner)
        recovery=ui.RecoveryReview(proof.intent.id,admission.Operation.RESET,Mode.FULL,
            ('rollback',),proof.plan,'a'*64)
        for disposition,confirm,expected in (('commit',True,Outcome.CANCELLED),
                                             ('rollback',False,Outcome.CANCELLED),
                                             ('rollback',True,Outcome.CANCELLED)):
            with patch.object(ui,'_admin_anchor',return_value=anchor), \
                 patch.object(ui,'_discover_recovery',return_value=recovery), \
                 patch.object(ui,'_select_disposition',return_value=disposition) as select, \
                 patch.object(ui,'_ask',return_value=confirm),patch.object(ui,'_notice'), \
                 patch.object(backend,'REGISTERED_RESET_NO_BACKUP_RECOVERY_QUALIFIED',True), \
                 patch.object(backend,'recover_approved_service_transaction',return_value='completed') as resume:
                self.assertEqual(ui.run_manager_data_reset(),expected)
                select.assert_called_once_with(('rollback',))
                if disposition=='rollback' and confirm:
                    resume.assert_called_once()
                    self.assertEqual(resume.call_args.args,(proof.intent.id,'rollback'))
                    auth=resume.call_args.kwargs['authorize']
                    self.assertTrue(auth(proof.intent.id,'rollback'))
                    self.assertFalse(auth(proof.intent.id,'commit'))
                else:resume.assert_not_called()

    def test_portable_backup_confirmation_is_separate_from_reset(self):
        from awqm import service_reset_backup_scope as scope
        from awqm import service_reset_backup_native as native
        from awqm.windows_reset_backup import WindowsResetBackupReceipt
        from pathlib import Path
        (self.root/'data/radio_5m_202612.db').write_bytes(b'synthetic')
        proof=self.proof(Mode.HISTORY)
        reviewed=scope.bind_service_backup_review(proof,destination=r'E:\external',destination_identity=(20,21),
            snapshot_id='a'*32,partial_acknowledged=True)
        name=reviewed.partial_coverage.selected[0]
        original=next(row[2] for row in proof.custody.file_proofs if row[0]==name)
        receipt=WindowsResetBackupReceipt(reviewed,(20,22),(20,23),
            ((name,'0001.db',original[0],original[1],original[3],original[3],(20,24)),))
        for choices,expected,copy_count,execute_count in (
            ([False],Outcome.CANCELLED,0,0),
            ([True,False],Outcome.CANCELLED,1,0),
            ([True,True],Outcome.VERIFIED_COMPLETE,1,1)):
            with patch.object(ui,'_admin_anchor',return_value=SimpleNamespace(sid=self.owner)), \
                 patch.object(ui,'_discover_recovery',return_value=None), \
                 patch.object(ui,'_scm_state',return_value="stopped"), \
                 patch.object(ui,'_select_mode',return_value=Mode.HISTORY), \
                 patch.object(ui,'_select_backup',return_value="portable"), \
                 patch.object(ui,'_pick_backup_destination',return_value=Path('/fixture')), \
                 patch.object(ui,'_ask',side_effect=choices) as ask,patch.object(ui,'_notice'), \
                 patch.object(backend,'REGISTERED_RESET_BACKUP_QUALIFIED',True), \
                 patch.object(backend,'review_host_admin_service_transaction',return_value=proof), \
                 patch.object(native,'review_service_external_backup',return_value=reviewed), \
                 patch.object(native,'create_service_external_backup',return_value=receipt) as copy, \
                 patch.object(backend,'execute_approved_service_transaction',return_value=backend.HostServiceOutcome(
                    'completed',proof.intent.id,False)) as execute:
                self.assertEqual(ui.run_manager_data_reset(),expected)
                self.assertEqual(copy.call_count,copy_count)
                self.assertEqual(execute.call_count,execute_count)
                self.assertIn(str(reviewed.destination),ask.call_args_list[0].args[1])
                if copy_count:self.assertIn(str(reviewed.destination),ask.call_args_list[-1].args[1])
                if execute_count:
                    self.assertTrue(execute.call_args.args[0].intent.backup)
                    self.assertEqual(execute.call_args.args[0].backup_receipt,receipt)

    def test_expected_recovery_missing_never_turns_into_fresh_data_removal(self):
        from types import SimpleNamespace
        with patch.object(ui,'_admin_anchor',return_value=SimpleNamespace(sid=self.owner)), \
             patch.object(ui,'_discover_recovery',return_value=None), \
             patch.object(ui,'_notice'), \
             patch.object(backend,'review_host_admin_service_transaction') as preview, \
             patch.object(backend,'execute_approved_service_transaction') as execute:
            result=ui.run_elevated_service_uninstall_choice(Choice.B,transport=lambda:True,
                        expected_recovery=SimpleNamespace(operation=admission.Operation.UNINSTALL,mode=Mode.HISTORY))
            self.assertEqual(result,Outcome.BLOCKED)
            preview.assert_not_called();execute.assert_not_called()

    def test_proven_no_backup_routes_cannot_open_unqualified_backup(self):
        proof=self.proof()
        with patch.object(ui,'_admin_anchor',return_value=SimpleNamespace(sid=self.owner)), \
             patch.object(ui,'_discover_recovery',return_value=None), \
             patch.object(ui,'_scm_state',return_value="stopped"), \
             patch.object(ui,'_select_mode',return_value=Mode.FULL), \
             patch.object(ui,'_select_backup',return_value="portable") as select, \
             patch.object(ui,'_pick_backup_destination') as picker, \
             patch.object(ui,'_ask') as ask, \
             patch.object(backend,'REGISTERED_RESET_BACKUP_QUALIFIED',False), \
             patch.object(backend,'review_host_admin_service_transaction',return_value=proof), \
             patch.object(backend,'execute_approved_service_transaction') as execute:
            self.assertEqual(ui.run_manager_data_reset(),Outcome.BLOCKED)
            select.assert_called_once_with(allow_portable=False)
            picker.assert_not_called();ask.assert_not_called();execute.assert_not_called()

    def test_registered_recovery_is_not_enabled_by_initial_execution_gate(self):
        proof=self.proof()
        recovery=ui.RecoveryReview(proof.intent.id,admission.Operation.RESET,Mode.FULL,
            ('commit','rollback'),proof.plan,'a'*64)
        with patch.object(ui,'_admin_anchor',return_value=SimpleNamespace(sid=self.owner)), \
             patch.object(ui,'_discover_recovery',return_value=recovery), \
             patch.object(ui,'_select_disposition') as select,patch.object(ui,'_notice'), \
             patch.object(backend,'REGISTERED_RESET_NO_BACKUP_RECOVERY_QUALIFIED',False), \
             patch.object(backend,'recover_approved_service_transaction') as execute:
            self.assertEqual(ui.run_manager_data_reset(),Outcome.BLOCKED)
            select.assert_not_called();execute.assert_not_called()

    def test_native_picker_uses_unicode_shell_path_not_legacy_bytes(self):
        import sys
        from types import ModuleType
        from unittest.mock import Mock
        from pathlib import Path
        pythoncom=ModuleType("pythoncom")
        pythoncom.CoInitialize=Mock()
        pythoncom.CoUninitialize=Mock()
        win32com=ModuleType("win32com");shell_module=ModuleType("win32com.shell")
        shell=SimpleNamespace(SHBrowseForFolder=Mock(return_value=([b"pidl"],"folder",0)),
            SHGetPathFromIDList=Mock(return_value=b"E:\\backup"),
            SHGetPathFromIDListW=Mock(return_value="E:\\백업\\선택"))
        shell_module.shell=shell
        with patch.dict(sys.modules,{"pythoncom":pythoncom,"win32com":win32com,"win32com.shell":shell_module}):
            self.assertEqual(ui._pick_backup_destination(),Path("E:\\백업\\선택"))
            shell.SHGetPathFromIDList.assert_not_called()
            shell.SHGetPathFromIDListW.assert_called_once_with([b"pidl"])
            pythoncom.CoUninitialize.assert_called_once()
            shell.SHGetPathFromIDListW.return_value=b"not a Unicode path"
            self.assertIsNone(ui._pick_backup_destination())
            shell.SHBrowseForFolder.return_value=(None,"",0)
            self.assertIsNone(ui._pick_backup_destination())

    def test_hard_qualification_gate_never_asks_for_destructive_approval(self):
        result,preview,ask,execute,notices=self.exercise(qualified=False)
        self.assertEqual(result,Outcome.BLOCKED)
        preview.assert_called_once();ask.assert_not_called();execute.assert_not_called()
        self.assertTrue(any('검증' in note for note in notices))


if __name__=='__main__':
    unittest.main()
