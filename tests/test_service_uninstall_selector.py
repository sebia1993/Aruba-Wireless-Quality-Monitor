"""Actual orchestration contracts, all dialogs and Service state synthetic."""
import unittest
from contextlib import contextmanager
from unittest.mock import patch
from awqm.windows_uninstall_reset import Choice
from awqm.windows_uninstall_prompt import Outcome
from awqm import windows_uninstall_selector as selector
from awqm import service_reset_host_backend as backend

class ServiceUninstallSelectorTests(unittest.TestCase):
    @contextmanager
    def held(self, *, service):
        self.assertTrue(service)
        yield lambda:True

    def exercise(self,choice,*,qualified=False,preview=None,reset=Outcome.VERIFIED_COMPLETE,recovery=None):
        with patch('awqm.windows_uninstall_prompt._interactive_service_admin_token',return_value=True), \
             patch('awqm.windows_uninstall_transport.hold_native_uninstall_transport',side_effect=self.held), \
             patch.multiple(backend,UNINSTALL_NO_BACKUP_QUALIFIED=qualified,UNINSTALL_NO_BACKUP_RECOVERY_QUALIFIED=qualified), \
             patch('awqm.windows_service_reset_dialog._discover_recovery',side_effect=lambda **_:recovery), \
             patch('awqm.windows_service_reset_dialog._notice'), \
             patch.object(selector,'_service_choice_available',side_effect=preview or (lambda c,a:True)) as available, \
             patch('awqm.windows_service_reset_dialog.run_elevated_service_uninstall_choice',return_value=reset) as execute:
            called=[]
            def select(allowed):
                called.append(allowed)
                return choice
            result=selector.run_held_service_uninstall_review(select)
        return result,called,available,execute

    def test_unqualified_service_only_a_and_cancel_never_mutate(self):
        for choice,expected in ((Choice.A,Outcome.PROGRAM_ONLY),(None,Outcome.CANCELLED),
                                (Choice.B,Outcome.BLOCKED),(Choice.C,Outcome.BLOCKED)):
            result,allowed,available,execute=self.exercise(choice)
            self.assertIs(result,expected)
            self.assertEqual(allowed,[(Choice.A,)])
            available.assert_not_called();execute.assert_not_called()

    def test_qualified_only_exact_supported_mode_calls_existing_service_seam(self):
        result,allowed,available,execute=self.exercise(Choice.B,qualified=True,
            preview=lambda c,a:c is Choice.B)
        self.assertIs(result,Outcome.VERIFIED_COMPLETE)
        self.assertEqual(allowed,[(Choice.A,Choice.B)])
        self.assertEqual(execute.call_args.args,(Choice.B,))
        self.assertFalse(execute.call_args.kwargs["transport"]())  # expired outside held lifetime

    def test_failure_after_choice_never_requests_a_fallback(self):
        result,_,_,execute=self.exercise(Choice.C,qualified=True,reset=Outcome.NOT_AVAILABLE)
        self.assertIs(result,Outcome.BLOCKED);execute.assert_called_once()

    def test_initial_transport_unavailable_can_offer_separate_program_only(self):
        @contextmanager
        def denied(*,service):
            raise ValueError("synthetic unverified transport")
            yield
        with patch('awqm.windows_uninstall_prompt._interactive_service_admin_token',return_value=True), \
             patch('awqm.windows_uninstall_transport.hold_native_uninstall_transport',side_effect=denied):
            self.assertIs(selector.run_held_service_uninstall_review(lambda _:self.fail('unexpected dialog')),
                          Outcome.NOT_AVAILABLE)

    def test_pending_uninstall_recovery_reaches_only_exact_mode_without_a_selector(self):
        from types import SimpleNamespace
        from awqm.service_reset_admission import Operation
        from awqm.data_reset import Mode
        for mode,expected in ((Mode.HISTORY,Choice.B),(Mode.FULL,Choice.C)):
            recovered=SimpleNamespace(operation=Operation.UNINSTALL,mode=mode,backup=False,allowed=("commit","rollback"))
            result,selected,available,execute=self.exercise(Choice.A,qualified=True,recovery=recovered)
            self.assertIs(result,Outcome.VERIFIED_COMPLETE)
            self.assertEqual(selected,[])
            available.assert_not_called()
            self.assertEqual(execute.call_args.args,(expected,))

    def test_pending_unqualified_or_registered_reset_blocks_program_removal(self):
        from types import SimpleNamespace
        from awqm.service_reset_admission import Operation
        from awqm.data_reset import Mode
        for qualified,operation in ((False,Operation.UNINSTALL),(True,Operation.RESET)):
            result,selected,available,execute=self.exercise(Choice.A,qualified=qualified,
                recovery=SimpleNamespace(operation=operation,mode=Mode.FULL,backup=False,allowed=("commit","rollback")))
            self.assertIs(result,Outcome.BLOCKED)
            self.assertEqual(selected,[])
            available.assert_not_called();execute.assert_not_called()

    def test_recovery_discovery_failure_never_allows_a_fallback(self):
        with patch('awqm.windows_uninstall_prompt._interactive_service_admin_token',return_value=True), \
             patch('awqm.windows_uninstall_transport.hold_native_uninstall_transport',side_effect=self.held), \
             patch('awqm.windows_service_reset_dialog._discover_recovery',side_effect=ValueError("corrupt marker")):
            self.assertIs(selector.run_held_service_uninstall_review(lambda _:self.fail("unexpected selector")),
                          Outcome.BLOCKED)

    def test_actual_child_hwnd_disables_only_exact_own_unavailable_radio_controls(self):
        import sys,os
        from types import SimpleNamespace
        from unittest.mock import Mock
        labels=("A exact","B exact","C exact")
        names={11:"A exact",21:"B exact (현재 사용할 수 없음)",31:"C exact (현재 사용할 수 없음)",41:"C exact"}
        states={handle:True for handle in names}
        foreign=41
        gui=SimpleNamespace(
            EnumChildWindows=lambda hwnd,visit,arg:[visit(handle,arg) for handle in names],
            GetClassName=lambda handle:"Button",GetWindowLong=lambda handle,index:9,
            GetWindowText=names.__getitem__,IsWindowEnabled=states.__getitem__,
            EnableWindow=Mock(side_effect=lambda handle,value:states.__setitem__(handle,value)))
        process=SimpleNamespace(GetWindowThreadProcessId=lambda handle:(1,os.getpid()+1 if handle==foreign else os.getpid()))
        with patch.dict(sys.modules,{"win32gui":gui,"win32process":process}):
            self.assertTrue(selector._apply_service_radio_availability(1,(Choice.A,),labels))
            self.assertEqual(states,{11:True,21:False,31:False,41:True})
            self.assertEqual([call.args for call in gui.EnableWindow.call_args_list],[(21,False),(31,False)])
            # A mismatched or duplicate own radio never certifies Continue.
            names[31]="C exact different"
            self.assertFalse(selector._apply_service_radio_availability(1,(Choice.A,),labels))
