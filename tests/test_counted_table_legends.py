"""Field-style note blocks inside one counted response, using the documented fixtures."""
from dataclasses import replace
from pathlib import Path
import unittest
from unittest.mock import Mock, patch

from awqm.aos8 import ParseError, active_details, inventory, associations
from awqm.client import bss_table
from awqm.cli_tables import BSS_TABLE_POLICY
from awqm.cli_observation import LocalTable
from awqm.cli_response import ParseContext, synthetic_context, offline_context
from awqm.ssh_shell import ShellSession
from test_cli_response import InteractiveChannel
from test_scheduler import Clock, Transport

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


class CountedTableLegendTests(unittest.TestCase):
    def test_pager_confirmed_empty_groups_cannot_prove_a_resized_join(self):
        command, parse, _, _, total, _ = CASES[1]
        pre, header, rows, _, _ = fixture_parts(CASES[1])
        for widths, populated, allowed in (
                ((0, 2, 2), (True, False, True), False),
                ((0, 0, 2), (False, True, True), False),
                ((0, 2, 2), (True, True, False), False),
                ((0, 0, 0), (True, False, True), True),
                ((0, 2, 2), (True, True, True), True)):
            with self.subTest(widths=widths, populated=populated):
                pages = []
                for width, has_row in zip(widths, populated):
                    lines = [*header[2:], *([rows[0]] if has_row else [])]
                    pages.append("\n".join(" " * width + line for line in lines) + "\n")
                pages[0] = "\n".join([*pre, *header[:2], pages[0]])
                offsets = (len(pages[0]), len(pages[0]) + len(pages[1]))
                response = "".join(pages) + total + str(sum(populated))
                ctx = synthetic_context(command, pager_break_offsets=offsets)
                if allowed:
                    self.assertEqual(len(parse(response, context=ctx)), sum(populated))
                else:
                    with self.assertRaises(ParseError) as raised:
                        parse(response, context=ctx)
                    self.assertEqual(raised.exception.code, "AMBIGUOUS_TABLE_BLOCKS")
                self.assertEqual(ctx.diagnostics.batch_complete, allowed)

    def test_resized_repeats_use_the_local_ruler_and_one_closing_total(self):
        for case, count in zip(CASES, (64, 32, 32, 32)):
            command, parse, _, _, total, _ = case
            pre, header, rows, legends, _ = fixture_parts(case)
            first_rows = [rows[0]] * count
            # Both the starting indent and the width of the first column change.
            second_column = header[3].index("-", header[3].index(" "))
            resized = ["  " + line[:second_column] + "   " + line[second_column:]
                       for line in [*header[2:], rows[-1]]]
            opening = [*pre, *header, *first_rows, *(legends or pre)]
            closing = total + str(count + 1)
            ctx = synthetic_context(command)
            ctx.local_table = LocalTable(Mock(spec=["on_discard"]))
            with self.subTest(command=command):
                result = parse("\n".join([*opening, *resized, *legends, closing]), context=ctx)
                expected = parse("\n".join([*pre, *header, *first_rows, rows[-1], closing]),
                                 context=synthetic_context(command))
                self.assertEqual(result, expected)
                self.assertEqual((ctx.diagnostics.raw_row_count, ctx.diagnostics.declared_row_count),
                                 (count + 1, count + 1))
                self.assertTrue(ctx.diagnostics.batch_complete)
                self.assertEqual(ctx.diagnostics.repeated_headers_accepted, 1)
                self.assertEqual([(b["kind"], len(b["rows"])) for b in ctx.local_table.view()["blocks"]],
                                 [("selected", count), ("repeated", 1)])
            for footers, reason in (([], "AMBIGUOUS_TABLE_BLOCKS"),
                                    ([total + str(count)], "TABLE_ROW_COUNT_MISMATCH"),
                                    ([closing, closing], "TABLE_FOOTER_AMBIGUOUS")):
                ctx = synthetic_context(command)
                with self.subTest(command=command, footers=footers), self.assertRaises(ParseError) as raised:
                    parse("\n".join([*opening, *resized, *legends, *footers]), context=ctx)
                self.assertEqual(raised.exception.code, reason)
                self.assertFalse(ctx.diagnostics.batch_complete)
                self.assertEqual(ctx.diagnostics.repeated_headers_accepted, 0)

    def test_clipped_active_ap_display_still_uses_the_full_ssh_reply_for_the_count(self):
        command, parse, _, _, total, _ = CASES[0]
        pre, header, rows, legends, _ = fixture_parts(CASES[0])
        groups = [*pre, *header, *([rows[0]] * 64), *legends,
                  *["  " + line for line in header[2:]], *(["  " + rows[0]] * 656), *legends]
        closing = total + "720"
        raw = "\r\n".join([command, *groups, closing, "(demo)>"]).encode()
        channel = InteractiveChannel([b"(demo)>"], {command + "\n": [raw]})
        clock = Clock()
        session = ShellSession(Transport(channel), clock.now, clock.sleep)
        self.addCleanup(session.close)
        session.open()
        receiver = Mock()
        reply = session.run_response(command, capture=receiver)
        stored = receiver.receive.call_args.kwargs
        self.assertEqual((stored["status"], stored["prompt_seen"], stored["page_transitions"]),
                         ("capture_limit", True, 0))
        self.assertNotIn(closing.encode(), stored["raw"])
        self.assertNotIn(closing, stored["normalized"])
        self.assertTrue(reply.text.endswith(closing))
        ctx = ParseContext.from_reply(reply)
        self.assertEqual(len(parse(reply.text, context=ctx)), 720)
        self.assertTrue(ctx.diagnostics.batch_complete)
        self.assertEqual((ctx.diagnostics.received_row_count, ctx.diagnostics.declared_row_count), (720, 720))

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
