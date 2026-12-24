import io
import os
from contextlib import redirect_stderr
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from awqm import manager, windows_security


@unittest.skipUnless(sys.platform == "win32", "Windows manager")
class InstallLayoutTests(unittest.TestCase):
    def test_manager_reports_native_error_number_without_account_or_exception_text(self):
        import pywintypes
        console = io.StringIO()
        failure = pywintypes.error(1332, "LookupAccountName", "private account detail")
        with patch.object(sys, "argv", ["AWQM_Manager.exe", "status"]), \
             patch.object(manager, "control", side_effect=failure), \
             redirect_stderr(console), self.assertRaises(SystemExit) as result:
            manager.main()
        self.assertEqual(result.exception.code, 2)
        self.assertIn("Windows error 1332", console.getvalue())
        self.assertNotIn("private account detail", console.getvalue())

    def test_program_tree_checked_before_password_prompt_or_registration(self):
        with tempfile.TemporaryDirectory() as directory:
            program = Path(directory) / "AWQM"
            runtime = program / "_internal"
            runtime.mkdir(parents=True)
            library = runtime / "example.dll"
            library.touch()
            (program / "AWQM.exe").touch()
            (program / "VERSION.txt").write_text("0.45.0", encoding="utf-8")

            def inspect(path):
                if path.samefile(library):
                    raise ValueError("unprotected fixture library")

            with (patch.dict(os.environ, {"ProgramFiles": directory}),
                  patch.object(sys, "frozen", True, create=True),
                  patch.object(sys, "executable", str(program / "AWQM.exe")),
                  patch("awqm.windows_update.require_admin"),
                  patch.object(manager, "account_sid"), patch.object(manager, "check_layout"),
                  patch.object(windows_security, "check_program_acl", side_effect=inspect),
                  patch.object(manager, "prompt", side_effect=AssertionError("unexpected password prompt"))):
                with self.assertRaisesRegex(ValueError, "unprotected fixture library"):
                    manager.install(SimpleNamespace(account="fixture"))


class UninstallEntrySourceTests(unittest.TestCase):
    """Source contract only; interactive Inno execution is a separate check."""

    @classmethod
    def setUpClass(cls):
        src=Path(__file__).resolve().parents[1]/"tools/windows-installer.iss"
        code=src.read_text(encoding="utf-8-sig")
        cls.dialog,remaining=code.split("function ConfirmProgramOnlyUninstall: Boolean;",1)[1].split(
            "function ServiceRegistrationAbsent: Boolean;",1)
        cls.entry,cls.pre_remove=remaining.split("procedure CurUninstallStepChanged",1)

    def test_interactive_cancel_and_unsupported_modes_fail_closed(self):
        for expected in (
            "Result := False", "ModeA.Checked := True", "ModeB.Enabled := False",
            "ModeC.Enabled := False", "CancelButton.ModalResult := mrCancel",
            "CancelButton.Cancel := True", "CancelButton.Default := True",
            "Choice.ActiveControl := CancelButton",
            "(Choice.ShowModal = mrOk) and ModeA.Checked and not ModeB.Checked and not ModeC.Checked",
        ):
            self.assertIn(expected,self.dialog)
        # The administrator-only fallback never launches a data worker.
        self.assertNotRegex(self.dialog,r"(?i)\b(exec|shellexec|deletefile|deltree|regdeletevalue)\s*\(")

    def test_exact_pre_uninstall_native_selector_and_fail_closed_outcomes(self):
        for expected in (
            "CurUninstallStep = usUninstall", "(not UninstallSilent)",
            "'--internal-uninstall-review'", "'--internal-service-uninstall-review'",
            "SW_SHOWNORMAL, ewWaitUntilTerminated, ReviewCode",
            "IsAdminInstallMode and (ReviewCode = 13)", "ServiceRegistrationAbsent and ConfirmProgramOnlyUninstall",
            "(ReviewCode <> 0) and (ReviewCode <> 10)", "Abort;",
        ):
            self.assertIn(expected,self.pre_remove)
        self.assertEqual(self.pre_remove.count("Exec("),1)
        self.assertLess(self.pre_remove.index("Abort;"),self.pre_remove.index("usPostUninstall"))
        self.assertNotIn("--internal-uninstall-attestation",self.pre_remove)

    def test_silent_path_retains_service_guard_without_dialog_or_data_reset(self):
        self.assertIn("RegKeyExists(HKLM, 'SYSTEM\\CurrentControlSet\\Services\\AWQM')",self.entry)
        self.assertIn("ExpandConstant('{sys}\\sc.exe')",self.entry)
        self.assertIn("'query \"AWQM\"'",self.entry)
        self.assertIn("ScmCode = 1060",self.entry)
        self.assertNotIn("ConfirmProgramOnlyUninstall",self.entry)
        self.assertEqual(self.entry.count("Exec("),1)
        self.assertNotRegex(self.entry,r"(?i)\b(shellexec|deletefile|deltree|regdeletevalue)\s*\(")


    def test_pending_service_recovery_preserves_program_on_fallback_and_silent(self):
        self.assertIn("function ServiceRecoveryMarkerPresent: Boolean;",self.entry)
        self.assertIn(r"{commonappdata}\AWQM\.awqm-reset-pending.json",self.entry)
        self.assertIn("UninstallSilent and ServiceRecoveryMarkerPresent",self.pre_remove)
        self.assertIn("not ServiceRecoveryMarkerPresent",self.pre_remove)
        self.assertIn("if IsAdminInstallMode and ServiceRecoveryMarkerPresent then Abort;",self.pre_remove)
