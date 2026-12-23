import tempfile
import unittest
import sys
import hashlib
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from tools.installed_app_validation import verified_uninstaller


class ImmediatePriorUpgradeTests(unittest.TestCase):
    def test_v063_pinned_live_upgrade_preserves_required_receipt(self):
        from tools.installed_app_validation import verify_previous_rc_upgrade
        digest="aa723e027924192907fe374626fb7674a4b9acee7a24aef7a61f1c9cc2520d91"
        previous=SimpleNamespace(read_bytes=lambda:b"fixture")
        proof=object()
        with tempfile.TemporaryDirectory() as tmp, patch(
                "tools.installed_app_validation.hashlib.sha256",return_value=SimpleNamespace(
                    hexdigest=lambda:digest)), patch(
                "tools.installed_app_validation.validate",return_value=proof) as validate:
            root=Path(tmp)
            for version in ("1.0.62","1.0.63"):
                with self.assertRaisesRegex(RuntimeError,"must be newer"):
                    verify_previous_rc_upgrade(previous,root/"new.exe",root/"app.exe",root/"core.db",
                                               version,lambda _:None,root)
            validate.assert_not_called()
            self.assertIs(verify_previous_rc_upgrade(previous,root/"new.exe",root/"app.exe",root/"core.db",
                                                    "1.0.64",lambda _:None,root),proof)
            validate.assert_called_once()
            self.assertIs(validate.call_args.args[0],previous)
            self.assertTrue(callable(validate.call_args.kwargs["while_running"]))

    def test_v062_uses_live_path_only_when_candidate_is_newer(self):
        from tools.installed_app_validation import verify_previous_rc_upgrade

        expected_digest = "5ccd3688f575e797979d60a9578fcdb51789341134ffaaa0e9fb2938893721a5"
        previous = SimpleNamespace(read_bytes=lambda: b"dummy payload; only the digest lookup is mocked")
        proof = object()
        with tempfile.TemporaryDirectory() as tmp, patch(
                "tools.installed_app_validation.hashlib.sha256", return_value=SimpleNamespace(
                    hexdigest=lambda: expected_digest)), patch(
                "tools.installed_app_validation.validate", return_value=proof) as validate:
            root = Path(tmp)
            for version in ("1.0.61", "1.0.62"):
                with self.subTest(version=version), self.assertRaisesRegex(RuntimeError, "must be newer"):
                    verify_previous_rc_upgrade(previous, root / "new.exe", root / "app.exe", root / "core.db",
                                               version, lambda _: None, root)
            validate.assert_not_called()
            self.assertIs(verify_previous_rc_upgrade(previous, root / "new.exe", root / "app.exe",
                                                     root / "core.db", "1.0.63", lambda _: None, root), proof)
            validate.assert_called_once()
            self.assertIs(validate.call_args.args[0], previous)
            self.assertTrue(callable(validate.call_args.kwargs["while_running"]))


class InstalledLoopbackTests(unittest.TestCase):
    def test_supplemental_commands_are_exact_and_do_not_expand_probe_or_collect_once(self):
        from awqm.collector import UNSUPPORTED
        from awqm.field_validation import version_identity
        from tools import device_settings_validation as fixture
        version = fixture.supplemental_reply("show version", {})
        self.assertEqual(version_identity(version), ("CI-Loopback", "8.10.0.1"))
        self.assertEqual(fixture.supplemental_reply("show version", {"version_reply":"override"}), "override")
        for name in ("show user-table", "show user-table standby", "show ap standby",
                     "show ap uac-database", "show datapath utilization", "show lc-cluster group-membership",
                     "show lc-cluster load distribution ap", "show lc-cluster load distribution client"):
            self.assertRegex(fixture.supplemental_reply(name, {}), UNSUPPORTED)
            self.assertNotIn(name, fixture.DESKTOP_MONITOR_COMMANDS)
        self.assertNotIn("show version", fixture.READ_ONLY_COMMANDS)
        for name in ("show version extra", "show running-config", "show user-table | include foo",
                     "show ap debug client-table ap-name OTHER", "configure terminal", ""):
            with self.subTest(name=name), self.assertRaisesRegex(ValueError, "^Unexpected device command$"):
                fixture.supplemental_reply(name, {})

    def test_packaged_core_requires_memory_after_cpu_and_radio_and_one_heavy_read(self):
        from tools import device_settings_validation as fixture
        from tools.ssh_validation import USER

        first_round = [
            "show cpuload", "show ap radio-summary", "show memory",
            "show ap active details", "show ap database long",
        ]
        commands = ["show hostname", *first_round]
        session = SimpleNamespace(expected_probe=["show hostname"], commands=commands,
                                  attempts=[USER], shell_requests=1)
        with patch.object(fixture, "wait_for", side_effect=lambda _description, probe, **_kwargs: (
            result if (result := probe()) else self.fail("Unexpected wire command requirement")
        )):
            self.assertIs(fixture.collected([session], 0, "missing collection"), session)
        leaked = SimpleNamespace(expected_probe=session.expected_probe,
                                 commands=commands + ["show ap bss-table"])
        with self.assertRaisesRegex(RuntimeError, "staggered"):
            fixture.check_initial_core_wire(leaked)
        rows = [(name, "조회 성공") for name in fixture.READ_ONLY_COMMANDS]
        rows.append(("show memory", "조회 성공"))
        fixture.check_core_command_rows(rows)
        rows[-1] = ("show memory", "사용자 설정으로 미수집")
        with self.assertRaisesRegex(RuntimeError, "memory"):
            fixture.check_core_command_rows(rows)

    def test_default_supplemental_reads_keep_the_pinned_loopback_session(self):
        import paramiko
        from awqm.collector import PinnedSSH, UNSUPPORTED
        from awqm.field_validation import version_identity
        from awqm.ssh_shell import ShellSession
        from tools.device_settings_validation import controller, collected
        from tools.ssh_validation import PASSWORD, USER, known_file
        key = paramiko.RSAKey.generate(2048)
        with tempfile.TemporaryDirectory() as tmp, controller(
                "127.0.0.1", "allowed", key=key, port=0) as (sessions, _, state):
            port = state["port"]
            ssh = PinnedSSH("127.0.0.1", str(known_file(Path(tmp), port, key)), port=port)
            try:
                ssh.connect(USER, PASSWORD)
                shell = ShellSession(ssh)
                shell.open()
                self.assertEqual(shell.run("show hostname"), "hostname is fixture-1")
                for name in ("show cpuload", "show ap radio-summary", "show memory",
                             "show ap active details", "show ap database long"):
                    self.assertTrue(shell.run(name))
                self.assertEqual(version_identity(shell.run("show version")), ("CI-Loopback", "8.10.0.1"))
                for name in ("show lc-cluster group-membership", "show user-table", "show datapath utilization",
                             "show ap standby", "show ap uac-database", "show user-table standby"):
                    self.assertRegex(shell.run(name), UNSUPPORTED)
                self.assertIn("idle", shell.run("show cpuload"))
                self.assertEqual(len(sessions), 1)
                self.assertIs(collected(sessions, 0, "missing base collection"), sessions[0])
            finally:
                ssh.close()


@unittest.skipUnless(sys.platform == "win32", "Windows shortcut verifier")
class DesktopShortcutTests(unittest.TestCase):
    def test_shell_resolves_only_the_explicit_matching_ico(self):
        from concurrent.futures import ThreadPoolExecutor
        import pythoncom

        def check():
            # CoInitialize is per-thread; importing pywin32 is not evidence
            # that the shared unittest thread still owns an apartment.
            pythoncom.CoInitializeEx(pythoncom.COINIT_APARTMENTTHREADED)
            try:
                self._check_shell_shortcut(pythoncom)
            finally:
                pythoncom.CoUninitialize()

        with ThreadPoolExecutor(max_workers=1) as worker:
            worker.submit(check).result()

    def _check_shell_shortcut(self, pythoncom):
        import shutil
        from win32com.shell import shell
        from tools.installed_app_validation import verify_desktop_shortcut

        icon = Path(__file__).resolve().parents[1] / "awqm/assets/app.ico"
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "한글 📁"
            desktop = root / "redirected Desktop"
            desktop.mkdir(parents=True)
            app = root / "program" / "AWQM.exe"
            asset = app.parent / "_internal/awqm/assets/app.ico"
            asset.parent.mkdir(parents=True)
            app.touch()
            shutil.copyfile(icon, asset)
            link = desktop / "Aruba Wireless Quality Monitor.lnk"
            shell_link = pythoncom.CoCreateInstance(
                shell.CLSID_ShellLink, None, pythoncom.CLSCTX_INPROC_SERVER, shell.IID_IShellLink)
            shell_link.SetPath(str(app))
            shell_link.SetWorkingDirectory(str(app.parent))
            persist_file = None
            try:
                persist_file = shell_link.QueryInterface(pythoncom.IID_IPersistFile)
                persist_file.Save(str(link), 0)
                with self.assertRaisesRegex(RuntimeError, "icon location"):
                    verify_desktop_shortcut(desktop, app, icon)
                shell_link.SetIconLocation(str(asset), 1)
                persist_file.Save(str(link), 0)
                with self.assertRaisesRegex(RuntimeError, "icon location"):
                    verify_desktop_shortcut(desktop, app, icon)
                shell_link.SetIconLocation(str(asset), 0)
                persist_file.Save(str(link), 0)
                evidence = verify_desktop_shortcut(desktop, app, icon)
                self.assertEqual(evidence["icon_sha256"], hashlib.sha256(icon.read_bytes()).hexdigest())
                self.assertEqual(evidence["frame_sizes"], [16, 20, 24, 32, 48, 64, 128, 256])
                self.assertTrue(evidence["source_icon_verified"])
                shutil.copyfile(link, desktop / "Aruba Wireless Quality Monitor (2).lnk")
                with self.assertRaisesRegex(RuntimeError, "exactly one"):
                    verify_desktop_shortcut(desktop, app, icon)
            finally:
                # Release both native interfaces before unwinding the STA.
                persist_file = shell_link = None


class RegisteredUninstallerTests(unittest.TestCase):
    @unittest.skipUnless(sys.platform == "win32", "Windows 11 verifier")
    def test_v0507_digest_and_clean_profile_gates_precede_install(self):
        from tools import windows11_installer_validation as v
        self.assertEqual(v.V0507_SHA256, "9346451424593f500375c6639236c770b14c4bdf0f1b2771dd38426f4bae39fa")
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            candidate = root / "AWQM.exe"
            candidate.write_bytes(b"synthetic candidate")
            baseline = root / "baseline.exe"
            baseline.write_bytes(b"synthetic baseline")
            digest = hashlib.sha256(candidate.read_bytes()).hexdigest()
            with (patch.object(v.sys, "getwindowsversion", return_value=SimpleNamespace(product_type=1, build=22000)),
                  patch.object(v.ctypes.windll.shell32, "IsUserAnAdmin", return_value=0),
                  patch.object(v.shell, "SHGetFolderPath", return_value=str(root)),
                  patch.object(v, "registration", return_value={"existing": True}),
                  patch.object(v, "run_on_desktop") as runner):
                with self.assertRaisesRegex(ValueError, "baseline installer digest"):
                    v.verify(candidate, digest, root/"evidence", upgrade_from_v0507=baseline)
                with patch.object(v, "V0507_SHA256", hashlib.sha256(baseline.read_bytes()).hexdigest()):
                    with self.assertRaisesRegex(RuntimeError, "clean AWQM user profile"):
                        v.verify(candidate, digest, root/"evidence", upgrade_from_v0507=baseline)
                runner.assert_not_called()
                self.assertFalse((root/"evidence").exists())

    def test_numbered_uninstaller_requires_existing_file_in_expected_directory(self):
        with tempfile.TemporaryDirectory() as directory:
            local = Path(directory)
            app = local / "Programs" / "AWQM" / "AWQM.exe"
            app.parent.mkdir(parents=True)
            app.touch()
            target = local / "Programs" / "AWQM Setup" / "Uninstall"
            target.mkdir(parents=True)
            for name in ("unins000.exe", "unins001.exe", "unins999.exe"):
                entry = target / name
                entry.touch()
                self.assertEqual(verified_uninstaller(app.parent, entry, app, local), entry)
            bad_name = target / "other.exe"
            bad_name.touch()
            wrong_directory = local / "unins001.exe"
            wrong_directory.touch()
            for entry in (target / "unins002.exe", bad_name, wrong_directory, Path("unins001.exe")):
                with self.subTest(entry=entry), self.assertRaises(RuntimeError):
                    verified_uninstaller(app.parent, entry, app, local)
            with self.assertRaises(RuntimeError):
                verified_uninstaller(target, target / "unins001.exe", app, local)
