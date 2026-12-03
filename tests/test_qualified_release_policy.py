from pathlib import Path
import re
import subprocess
import unittest


WORKFLOW = Path(__file__).resolve().parents[1] / ".github/workflows/qualified-release.yml"


class QualifiedReleasePolicyTests(unittest.TestCase):
    def test_release_workflow_allows_exact_branches_rc_tags_and_preserves_guards(self):
        text = WORKFLOW.read_text(encoding="utf-8")
        self.assertIn("refs/heads/feature/unified-launcher", text)
        self.assertIn("refs/heads/feature/awqm-tray-status", text)
        # Push trigger remains scoped only to feature/unified-launcher.
        self.assertIn("github.ref == 'refs/heads/feature/awqm-tray-status' && github.event_name == 'workflow_dispatch'", text)
        self.assertIn("--draft --prerelease --latest=false", text)
        self.assertIn("--draft=false --prerelease --latest=false", text)
        self.assertIn('.draft == false and .prerelease == true', text)
        self.assertIn('["windows","browser-ui","dependency-audit","service-lifecycle","installed-app","standard-user-launch"]', text)
        # Ensure no private email address is committed to the workflow.
        self.assertNotIn("@", text)

        match = re.search(r'\[\[ "\$RELEASE_REQUEST" =~ (\^.+?\$) \]\]', text)
        self.assertIsNotNone(match, "Release request regex not found")
        bash_regex = match.group(1)
        sha = "a" * 40
        valid = [
            (f"AWQM release request: v1.0.14 123456 {sha}", "v1.0.14", "1.0.14"),
            (f"AWQM release request: v1.0.14-rc.1 123456 {sha}", "v1.0.14-rc.1", "1.0.14"),
            (f"AWQM release request: v1.0.14-rc.12 987654321 {sha}", "v1.0.14-rc.12", "1.0.14"),
        ]
        invalid = [
            f"AWQM release request: v1.0.14-rc.0 123456 {sha}",
            f"AWQM release request: v1.0.14-beta.1 123456 {sha}",
            f"AWQM release request: 1.0.14-rc.1 123456 {sha}",
            f"AWQM release request: v1.0.14-rc.1 abc {sha}",
            "AWQM release request: v1.0.14-rc.1 123456 shortsha",
        ]
        if Path("/bin/bash").is_file():
            for sample, expected_tag, expected_base in valid:
                out = subprocess.check_output(
                    ["/bin/bash", "-c", f'REQ="$1"; [[ "$REQ" =~ {bash_regex} ]] && printf "%s|%s|%s|%s" "${{BASH_REMATCH[1]}}" "${{BASH_REMATCH[2]}}" "${{BASH_REMATCH[4]}}" "${{BASH_REMATCH[5]}}"', "_", sample],
                    text=True,
                )
                self.assertEqual(out, f"{expected_tag}|{expected_base}|{sample.split()[-2]}|{sha}")
            for sample in invalid:
                proc = subprocess.run(
                    ["/bin/bash", "-c", f'REQ="$1"; [[ "$REQ" =~ {bash_regex} ]]', "_", sample],
                    check=False,
                )
                self.assertNotEqual(proc.returncode, 0, f"Should reject: {sample}")


if __name__ == "__main__":
    unittest.main()
