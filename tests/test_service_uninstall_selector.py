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

    def exercise(self,choice,*,qualified=False,preview=None,reset=Outcome.VERIFIED_COMPLETE):
        with patch('awqm.windows_uninstall_prompt._interactive_service_admin_token',return_value=True), \
             patch('awqm.windows_uninstall_transport.hold_native_uninstall_transport',side_effect=self.held), \
             patch.object(backend,'SERVICE_EXECUTION_QUALIFIED',qualified), \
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
