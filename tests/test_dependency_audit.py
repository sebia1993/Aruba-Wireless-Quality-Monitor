from pathlib import Path
import unittest
from tools.check_dependency_audit import evaluate

class DependencyAuditTests(unittest.TestCase):
    def test_refactor_runtime_dependencies_are_exact(self):
        root = Path(__file__).resolve().parents[1]
        pins = (root / "requirements.txt").read_text(encoding="utf-8").splitlines()
        for name in ("waitress", "textfsm", "pyte", "wcwidth"):
            with self.subTest(name=name):
                matching = [line for line in pins if line.startswith(name)]
                self.assertEqual(len(matching), 1)
                self.assertRegex(matching[0], rf"^{name}==[0-9]+(?:[.][0-9]+)+$")
        build = (root / "requirements-build.txt").read_text(encoding="utf-8")
        self.assertRegex(build, r"(?m)^pyinstaller==[0-9]+(?:[.][0-9]+)+$")

    def test_exact_inventory(self):
        report={"dependencies":[{"name":"example_pkg","version":"1.0","vulns":[]},{"name":"another","version":"2.1","vulns":[]}]}
        freeze="Example-Pkg==1.0\nanother==2.1\n"
        self.assertEqual(evaluate(freeze,report,0)["result"],"pass")
        self.assertEqual(evaluate(freeze,report,1)["result"],"blocked")
        self.assertIn("missing_packages",evaluate(freeze,{"dependencies":report["dependencies"][:1]},0)["issues"])
        report["dependencies"][1]["version"]="2.0"
        self.assertIn("version_mismatch",evaluate(freeze,report,0)["issues"])
    def test_skipped_and_advisory_not_success(self):
        self.assertIn("skipped_packages",evaluate("foo==1",{"dependencies":[{"name":"foo","skip_reason":"not found"}]},0)["issues"])
        self.assertIn("known_vulnerabilities",evaluate("foo==1",{"dependencies":[{"name":"foo","version":"1","vulns":[{"id":"GHSA-fixture","fix_versions":["2"]}]}]},1)["issues"])
    def test_unpinned_duplicate_empty(self):
        for freeze in ("foo>=1","foo==1\nfoo==2",""):
            with self.assertRaises(ValueError):evaluate(freeze,{"dependencies":[]},0)
        with self.assertRaises(ValueError):evaluate("foo==1",{"dependencies":[{"name":"foo","version":"1","vulns":[]},{"name":"foo","version":"1","vulns":[]}]},0)
