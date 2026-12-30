"""Source contracts for the installer. Interactive checks run in Windows CI."""
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import MagicMock, patch

from tools import hosted_desktop_transition as transition

ROOT = Path(__file__).resolve().parents[1]


class DesktopInstallTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.setup = (ROOT / "tools/windows-installer.iss").read_text(encoding="utf-8-sig")
        cls.launcher = (ROOT / "tools/download-launcher.cs").read_text(encoding="utf-8")
        cls.build = (ROOT / "tools/build-installer.ps1").read_text(encoding="utf-8")
        cls.workflow = (ROOT / ".github/workflows/windows-build.yml").read_text(encoding="utf-8")

    def test_blocked_update_explains_how_to_exit_from_the_tray(self):
        for source in (self.setup, self.launcher):
            self.assertIn("작업 표시줄 시계 옆 AWQM 아이콘을 오른쪽 클릭하고 ‘AWQM 종료’를 선택한 뒤 설치 파일을 다시 실행하세요.", source)

    def test_only_personal_installer_has_no_service_payload(self):
        self.assertIn("PrivilegesRequired=lowest", self.setup)
        self.assertNotIn("PrivilegesRequiredOverridesAllowed", self.setup)
        self.assertIn(r"DefaultDirName={autopf}\AWQM", self.setup)
        self.assertIn(r"ExpandConstant('{userpf}\AWQM')", self.setup)
        for name in ("StageUpgrade", "ServiceArchive", "ServiceManifest", "Packages\\", "Candidates\\"):
            self.assertNotIn(name, self.setup + self.build)
        self.assertNotIn("LaunchMachine", self.launcher)
        self.assertNotIn("SelectExisting", self.launcher)
        self.assertNotIn("Compress-Archive -Path dist", self.workflow)

    def test_stopped_service_blocks_both_normal_and_silent_paths_without_scm_mutation(self):
        for code in (self.setup, self.launcher):
            self.assertIn(r"SYSTEM\CurrentControlSet\Services\AWQM", code)
            self.assertNotIn("sc.exe", code)
        entry = self.launcher.split("private static int Main", 1)[1]
        self.assertLess(entry.index("IsServiceRegistered()"), entry.index("RunSetup("))
        self.assertLess(entry.index("IsServiceRegistered()"), entry.index("LaunchInstalled("))
        self.assertIn('"/ALLUSERS"', entry)
        self.assertNotIn("DashboardUrl", self.launcher)

    def test_interactive_personal_removal_requires_verified_outcome_before_files(self):
        selector = self.setup.split("procedure CurUninstallStepChanged", 1)[1]
        for expected in (
            "CurUninstallStep = usUninstall", "(not UninstallSilent)",
            "'--internal-uninstall-review'", "SW_SHOWNORMAL, ewWaitUntilTerminated, ReviewCode",
            "(ReviewCode <> 0) and (ReviewCode <> 10)", "Abort;",
        ):
            self.assertIn(expected, selector)
        self.assertEqual(selector.count("Exec("), 1)
        self.assertLess(selector.index("Abort;"), selector.index("usPostUninstall"))
        self.assertNotIn("--internal-service-uninstall-review", self.setup)
        self.assertNotIn("--internal-uninstall-attestation", self.setup)

    def test_transition_job_uses_same_install_artifact_and_no_retry_override(self):
        job = self.workflow.split("\n  service-lifecycle:\n")[1].split("\n  dependency-audit:\n")[0]
        for expected in ("needs: windows", "runs-on: windows-latest", "AWQM-unified-installer",
                         "tools.hosted_desktop_transition", "desktop-transition.json"):
            self.assertIn(expected, job)
        for retired in ("awqm-scm", "steps.candidate.outputs", "tools.hosted_scm_validation",
                        "tools.hosted_admin_inno_validation"):
            self.assertNotIn(retired, self.workflow)
        self.assertIn("-PreviousVersion '1.0.70'", self.workflow)
        self.assertIn("standard-user-v070-upgrade.json", self.workflow)
        self.assertIn("-PreviousVersion '1.0.74'", self.workflow)
        self.assertIn("8b8f967a81a36c160591c0813dcd1f2580290f015ba1c8236faf11a3752704ba", self.workflow)
        self.assertEqual(self.workflow.count("standard-user-v074-upgrade.json"), 3)
        self.assertIn("-PreviousVersion '1.0.75'", self.workflow)
        self.assertIn("a0036bab50a3d2e982cf6e2bf3aeed2234169763b188b763a6aae495cc422d75", self.workflow)
        self.assertEqual(self.workflow.count("standard-user-v075-upgrade.json"), 3)
        self.assertIn("-PreviousVersion '1.0.76'", self.workflow)
        self.assertIn("59eeb76a24ec57d1fda4f75c8b1feee7adc7dda1efdbd72d8a1a1f27c1f7315e", self.workflow)
        self.assertEqual(self.workflow.count("standard-user-v076-upgrade.json"), 3)

    def test_fixture_does_not_run_outside_disposable_job(self):
        for changes in ({"GITHUB_JOB": "windows"}, {"RUNNER_ENVIRONMENT": "self-hosted"},
                        {"GITHUB_ACTIONS": "false"}):
            env = {"GITHUB_ACTIONS": "true", "RUNNER_ENVIRONMENT": "github-hosted",
                   "GITHUB_JOB": "service-lifecycle"} | changes
            with self.subTest(changes=changes), patch.dict(os.environ, env, clear=True), \
                    patch.object(transition.sys, "platform", "win32"), \
                    patch.object(transition, "run") as run, self.assertRaises(RuntimeError):
                transition.verify(Path("unused"))
            run.assert_not_called()

    def test_transition_fixture_refuses_existing_policy_or_registration_before_any_write(self):
        with TemporaryDirectory() as tmp:
            source = Path(tmp)
            env = {name: str(source / name)
                   for name in ("LOCALAPPDATA", "ProgramFiles", "ProgramData", "SystemRoot")}
            for existing in (r"SOFTWARE\Policies\AWQM", r"SYSTEM\CurrentControlSet\Services\AWQM"):
                def read_key(root, path):
                    if path != existing:
                        raise FileNotFoundError
                    return MagicMock()

                registry = MagicMock()
                registry.OpenKey.side_effect = read_key
                with (self.subTest(existing=existing), patch.dict(os.environ, env),
                      patch.dict("sys.modules", {"winreg": registry}),
                      patch.object(transition, "require_hosted"),
                      patch.object(transition, "run") as run,
                      self.assertRaisesRegex(RuntimeError, "Existing AWQM policy or registration")):
                    transition.verify(source / "AWQM.exe")
                run.assert_not_called()
                registry.CreateKeyEx.assert_not_called()
                registry.DeleteKey.assert_not_called()
                self.assertEqual(list(source.iterdir()), [])
