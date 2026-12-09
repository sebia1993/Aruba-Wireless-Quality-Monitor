"""Phase 2 verification using invented, documentation-shaped tables only."""
from pathlib import Path
import unittest
from unittest.mock import patch

from awqm.aos8 import ParseError, inventory, radio_summary
from awqm.association_history import user_table
from awqm.cli_response import synthetic_context
from awqm.cli_table_engines import TextFSMEngine, table_shadow
from awqm.client import bss_table
from test_association_history import table as synthetic_users

FIXTURES = Path(__file__).parent / "fixtures" / "aruba_cli"
CASES = (
    ("show ap radio-summary", radio_summary, "radio_doc_01.txt", 3),
    ("show ap bss-table", bss_table, "bss_89_810_01.txt", 2),
    ("show ap database long", inventory, "db_long_normal_01.txt", 3),
)


class CliTableShadowTests(unittest.TestCase):
    def test_all_requested_command_profiles_compare_without_retaining_values(self):
        expected = {command: parser((FIXTURES / fixture).read_text(encoding="utf-8"),
                                    context=synthetic_context(command))
                    for command, parser, fixture, _ in CASES}
        with table_shadow() as observations:
            for command, parser, fixture, count in CASES:
                with self.subTest(command=command):
                    raw = (FIXTURES / fixture).read_text(encoding="utf-8")
                    self.assertEqual(parser(raw, context=synthetic_context(command)),
                                     expected[command])
                    self.assertEqual(observations[-1].matched, count)
                    self.assertEqual(observations[-1].mismatched, 0)
                    self.assertEqual(observations[-1].not_comparable, 0)
            users = user_table(synthetic_users())
            self.assertEqual(len(users), 1)
            self.assertEqual(observations[-1].command, "show user-table")
            self.assertEqual(observations[-1].matched, 1)
        self.assertNotIn("fictional", repr(observations))
        self.assertNotIn("192.0.2.", repr(observations))

    def test_genuine_shadow_difference_cannot_become_observations(self):
        command, parser, fixture, _ = CASES[0]
        raw = (FIXTURES / fixture).read_text(encoding="utf-8")
        real_reader = TextFSMEngine.read
        def altered(engine, layout, line):
            result = real_reader(engine, layout, line)
            return ("mismatched-value", *result[1:]) if result else result
        ctx = synthetic_context(command)
        with table_shadow() as observations, patch.object(TextFSMEngine, "read", altered):
            with self.assertRaises(ParseError) as caught:
                parser(raw, context=ctx)
        self.assertEqual(caught.exception.code, "TABLE_SHADOW_MISMATCH")
        self.assertFalse(ctx.diagnostics.batch_complete)
        self.assertEqual(observations[-1].mismatched, 3)
        self.assertEqual(len(parser(raw, context=synthetic_context(command))), 3)

    def test_600_row_count_and_mismatch_gate(self):
        command, parser, fixture, _ = CASES[0]
        lines = (FIXTURES / fixture).read_text(encoding="utf-8").splitlines()
        raw = "\n".join([*lines[:4], *([lines[4]] * 600), "Total Radios:600"])
        with table_shadow() as observations:
            self.assertEqual(len(parser(raw, context=synthetic_context(command))), 600)
            self.assertEqual(observations[-1].matched, 600)
            with self.assertRaises(ParseError) as caught:
                parser(raw.replace("Total Radios:600", "Total Radios:601"),
                       context=synthetic_context(command))
        self.assertEqual(caught.exception.code, "TABLE_ROW_COUNT_MISMATCH")
        with self.assertRaises(ParseError) as users:
            user_table(synthetic_users().replace("User Entries: 1/1", "User Entries: 2"))
        self.assertEqual(users.exception.code, "TABLE_ROW_COUNT_MISMATCH")

    def test_non_ascii_correction_is_not_claimed_as_shadow_agreement(self):
        command, parser, fixture, _ = CASES[0]
        raw = (FIXTURES / fixture).read_text(encoding="utf-8").replace("LAB-AP-01", "한-AP-01 ", 1)
        with table_shadow() as observations:
            self.assertEqual(len(parser(raw, context=synthetic_context(command))), 3)
        self.assertEqual(observations[-1].not_comparable, 1)


if __name__ == "__main__":
    unittest.main()
