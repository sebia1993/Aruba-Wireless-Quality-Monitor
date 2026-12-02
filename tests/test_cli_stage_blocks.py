"""Synthetic AOS single-reply table sections and terminal-cell boundaries."""
import unittest

from awqm.aos8 import ParseError, active_details, associations, inventory, radio_summary
from awqm.cli_response import offline_context
from awqm.cli_tables import ArubaTableParser, TablePolicy, TableScanError, parse_cli_table
from awqm.client import bss_table, client_table
from awqm.rf_neighbors import arm_neighbors
from tools.fixtures.fixture_session import fixtures
from test_table_v2_client_neighbors import NEIGHBOR_88, fixed_table


class StageBlockTests(unittest.TestCase):
    def parse(self, body, context=None):
        return parse_cli_table(body, title="AP Database", required=("name", "status"),
                               footer=r"Total APs:\s*(\d+)", policy=TablePolicy("test", "show ap database"),
                               context=context or offline_context("show ap database"))

    def test_counted_sections_use_own_layout_and_aggregate(self):
        body = ("AP Database\nName        Group      Status\n----        -----      ------\n"
                "한글-AP     동관       Up 2d\nTotal APs:1\n\n"
                "AP Database\nStatus    Name\n------    ----\nDown      TEST-LONG\nTotal APs:1")
        result = self.parse(body)
        self.assertEqual(result.rows, [{"name":"한글-AP", "group":"동관", "status":"Up 2d"},
                                       {"name":"TEST-LONG", "status":"Down"}])
        diag = result.diagnostics
        self.assertEqual((diag.dash_block_count, diag.raw_row_count, diag.declared_row_count), (2,2,2))
        self.assertEqual(diag.boundary_collision_count, 0)

    def test_overflow_corrected_in_display_cells_including_two_cell_glyph(self):
        layout = ArubaTableParser.from_header("Name      Status", "----      ------")
        self.assertEqual(layout.cells("한글데이터AB Up 2d"), ("한글데이터AB", "Up 2d"))
        body = "AP Database\nName      Status\n----      ------\n한글데이터AB Up 2d\nTotal APs:1"
        self.assertEqual(self.parse(body).diagnostics.boundary_collision_count, 1)

    def test_missing_header_and_partial_table_row_counts(self):
        ctx = offline_context("show ap database")
        first = "AP Database\nName      Status\n----      ------\nTEST-ONE  Up\nTotal APs:1\n"
        with self.assertRaises(TableScanError):
            self.parse(first + "AP Database\nName      Other\n----      -----\nTEST-TWO  Up\nTotal APs:1", ctx)
        self.assertEqual(tuple(ctx.diagnostics.missing_columns), ("status",))
        self.assertEqual(ctx.diagnostics.raw_row_count, 1)
        self.assertEqual(ctx.diagnostics.dash_block_count, 2)

    def test_continuations_under_one_total_but_each_complete_footer_must_match(self):
        first = "AP Database\nName      Status\n----      ------\nTEST-ONE  Up\n"
        second = "Status    Name\n------    ----\nDown      TEST-TWO\n"
        self.assertEqual(len(self.parse(first + second + "Total APs:2").rows), 2)
        with self.assertRaises(TableScanError) as issue:
            self.parse(first + "Total APs:2\n" + second + "Total APs:0")
        self.assertEqual(issue.exception.code, "TABLE_ROW_COUNT_MISMATCH")

    def test_seven_adapters_join_sections_without_changing_records(self):
        _, first = fixtures(1)
        _, second = fixtures(2)
        neighbor_new = {"phy-type": "5GHz", **NEIGHBOR_88, "BSSID": "02:00:00:00:00:85"}
        first["show ap arm neighbors"] = fixed_table("ARM Neighbors", list(NEIGHBOR_88), [NEIGHBOR_88])
        second["show ap arm neighbors"] = fixed_table("ARM Neighbors", list(neighbor_new), [neighbor_new])
        for command, parse in (("show ap radio-summary", radio_summary), ("show ap active details", active_details),
                               ("show ap database long", inventory), ("show ap bss-table", bss_table),
                               ("show ap association", associations), ("show ap debug client-table", client_table),
                               ("show ap arm neighbors", arm_neighbors)):
            with self.subTest(command=command):
                expected = parse(first[command]) + parse(second[command])
                ctx = offline_context(command)
                source = first[command] + "\n\n" + second[command]
                self.assertEqual(parse(source, context=ctx), expected)
                self.assertEqual(ctx.diagnostics.dash_block_count, 2)
                self.assertEqual(ctx.diagnostics.raw_row_count, len(expected))

    def test_section_labels_and_embedded_command_boundary(self):
        first = "AP Database\nName     Status\n----     ------\nA        Up\nTotal APs:1\n"
        section = "AP Group: Training\n------------------\nStatus    Name\n------    ----\nDown      B\nTotal APs:1"
        self.assertEqual(self.parse(first + section).rows[-1]["name"], "B")
        summary = "Summary by group\n----------------\nGroup       Count\n-----       -----\nWest        1\n"
        result = self.parse(first + summary + section)
        self.assertEqual([row["name"] for row in result.rows], ["A", "B"])
        self.assertEqual(result.diagnostics.dash_block_count, 3)
        for boundary in ("(lab) #show ap association", "(lab) #", "show ap database"):
            with self.subTest(boundary=boundary), self.assertRaises(TableScanError) as issue:
                self.parse(first + boundary + "\n" + first)
            self.assertEqual(issue.exception.code, "CLI_RESPONSE_MIXED")

    def test_client_group_cannot_borrow_another_groups_completion_legend(self):
        command = "show ap debug client-table"
        first = fixtures(1)[1][command].partition("\nHT_State")[0]
        last = fixtures(2)[1][command]
        with self.assertRaises(ParseError) as error:
            client_table(first + "\n" + last)
        self.assertEqual(error.exception.code, "TABLE_FOOTER_MISSING")
