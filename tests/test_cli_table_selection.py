"""Synthetic controls for selecting exactly one command table and its observed pages."""
import json
import unittest
from unittest.mock import Mock

from awqm.aos8 import ControllerSnapshot, ParseError, active_details, associations, cpu_load, inventory, merge_radios, radio_summary
from awqm.cli_observation import LocalTable
from awqm.cli_response import offline_context, synthetic_context
from awqm.cli_tables import ArubaTableParser, TablePolicy, TableScanError, parse_cli_table
from test_aos8 import sample
from test_cli_schema_stages import cases
from test_table_v2_client_neighbors import fixed_table


TITLE = "AP Database"
HEAD = "Name      Status\n----      ------"
ONE = TITLE + "\n" + HEAD + "\nKNOWN     Up 3d\nTotal APs:1"
OTHER = "Health history\n--------------\nYear   Count\n----   -----\n2025   17\nTotal entries:1"
SPECTRUM_NOTES = ('AP followed by "^" indicates that spctrum monitoring is enable on the radio in AP mode',
                  'AP followed by "?" indicates that spctrum monitoring is enable on a radio that does not support it')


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

    def test_whitespace_inside_overflowing_name_preserves_the_neighboring_address(self):
        header = ("Name      IP Address        Status  Group\n"
                  "----      ----------        ------  -----")
        rows = ["ABCDEFGHI X 192.0.2.8       Up      East  Wing",
                "ABCDEFGHI X                 Down    West",
                "ABC DEF   N/A               Down    North",
                "ABC DEF                     Down    South"]
        ctx = offline_context("show ap database")
        records = inventory("\n".join((TITLE, header, *rows, "Total APs:4")), context=ctx)
        self.assertEqual([(r["name"], r["ip"], r["group"]) for r in records],
                         [("ABCDEFGHI X", "192.0.2.8", "East  Wing"),
                          ("ABCDEFGHI", None, "West"), ("ABC DEF", None, "North"),
                          ("ABC DEF", None, "South")])
        self.assertEqual(ctx.diagnostics.boundary_collision_count, 1)
        self.assertEqual(ctx.diagnostics.optional_null_reasons["OPTIONAL_FIELD_INVALID"], 1)
        self.assertTrue(ctx.diagnostics.batch_complete)

    def test_early_free_text_starts_where_the_preceding_address_ends(self):
        parser = ArubaTableParser.from_header("IP Address  Group", "----------  -----")
        self.assertEqual(parser.cells_with_collisions("192.0.2.1 X East  Wing"),
                         (("192.0.2.1", "X East  Wing"), 1))

    def test_compound_band_straddling_the_nominal_start_keeps_its_numeric_value(self):
        parser = ArubaTableParser.from_header("Group     Band", "-----     ----")
        self.assertEqual(parser.cells_with_collisions("Hall    5 GHz"), (("Hall", "5 GHz"), 1))

    def test_damaged_target_schema_cannot_be_skipped_in_favor_of_another_target(self):
        radio = sample()[2]
        damaged = radio.replace("NF/U/I", "N?/U/I")
        for first, last in ((damaged, radio), (radio, damaged)):
            ctx = offline_context("show ap radio-summary")
            with self.subTest(first_damaged=first == damaged):
                with self.assertRaises(ParseError) as error:
                    radio_summary(first + "\n" + last, context=ctx)
                self.assertEqual(error.exception.code, "TABLE_HEADER_UNRECOGNIZED")
                self.assertEqual(ctx.diagnostics.missing_columns, ("nf/u/i",))
                self.assertFalse(ctx.diagnostics.batch_complete)

    def test_same_title_band_counts_are_a_distinct_radio_summary_schema(self):
        radio = sample()[2]
        counts = "APs Radios information\nBand   Count\n----   -----\n5GHz   27\nTotal bands:1"
        for first, last in ((counts, radio), (radio, counts)):
            self.assertEqual([r["name"] for r in radio_summary(first + "\n" + last)],
                             ["DEMO-AP", "DEMO-AP"])

    def test_radio_unpaged_repeats_preserve_both_local_blocks_under_one_total(self):
        lines = sample()[2].splitlines()
        for repeated in (lines[:4], lines[2:4]):
            ctx = synthetic_context("show ap radio-summary")
            ctx.local_table = LocalTable(Mock(spec=["on_discard"]))
            with self.subTest(titled=len(repeated) == 4):
                text = "\n".join((*lines[:5], "", *repeated, *lines[5:]))
                records = radio_summary(text, context=ctx)
                self.assertEqual([r["channel"] for r in records], [44, 6])
                diag = ctx.diagnostics
                self.assertTrue(diag.batch_complete)
                self.assertEqual((diag.raw_row_count, diag.parsed_record_count, diag.declared_row_count), (2, 2, 2))
                self.assertEqual((diag.page_transition_count, diag.repeated_headers_accepted), (0, 1))
                blocks = ctx.local_table.view()["blocks"]
                self.assertEqual([(b["kind"], len(b["rows"])) for b in blocks], [("selected", 1), ("repeated", 1)])
                self.assertEqual([b["rows"][0][b["columns"].index("mode")] for b in blocks], ["AP:44+", "AP:6"])

    def test_resized_radio_blocks_require_one_matching_total_from_an_attributed_response(self):
        title, rule, header, separator, first, second, total = sample()[2].splitlines()
        command = "show ap radio-summary"
        first_page = [title, rule, header, separator, first, *SPECTRUM_NOTES]
        second_page = ["   " + line for line in (header, separator, second)]
        for declared, code in ((1, "TABLE_ROW_COUNT_MISMATCH"), (3, "TABLE_ROW_COUNT_MISMATCH"),
                               (None, "AMBIGUOUS_TABLE_BLOCKS")):
            footer = [] if declared is None else [f"Total Radios:{declared}"]
            ctx = synthetic_context(command)
            with self.subTest(declared=declared), self.assertRaises(ParseError) as issue:
                radio_summary("\n".join(first_page + second_page + footer), context=ctx)
            self.assertEqual(issue.exception.code, code)
            self.assertFalse(ctx.diagnostics.batch_complete)
            self.assertEqual((ctx.diagnostics.received_row_count, ctx.diagnostics.declared_row_count), (2, declared))
            self.assertEqual(ctx.diagnostics.repeated_headers_accepted, 0)
        for ctx in (offline_context(command), synthetic_context(command, prompt_status="lost"),
                    synthetic_context(command, echo_status="mismatch")):
            with self.subTest(source=ctx.evidence), self.assertRaises(ParseError):
                radio_summary("\n".join([*first_page, *second_page, total]), context=ctx)

    def test_combined_total_does_not_override_invalid_fields_or_duplicate_physical_radios(self):
        inv, active, text, _ = sample()
        title, rule, header, separator, first, second, total = text.splitlines()
        first_block = [title, rule, header, separator, first, *SPECTRUM_NOTES]
        def collect(second_row, ctx):
            second_block = ["  " + line for line in (header, separator, second_row)]
            return radio_summary("\n".join([*first_block, *second_block, total]), context=ctx)

        ctx = synthetic_context("show ap radio-summary")
        rows = collect(second.replace("AP:6", "XX:6"), ctx)
        self.assertEqual(ctx.diagnostics.declared_row_count, 2)
        self.assertEqual([r["channel"] for r in rows], [44])
        self.assertEqual(ctx.diagnostics.dropped_row_count, 1)
        self.assertFalse(ctx.diagnostics.batch_complete)

        rows = collect(first, synthetic_context("show ap radio-summary"))
        snapshot = ControllerSnapshot("WLC-1", 120, inventory(inv), active_details(active), rows)
        observations, conflicts = merge_radios([snapshot])
        self.assertEqual(observations, [])
        self.assertEqual([issue["reason"] for issue in conflicts], ["duplicate physical radio"])

    def test_resized_radio_count_uses_every_received_row_beyond_local_display_limits(self):
        title, rule, header, separator, first, second, _ = sample()[2].splitlines()
        # Two reports per AP; the backend must include rows beyond the UI preview cap.
        def radios(template):
            return [template.replace("DEMO-AP", f"AP-{index:04d}") for index in range(300)]

        ctx = synthetic_context("show ap radio-summary")
        ctx.local_table = LocalTable(Mock(spec=["on_discard"]))
        first_group = [title, rule, header, separator, *radios(first)]
        second_group = [" " + line for line in (header, separator, *radios(second))]
        records = radio_summary("\n".join([*first_group, *SPECTRUM_NOTES, *second_group, "Total Radios:600"]), context=ctx)
        self.assertEqual([(r["name"], r["channel"]) for r in records],
                         [(f"AP-{index:04d}", channel) for channel in (44, 6) for index in range(300)])
        self.assertEqual((ctx.diagnostics.raw_row_count, ctx.diagnostics.parsed_record_count,
                          ctx.diagnostics.declared_row_count, ctx.diagnostics.repeated_headers_accepted), (600, 600, 600, 1))
        self.assertTrue(ctx.diagnostics.batch_complete)

    def test_spectrum_mode_explanations_decorate_only_the_following_header(self):
        title, rule, header, separator, first, second, total = sample()[2].splitlines()
        notes = SPECTRUM_NOTES
        for prefix, repeated in (
                ([], [*notes, "", header, separator]),
                ([*notes, ""], [*notes, title, rule, header, separator]),
                ([], [title, rule, *notes, header, separator]),
                ([], [*(line + r"\r" for line in notes), header, separator])):
            ctx = synthetic_context("show ap radio-summary")
            ctx.local_table = LocalTable(Mock(spec=["on_discard"]))
            with self.subTest(prefix=bool(prefix), repeated=repeated[0]):
                frame = [*prefix, title, rule, header, separator, first, *repeated, second, *notes, total]
                records = radio_summary("\r\n".join(frame), context=ctx)
                self.assertEqual([r["channel"] for r in records], [44, 6])
                diag = ctx.diagnostics
                self.assertEqual((diag.page_transition_count, diag.repeated_headers_accepted), (0, 1))
                self.assertEqual((diag.raw_row_count, diag.parsed_record_count, diag.declared_row_count), (2, 2, 2))
                self.assertTrue(diag.batch_complete)
                blocks = ctx.local_table.view()["blocks"]
                self.assertEqual([(b["kind"], len(b["rows"])) for b in blocks], [("selected", 1), ("repeated", 1)])
                self.assertEqual([b["rows"][0][b["columns"].index("mode")] for b in blocks], ["AP:44+", "AP:6"])

    def test_spectrum_note_at_a_real_pager_keeps_the_observed_page_count(self):
        title, rule, header, sep, first, second, total = sample()[2].splitlines()
        page1 = "\n".join([title, rule, header, sep, first]) + "\n"
        page2 = "\n".join([*SPECTRUM_NOTES, header, sep, second, total])
        ctx = synthetic_context("show ap radio-summary", pager_break_offsets=(len(page1),))
        self.assertEqual(len(radio_summary(page1 + page2, context=ctx)), 2)
        self.assertEqual((ctx.diagnostics.page_transition_count, ctx.diagnostics.repeated_headers_accepted), (1, 1))

    def test_spectrum_explanations_do_not_override_other_boundaries(self):
        title, rule, header, sep, first, second, total = sample()[2].splitlines()
        caret, question = SPECTRUM_NOTES
        for between in ([caret], [question, caret], [caret, question + " changed"],
                        ["NF: noise floor", caret, question], ["Total Radios:1", caret, question],
                        [caret, "(LAB) #show ap active", question]):
            with self.subTest(between=between):
                ctx = synthetic_context("show ap radio-summary")
                frame = [title, rule, header, sep, first, *between, header, sep, second, total]
                with self.assertRaises(ParseError):
                    radio_summary("\n".join(frame), context=ctx)
                self.assertFalse(ctx.diagnostics.batch_complete)
        # A recognized pair is also a valid terminal legend. Without a new header
        # the scanner must not silently resume consuming rows after it.
        ctx = synthetic_context("show ap radio-summary")
        with self.assertRaises(ParseError):
            radio_summary("\n".join([title, rule, header, sep, first, caret, question, second, total]), context=ctx)

    def test_radio_unpaged_repeats_require_populated_groups_and_one_matching_total(self):
        title, underline, header, separator, first, second, total = sample()[2].splitlines()
        repeat = [header, separator]
        cases = {
            "empty first": [*repeat, first, second, total],
            "empty last": [first, second, *repeat, total],
            "empty middle": [first, *repeat, *repeat, second, total],
            "missing total": [first, *repeat, second],
            "short total": [first, *repeat, second, "Total Radios:1"],
            "two totals": [first, "Total Radios:1", *repeat, second, "Total Radios:1"],
            "closing legend": [first, "NF: Noise Floor(dBm)", *repeat, second, total],
            "different layout": [first, " " + header, " " + separator, second, total],
            "foreign table": [first, OTHER, *repeat, second, total],
            "different command": [first, "(lab) #show ap active", *repeat, second, total],
        }
        for label, body in cases.items():
            with self.subTest(label=label):
                ctx = synthetic_context("show ap radio-summary")
                with self.assertRaises(ParseError):
                    radio_summary("\n".join([title, underline, *repeat, *body]), context=ctx)
                self.assertFalse(ctx.diagnostics.batch_complete)
                self.assertEqual(ctx.diagnostics.repeated_headers_accepted, 0)

    def test_pager_after_radio_legends_cannot_reopen_the_table_body(self):
        radio = sample()[2].splitlines()
        for legend in ("NF: noise floor", "TD/TM/TC: transmit time"):
            for repeated in (radio[:4], radio[2:4]):
                page1 = "\n".join((*radio[:5], legend, ""))
                page2 = "\n".join((*repeated, *radio[5:]))
                ctx = synthetic_context("show ap radio-summary", pager_break_offsets=(len(page1),))
                with self.subTest(legend=legend, titled=len(repeated) == 4):
                    with self.assertRaises(ParseError) as error:
                        radio_summary(page1 + page2, context=ctx)
                    self.assertEqual(error.exception.code, "AMBIGUOUS_TABLE_BLOCKS")
                    self.assertEqual(ctx.diagnostics.repeated_headers_accepted, 0)
                    self.assertFalse(ctx.diagnostics.batch_complete)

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

    def test_cpu_control_never_authorizes_collection_from_an_unconfirmed_command(self):
        line = "user 5%, system 10%, idle 85%"
        for text, ctx, reason in (
            ("(lab) #show ap radio-summary\n" + line + "\n(lab) #", offline_context("show cpuload"), "CLI_RESPONSE_MIXED"),
            ("show unsupported-cpu-view\n" + line, offline_context("show cpuload"), "CLI_RESPONSE_MIXED"),
            (line, synthetic_context("show cpuload", prompt_status="lost"), "CLI_BOUNDARY_UNCONFIRMED"),
            (line, synthetic_context("show cpuload", echo_status="mismatch"), "CLI_RESPONSE_MIXED"),
            (line, synthetic_context("show ap radio-summary"), "CLI_RESPONSE_MIXED"),
            (line, offline_context("show ap radio-summary"), "CLI_RESPONSE_MIXED"),
            (line.replace(", system", ",\nsystem"), offline_context("show cpuload"), "FIELD_INVALID"),
        ):
            with self.subTest(reason=reason):
                with self.assertRaises(ParseError) as error:
                    cpu_load(text, context=ctx)
                self.assertEqual(error.exception.code, reason)
                self.assertFalse(ctx.diagnostics.batch_complete)
        self.assertEqual(cpu_load("(lab) #show cpuload\n" + line + "\n(lab) #"), 15)

    def test_optional_components_increment_the_reason_when_the_observation_is_missing(self):
        for command, column, normal, incomplete, reason in (
            ("show ap radio-summary", "Mode", "AP:36", "AP:-", "OPTIONAL_FIELD_SENTINEL"),
            ("show ap active", "Radio 2 Band Ch/EIRP/MaxEIRP/Clients", "AP:6GHz-HE:37/18/24/2",
             "AP:6GHz-HE:-/18/24/2", "OPTIONAL_FIELD_SENTINEL"),
            ("show ap bss-table", "ch/EIRP/max-EIRP", "36/15/22", "-/15/22", "OPTIONAL_FIELD_SENTINEL"),
            ("show ap arm neighbors", "Last Update (Total updates)", "2026-12-01 10:00:10(7)",
             "2026-12-01 10:00:10", "OPTIONAL_FIELD_ABSENT"),
        ):
            _, parser, title, source, _, _, _, footer = next(item for item in cases(True) if item[0] == command)
            counts = []
            for value in (normal, incomplete):
                row = {**source, column: value}
                ctx = offline_context(command)
                parser(fixed_table(title, list(row), [row]) + "\n" + footer.format(1), context=ctx)
                counts.append(ctx.diagnostics.optional_null_reasons.get(reason, 0))
                self.assertTrue(ctx.diagnostics.batch_complete)
            with self.subTest(command=command):
                self.assertEqual(counts[1], counts[0] + 1)

    def test_all_seven_profiles_keep_known_values_and_identify_invalid_optional_cells(self):
        profiles = {
            "show ap radio-summary": ("Clients", "19", "bad", "clients", 19),
            "show ap database": ("Standby IP", "192.0.2.18", "bad", "standby_ip", "192.0.2.18"),
            "show ap bss-table": ("cur-cl", "8", "bad", "clients", 8),
            "show ap association": ("aid", "17", "bad", "aid", 17),
            "show ap debug client-table": ("Rx_Rate", "144", "bad", "rx_rate", 144),
            "show ap arm neighbors": ("SNR", "38", "bad", "snr", 38),
        }
        for modern in (False, True):
            for command, parser, title, source, _, _, _, footer in cases(modern):
                if command == "show ap active":
                    key = "Radio 2 Band Ch/EIRP/MaxEIRP/Clients" if modern else "11a Clients"
                    prefix = "AP:6GHz-HE:37/18/24/" if modern else ""
                    good, bad, field, expected = prefix + "5", prefix + "bad", "clients", 5
                else:
                    key, good, bad, field, expected = profiles[command]
                with self.subTest(command=command, modern=modern):
                    for cell, value, invalid in ((good, expected, 0), (bad, None, 1)):
                        source = {**source, key: cell}
                        ctx = offline_context(command)
                        ctx.local_table = LocalTable(Mock(spec=["on_discard"]))
                        record, = parser(fixed_table(title, list(source), [source]) + "\n" + footer.format(1),
                                         context=ctx)
                        block, = ctx.local_table.view()["blocks"]
                        cells, = block["rows"]
                        self.assertEqual(cells[block["columns"].index(key.lower())], cell)
                        if command == "show ap active":
                            record, = record["radios" if modern else "band_radios"]
                        self.assertEqual(record[field], value)
                        self.assertEqual(ctx.diagnostics.optional_null_reasons.get("OPTIONAL_FIELD_INVALID", 0), invalid)
                        self.assertTrue(ctx.diagnostics.batch_complete)
