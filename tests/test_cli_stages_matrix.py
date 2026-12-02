"""Exercise each versioned table family through both Windows CLI validation modes."""
import json
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import unittest

from test_cli_schema_stages import cases
from test_table_v2_client_neighbors import fixed_table


KINDS = {
    "show ap radio-summary": "radio", "show ap database": "inventory",
    "show ap active": "active", "show ap bss-table": "bss", "show ap association": "association",
    "show ap debug client-table": "client", "show ap arm neighbors": "neighbors",
}
LAUNCHER = Path(__file__).resolve().parents[1] / "launcher.py"


def stream_block(title, sample, footer, *, overflow=0):
    # The ASCII fixture token and its replacement both occupy seven display
    # cells. Keep the generated column widths while sending actual Hangul.
    if overflow:
        sample = {**sample, "IP Address": sample["IP Address"] + "  "}
    lines = fixed_table(title, list(sample), [sample]).splitlines()
    if overflow:
        # The AP consumes one or two display cells of the next nominal field.
        # Take padding from the IP field so later columns stay in position.
        starts = [match.start() for match in re.finditer("-+", lines[3])]
        old = lines[4]
        ip = old[starts[1]:starts[2]].strip()
        pair = "DUMMYAP".ljust(starts[1] + overflow, "X") + " " + ip
        lines[4] = pair.ljust(starts[2]) + old[starts[2]:]
    for i in (2, 3, 4):
        # A tab-indented command table with a CUF in a true padding region.
        lines[i] = "\t" + lines[i].replace("  ", "\x1b[2C", 1).replace("DUMMYAP", "실험#>A")
    lines.insert(4, "\x1b[7m-- More --\x1b[0m")
    return "\n".join([*lines, footer.format(1)])


class CLIStagesMatrix(unittest.TestCase):
    def test_all_versioned_profiles_report_clean_and_dropped_rows(self):
        with tempfile.TemporaryDirectory() as folder:
            capture = Path(folder, "private-customer-fixture.txt")
            for modern in (False, True):
                seen = set()
                for command, _, title, source, invalid_key, invalid_value, _, footer in cases(modern):
                    kind = KINDS[command]
                    seen.add(kind)
                    clean = dict(source)
                    for key in source:
                        if key.lower() in ("essid", "ess"):
                            clean[key] = "DUMMYAP  Guest"
                        elif key.lower() in ("name", "ap name", "group"):
                            clean[key] = "DUMMYAP"
                    if kind == "inventory" and modern:
                        clean["Location"] = "DUMMYAP Annex"
                    if kind == "radio":
                        clean["Clients"] = "N/A"
                    bad = {**clean, invalid_key: invalid_value}
                    # Distinct observations exercise numeric validation independently
                    # of the detail parsers' duplicate station/neighbor checks.
                    if kind in ("client", "neighbors"):
                        bad["BSSID"] = "02:00:00:00:09:98"
                    overflow = (2 if modern else 1) if kind == "radio" else 0
                    block = stream_block(title, clean, footer, overflow=overflow)
                    damaged = stream_block(title, bad, footer)
                    echo = command + (" ap-name DUMMYAP" if kind in ("client", "neighbors") else "")
                    transcript = ("(private-console) # " + echo + "\n" + block + "\n\n" + damaged
                                  + "\n(private-console) #").replace("\n", "\r\n")
                    capture.write_bytes(transcript.encode("utf-8"))
                    for flags in ((), ("--structure-only",)):
                        with self.subTest(kind=kind, version="8.10" if modern else "8.8", flags=flags):
                            run = subprocess.run([sys.executable, str(LAUNCHER), "--validate-cli",
                                                  kind, str(capture), *flags],
                                                 capture_output=True, encoding="utf-8", timeout=20)
                            for private in ("실험", "private-console", "private-customer", "private-invalid",
                                            "DUMMYAP", "192.0.2.", "02:00:00:", "Synthetic  Guest"):
                                self.assertNotIn(private, run.stdout + run.stderr)
                            result = json.loads(run.stdout)
                            self.assertEqual(run.returncode, 0, result.get("reason_code"))
                            self.assertEqual((result["status"], result["count"]), ("parsed", 1))
                            self.assertNotIn("rows", result)
                            meta = result["structure"]
                            self.assertEqual(meta["raw_bytes"], capture.stat().st_size)
                            self.assertTrue(meta["has_non_ascii_or_tab"])
                            self.assertGreaterEqual(meta["non_ascii_line_count"], 1)
                            self.assertEqual(meta["tab_line_count"], 6)
                            self.assertEqual(meta["cursor_ansi_count"], 6)
                            self.assertEqual(meta["pager_count"], 2)
                            self.assertGreater(meta["ansi_count"], meta["cursor_ansi_count"])
                            one, two = meta["stage1"], meta["stage2"]
                            self.assertEqual((one["dash_block_count"], one["raw_row_count"]), (2, 2))
                            self.assertEqual(one["missing_columns"], [])
                            self.assertEqual(meta["dash_starts"][0], 8)
                            self.assertEqual(len(meta["first_row"]), meta["segment_count"])
                            if kind == "radio":
                                self.assertGreaterEqual(one["boundary_collision_count"], 1)
                                self.assertEqual(meta["first_row"][0]["length"], len("실험#>A") + 2 + overflow)
                            self.assertEqual(two["status"], "partial")
                            self.assertEqual((two["parsed_record_count"], two["dropped_row_count"]), (1, 1))
                            expected = "REQUIRED_FIELD_EMPTY" if invalid_value == "" else "INVALID_NUMERIC_CAST"
                            self.assertEqual(two["drop_reasons"], {expected: 1})
                self.assertEqual(seen, set(KINDS.values()))
