import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from awqm.cli_response import ParseContext, legacy_reply, sanitize_diagnostics
from tools.fixtures.fixture_session import fixtures


class StructuralDiagnosticsTests(unittest.TestCase):
    def run_probe(self, text, *flags, kind="radio"):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory, "private-device.log")
            path.write_bytes(text.encode("utf-8"))
            run = subprocess.run([sys.executable, "launcher.py", "--validate-cli", kind,
                                  str(path), *flags], capture_output=True, encoding="utf-8")
        for secret in ("private-device", "private-field", "private-ap", "192.0.2."):
            self.assertNotIn(secret, run.stdout + run.stderr)
        return run.returncode, json.loads(run.stdout)

    def test_both_modes_include_same_safe_layout(self):
        raw = fixtures(1)[1]["show ap radio-summary"]
        wrapped = "(private-device) #show ap radio-summary\r\n\x1b[31m" + raw + "\x1b[0m\r\n(private-device) #"
        for flags in ((), ("--structure-only",)):
            status, result = self.run_probe(wrapped, *flags)
            self.assertEqual(status, 0)
            structure = result["structure"]
            self.assertEqual(structure["ansi_count"], 2)
            self.assertGreater(structure["raw_line_count"], structure["clean_line_count"])
            self.assertEqual(structure["columns"][0].casefold(), "name")
            self.assertIn("NF/U/I", structure["header_line"])
            self.assertEqual(structure["dash_starts"][0], 0)
            self.assertEqual(structure["segment_count"], len(structure["columns"]))
            self.assertEqual(structure["parsed_rows"], result["count"])
            self.assertEqual(len(structure["first_row"]), len(structure["columns"]))
            self.assertGreater(structure["first_row"][0]["length"], 0)
            self.assertNotIn("rows", result)

    def test_malformed_header_and_missing_separator(self):
        raw = "APs Radios information\nName          private-field\n----          -------------\nprivate-ap    private-field\nTotal Radios:1"
        for data, reason in ((raw, "HEADER_MISMATCH"),
                             (raw.replace("----          -------------", ""), "NO_DASH_LINE_FOUND")):
            for flags in ((), ("--structure-only",)):
                status, result = self.run_probe(data, *flags)
                self.assertEqual(status, 2)
                self.assertEqual(result["reason_code"], reason)
        ctx = ParseContext.from_reply(legacy_reply("show ap radio-summary", raw))
        result = ctx.diagnostics.to_dict()["structure"]
        result["columns"] = ["private-field"]
        result["first_row"] = [{"length": 12, "pattern": "private-field", "raw": "private-ap"}]
        public = json.dumps(sanitize_diagnostics(ctx.diagnostics.to_dict() | {"structure": result}))
        self.assertNotIn("private-", public)

    def test_explicit_structure_cannot_emit_detail_or_cpu_value(self):
        status, report = self.run_probe("user 10%, system 10%, idle 80%", "--structure-only", kind="cpu")
        self.assertEqual(status, 0)
        self.assertNotIn("cpu_percent", report)

    def test_layout_tracks_parser_through_title_spacing_and_blank_before_data(self):
        lines = fixtures(1)[1]["show ap radio-summary"].splitlines()
        lines[0] = lines[0].replace(" ", "  ")
        lines.insert(4, "")
        status, report = self.run_probe("\n".join(lines), "--structure-only")
        self.assertEqual(status, 0)
        self.assertEqual(report["structure"]["segment_count"], 11)
        self.assertEqual(len(report["structure"]["first_row"]), 11)

    def test_empty_and_wrapped_rows_have_distinct_diagnostics(self):
        raw = fixtures(1)[1]["show ap radio-summary"]
        head, underline, headers, dashes, first, *_ = raw.splitlines()
        prefix = "\n".join((head, underline, headers, dashes))
        status, missing = self.run_probe(prefix + "\nTotal Radios:1", "--structure-only")
        self.assertEqual((status, missing["reason_code"]), (2, "ZERO_DATA_ROWS"))
        status, empty = self.run_probe(prefix + "\nTotal Radios:0", "--structure-only")
        self.assertEqual((status, empty["count"], empty["structure"]["first_row"]), (0, 0, []))
        continuation = " " * 12 + "private-ap"
        status, wrapped = self.run_probe("\n".join((prefix, first, continuation, "Total Radios:1")))
        self.assertEqual((status, wrapped["reason_code"]), (2, "LINE_WRAP_SUSPECTED"))
