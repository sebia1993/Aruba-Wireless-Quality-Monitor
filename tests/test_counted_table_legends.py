"""Field-style note blocks inside one counted response, using the documented fixtures."""
from dataclasses import replace
from pathlib import Path
import re
import unittest
from unittest.mock import Mock, patch

from awqm.aos8 import ParseError, active_details, inventory, associations
from awqm.client import bss_table
from awqm.cli_tables import BSS_TABLE_POLICY
from awqm.cli_observation import LocalTable
from awqm.cli_response import synthetic_context, offline_context

FIXTURES = Path(__file__).parent / "fixtures" / "aruba_cli"
CASES = (
    ("show ap active details", active_details, "active_6ghz_sparse_01", "Active AP Table", "Num APs:", 2),
    ("show ap database long", inventory, "db_long_normal_01", "AP Database", "Total APs:", 3),
    ("show ap association", associations, "assoc_normal_01", "Association Table", "Num Clients:", 2),
    ("show ap bss-table", bss_table, "bss_89_810_01", "Aruba AP BSS Table", "Num APs:", 2),
)


def fixture_parts(case):
    _, _, name, title, total, row_count = case
    lines = (FIXTURES / (name + ".txt")).read_text(encoding="utf-8").splitlines()
    title_at = lines.index(title)
    footer_at = next(i for i, line in enumerate(lines) if line.startswith(total))
    first_row = title_at + 4
    return (lines[:title_at], lines[title_at:first_row], lines[first_row:first_row + row_count],
            lines[first_row + row_count:footer_at], lines[footer_at:])


def resized_reply(case):
    pre, header, rows, legends, footer = fixture_parts(case)
    second_column = list(re.finditer(r"-+", header[-1]))[1].start()
    # Make the second block both indented and wider after its first column.
    second = ["  " + line[:second_column] + "      " + line[second_column:]
              for line in (*header[2:], *rows[1:])]
    before = "\n".join((*pre, *header, rows[0])) + "\n"
    return before, (legends or pre), second, footer


class CountedTableLegendTests(unittest.TestCase):
    def test_resized_blocks_match_full_fixture_records_and_use_each_own_ruler(self):
        for case in CASES:
            command, parser, filename, _, _, count = case
            expected = parser((FIXTURES / (filename + ".txt")).read_text(encoding="utf-8"),
                              context=synthetic_context(command))
            before, notes, second, footer = resized_reply(case)
            response = before + "\n".join((*notes, *second, *footer))
            for paged in (False, True):
                with self.subTest(command=command, paged=paged):
                    ctx = synthetic_context(command, pager_break_offsets=(len(before),) if paged else ())
                    ctx.local_table = LocalTable(Mock(spec=["on_discard"]))
                    self.assertEqual(parser(response, context=ctx), expected)
                    diag = ctx.diagnostics
                    self.assertTrue(diag.batch_complete)
                    self.assertEqual((diag.received_row_count, diag.parsed_record_count, diag.declared_row_count),
                                     (count, count, count))
                    self.assertEqual((diag.repeated_headers_accepted, diag.page_transition_count), (1, int(paged)))
                    self.assertEqual([(b["kind"], len(b["rows"])) for b in ctx.local_table.view()["blocks"]],
                                     [("selected", 1), ("repeated", count - 1)])

    def test_short_commands_use_their_own_schema_for_resized_blocks(self):
        for case, base, detail_column in ((CASES[0], "show ap active", "Cluster Role"),
                                          (CASES[1], "show ap database", "Wired MAC Address")):
            command, parser, _, _, _, count = case
            before, notes, second, footer = resized_reply(case)
            replacement = "Extra".ljust(len(detail_column))
            before = before.replace(detail_column, replacement, 1)
            second[0] = second[0].replace(detail_column, replacement, 1)
            reply = before + "\n".join((*notes, *second, *footer))
            with self.subTest(command=base):
                ctx = synthetic_context(base)
                self.assertEqual(len(parser(reply, context=ctx)), count)
                self.assertEqual(ctx.diagnostics.repeated_headers_accepted, 1)
                self.assertTrue(ctx.diagnostics.batch_complete)
            with self.subTest(command=command), self.assertRaises(ParseError) as error:
                parser(reply, context=synthetic_context(command))
            self.assertEqual(error.exception.code, "TABLE_HEADER_UNRECOGNIZED")

    def test_resized_blocks_require_a_single_matching_primary_count_and_attribution(self):
        for case in CASES:
            command, parser, _, _, primary, count = case
            before, notes, second, footer = resized_reply(case)
            payload = before + "\n".join((*notes, *second)) + "\n"
            for ending, code in (([primary + str(count + 1)], "TABLE_ROW_COUNT_MISMATCH"),
                                 ([], "AMBIGUOUS_TABLE_BLOCKS"),
                                 ([footer[0], footer[0]], "TABLE_FOOTER_AMBIGUOUS")):
                with self.subTest(command=command, code=code):
                    ctx = synthetic_context(command)
                    with self.assertRaises(ParseError) as error:
                        parser(payload + "\n".join(ending), context=ctx)
                    self.assertEqual(error.exception.code, code)
                    self.assertFalse(ctx.diagnostics.batch_complete)
                    self.assertEqual(ctx.diagnostics.repeated_headers_accepted, 0)
            for ctx in (offline_context(command), synthetic_context(command, prompt_status="lost"),
                        synthetic_context(command, echo_status="mismatch")):
                with self.subTest(command=command, evidence=ctx.evidence), self.assertRaises(ParseError):
                    parser(payload + "\n".join(footer), context=ctx)

    def test_full_documented_notes_and_known_prefixes_keep_both_data_blocks(self):
        for case in CASES:
            command, parser, _, _, _, count = case
            pre, header, rows, legends, footer = fixture_parts(case)
            variants = [[], legends]
            if pre:
                variants.extend((pre, pre[:1]))
            if command in ("show ap active details", "show ap database long"):
                variants += [[legends[0]], ["Flags", legends[0].split(":", 1)[1], legends[1]]]
            if command == "show ap bss-table":
                variants += [[legends[0]], footer[2:]]
            for notes in variants:
                with self.subTest(command=command, notes=notes[:1]):
                    ctx = synthetic_context(command)
                    ctx.local_table = LocalTable(Mock(spec=["on_discard"]))
                    original = "\n".join(pre + header + rows + legends + footer)
                    response = "\n".join(pre + header + rows[:1] + notes + header[2:] + rows[1:] + legends + footer)
                    expected = parser(original, context=synthetic_context(command))
                    self.assertEqual(parser(response, context=ctx), expected)
                    self.assertEqual((ctx.diagnostics.raw_row_count, ctx.diagnostics.declared_row_count), (count, count))
                    self.assertEqual((ctx.diagnostics.page_transition_count, ctx.diagnostics.repeated_headers_accepted), (0, 1))
                    self.assertEqual([(b["kind"], len(b["rows"])) for b in ctx.local_table.view()["blocks"]],
                                     [("selected", 1), ("repeated", count - 1)])

    def test_notes_do_not_bridge_unknown_text_finished_or_different_outputs(self):
        for case in CASES:
            command, parser, _, _, total, _ = case
            pre, header, rows, legends, footer = fixture_parts(case)
            notes = legends or pre
            opening = pre + header + rows[:1]
            body = header[2:] + rows[1:] + legends
            variants = {
                "foreign": opening + notes + ["(fixture) #show ap active"] + body + footer,
                "unknown": opening + notes + ["Unknown field: unrecognized text"] + body + footer,
                "short total": opening + notes + body + [total + "1"],
                "no total": opening + notes + body,
                "completed": opening + [total + "1"] + notes + body + footer,
                "changed columns": opening + notes + [header[2], "  " + header[3]] + rows[1:] + footer,
            }
            for kind, data in variants.items():
                with self.subTest(command=command, invalid=kind):
                    with self.assertRaises(ParseError):
                        parser("\n".join(data), context=synthetic_context(command))
            with self.subTest(command=command, invalid="copied transcript"):
                with self.assertRaises(ParseError):
                    parser("\n".join(opening + notes + body + footer), context=offline_context(command))

    def test_secondary_totals_do_not_reopen_a_completed_association_or_bss_table(self):
        for case in CASES[2:]:
            command, parser, _, _, total, _ = case
            pre, header, rows, legends, footer = fixture_parts(case)
            completed = pre + header + rows[:1] + legends + [total + "1"] + footer[1:]
            more = pre + header + rows[1:] + legends + [total + "1"]
            with self.subTest(command=command), self.assertRaises(ParseError):
                parser("\n".join(completed + more), context=synthetic_context(command))

    def test_bss_legend_lookahead_visits_each_note_once_on_fallback(self):
        command, parser, _, _, _, count = CASES[-1]
        pre, header, rows, legends, footer = fixture_parts(CASES[-1])
        for prefix, body, expected in (
                (pre * 4 + ["Unsupported preamble"], rows + legends, "UNEXPECTED_TRAILING_DATA"),
                (pre, rows + legends * 4, None)):
            with self.subTest(expected=expected):
                visited = []

                def measure(lines, index):
                    end = BSS_TABLE_POLICY.header_note_end(lines, index)
                    visited.extend(range(index, end))
                    return end

                policy = replace(BSS_TABLE_POLICY, header_note_end=measure)
                response = "\n".join(prefix + header + body + footer)
                with patch("awqm.client.BSS_TABLE_POLICY", policy):
                    if expected:
                        with self.assertRaises(ParseError) as error:
                            parser(response, context=synthetic_context(command))
                        self.assertEqual(error.exception.code, expected)
                    else:
                        self.assertEqual(len(parser(response, context=synthetic_context(command))), count)
                self.assertTrue(visited)
                self.assertEqual(len(visited), len(set(visited)))

    def test_flags_requires_definitions_from_the_heading_or_following_line(self):
        for case in CASES[:2]:
            command, parser, _, _, _, _ = case
            pre, header, rows, legends, footer = fixture_parts(case)
            for notes in (["Flags:"], ["Flags: arbitrary note"], ["Flags", "no field=value definitions here"],
                          ["Flags: A = Active", "not an assignment"]):
                with self.subTest(command=command, notes=notes):
                    with self.assertRaises(ParseError):
                        parser("\n".join(pre + header + rows[:1] + notes + header[2:] + rows[1:] + legends + footer),
                               context=synthetic_context(command))
