from pathlib import Path
from unittest import TestCase
from unittest.mock import Mock, patch

from awqm.data_reset_fence import RecoveryRequired
from awqm.windows_uninstall_prompt import Choice, Outcome, confirm_and_run


class UninstallPromptTests(TestCase):
    def setUp(self):
        self.review = Mock(file_count=2, mixed_database_count=1, reclaim_bytes=123,
                           unclassified_count=3, retain=("retained",), root=Path("/synthetic"))
        self.live=True
        self.session = Mock()
        self.session.preview.return_value = self.review
        self.context = self.enterContext(patch("awqm.windows_uninstall_prompt._interactive_standard_token",
                                               return_value=True))
        self.modal = self.enterContext(patch("awqm.windows_uninstall_prompt._ask", return_value=True))
        self.runner = self.enterContext(patch("awqm.windows_uninstall_prompt.WindowsUninstallReset",
                                              return_value=self.session))

    def test_without_held_native_transport_no_data_prompt_or_engine_is_admitted(self):
        self.session.execute.return_value="completed"
        self.assertIs(confirm_and_run(Choice.B),Outcome.NOT_AVAILABLE)
        self.runner.assert_not_called()
        self.modal.assert_not_called()

    def test_exact_explicit_result_releases_removal_only_after_completed_backend(self):
        self.session.execute.return_value = "completed"
        self.assertIs(confirm_and_run(Choice.B,transport=lambda:self.live), Outcome.VERIFIED_COMPLETE)
        self.session.execute.assert_called_once_with(self.review, choice=Choice.B, approved=True)
        title, text = self.modal.call_args.args
        self.assertIn("수집 이력 삭제", title)
        self.assertIn(str(self.review.root), text)
        self.assertIn("위 용량에 포함되지 않습니다", text)

    def test_close_no_esc_returns_without_execution(self):
        for rejected in (False, None, 1):
            self.modal.return_value = rejected
            self.assertIs(confirm_and_run(Choice.C,transport=lambda:self.live), Outcome.CANCELLED)
        self.session.execute.assert_not_called()
        self.assertEqual(self.session.cancel.call_count, 3)
        title, text = self.modal.call_args.args
        self.assertIn("현재 사용자의 앱 내부 데이터 삭제", title)
        self.assertIn("내부 백업을 삭제합니다. 되돌릴 수 없습니다.", text)

    def test_a_and_noninteractive_or_elevated_cannot_enter_native_backend(self):
        self.assertIs(confirm_and_run(Choice.A), Outcome.NOT_AVAILABLE)
        self.context.return_value = False
        self.assertIs(confirm_and_run(Choice.C,transport=lambda:self.live), Outcome.NOT_AVAILABLE)
        self.runner.assert_not_called()
        self.modal.assert_not_called()

    def test_transport_lost_while_user_considers_preview_never_executes(self):
        def approve(*_):
            self.live=False
            return True
        self.modal.side_effect=approve
        self.assertIs(confirm_and_run(Choice.B,transport=lambda:self.live),Outcome.BLOCKED)
        self.session.execute.assert_not_called()
        self.session.cancel.assert_called_once()

    def test_incomplete_and_recovery_never_become_program_removal_permission(self):
        self.session.execute.return_value = "unconfirmed"
        self.assertIs(confirm_and_run(Choice.C,transport=lambda:self.live), Outcome.BLOCKED)
        self.session.execute.side_effect = RecoveryRequired()
        self.assertIs(confirm_and_run(Choice.C,transport=lambda:self.live), Outcome.BLOCKED)


    def test_single_review_holder_keeps_choice_and_final_consent_bound(self):
        from contextlib import contextmanager
        from awqm.windows_uninstall_prompt import run_held_uninstall_review
        held=[False]
        @contextmanager
        def holder():
            held[0]=True
            try:yield lambda:held[0]
            finally:held[0]=False
        def select():
            self.assertTrue(held[0])
            return Choice.C
        def execute(*args,**kwargs):
            self.assertTrue(held[0])
            return "completed"
        self.session.execute.side_effect=execute
        with patch("awqm.windows_uninstall_transport.hold_verified_uninstall_review",holder):
            self.assertIs(run_held_uninstall_review(select),Outcome.VERIFIED_COMPLETE)
        self.assertFalse(held[0])
        self.session.execute.assert_called_once()

    def test_select_cancel_and_program_only_never_enter_data_backend(self):
        from contextlib import contextmanager
        from awqm.windows_uninstall_prompt import run_held_uninstall_review
        @contextmanager
        def holder():
            yield lambda:True
        with patch("awqm.windows_uninstall_transport.hold_verified_uninstall_review",holder):
            for answer in (None,"program_and_data",False):
                self.assertIs(run_held_uninstall_review(lambda:answer),Outcome.CANCELLED)
            self.assertIs(run_held_uninstall_review(lambda:Choice.A),Outcome.PROGRAM_ONLY)
        self.runner.assert_not_called()
        self.modal.assert_not_called()

    def test_preview_rejection_is_a_distinct_fail_closed_support_result(self):
        self.session.preview.side_effect=RecoveryRequired()
        self.assertIs(confirm_and_run(Choice.B,transport=lambda:self.live),Outcome.REVIEW_REJECTED)
        self.modal.assert_not_called()
        self.session.execute.assert_not_called()
        self.session.cancel.assert_called_once()
