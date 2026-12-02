"""Invented AOS 8 fixtures using the client-table and ARM neighbors CLI-Bank headers."""
import unittest

from awqm.aos8 import ParseError
from awqm.cli_response import offline_context
from awqm.client import client_table
from awqm.rf_neighbors import arm_neighbors


def fixed_table(title, fields, rows):
    widths = [max(len(name), *(len(row.get(name, "")) for row in rows)) + 2 for name in fields]

    def line(values):
        return "".join(value.ljust(width) for value, width in zip(values, widths)).rstrip()

    return "\n".join([
        title, "-" * len(title), line(fields), line(["-" * len(name) for name in fields]),
        *(line([row.get(name, "") for name in fields]) for row in rows),
    ])


CLIENT_88 = {
    "MAC": "02:00:00:00:00:11", "ESSID": "Synthetic  Guest", "BSSID": "02:00:00:00:00:21",
    "Assoc_State": "Associated", "HT_State": "", "AID": "0x21", "PS_State": "Awake",
    "UAPSD": "", "Tx_Pkts": "41", "Rx_Pkts": "59", "PS_Qlen": "0", "Tx_Retries": "3",
    "Tx_Rate": "150", "Rx_Rate": "144", "Last_ACK_SNR": "29", "Last_Rx_SNR": "28",
    "TX_Chains": "2 [0x5]", "Tx_Timestamp": "Tue Dec  1 10:00:00 2026",
    "Rx_Timestamp": "Tue Dec  1 10:00:02 2026", "MFP Status (C,R)": "(1,0)",
    "Idle time": "3", "Client health (C/R)": "81/89",
}
CLIENT_LEGEND = ("\nUAPSD:(VO,VI,BK,BE,Max SP,Q Len)\n"
                 "HT_State shows client's original capabilities (not operational capabilities)")

NEIGHBOR_88 = {
    "BSSID": "02:00:00:00:00:41", "ESSID": "Synthetic  Guest", "Channel": "44",
    "SNR": "32", "Tx-power": "12", "PL (dB)": "78", "AP Flags": "Indirect",
    "Last Update (Total updates)": "2026-12-01 10:00:00",
}
NEIGHBOR_LEGEND = "BSSID: BSSID of discovered radio\nLast Update: time of last reported update\n"


class DetailTableTests(unittest.TestCase):
    def test_88_client_preserves_spaced_chains_timestamp_and_empty_cells(self):
        raw = fixed_table("Client Table", list(CLIENT_88), [CLIENT_88]) + CLIENT_LEGEND
        row, = client_table(raw)
        self.assertEqual(row["ssid"], "Synthetic  Guest")
        self.assertEqual(row.get("tx_chains"), "2 [0x5]")
        self.assertEqual(row.get("tx_timestamp"), "Tue Dec  1 10:00:00 2026")
        self.assertEqual(row.get("rx_timestamp"), "Tue Dec  1 10:00:02 2026")
        self.assertIsNone(row.get("rx_chains"))
        self.assertIsNone(row["tx_bytes"])

    def test_810_client_with_extended_reordered_columns_and_paging(self):
        data = {"RX_Chains": "3 [0x7]", "Tx_Bytes": "12345", **CLIENT_88, "Rx_Bytes": "23456"}
        raw = fixed_table("Client Table", list(data), [data]) + CLIENT_LEGEND
        raw = raw.replace("Synthetic  Guest", "Synthe\x1b[7m-- More --\x1b[0m" + "\b"*10 + " "*10 + "\b"*10 + "tic  Guest")
        raw = "\x1b[32m" + raw.replace("\n", "\r\n") + "\x1b[0m\r\n(lab) >"
        ctx = offline_context("show ap debug client-table")
        row, = client_table(raw, context=ctx)
        self.assertEqual((row["ssid"], row["rx_chains"]), ("Synthetic  Guest", "3 [0x7]"))
        self.assertEqual((row["tx_bytes"], row["rx_bytes"]), (12345, 23456))
        self.assertEqual(ctx.diagnostics.received_row_count, 1)

    def test_shifted_bssid_keeps_the_whole_identifier_and_adjacent_ssid(self):
        raw = fixed_table("Client Table", list(CLIENT_88), [CLIENT_88]) + CLIENT_LEGEND
        raw = raw.replace("  02:00:00:00:00:21  Associated", " 02:00:00:00:00:21   Associated")
        row, = client_table(raw)
        self.assertEqual((row["ssid"], row["bssid"]), ("Synthetic  Guest", "02:00:00:00:00:21"))

    def test_reordered_client_ssid_can_begin_with_total(self):
        data = {"ESSID": "Total Guest", **{k: v for k, v in CLIENT_88.items() if k != "ESSID"}}
        raw = fixed_table("Client Table", list(data), [data]) + CLIENT_LEGEND
        self.assertEqual([row["ssid"] for row in client_table(raw)], ["Total Guest"])

    def test_88_neighbor_without_phy_or_update_count(self):
        raw = NEIGHBOR_LEGEND + fixed_table("ARM Neighbors", list(NEIGHBOR_88), [NEIGHBOR_88])
        row, = arm_neighbors(raw)
        self.assertEqual(row["primary_channel"], 44)
        self.assertIsNone(row["band"])
        self.assertEqual(row["last_update_raw"], "2026-12-01 10:00:00")
        self.assertIsNone(row["total_updates"])
        self.assertFalse(row["timestamp_verified"])

    def test_810_neighbor_accepts_both_phy_positions_and_blank_update(self):
        data = {**NEIGHBOR_88, "phy-type": "6GHz", "Channel": "37+",
                "Last Update (Total updates)": "2026-12-01 10:00:01(7)"}
        passive = {**data, "BSSID": "02:00:00:00:00:42", "AP Flags": "Passive",
                   "Last Update (Total updates)": ""}
        for position in (2, 3):
            fields = list(NEIGHBOR_88)
            fields.insert(position, "phy-type")
            raw = NEIGHBOR_LEGEND + fixed_table("ARM Neighbors", fields, [data, passive])
            raw += "\r\n(lab) #"
            ctx = offline_context("show ap arm neighbors")
            with self.subTest(position=position):
                first, second = arm_neighbors(raw, context=ctx)
                self.assertEqual((first["band"], first["primary_channel"]), ("6GHz", 37))
                self.assertEqual(first["total_updates"], 7)
                self.assertIsNone(second["last_update_raw"])
                self.assertEqual(ctx.diagnostics.received_row_count, 2)

    def test_leading_blanks_and_optional_detail_totals(self):
        for parse, command, title, record, legend, label in (
            (client_table, "show ap debug client-table", "Client Table", CLIENT_88, CLIENT_LEGEND, "clients"),
            (arm_neighbors, "show ap arm neighbors", "ARM Neighbors", NEIGHBOR_88, "", "neighbors"),
        ):
            lines = fixed_table(title, list(record), [record]).splitlines()
            header = "\n".join(lines[:-1]) + "\n \t\n\n"
            row = lines[-1]
            for observed, declared in ((1, 1), (0, 0), (0, 2), (1, 2)):
                with self.subTest(title=title, observed=observed, declared=declared):
                    raw = header + (row if observed else "") + f"\n\nTotal {label}: {declared}" + legend
                    ctx = offline_context(command)
                    if observed == declared:
                        self.assertEqual(len(parse(raw, context=ctx)), observed)
                    else:
                        with self.assertRaises(ParseError) as failure:
                            parse(raw, context=ctx)
                        self.assertEqual(failure.exception.code, "TABLE_ROW_COUNT_MISMATCH")
                    self.assertEqual(ctx.diagnostics.received_row_count, observed)
                    self.assertEqual(ctx.diagnostics.declared_row_count, declared)
            # An unrelated secondary count remains a section boundary.
            self.assertEqual(len(parse(header + row + "\nTotal packets: 500" + legend)), 1)

    def test_detail_failures_identify_missing_headers_and_client_completion(self):
        bad = fixed_table("ARM Neighbors", list(NEIGHBOR_88), [NEIGHBOR_88]).replace("Tx-power", "Tx-other")
        with self.assertRaises(ParseError) as mismatch:
            arm_neighbors(bad)
        self.assertEqual(mismatch.exception.code, "TABLE_HEADER_UNRECOGNIZED")
        with self.assertRaises(ParseError) as truncated:
            client_table(fixed_table("Client Table", list(CLIENT_88), [CLIENT_88]))
        self.assertEqual(truncated.exception.code, "TABLE_FOOTER_MISSING")
