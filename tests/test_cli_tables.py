"""State-based table structure parser and repeated-header policy tests (T3)."""
import json
import unittest

from awqm.aos8 import ParseError, table as legacy_table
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
