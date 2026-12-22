from pathlib import Path
from unittest import TestCase
from unittest.mock import Mock, patch

from awqm.data_reset_fence import RecoveryRequired
from awqm.windows_uninstall_prompt import Choice, Outcome, confirm_and_run


class UninstallPromptTests(TestCase):
    def setUp(self):
        self.review = Mock(file_count=2, mixed_database_count=1, reclaim_bytes=123,
                           unclassified_count=3, retain=("retained",), root=Path("/synthetic"))
        self.session = Mock()
        self.session.preview.return_value = self.review
        self.context = self.enterContext(patch("awqm.windows_uninstall_prompt._interactive_standard_token",
                                               return_value=True))
        self.modal = self.enterContext(patch("awqm.windows_uninstall_prompt._ask", return_value=True))
        self.runner = self.enterContext(patch("awqm.windows_uninstall_prompt.WindowsUninstallReset",
                                              return_value=self.session))

    def test_exact_explicit_result_releases_removal_only_after_completed_backend(self):
        self.session.execute.return_value = "completed"
        self.assertIs(confirm_and_run(Choice.B), Outcome.VERIFIED_COMPLETE)
        self.session.execute.assert_called_once_with(self.review, choice=Choice.B, approved=True)
        title, text = self.modal.call_args.args
        self.assertIn("수집 이력 삭제", title)
        self.assertIn(str(self.review.root), text)
        self.assertIn("크기를 포함하지", text)

    def test_close_no_esc_returns_without_execution(self):
        for rejected in (False, None, 1):
            self.modal.return_value = rejected
            self.assertIs(confirm_and_run(Choice.C), Outcome.CANCELLED)
        self.session.execute.assert_not_called()
        self.assertEqual(self.session.cancel.call_count, 3)

    def test_a_and_noninteractive_or_elevated_cannot_enter_native_backend(self):
        self.assertIs(confirm_and_run(Choice.A), Outcome.NOT_AVAILABLE)
        self.context.return_value = False
        self.assertIs(confirm_and_run(Choice.C), Outcome.NOT_AVAILABLE)
        self.runner.assert_not_called()
        self.modal.assert_not_called()

    def test_incomplete_and_recovery_never_become_program_removal_permission(self):
        self.session.execute.return_value = "unconfirmed"
        self.assertIs(confirm_and_run(Choice.C), Outcome.BLOCKED)
        self.session.execute.side_effect = RecoveryRequired()
        self.assertIs(confirm_and_run(Choice.C), Outcome.BLOCKED)
