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
            "function InitializeUninstall: Boolean;",1)
        cls.entry=remaining.split("procedure CurUninstallStepChanged",1)[0]

    def test_interactive_cancel_and_unsupported_modes_fail_closed(self):
        for expected in (
            "Result := False", "ModeA.Checked := True", "ModeB.Enabled := False",
            "ModeC.Enabled := False", "CancelButton.ModalResult := mrCancel",
            "CancelButton.Cancel := True", "CancelButton.Default := True",
            "Choice.ActiveControl := CancelButton",
            "(Choice.ShowModal = mrOk) and ModeA.Checked and not ModeB.Checked and not ModeC.Checked",
        ):
            self.assertIn(expected,self.dialog)
        # The only newly permitted process launch is a fixed, read-only,
        # current-user attestation that waits for a bounded exit status.
        # No data deletion, path/choice parameter, shell, or extra Exec is
        # admitted; B/C and the existing silent path remain fail-closed.
        probe = (
            "if not IsAdminInstallMode then begin\n"
            "    if not Exec(ExpandConstant('{app}\\AWQM.exe'), '--internal-uninstall-attestation',\n"
            "        ExpandConstant('{app}'), SW_HIDE, ewWaitUntilTerminated, AttestationCode) then\n"
            "      AttestationCode := 28;\n"
            "    if (AttestationCode <> 0) and ((AttestationCode < 21) or (AttestationCode > 42) or ((AttestationCode > 28) and (AttestationCode < 31))) then\n"
            "      AttestationCode := 28;\n"
            "  end;"
        )
        self.assertEqual(self.dialog.count(probe), 1)
        self.assertLess(self.dialog.index(probe), self.dialog.index("Choice := CreateCustomForm("))
        self.assertNotRegex(self.dialog.replace(probe, "", 1),
                            r"(?i)\b(exec|shellexec|deletefile|deltree|regdeletevalue)\s*\(")

    def test_silent_path_retains_service_guard_without_dialog_or_data_reset(self):
        self.assertIn("RegKeyExists(HKLM, 'SYSTEM\\CurrentControlSet\\Services\\AWQM')",self.entry)
        self.assertLess(self.entry.index("Exit;"),self.entry.index("Result := ConfirmProgramOnlyUninstall;"))
        self.assertIn("if not UninstallSilent then\n    Result := ConfirmProgramOnlyUninstall;",self.entry)
        self.assertNotRegex(self.entry,r"(?i)\b(exec|shellexec|deletefile|deltree|regdeletevalue)\s*\(")
