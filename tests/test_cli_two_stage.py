import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from awqm.cli_response import ParseDiagnostics, sanitize_diagnostics


class TwoStageDiagnosticTests(unittest.TestCase):
    def test_cached_diagnostics_keep_only_known_columns_and_failure_categories(self):
        diag = ParseDiagnostics(command_key="show ap radio-summary", structure={})
        diag.dash_block_count = 2
        diag.raw_row_count = 3
        diag.parsed_record_count = 2
        diag.dropped_row_count = 1
        diag.drop_reasons = {"INVALID_NUMERIC_CAST": 1}
        safe = diag.to_dict()
        self.assertEqual(sanitize_diagnostics(safe), safe)
        first = safe["structure"]["stage1"]
        first["missing_columns"] = ["Band", "private-device"]
        safe["structure"]["stage2"]["drop_reasons"]["private-device"] = 19
        safe["command_key"] = "show ap debug client-table ap-name private-device"
        safe["parser_contract"] = "private-device"
        safe["structure"]["block_layouts"] = [{"columns": ["Band", "private-device"],
                                              "dash_starts": [0, 16], "segment_count": 2}]
        self.assertNotIn("private-device", json.dumps(sanitize_diagnostics(safe)))
        clean = sanitize_diagnostics(safe)["structure"]
        self.assertNotIn("private-device", json.dumps(clean))
        self.assertEqual(clean["stage1"]["missing_columns"], ["Band"])
        self.assertEqual(clean["stage2"]["drop_reasons"], {"INVALID_NUMERIC_CAST": 1})
        self.assertEqual(clean["stage2"]["status"], "partial")

    def test_distinct_sections_are_not_combined_into_public_diagnostics(self):
        from awqm.cli_response import ParseContext, legacy_reply
        from awqm.cli_tables import TablePolicy, TableScanError, parse_cli_table

        command = "show ap database"
        text = ("AP Database\nName     Status\n----     ------\nTotal APs:0\n"
                "AP Database\nStatus   Name\n------   ----\nDown     private-device\nTotal APs:1")
        ctx = ParseContext.from_reply(legacy_reply(command, text))
        with self.assertRaises(TableScanError) as error:
            parse_cli_table(text, title="AP Database", required=("name", "status"),
                            footer=r"Total APs:\s*(\d+)", policy=TablePolicy("test", command), context=ctx)
        self.assertEqual(error.exception.code, "AMBIGUOUS_TABLE_BLOCKS")
        structure = ctx.diagnostics.to_dict()["structure"]
        self.assertNotIn("first_row", structure)
        self.assertNotIn("private-device", json.dumps(structure))

    def probe(self, path, *flags):
        process = subprocess.run([sys.executable, "launcher.py", "--validate-cli", "radio", str(path), *flags],
                                 capture_output=True, encoding="utf-8")
        self.assertNotIn("LAB-", process.stdout + process.stderr)
        self.assertNotIn("192.0.2.", process.stdout + process.stderr)
        return process.returncode, json.loads(process.stdout)

    def test_sources_and_cast_counts_are_distinct_in_both_cli_modes(self):
        raw = (Path(__file__).parent / "fixtures/aruba_cli/radio_doc_01.txt").read_text(encoding="utf-8")
        rows = [line for line in raw.splitlines() if line.startswith("LAB-")]
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory, "capture.txt")
            for bad_count in (0, 1, 3):
                sample = raw
                for row in rows[:bad_count]:
                    sample = sample.replace(row, row.replace("-9", "xx", 1))
                path.write_bytes(sample.encode("utf-8"))
                for flags in ((), ("--structure-only",)):
                    code, report = self.probe(path, *flags)
                    self.assertEqual(code, 2 if bad_count else 0)
                    meta = report["structure"]
                    self.assertEqual(meta["raw_bytes"], path.stat().st_size)
                    self.assertEqual(meta["stage1"]["raw_row_count"], 3)
                    self.assertEqual(meta["stage1"]["dash_block_count"], 1)
                    self.assertEqual(meta["stage2"]["parsed_record_count"], 3 - bad_count)
                    self.assertEqual(meta["stage2"]["dropped_row_count"], bad_count)
                    if bad_count:
                        self.assertEqual(meta["stage2"]["drop_reasons"], {"INVALID_NUMERIC_CAST": bad_count})
                    if bad_count == 3:
                        self.assertEqual(report["reason_code"], "SCHEMA_VALIDATION_FAILED")

    def test_truncated_capture_distinguished_from_file_without_footer(self):
        raw = (Path(__file__).parent / "fixtures/aruba_cli/radio_doc_01.txt").read_text(encoding="utf-8")
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory, "capture.txt")
            path.write_text(raw.partition("Total Radios:")[0] + "(private-device) #\n", encoding="utf-8")
            code, report = self.probe(path, "--structure-only")
            self.assertEqual((code, report["reason_code"]), (2, "PROMPT_TRUNCATION_SUSPECTED"))
