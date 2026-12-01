import tempfile
import unittest
import sys
import hashlib
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from tools.installed_app_validation import verified_uninstaller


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
