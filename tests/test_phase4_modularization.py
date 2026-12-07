"""Regression tests for Phase 4 structural decomposition and frontend asset contracts."""

from pathlib import Path
import re
import unittest

from awqm import (
    cause_attestation,
    cause_candidates,
    cause_inputs,
    cause_provider,
    cause_rules,
    cli_response,
    cli_table_blocks,
    cli_table_columns,
    cli_table_policies,
    cli_tables,
    desktop_web,
    operations_shell,
)
from tools import windows_runtime


ROOT = Path(__file__).resolve().parents[1]
STATIC = ROOT / "awqm" / "static"


class Phase4ModularizationTests(unittest.TestCase):
    def test_cli_tables_stage_modules_and_reexports(self):
        self.assertIs(cli_tables.ArubaTableParser, cli_table_columns.ArubaTableParser)
        self.assertIs(cli_tables._POLICIES, cli_table_policies._POLICIES)
        self.assertIs(cli_tables.TablePolicy, cli_table_policies.TablePolicy)
        self.assertIs(cli_tables.TableParseResult, cli_table_policies.TableParseResult)
        self.assertIs(cli_tables.TableScanError, cli_table_policies.TableScanError)
        self.assertIs(cli_tables.normalize_table_lines, cli_table_blocks.normalize_table_lines)
        self.assertIs(cli_tables.discover_titled_blocks, cli_table_blocks.discover_titled_blocks)
        self.assertIs(cli_tables.finalize_table_result, cli_table_blocks.finalize_table_result)

        code_re = re.compile(r'code="([A-Z0-9_]+)"|reason_code="([A-Z0-9_]+)"')
        for rel in (
            "awqm/cli_tables.py",
            "awqm/cli_table_blocks.py",
            "awqm/cli_table_columns.py",
            "awqm/cli_table_policies.py",
        ):
            src = (ROOT / rel).read_text(encoding="utf-8")
            for match in code_re.finditer(src):
                code = match.group(1) or match.group(2)
                self.assertIn(code, cli_response.PARSE_REASON_LABELS, f"unregistered code {code} in {rel}")

    def test_cause_candidates_submodules_and_reexports(self):
        self.assertIs(cause_candidates.CAUSE_LABELS, cause_rules.CAUSE_LABELS)
        self.assertIs(cause_candidates.evaluate_rf01, cause_rules.evaluate_rf01)
        self.assertIs(cause_candidates.evaluate_rf02, cause_rules.evaluate_rf02)
        self.assertIs(cause_candidates.evaluate_rf07, cause_rules.evaluate_rf07)
        self.assertIs(cause_candidates.evaluate_rf08, cause_rules.evaluate_rf08)
        self.assertIs(cause_candidates.evaluate_ap01, cause_rules.evaluate_ap01)
        self.assertIs(cause_candidates.evaluate_ap02, cause_rules.evaluate_ap02)
        self.assertIs(cause_candidates.combine_candidates, cause_rules.combine_candidates)
        self.assertIs(cause_candidates.normalize_collection_inputs, cause_inputs.normalize_collection_inputs)
        self.assertIs(cause_candidates.CauseInputApproval, cause_attestation.CauseInputApproval)
        self.assertIs(cause_candidates.load_cause_input_approvals, cause_attestation.load_cause_input_approvals)
        self.assertIs(cause_candidates.ServiceCauseInputAdapter, cause_attestation.ServiceCauseInputAdapter)
        self.assertIs(cause_candidates.AttestedCauseInputProvider, cause_provider.AttestedCauseInputProvider)

    def test_diagnostic_js_split_registered_across_desktop_service_and_windows_runtime(self):
        extracted = ("diagnostic-dom.js", "diagnostic-charts.js", "diagnostic-panels.js")
        diag_web_src = (ROOT / "awqm" / "diagnostic_web.py").read_text(encoding="utf-8")
        for name in extracted:
            self.assertTrue((STATIC / name).is_file(), f"missing static file {name}")
            self.assertIn(name, windows_runtime.WEB_ASSETS)
            self.assertIn("/" + name, desktop_web._ROUTES)
            self.assertIn("/" + name, diag_web_src)

        for desktop in (False, True):
            html = operations_shell.operations_shell(desktop=desktop, role="admin", csrf="tok").decode("utf-8")
            positions = [html.index(f'<script src="/{name}" defer></script>') for name in extracted]
            main_pos = html.index('<script src="/diagnostic.js"')
            self.assertEqual(positions, sorted(positions))
            self.assertLess(positions[-1], main_pos)

    def test_frontend_no_innerhtml_and_no_external_cdn(self):
        url_re = re.compile(r"https?://[^\s'\"`<>]+", re.IGNORECASE)
        forbidden_dom = ("innerHTML", "outerHTML", "insertAdjacentHTML", "document.write(")
        for path in sorted(STATIC.iterdir()):
            if not path.is_file() or path.suffix not in {".js", ".html", ".css"}:
                continue
            text = path.read_text(encoding="utf-8")
            for token in forbidden_dom:
                self.assertNotIn(token, text, f"forbidden DOM sink {token} in {path.name}")
            for match in url_re.finditer(text):
                self.assertEqual(
                    match.group(0),
                    "http://www.w3.org/2000/svg",
                    f"unexpected external URL {match.group(0)} in {path.name}",
                )

    def test_diagnostic_js_preserves_regression_slice_boundaries(self):
        src = (STATIC / "diagnostic.js").read_text(encoding="utf-8")
        self.assertLess(src.index("const radioPolicyLabels="), src.index("function clientButton("))
        self.assertLess(src.index("const interestTargets=new Map()"), src.index("function searchGroup("))
        self.assertIn("window.AwqmDiagnosticDom", src)
        self.assertIn("window.AwqmDiagnosticCharts", src)
        self.assertIn("window.AwqmDiagnosticPanels", src)


if __name__ == "__main__":
    unittest.main()
