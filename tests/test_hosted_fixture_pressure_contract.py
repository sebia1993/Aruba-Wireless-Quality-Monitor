"""Static contract for diagnostic-only Windows fixture telemetry."""
from pathlib import Path
import unittest


class FixturePressureContract(unittest.TestCase):
    def test_only_exact_fixture_sid_queried_and_no_new_mutating_command(self):
        source = (Path(__file__).resolve().parents[1] /
                  "tools/hosted_standard_user_validation.ps1").read_text()
        function = source.split("function Write-FixturePressure",1)[1].split("# Only the user",1)[0]
        self.assertIn('Win32_UserProfile -Filter "SID=\'$FixtureSid\'"', function)
        self.assertIn("$profiles[0].SID -ceq $FixtureSid",function)
        self.assertIn("$profiles.Count -eq 1",function)
        for forbidden in ("Remove-", "Set-", "LocalPath", ".Exception", "Username"):
            self.assertNotIn(forbidden,function)
        self.assertIn("free_mib",function)
        self.assertIn("total_mib",function)
        self.assertEqual(source.count("Write-FixturePressure -Stage"),3)
        self.assertLess(source.index("-Stage before_fixture -"),source.index("$user = New-LocalUser"))
        self.assertLess(source.index("-Stage before_fixture_cleanup -"),source.index("Remove-LocalUser"))
        self.assertGreater(source.index("-Stage after_fixture_cleanup -"),source.index("Remove-LocalUser"))

    def test_profile_cleanup_is_exact_native_and_fail_closed(self):
        source = (Path(__file__).resolve().parents[1] /
                  "tools/hosted_standard_user_validation.ps1").read_text()
        function = source.split("function Remove-ExactFixtureProfile",1)[1].split("# Start-Process",1)[0]
        for clause in ("$account.SID.Value -cne $FixtureSid", "$account.Name -cne $FixtureName",
                       "$account.Description -cne", "$canonical -ine $ExpectedProfile",
                       "$profiles[0].Loaded", "$profiles[0].Special", "ReparsePoint",
                       "Win32_UserProfile -Filter",
                       "Remove-CimInstance -InputObject $profiles[0] -ErrorAction Stop"):
            self.assertIn(clause, function)
        self.assertNotIn("Remove-Item",function)
        self.assertEqual(function.count("Remove-CimInstance"),1)
        self.assertLess(source.index("if (Test-Path -LiteralPath $expectedProfile)"),
                        source.index("$user = New-LocalUser"))
        self.assertLess(source.index("[AwqmCiLogon]::Run"),source.index("Remove-ExactFixtureProfile -FixtureName"))
        self.assertIn("qualification not accepted",source)

    def test_native_ancestor_guard_resolves_every_provider_item_without_relaxing_reparse(self):
        source = (Path(__file__).resolve().parents[1] /
                  "tools/hosted_standard_user_validation.ps1").read_text()
        loop = source.split("while ($ancestorPath)",1)[1].split("$deadline =",1)[0]
        self.assertIn("Get-Item -LiteralPath $ancestorPath -Force -ErrorAction Stop",loop)
        self.assertIn("$ancestor -isnot [IO.DirectoryInfo]",loop)
        self.assertIn("[IO.FileAttributes]::Directory",loop)
        self.assertIn("[IO.FileAttributes]::ReparsePoint",loop)
        self.assertIn("$ancestor.Parent.FullName",loop)
        self.assertIn("[IO.Path]::GetFullPath($ancestor.FullName) -ine [IO.Path]::GetFullPath($ancestorPath)",loop)
        self.assertNotIn("PSIsContainer",loop)
