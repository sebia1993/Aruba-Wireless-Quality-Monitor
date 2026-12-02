"""Mixed-row, two-version fixtures for the documented AOS 8 CLI table families."""
import re
import unittest

from awqm.aos8 import ParseError, active_details, associations, cpu_load, inventory, radio_summary
from awqm.cli_response import offline_context
from awqm.client import bss_table, client_table
from awqm.rf_neighbors import arm_neighbors
from test_table_v2_client_neighbors import CLIENT_88, CLIENT_LEGEND, NEIGHBOR_88, fixed_table


def cases(modern):
    marker = "Down" if modern else "*"
    name = "name" if modern else "AP Name"
    phy = "6GHz" if modern else "dot11a"
    yield ("show ap radio-summary", radio_summary, "APs Radios information",
           {name: "LAB #1", "IP Address": "192.0.2.1", "Band": phy, "Mode": "AP:36",
            "EIRP/MaxEIRP": "14/21", "NF/U/I": "-96/ " + marker + "/ 4"}, "NF/U/I", "private-invalid",
           "utilization", "NF: noise floor\nTotal Radios:{}")
    inv = {"Group": "Lab Floor", "Name": "LAB #1", "Status": "Down", "AP Type": "635",
           "IP Address": marker, "Switch IP": "192.0.2.2", "Flags": ""}
    if modern:
        inv.update({"Standby IP": "", "Wired MAC Address": "02:00:00:00:00:01"})
    yield ("show ap database", inventory, "AP Database", inv, "Name", "", "ip",
           "Flags: A = active\nTotal APs:{}")
    details = {"Group": "Lab Floor", "Name": "LAB #1", "IP Address": "192.0.2.1"}
    if modern:
        details["Radio 2 Band Ch/EIRP/MaxEIRP/Clients"] = "AP:6GHz-HE:37/18/24/" + marker
    else:
        details.update({"11a Ch/EIRP/MaxEIRP": "36/15/22", "11a Clients": marker})
    yield ("show ap active", active_details, "Active AP Table", details, "Name", "", None,
           "Flags: A = active\nNum APs:{}")
    yield ("show ap bss-table", bss_table, "Aruba AP BSS Table",
           {"bss": "02:00:00:00:00:01", "ess": "Lab Floor", "ip": "192.0.2.1",
            ("band/ht-mode/bandwidth" if modern else "phy"): ("6GHz/HE/80MHz" if modern else "a-HT"),
            "type": "ap", "ch/EIRP/max-EIRP": "36/15/22", "cur-cl": marker, "ap name": "LAB #1", "fm": "T"},
           "cur-cl", "private-invalid", "clients", "Num APs:{}")
    yield ("show ap association", associations, "Association Table",
           {"Name": "LAB #1", "bssid": "02:00:00:00:00:01", "mac": "02:00:00:00:00:02",
            "auth": "y", "assoc": "y", "essid": "Lab Floor", "Flags": "", "aid": marker,
            "phy": "6GHz-HE" if modern else "a-VHT"},
           "aid", "private-invalid", "aid", "Num Clients:{}")
    client = {**CLIENT_88, "Rx_Rate": marker}
    if modern:
        client.update({"RX_Chains": "2 [0x5]", "Tx_Bytes": ""})
    yield ("show ap debug client-table", client_table, "Client Table", client, "Rx_Rate", "private-invalid",
           "rx_rate", "Total clients:{}" + CLIENT_LEGEND)
    neighbor = {**NEIGHBOR_88, "SNR": marker}
    if modern:
        neighbor["phy-type"] = "6GHz"
    yield ("show ap arm neighbors", arm_neighbors, "ARM Neighbors", neighbor, "SNR", "private-invalid",
           "snr", "Total neighbors:{}")


class ConversionStages(unittest.TestCase):
    def test_documented_layouts_after_cursor_motion_tab_and_wide_cell_pager(self):
        # The synthetic label has two two-column Hangul syllables. Widths here
        # are independent of the production display-width implementation.
        def width(value):
            return len(value) + sum(ch in "동관" for ch in value)

        for modern in (False, True):
            for command, parser, title, sample, _, _, _, footer in cases(modern):
                with self.subTest(command=command, modern=modern):
                    row = dict(sample)
                    text_column = next(k for k in row if k.lower() in ("name", "ap name", "ess", "essid", "group"))
                    row[text_column] = "동관#Lab"
                    widths = [(max(width(k), width(v)) // 8 + 2) * 8 for k, v in row.items()]

                    def line(values):
                        return "".join(v + " " * (w - width(v)) for v, w in zip(values, widths)).rstrip()

                    headers = line(row)
                    # A tab at the last display column, immediately before the
                    # next header, reaches the same tab stop as the prior padding.
                    headers = headers[:widths[0] - 1] + "\t" + headers[widths[0]:]
                    data = line(row.values()).replace("동관#Lab", "동\x1b[7m-- More --\x1b[0m관#Lab")
                    data = re.sub(" {4}", "\x1b[4C", data, count=1)
                    raw = "\r\n".join([title, "-" * len(title), headers,
                                       line(["-" * len(k) for k in row]), data, footer.format(1), "(lab) #"])
                    ctx = offline_context(command)
                    records = parser(raw, context=ctx)
                    self.assertEqual(len(records), 1)
                    self.assertEqual((ctx.diagnostics.raw_row_count, ctx.diagnostics.dropped_row_count), (1, 0))
                    if command != "show ap arm neighbors":  # Discovery ESSID is deliberately never retained.
                        self.assertIn("동관#Lab", records[0].values())

    def test_two_layouts_each_keep_valid_rows_and_count_schema_drops(self):
        for modern in (False, True):
            for command, parser, title, sample, key, invalid, optional, footer in cases(modern):
                with self.subTest(command=command, modern=modern):
                    bad = {**sample, key: invalid}
                    if "MAC" in bad:
                        bad["MAC"] = "02:00:00:00:00:77"
                    elif "BSSID" in bad:
                        bad["BSSID"] = "02:00:00:00:00:78"
                    raw = fixed_table(title, list(sample), [bad, sample]) + "\n" + footer.format(2)
                    raw = "\x1b[32m" + raw.replace("\n", "\r\n") + "\x1b[0m\r\n(lab) #"
                    ctx = offline_context(command)
                    rows = parser(raw, context=ctx)
                    self.assertEqual(len(rows), 1)
                    if optional is not None:
                        self.assertIsNone(rows[0][optional])
                    else:
                        radios = rows[0]["radios"] if modern else rows[0]["band_radios"]
                        self.assertIsNone(radios[0]["clients"])
                    diag = ctx.diagnostics
                    self.assertEqual((diag.received_row_count, diag.parsed_record_count, diag.dropped_row_count),
                                     (2, 1, 1))
                    expected = "REQUIRED_FIELD_EMPTY" if not invalid else "INVALID_NUMERIC_CAST"
                    self.assertEqual(diag.drop_reasons, {expected: 1})

    def test_no_valid_record_fails_with_schema_counts(self):
        for command, parser, title, sample, key, invalid, _, footer in cases(True):
            with self.subTest(command=command):
                bad = {**sample, key: invalid}
                raw = fixed_table(title, list(sample), [bad]) + "\n" + footer.format(1)
                ctx = offline_context(command)
                with self.assertRaises(ParseError) as issue:
                    parser(raw, context=ctx)
                self.assertEqual(issue.exception.code, "SCHEMA_VALIDATION_FAILED")
                self.assertEqual((ctx.diagnostics.parsed_record_count, ctx.diagnostics.dropped_row_count), (0, 1))

    def test_invalid_duplicate_does_not_establish_a_unique_client(self):
        rows = [CLIENT_88, {**CLIENT_88, "Tx_Rate": "invalid"},
                {**CLIENT_88, "MAC": "02:00:00:00:00:79"}]
        ctx = offline_context("show ap debug client-table")
        text = fixed_table("Client Table", list(CLIENT_88), rows) + CLIENT_LEGEND
        retained = client_table(text, context=ctx)
        self.assertEqual([item["client_mac"] for item in retained], ["02:00:00:00:00:79"])
        self.assertEqual(ctx.diagnostics.drop_reasons, {"INVALID_NUMERIC_CAST": 1, "DUPLICATE_RECORD": 1})

    def test_cpu_is_one_measurement_sample(self):
        ctx = offline_context("show cpuload")
        self.assertEqual(cpu_load("user 5%, system 10%, idle 85%", context=ctx), 15)
        self.assertEqual((ctx.diagnostics.parsed_record_count, ctx.diagnostics.dropped_row_count), (1, 0))
        ctx = offline_context("show cpuload")
        with self.assertRaises(ParseError):
            cpu_load("user N/A%, system 10%, idle 85%", context=ctx)
        self.assertEqual((ctx.diagnostics.parsed_record_count, ctx.diagnostics.dropped_row_count), (0, 1))

    def test_cpu_malformed_and_ambiguous_output_never_reports_healthy(self):
        for lines, drops in ((["CPU Load"], 0), (["user 1%, system 2%"], 1),
                             (["user 1%, system 2%, idle 97%", "user Down%, system 89%, idle 11%"], 2)):
            with self.subTest(lines=lines):
                ctx = offline_context("show cpuload")
                with self.assertRaises(ParseError) as err:
                    cpu_load("\n".join(lines), context=ctx)
                self.assertEqual(err.exception.code, "FIELD_INVALID")
                self.assertEqual(ctx.diagnostics.dropped_row_count, drops)
                self.assertNotEqual(ctx.diagnostics.to_dict()["structure"]["stage2"]["status"], "ok")

    def test_banded_active_and_bss_numeric_slash_fields_handle_na_atomically(self):
        for modern, command, column in ((False, "show ap active", "11a Ch/EIRP/MaxEIRP"),
                                        (True, "show ap active", "Radio 2 Band Ch/EIRP/MaxEIRP/Clients"),
                                        (True, "show ap bss-table", "ch/EIRP/max-EIRP"),
                                        (True, "show ap radio-summary", "EIRP/MaxEIRP")):
            _, parser, title, sample, _, _, _, footer = next(case for case in cases(modern) if case[0] == command)
            for invalid in (False, True):
                with self.subTest(command=command, modern=modern, invalid=invalid):
                    power = "unknown-number" if invalid else "N/A"
                    value = "N/A/" + power
                    if command != "show ap radio-summary":
                        value = "N/A/" + value
                    if column.startswith("Radio"):
                        value = "AP:6GHz-HE:" + value + "/2"
                    data = {**sample, column: value}
                    ctx = offline_context(command)
                    text = fixed_table(title, list(data), [data]) + "\n" + footer.format(1)
                    if invalid:
                        with self.assertRaises(ParseError):
                            parser(text, context=ctx)
                        self.assertEqual(ctx.diagnostics.drop_reasons, {"INVALID_NUMERIC_CAST": 1})
                    else:
                        result, = parser(text, context=ctx)
                        self.assertEqual(ctx.diagnostics.dropped_row_count, 0)
                        if command == "show ap bss-table":
                            self.assertIsNone(result["channel"])
