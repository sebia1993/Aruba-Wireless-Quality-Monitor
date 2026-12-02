"""Synthetic controls for selecting exactly one command table and its observed pages."""
import json
import unittest
from unittest.mock import Mock

from awqm.aos8 import ControllerSnapshot, active_details, associations, inventory, merge_radios, radio_summary
from awqm.cli_observation import LocalTable
from awqm.cli_response import offline_context, synthetic_context
from awqm.cli_tables import ArubaTableParser, TablePolicy, TableScanError, parse_cli_table
from test_aos8 import sample


TITLE = "AP Database"
HEAD = "Name      Status\n----      ------"
ONE = TITLE + "\n" + HEAD + "\nKNOWN     Up 3d\nTotal APs:1"
OTHER = "Health history\n--------------\nYear   Count\n----   -----\n2025   17\nTotal entries:1"


def parse(text, ctx=None):
    return parse_cli_table(text, title=TITLE, required=("name", "status"),
                           footer=r"Total APs:\s*(\d+)", policy=TablePolicy("test", "show ap database"),
                           context=ctx)


class SingleTableSelection(unittest.TestCase):
    def test_expected_schema_among_other_complete_blocks(self):
        wrong = OTHER.replace("Health history\n--------------", TITLE)
        plain = OTHER.replace("\n--------------", "")
        for first, last in ((wrong, OTHER), (OTHER, wrong), (plain, OTHER), (wrong, plain)):
            with self.subTest(first=first):
                result = parse("\n".join([first, ONE, last]))
                self.assertEqual(result.rows, [{"name": "KNOWN", "status": "Up 3d"}])
                self.assertEqual(result.diagnostics.dash_block_count, 3)
        with self.assertRaises(TableScanError) as issue:
            parse(OTHER + "\n(lab) #show ap active\n" + ONE)
        self.assertEqual(issue.exception.code, "CLI_RESPONSE_MIXED")

    def test_local_sink_contains_separate_and_selected_cells_only_in_that_run(self):
        ctx = offline_context("show ap database")
        self.assertIsNone(ctx.local_table)
        ctx.local_table = LocalTable(Mock(spec=["on_discard"]))
        result = parse(OTHER + "\n" + ONE, ctx)
        separate, selected = ctx.local_table.view()["blocks"]
        self.assertEqual((separate["kind"], separate["rows"]), ("separate", [["2025", "17"]]))
        self.assertEqual((selected["kind"], selected["rows"]), ("selected", [["KNOWN", "Up 3d"]]))
        public = json.dumps(result.diagnostics.to_dict())
        for data in ("2025", "KNOWN", "Up 3d"):
            self.assertNotIn(data, public)

    def test_correct_rows_survive_an_ambiguous_row_without_becoming_a_complete_observation(self):
        raw = ("AP Database\nName      Group     Status   IP Address\n"
               "----      -----     ------   ----------\n"
               "ABCDEFGH AB East    Up       192.0.2.7\n"
               "KNOWN     West      Up       192.0.2.8\nTotal APs:2")
        ctx = offline_context("show ap database")
        good, = inventory(raw, context=ctx)
        self.assertEqual(good["name"], "KNOWN")
        diag = ctx.diagnostics
        self.assertEqual((diag.raw_row_count, diag.declared_row_count, diag.parsed_record_count), (2, 2, 1))
        self.assertFalse(diag.batch_complete)
        self.assertEqual(diag.reason_code, "AMBIGUOUS_COLUMN_BOUNDARY")
        self.assertEqual(diag.drop_reasons, {"AMBIGUOUS_COLUMN_BOUNDARY": 1})

    def test_same_header_with_and_without_observed_continuation(self):
        page1 = ONE.partition("Total APs")[0]
        page2 = ONE.replace("KNOWN", "OTHER").replace("APs:1", "APs:2")
        complete = synthetic_context("show ap database", pager_break_offsets=(len(page1),))
        self.assertEqual(len(parse(page1 + page2, complete).rows), 2)
        for text, ctx in ((page1 + page2, offline_context("show ap database")),
                          (ONE + "\n" + ONE, synthetic_context("show ap database", pager_break_offsets=(len(ONE)+1,)))):
            with self.subTest(text=text), self.assertRaises(TableScanError) as issue:
                parse(text, ctx)
            self.assertEqual(issue.exception.code, "AMBIGUOUS_TABLE_BLOCKS")

    def test_multiple_whitespace_choices_require_a_unique_typed_split(self):
        # Offsets ±2 both meet whitespace. Only the second starts a valid IP.
        typed = ArubaTableParser.from_header("Name      IP Address", "----      ----------")
        self.assertEqual(typed.cells("ABCDEFGH AB 192.0.2.8"), ("ABCDEFGH AB", "192.0.2.8"))
        text = "AP Database\nName      Group\n----      -----\nABCDEFGH AB East"
        with self.assertRaises(TableScanError) as issue:
            parse_cli_table(text + "\nTotal APs:1", title=TITLE, required=("name", "group"),
                            footer=r"Total APs:(\d+)", policy=TablePolicy("test", "show ap database"))
        self.assertEqual(issue.exception.code, "AMBIGUOUS_COLUMN_BOUNDARY")

    def test_optional_sentinels_do_not_publish_an_invented_ip(self):
        fields = "Name      Status   IP Address    Wired MAC Address\n----      ------   ----------    -----------------"
        ctx = offline_context("show ap database")
        record, = inventory(TITLE+"\n"+fields+"\nKNOWN     Down     N/A           -\nTotal APs:1", context=ctx)
        self.assertIsNone(record["ip"])
        self.assertIsNone(record["mac"])
        self.assertEqual(ctx.diagnostics.optional_null_reasons["OPTIONAL_FIELD_SENTINEL"], 2)
        self.assertTrue(ctx.diagnostics.batch_complete)

    def test_radio_client_counts_use_the_selected_command_and_preserve_its_null(self):
        inv, active, radio, assoc = sample()
        text = radio.splitlines()
        self.assertNotIn("Clients", text[2])
        width = max(map(len, text)) + 2
        for value, expected in (("17", 17), ("N/A", None), ("0", 0)):
            with self.subTest(value=value):
                changed = list(text)
                for index, field in ((2, "Clients"), (3, "-------"), (4, value), (5, value)):
                    changed[index] = changed[index].ljust(width) + field
                records = radio_summary("\n".join(changed))
                snap = ControllerSnapshot("fixture", 120, inventory(inv), active_details(active), records, associations(assoc))
                radios, _ = merge_radios([snap])
                self.assertEqual([item.clients for item in radios], [expected, expected])
