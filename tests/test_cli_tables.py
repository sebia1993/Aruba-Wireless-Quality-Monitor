"""State-based table structure parser and repeated-header policy tests (T3)."""
import json
import unittest
from pathlib import Path

from awqm.aos8 import ParseError, table as legacy_table
from awqm.aos8 import active_details, associations, inventory, radio_summary
from awqm.client import bss_table
from awqm.cli_response import (
    CliReply,
    ParseContext,
    ReceiveEvidence,
    offline_context,
    synthetic_context,
)
from awqm.cli_tables import (
    ACTIVE_DETAILS_POLICY,
    ASSOCIATION_POLICY,
    BSS_TABLE_POLICY,
    DATABASE_LONG_POLICY,
    RADIO_SUMMARY_POLICY,
    TablePolicy,
    TableScanError,
    parse_cli_table,
)
from test_aos8 import table as make_table


def _radio_parts(widths=None):
    cols = ["Name", "Group", "AP Type", "IP Address", "Band", "Mode", "EIRP/MaxEIRP", "NF/U/I", "TD", "TM", "TC"]
    rows = [
        ["LAB-AP-01", "LAB-G", "535", "192.0.2.11", "5", "AP:44+", "18/24", "-95/ 20/ 2", "0", "1", "0"],
        ["LAB-AP-02", "LAB-G", "535", "192.0.2.12", "2.4", "AP:6", "12/20", "-96/ 15/ 1", "0", "1", "0"],
        ["LAB-AP-03", "LAB-G", "635", "192.0.2.13", "6", "AP:37S", "15/21", "-94/ 10/ 0", "0", "1", "0"],
    ]
    if widths is None:
        widths = [max(len(k), *(len(r[i]) for r in rows), 1) + 2 for i, k in enumerate(cols)]

    def fmt(vals):
        return "".join(str(v).ljust(w) for v, w in zip(vals, widths)).rstrip()

    sep = fmt(["-" * max(len(k), 2) for k in cols])
    hdr = fmt(cols)
    return cols, hdr, sep, [fmt(r) for r in rows]


class CliTablesTests(unittest.TestCase):
    def test_documented_radio_legend_after_sum_with_terminal_rule(self):
        original = self.fixture("radio_doc_01.txt")
        body, legends = original.split("NF:", 1)
        legends, total = legends.split("Total Radios:", 1)
        expected = radio_summary(original)
        for rule in ("---------", "----     ----"):
            text = body + "Total Radios:" + total.strip() + "\nNF:" + legends + rule
            self.assertEqual(radio_summary(text), expected)
            for trailing in (body.splitlines()[4], "Unknown: legend"):
                with self.assertRaises(ParseError) as caught:
                    radio_summary(text + "\n" + trailing)
                self.assertEqual(caught.exception.code, "UNEXPECTED_TRAILING_DATA")
        cases = [
            ("arbitrary unexplained sentence.\n---    ---", "UNEXPECTED_TRAILING_DATA", "other"),
            ("TD: arbitrary unexplained sentence.", "UNEXPECTED_TRAILING_DATA", "other"),
            ("Unknown section\nColumn A    Column B\n--------    --------\nX           Y", "MULTIPLE_TABLE_BLOCKS", "table_block"),
            ("Unknown section\n802.11 Mode    # Clients\n-----------    ---------\nx              5", "MULTIPLE_TABLE_BLOCKS", "table_block"),
        ]
        for suffix, code, shape in cases:
            with self.subTest(suffix=suffix):
                with self.assertRaises(ParseError) as caught:
                    radio_summary(original.rstrip() + "\n" + suffix)
                self.assertEqual(caught.exception.code, code)
                diag = caught.exception.diagnostics
                self.assertEqual((diag.failure_stage, diag.failure_line, diag.failure_shape),
                                 ("after_footer", len(original.splitlines()) + 1, shape))

    def test_radio_name_with_legend_prefix_is_a_data_row(self):
        original = self.fixture("radio_doc_01.txt")
        for name in ("TD-AP-002", "NF-AP-002", "Mode-AP02", "AP-TEST02"):
            changed = original.replace("LAB-AP-02", name)
            row = next(line for line in changed.splitlines() if line.startswith(name))
            with self.subTest(name=name):
                self.assertEqual(radio_summary(changed)[-1]["name"], name)
                with self.assertRaises(ParseError) as caught:
                    radio_summary(changed + "\n" + row)
                self.assertEqual(caught.exception.code, "UNEXPECTED_TRAILING_DATA")

    def test_command_specific_flags_after_primary_total(self):
        for filename, parser, footer in (
            ("active_6ghz_sparse_01.txt", active_details, "Num APs:2"),
            ("db_long_normal_01.txt", inventory, "Total APs:3"),
            ("assoc_normal_01.txt", associations, "Num Clients:2"),
        ):
            with self.subTest(filename=filename):
                original = self.fixture(filename)
                before, after = original.split("Flags:", 1)
                if parser is associations:
                    flag_line, after = after.split("\n", 1)
                    # Wrap after the first complete flag list entry.
                    flags = "Flags:" + flag_line.replace(", ", ",\n       ", 1)
                    changed = (before + after).replace(footer, footer + "\n" + flags)
                else:
                    flags, after = after.split(footer)
                    changed = before + footer + "\nFlags:" + flags + after
                self.assertEqual(parser(changed), parser(original))
                row = next(line for line in original.splitlines() if line.startswith("LAB-AP-"))
                for junk, code in (
                    (row, "UNEXPECTED_TRAILING_DATA"),
                    ("Flags: unrelated output", "UNEXPECTED_TRAILING_DATA"),
                    (footer, "TABLE_FOOTER_AMBIGUOUS"),
                    ("Another table\nCol One    Col Two\n-------    -------", "MULTIPLE_TABLE_BLOCKS"),
                ):
                    with self.assertRaises(ParseError) as caught:
                        parser(changed + "\n" + junk)
                    self.assertEqual(caught.exception.code, code)

    @staticmethod
    def fixture(name):
        return (Path(__file__).parent / "fixtures" / "aruba_cli" / name).read_text(encoding="utf-8")

    def test_bss_safe_divider_and_wrapped_documented_legends(self):
        original = self.fixture("bss_89_810_01.txt")
        expected = bss_table(original)
        lines = original.splitlines()
        first = next(i for i, line in enumerate(lines) if line.startswith("02:"))
        for rule in ("------------------", lines[first - 1]):
            changed = "\n".join([*lines[:first], "", rule, *lines[first:]])
            for left, right in (("due to", "unsupported"), ("Spectrum Override", "in effect.")):
                split = changed.replace(left + " " + right, left + "\n  " + right)
                self.assertEqual(bss_table(split), expected)
        self.assertEqual(bss_table(original.replace("unsupported", "unsuppor\n ted")), expected)
        with self.assertRaises(ParseError) as caught:
            bss_table(original + "\nChannel followed by completely unrelated output")
        self.assertEqual(caught.exception.code, "UNEXPECTED_TRAILING_DATA")
        for bad in ("unsupported made-up remainder.", "02:d4:7e:e6:17:50"):
            changed = original.replace("due to unsupported configured channel.", "due to\n  " + bad)
            with self.assertRaises(ParseError) as caught:
                bss_table(changed)
            diag = caught.exception.diagnostics
            self.assertEqual((diag.failure_stage, diag.failure_shape), ("legend", "legend_continuation"))
            self.assertEqual(diag.failure_line, changed.splitlines().index("  " + bad) + 1)

    def test_bss_bind_only_unambiguous_aligned_tail(self):
        text = self.fixture("bss_89_810_01.txt")
        lines = text.splitlines()
        fm = next(line for line in lines if line.startswith("bss ")).index("fm ")
        first = next(i for i, line in enumerate(lines) if line.startswith("02:"))
        row = lines[first]
        split = "\n".join([*lines[:first], row[:fm].rstrip(), " " * fm + row[fm:], *lines[first + 1:]])
        self.assertEqual(bss_table(split), bss_table(text))
        for page_text in (split, split.replace("\n", "\r\n")):
            offset = page_text.index(" " * fm + row[fm:])
            ctx = synthetic_context("show ap bss-table", pager_break_offsets=(offset,))
            with self.subTest(eol=len(page_text)), self.assertRaises(ParseError):
                bss_table(page_text, context=ctx)
        for changed in (split.replace("Num APs:2", "Num APs:1"),
                        split.replace(row[:17], "invalid-bssid", 1),
                        split.replace(" " * fm + row[fm:], " " * fm + "ZZ", 1),
                        text.replace(row, row + "\n" + " " * fm + row[fm:])):
            with self.assertRaises(ParseError):
                bss_table(changed)
        for extra, shape in (("                   unknown fragment", "empty_first_column"),
                             ("------------------", "separator")):
            changed = text.replace(row, row + "\n" + extra)
            with self.assertRaises(ParseError) as caught:
                bss_table(changed)
            diag = caught.exception.diagnostics
            self.assertEqual((diag.reason_code, diag.failure_stage, diag.failure_shape, diag.failure_line),
                             ("TABLE_ROW_LAYOUT", "data", shape, first + 2))

    def test_bss_cut_before_forward_mode_and_followed_by_footer(self):
        lines = self.fixture("bss_89_810_01.txt").splitlines()
        header = next(line for line in lines if line.startswith("bss "))
        last = max(i for i, line in enumerate(lines) if line.startswith("02:"))
        text = "\n".join([*lines[:last], lines[last][:header.index("fm ")].rstrip(), "Num APs:2"])
        with self.assertRaises(ParseError) as caught:
            bss_table(text)
        diag = caught.exception.diagnostics
        self.assertEqual((diag.reason_code, diag.failure_stage, diag.failure_shape, diag.failure_line),
                         ("TABLE_ROW_LAYOUT", "data", "data_row", last + 1))

    def test_continuation_header_with_transport_evidence(self):
        _, hdr, sep, rows = _radio_parts()
        required = ("name", "group", "ap type", "ip address", "band", "mode", "eirp/maxeirp", "nf/u/i", "td", "tm", "tc")

        # 3-page table: page 2 has repeated title+header after a blank line; page 3 has title-less repeated header.
        page1 = "\n".join(["APs Radios information", "----------------------", hdr, sep, rows[0]]) + "\n"
        page2 = "\n" + "\n".join(["APs Radios information", "----------------------", hdr, sep, rows[1]]) + "\n"
        page3 = "\n".join([hdr, sep, rows[2], "Total Radios:3"])
        full = page1 + page2 + page3
        offsets = (len(page1), len(page1) + len(page2))

        ctx = synthetic_context("show ap radio-summary", pager_break_offsets=offsets, prompt_status="matched")
        res = parse_cli_table(
            full,
            title="APs Radios information",
            required=required,
            footer=r"Total Radios:\s*(\d+)",
            policy=RADIO_SUMMARY_POLICY,
            context=ctx,
        )
        self.assertEqual([r["name"] for r in res.rows], ["LAB-AP-01", "LAB-AP-02", "LAB-AP-03"])
        self.assertEqual(res.diagnostics.title_count, 2)
        self.assertEqual(res.diagnostics.header_count, 3)
        self.assertEqual(res.diagnostics.repeated_headers_accepted, 2)
        self.assertEqual(res.diagnostics.page_transition_count, 2)
        self.assertEqual(res.diagnostics.received_row_count, 3)
        self.assertEqual(res.diagnostics.declared_row_count, 3)
        self.assertEqual(res.diagnostics.primary_footer_count, 1)
        self.assertIsNone(res.diagnostics.reason_code)

        # The first boundary (even if duplicated) cannot authorize page 3.
        ctx = synthetic_context("show ap radio-summary", pager_break_offsets=(offsets[0], offsets[0]))
        with self.assertRaises(ParseError) as caught:
            radio_summary(full, context=ctx)
        self.assertEqual(caught.exception.code, "TABLE_TITLE_AMBIGUOUS")
        self.assertEqual(ctx.diagnostics.repeated_headers_accepted, 1)

        # SSH input without confirmed ending prompt must be rejected even with pager offsets.
        ssh_lost = ParseContext(
            ReceiveEvidence(
                command_key="show ap radio-summary",
                source="ssh",
                pager_break_offsets=offsets,
                prompt_status="lost",
                echo_status="matched",
                no_paging_status="denied",
            )
        )
        with self.assertRaises(TableScanError) as err:
            parse_cli_table(
                full,
                title="APs Radios information",
                required=required,
                footer=r"Total Radios:\s*(\d+)",
                policy=RADIO_SUMMARY_POLICY,
                context=ssh_lost,
            )
        self.assertEqual(err.exception.code, "CLI_BOUNDARY_UNCONFIRMED")

    def test_page_headers_preserve_legend_and_footer_state_for_five_commands(self):
        fixtures = (
            ("radio_doc_01.txt", RADIO_SUMMARY_POLICY, radio_summary, "APs Radios information", "Total Radios:", "NF:"),
            ("active_6ghz_sparse_01.txt", ACTIVE_DETAILS_POLICY, active_details, "Active AP Table", "Num APs:", "Cluster Role:"),
            ("db_long_normal_01.txt", DATABASE_LONG_POLICY, inventory, "AP Database", "Total APs:", "Flags:"),
            ("assoc_normal_01.txt", ASSOCIATION_POLICY, associations, "Association Table", "Num Clients:", "Flags:"),
            ("bss_89_810_01.txt", BSS_TABLE_POLICY, bss_table, "Aruba AP BSS Table", "Num APs:", "Channel followed"),
        )
        for file, policy, parser, title, total, prefix in fixtures:
            original = self.fixture(file)
            expected = parser(original)
            lines = original.splitlines()
            title_idx = lines.index(title)
            footer_idx = next(i for i, line in enumerate(lines) if line.startswith(total))
            legend = next(line for line in lines if line.startswith(prefix))
            for state in ("legend", "after_footer"):
                if state == "legend":
                    first_page = [*lines[:footer_idx], legend]
                    continuation = lines[footer_idx:]
                else:
                    first_page = [*lines[:footer_idx + 1], legend]
                    continuation = [legend, *lines[footer_idx + 1:]]
                first = "\n".join(first_page) + "\n"
                for header in (lines[title_idx:title_idx + 4], lines[title_idx + 2:title_idx + 4]):
                    with self.subTest(command=policy.command_key, stage=state, titled=len(header) == 4):
                        ctx = synthetic_context(policy.command_key, pager_break_offsets=(len(first),))
                        result = parser(first + "\n".join([*header, "", *continuation]), context=ctx)
                        self.assertEqual(result, expected)
                        self.assertEqual(ctx.diagnostics.repeated_headers_accepted, 1)
                        self.assertEqual(ctx.diagnostics.primary_footer_count, 1)

    def test_footer_page_header_needs_evidence_identical_layout_and_a_real_continuation(self):
        text = self.fixture("radio_doc_01.txt").rstrip()
        title, underline, header, separator, row, *_ = text.splitlines()
        legend = next(line for line in text.splitlines() if line.startswith("NF:"))
        repeated = "\n".join((title, underline, header, separator))
        first = text + "\n"
        for suffix in ("", "\n", "-----", "----   ---", row, "Total Radios:0", "Total APs:0",
                       "Other table\nName   Group\n----   -----", repeated + "\n" + legend):
            with self.subTest(suffix=suffix), self.assertRaises(ParseError) as caught:
                ctx = synthetic_context(RADIO_SUMMARY_POLICY.command_key, pager_break_offsets=(len(first),))
                radio_summary(first + repeated + "\n" + suffix, context=ctx)
            self.assertEqual(caught.exception.code, "MULTIPLE_TABLE_BLOCKS")
            self.assertEqual(ctx.diagnostics.repeated_headers_accepted, 0)
        mismatch = first.replace("Total Radios:3", "Total Radios:4")
        ctx = synthetic_context(RADIO_SUMMARY_POLICY.command_key, pager_break_offsets=(len(mismatch),))
        with self.assertRaises(ParseError):
            radio_summary(mismatch + repeated + "\n" + legend, context=ctx)
        self.assertEqual(ctx.diagnostics.repeated_headers_accepted, 0)
        for candidate, offsets in (
            (first + repeated + "\n" + legend, ()),
            (first + repeated + "\n" + legend, (0,)),
            (first + repeated.replace("IP Address", "IP address changed") + "\n" + legend, (len(first),)),
            (first + title + "\n" + header + "\n" + legend, (len(first),)),
            ((first + repeated + "\n" + legend).replace("\n", "\r\n"), (len(first),)),
        ):
            with self.subTest(offsets=offsets), self.assertRaises(ParseError):
                ctx = synthetic_context(RADIO_SUMMARY_POLICY.command_key, pager_break_offsets=offsets)
                radio_summary(candidate, context=ctx)
            self.assertEqual(ctx.diagnostics.repeated_headers_accepted, 0)

    def test_repeat_without_evidence_is_ambiguous(self):
        _, hdr, sep, rows = _radio_parts()
        required = ("name", "group", "ap type", "ip address", "band", "mode", "eirp/maxeirp", "nf/u/i", "td", "tm", "tc")
        page1 = "\n".join(["APs Radios information", "----------------------", hdr, sep, rows[0]]) + "\n"
        page2 = "\n".join(["APs Radios information", "----------------------", hdr, sep, rows[1], "Total Radios:2"])
        full = page1 + page2

        # Offline / legacy / synthetic with no offsets / synthetic with wrong offset all fail closed.
        for label, ctx in (
            ("none", None),
            ("offline", offline_context("show ap radio-summary")),
            ("synthetic_no_breaks", synthetic_context("show ap radio-summary", pager_break_offsets=())),
            ("synthetic_wrong_offset", synthetic_context("show ap radio-summary", pager_break_offsets=(0,))),
        ):
            with self.subTest(case=label), self.assertRaises(TableScanError) as err:
                parse_cli_table(
                    full,
                    title="APs Radios information",
                    required=required,
                    footer=r"Total Radios:\s*(\d+)",
                    policy=RADIO_SUMMARY_POLICY,
                    context=ctx,
                )
            self.assertEqual(err.exception.code, "TABLE_TITLE_AMBIGUOUS")
            self.assertEqual(err.exception.diagnostics.title_count, 2)
            self.assertEqual(err.exception.diagnostics.repeated_headers_accepted, 0)

        # Title-less repeated header without pager evidence is also rejected.
        headless = page1 + "\n".join([hdr, sep, rows[1], "Total Radios:2"])
        with self.assertRaises(TableScanError) as err:
            parse_cli_table(
                headless,
                title="APs Radios information",
                required=required,
                footer=r"Total Radios:\s*(\d+)",
                policy=RADIO_SUMMARY_POLICY,
                context=offline_context("show ap radio-summary"),
            )
        self.assertEqual(err.exception.code, "TABLE_TITLE_AMBIGUOUS")

        # Policy with allow_paged_headers=False rejects repeated header even with pager offsets.
        no_paged_policy = TablePolicy(
            profile_id="no_paged",
            command_key="show ap radio-summary",
            allow_paged_headers=False,
        )
        ctx = synthetic_context("show ap radio-summary", pager_break_offsets=(len(page1),))
        with self.assertRaises(TableScanError) as err:
            parse_cli_table(
                full,
                title="APs Radios information",
                required=required,
                footer=r"Total Radios:\s*(\d+)",
                policy=no_paged_policy,
                context=ctx,
            )
        self.assertEqual(err.exception.code, "TABLE_TITLE_AMBIGUOUS")

    def test_second_complete_table_is_rejected(self):
        _, hdr, sep, rows = _radio_parts()
        required = ("name", "group", "ap type", "ip address", "band", "mode", "eirp/maxeirp", "nf/u/i", "td", "tm", "tc")
        first = "\n".join(["APs Radios information", "----------------------", hdr, sep, rows[0], "Total Radios:1"]) + "\n"
        second = "\n".join(["APs Radios information", "----------------------", hdr, sep, rows[1], "Total Radios:1"])
        combined = first + second

        # Even if a pager break occurred between two complete tables, primary footer was already seen -> MULTIPLE_TABLE_BLOCKS.
        for ctx in (
            offline_context("show ap radio-summary"),
            synthetic_context("show ap radio-summary", pager_break_offsets=(len(first),)),
        ):
            with self.assertRaises(TableScanError) as err:
                parse_cli_table(
                    combined,
                    title="APs Radios information",
                    required=required,
                    footer=r"Total Radios:\s*(\d+)",
                    policy=RADIO_SUMMARY_POLICY,
                    context=ctx,
                )
            self.assertEqual(err.exception.code, "MULTIPLE_TABLE_BLOCKS")
            self.assertEqual(err.exception.diagnostics.title_count, 2)

        # A completely different table appended after the primary footer -> MULTIPLE_TABLE_BLOCKS.
        other = "\n".join(["Active AP Table", "---------------", "Name   IP Address", "----   ----------", "Num APs:0"])
        with self.assertRaises(TableScanError) as err:
            parse_cli_table(
                first + other,
                title="APs Radios information",
                required=required,
                footer=r"Total Radios:\s*(\d+)",
                policy=RADIO_SUMMARY_POLICY,
            )
        self.assertEqual(err.exception.code, "MULTIPLE_TABLE_BLOCKS")

    def test_restarted_documented_tables_and_empty_table_with_its_own_footer(self):
        for filename, command, parser in (
            ("active_empty_doc_01.txt", "show ap active details", active_details),
            ("assoc_normal_01.txt", "show ap association", associations),
            ("bss_89_810_01.txt", "show ap bss-table", bss_table),
        ):
            first = self.fixture(filename).rstrip() + "\n"
            for offsets in ((), (len(first),)):
                with self.subTest(fixture=filename, offsets=offsets):
                    ctx = synthetic_context(command, pager_break_offsets=offsets)
                    with self.assertRaises(ParseError) as caught:
                        parser(first + first, context=ctx)
                    self.assertEqual(caught.exception.code, "MULTIPLE_TABLE_BLOCKS")
                    self.assertEqual(ctx.diagnostics.repeated_headers_accepted, 0)
                    self.assertEqual(ctx.diagnostics.failure_line, len(first.splitlines()) + 1)
                    expected = "same_header_at_page" if offsets else "same_header_without_page"
                    self.assertEqual(ctx.diagnostics.table_block_evidence, expected)

    def test_flags_prefix_alone_does_not_validate_a_legend(self):
        for filename, parser in (
            ("active_empty_doc_01.txt", active_details),
            ("db_long_normal_01.txt", inventory),
            ("assoc_normal_01.txt", associations),
        ):
            original = self.fixture(filename)
            with self.subTest(fixture=filename, layout="split_flags"):
                self.assertEqual(parser(original.replace("Flags: ", "Flags:\n    ", 1)), parser(original))
            lines = original.splitlines()
            index = next(i for i, line in enumerate(lines) if line.startswith("Flags:"))
            lines[index] = "Flags: unexplained layout"
            with self.subTest(fixture=filename), self.assertRaises(ParseError):
                parser("\n".join(lines))

    def test_verified_zero_requires_one_integer_primary_footer_for_each_command(self):
        for filename, parser, title, total in (
            ("radio_doc_01.txt", radio_summary, "APs Radios information", "Total Radios"),
            ("active_empty_doc_01.txt", active_details, "Active AP Table", "Num APs"),
            ("db_long_normal_01.txt", inventory, "AP Database", "Total APs"),
            ("assoc_empty_01.txt", associations, "Association Table", "Num Clients"),
            ("bss_89_810_01.txt", bss_table, "Aruba AP BSS Table", "Num APs"),
        ):
            lines = self.fixture(filename).splitlines()
            header = "\n".join(lines[:lines.index(title) + 4]) + "\n"
            with self.subTest(fixture=filename):
                self.assertEqual(parser(header + total + ":0"), [])
                for end in ("", total + ":invalid", total + ":1", total + ":0\n" + total + ":0"):
                    with self.subTest(end=end), self.assertRaises(ParseError):
                        parser(header + end)

    def test_block_diagnostics_compare_the_failing_header_and_its_own_page_boundary(self):
        first = self.fixture("radio_doc_01.txt").strip() + "\n"
        title, rule, header, separator = first.splitlines()[:4]
        shifted = "\n".join((title, rule, " " + header, " " + separator))
        other = "Other section\nName   IP Address\n----   ----------\n"
        headless = header + "\n" + separator
        for text, offsets, evidence in (
            (other + first, (0,), "before_target"),
            (first + first, (len(first),), "same_header_at_page"),
            (first + first, (), "same_header_without_page"),
            (first + headless, (1,), "same_header_without_page"),
            (first + shifted, (len(first),), "different_header_at_page"),
            (first + other, (len(first),), "different_header_at_page"),
            (first + other, (), "different_header_without_page"),
        ):
            with self.subTest(evidence=evidence, offsets=offsets):
                ctx = synthetic_context(RADIO_SUMMARY_POLICY.command_key, pager_break_offsets=offsets)
                with self.assertRaises(ParseError) as caught:
                    radio_summary(text, context=ctx)
                self.assertEqual(caught.exception.code, "MULTIPLE_TABLE_BLOCKS")
                self.assertEqual(getattr(ctx.diagnostics, "table_block_evidence", None), evidence)
                radio_summary(first, context=ctx)
                self.assertIsNone(ctx.diagnostics.table_block_evidence)

    def test_title_in_data_is_not_table_start(self):
        cols = ["Name", "Group", "AP Type", "IP Address", "Band", "Mode", "EIRP/MaxEIRP", "NF/U/I", "TD", "TM", "TC"]
        rows = [["LAB-AP-1", "APs Radios information", "535", "192.0.2.10", "5", "AP:36", "18/24", "-95/ 10/ 0", "0", "0", "0"]]
        text = make_table("APs Radios information", cols, rows, "Total Radios:1")
        required = tuple(c.lower() for c in cols)
        res = parse_cli_table(
            text,
            title="APs Radios information",
            required=required,
            footer=r"Total Radios:\s*(\d+)",
            policy=RADIO_SUMMARY_POLICY,
        )
        self.assertEqual(len(res.rows), 1)
        self.assertEqual(res.rows[0]["group"], "APs Radios information")
        self.assertEqual(res.diagnostics.title_count, 1)

    def test_header_width_change_and_duplicate_columns(self):
        required = ("name", "group", "ap type", "ip address", "band", "mode", "eirp/maxeirp", "nf/u/i", "td", "tm", "tc")

        # 1. First header with wider custom widths is accepted (not hardcoded to doc widths).
        _, wide_hdr, wide_sep, wide_rows = _radio_parts(widths=[16, 12, 10, 16, 8, 12, 18, 16, 6, 6, 6])
        wide_text = "\n".join(["APs Radios information", "----------------------", wide_hdr, wide_sep, wide_rows[0], "Total Radios:1"])
        res = parse_cli_table(
            wide_text,
            title="APs Radios information",
            required=required,
            footer=r"Total Radios:\s*(\d+)",
            policy=RADIO_SUMMARY_POLICY,
        )
        self.assertEqual(len(res.rows), 1)

        # 2. Repeated continuation header with shifted widths is rejected with TABLE_HEADER_MISMATCH.
        _, narrow_hdr, narrow_sep, narrow_rows = _radio_parts()
        p1 = "\n".join(["APs Radios information", "----------------------", narrow_hdr, narrow_sep, narrow_rows[0]]) + "\n"
        p2 = "\n".join(["APs Radios information", "----------------------", wide_hdr, wide_sep, wide_rows[1], "Total Radios:2"])
        ctx = synthetic_context("show ap radio-summary", pager_break_offsets=(len(p1),))
        with self.assertRaises(TableScanError) as err:
            parse_cli_table(
                p1 + p2,
                title="APs Radios information",
                required=required,
                footer=r"Total Radios:\s*(\d+)",
                policy=RADIO_SUMMARY_POLICY,
                context=ctx,
            )
        self.assertEqual(err.exception.code, "TABLE_HEADER_MISMATCH")

        # 3. Repeated continuation header with reordered columns is rejected with TABLE_HEADER_MISMATCH.
        reordered_cols = ["Group", "Name", "AP Type", "IP Address", "Band", "Mode", "EIRP/MaxEIRP", "NF/U/I", "TD", "TM", "TC"]
        widths = [12, 12, 9, 12, 6, 8, 14, 12, 5, 5, 5]
        fmt = lambda vals: "".join(str(v).ljust(w) for v, w in zip(vals, widths)).rstrip()
        orig_cols = ["Name", "Group", "AP Type", "IP Address", "Band", "Mode", "EIRP/MaxEIRP", "NF/U/I", "TD", "TM", "TC"]
        r1 = fmt(["LAB-AP-1", "LAB-G", "535", "192.0.2.1", "5", "AP:36", "18/24", "-95/ 10/ 0", "0", "0", "0"])
        r2 = fmt(["LAB-G", "LAB-AP-2", "535", "192.0.2.2", "5", "AP:40", "18/24", "-95/ 10/ 0", "0", "0", "0"])
        sep_same = fmt(["--" for _ in orig_cols])
        rp1 = "\n".join(["APs Radios information", "----------------------", fmt(orig_cols), sep_same, r1]) + "\n"
        rp2 = "\n".join(["APs Radios information", "----------------------", fmt(reordered_cols), sep_same, r2, "Total Radios:2"])
        ctx = synthetic_context("show ap radio-summary", pager_break_offsets=(len(rp1),))
        with self.assertRaises(TableScanError) as err:
            parse_cli_table(
                rp1 + rp2,
                title="APs Radios information",
                required=required,
                footer=r"Total Radios:\s*(\d+)",
                policy=RADIO_SUMMARY_POLICY,
                context=ctx,
            )
        self.assertEqual(err.exception.code, "TABLE_HEADER_MISMATCH")

        # 4. Duplicate normalized column via alias collision (EIRP/MaxEIRP + EIRP/Max EIRP) -> TABLE_HEADER_UNRECOGNIZED.
        dup_cols = ["Name", "Group", "AP Type", "IP Address", "Band", "Mode", "EIRP/MaxEIRP", "EIRP/Max EIRP", "NF/U/I", "TD", "TM", "TC"]
        dup_text = make_table("APs Radios information", dup_cols, [], "Total Radios:0")
        with self.assertRaises(TableScanError) as err:
            parse_cli_table(
                dup_text,
                title="APs Radios information",
                required=required,
                footer=r"Total Radios:\s*(\d+)",
                policy=RADIO_SUMMARY_POLICY,
            )
        self.assertEqual(err.exception.code, "TABLE_HEADER_UNRECOGNIZED")

    def test_indented_columns_reject_unaccounted_header_and_row_text(self):
        original = self.fixture("radio_doc_01.txt")
        lines = ["    " + line for line in original.splitlines()]
        self.assertEqual(radio_summary("\n".join(lines)), radio_summary(original))
        for index, code in ((2, "TABLE_HEADER_UNRECOGNIZED"), (4, "TABLE_ROW_LAYOUT")):
            changed = lines.copy()
            changed[index] = "JUNK" + lines[index][4:]
            with self.subTest(line=index + 1):
                with self.assertRaises(ParseError) as caught:
                    radio_summary("\n".join(changed))
                self.assertEqual(caught.exception.code, code)
                self.assertEqual(caught.exception.diagnostics.failure_line, index + 1)

    def test_legend_footer_and_trailing_records(self):
        # Empty / title-only / missing footer / duplicate footer / mismatch are all distinct failures.
        _, hdr, sep, rows = _radio_parts()
        required = ("name", "group", "ap type", "ip address", "band", "mode", "eirp/maxeirp", "nf/u/i", "td", "tm", "tc")
        error_cases = [
            ("", "RESPONSE_EMPTY"),
            ("APs Radios information\n----------------------\n", "TABLE_HEADER_UNRECOGNIZED"),
            ("\n".join(["APs Radios information", hdr, sep, rows[0]]), "TABLE_FOOTER_MISSING"),
            ("\n".join(["APs Radios information", hdr, sep, rows[0], "Total Radios:1", "Total Radios:1"]), "TABLE_FOOTER_AMBIGUOUS"),
            ("\n".join(["APs Radios information", hdr, sep, rows[0], "Total Radios:2"]), "TABLE_ROW_COUNT_MISMATCH"),
            ("\n".join(["APs Radios information", hdr, sep, rows[0], "Total Radios:1", "unexpected trailing row"]), "UNEXPECTED_TRAILING_DATA"),
        ]
        for raw, expected_code in error_cases:
            with self.subTest(expected=expected_code), self.assertRaises(TableScanError) as err:
                parse_cli_table(
                    raw,
                    title="APs Radios information",
                    required=required,
                    footer=r"Total Radios:\s*(\d+)",
                    policy=RADIO_SUMMARY_POLICY,
                )
            self.assertEqual(err.exception.code, expected_code)
            # No raw text leaks into exception message or serialized diagnostics.
            self.assertNotIn("unexpected trailing row", str(err.exception))
            self.assertNotIn("unexpected trailing row", json.dumps(err.exception.diagnostics.to_dict()))

        # Allowed Flags legend + continuation lines before footer pass; unknown legend fails closed.
        db_cols = ["Name", "Group", "AP Type", "IP Address", "Status", "Switch IP", "Standby IP", "Wired MAC Address"]
        db_req = tuple(c.lower() for c in db_cols)
        good_db = make_table(
            "AP Database",
            db_cols,
            [["LAB-AP-1", "G", "535", "192.0.2.1", "Up", "198.51.100.1", "0.0.0.0", "02:00:00:00:00:01"]],
            "Flags: 1 = 802.1x; 2 = IKEv2\n       B = Built-in AP; S = Standby\nTotal APs:1",
        )
        res = parse_cli_table(
            good_db, title="AP Database", required=db_req, footer=r"Total APs:\s*(\d+)", policy=DATABASE_LONG_POLICY
        )
        self.assertEqual(len(res.rows), 1)

        bad_legend = make_table(
            "AP Database",
            db_cols,
            [["LAB-AP-1", "G", "535", "192.0.2.1", "Up", "198.51.100.1", "0.0.0.0", "02:00:00:00:00:01"]],
            "Flags: 1 = 802.1x\nMysteryLegend: not allowed\nTotal APs:1",
        )
        with self.assertRaises(TableScanError) as err:
            parse_cli_table(
                bad_legend, title="AP Database", required=db_req, footer=r"Total APs:\s*(\d+)", policy=DATABASE_LONG_POLICY
            )
        self.assertEqual(err.exception.code, "TABLE_LEGEND_UNSUPPORTED")
        self.assertNotIn("MysteryLegend", str(err.exception))

        # Legacy aos8.table without policy keeps strict behavior for non-target commands.
        other = make_table("Custom Table", ["Name", "Val"], [["A", "1"]], "Total:1")
        self.assertEqual(legacy_table(other, "Custom Table", ("name", "val"), r"Total:\s*(\d+)"), [{"name": "A", "val": "1"}])
        with self.assertRaises(ParseError) as err:
            legacy_table(other + "\nCustom Table", "Custom Table", ("name", "val"), r"Total:\s*(\d+)")
        self.assertEqual(err.exception.code, "TABLE_TITLE_AMBIGUOUS")


if __name__ == "__main__":
    unittest.main()
