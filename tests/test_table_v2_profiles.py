"""Synthetic captures based on HPE AOS 8 CLI-Bank, with additional compatibility spellings."""
import unittest

from awqm.aos8 import ParseError, active_details, associations, cpu_load, inventory, radio_summary
from awqm.cli_response import offline_context
from awqm.client import bss_table


def capture(title, fields, footer, *, legends=()):
    """Render header-length dashes while allowing longer values and empty cells."""
    widths = [max(len(header), len(value)) + 3 for header, value in fields]

    def line(values):
        return "".join(value.ljust(width) for value, width in zip(values, widths)).rstrip()

    labels = [header for header, _ in fields]
    values = [value for _, value in fields]
    return "\n".join((*legends, title, "-" * len(title), line(labels),
                      line(["-" * len(header) for header in labels]), line(values), footer))


class VersionedTableProfiles(unittest.TestCase):
    def test_radio_old_new_and_compatibility_band_names(self):
        for heading, label, expected in (("Name", "5", "5GHz"), ("AP Name", "6GHz", "6GHz"),
                                         ("Name", "dot11g", "2.4GHz"), ("Name", "dot11a", "5GHz")):
            with self.subTest(label=label):
                text = capture("APs Radios information", [(heading, "LAB WEST"), ("Group", "LAB"),
                    ("AP Type", "635"), ("IP Address", "192.0.2.18"), ("Band", label), ("Mode", "AP:36"),
                    ("EIRP/Max EIRP", "15/21"), ("NF/U/I", "-96/ 70/ 4"), ("Clients", "11")],
                    "NF: noise floor\nTotal Radios:1")
                row = radio_summary(text)[0]
                self.assertEqual((row["band"], row["clients"], row["utilization"]), (expected, 11, 70))

    def test_inventory_base_and_extended_without_fabricated_wired_identity(self):
        common = [("Name", "LAB-WEST"), ("Group", "Training Room"), ("AP Type", "535"),
                  ("IP Address", "192.0.2.7"), ("Status", "Up 12d:4h:10m"), ("Flags", ""),
                  ("Switch IP", "192.0.2.1"), ("Standby IP", "")]
        for extra, expected in (([], None), ([("Wired MAC Address", "02:00:00:00:00:07")], "02:00:00:00:00:07")):
            with self.subTest(extended=bool(extra)):
                text = capture("AP Database", [*common, *extra], "Flags: U = Unprovisioned\nTotal APs:1")
                row = inventory(text, context=offline_context("show ap database"))[0]
                self.assertEqual((row["status"], row["flags"], row["standby_ip"]), ("Up 12d:4h:10m", "", None))
                self.assertEqual(row["mac"], expected)
                if not extra:
                    with self.assertRaises(ParseError):
                        inventory(text, context=offline_context("show ap database long"))

    def test_reordered_blank_first_column_and_trailing_capture_boundary(self):
        fields = [("Flags", ""), ("Name", "LAB"), ("Group", "Training Room"), ("AP Type", "535"),
                  ("IP Address", "192.0.2.7"), ("Status", "Down"), ("Switch IP", "192.0.2.1"), ("Standby IP", "")]
        text = capture("AP Database", fields, "Total APs:1")
        self.assertEqual(inventory(text)[0]["group"], "Training Room")
        lines = text.splitlines()
        with self.assertRaises(ParseError):
            inventory("\n".join([*lines[:-1], "", lines[-2], "Total APs:2"]))

    def test_copied_inventory_with_echo_prompt_and_mid_cell_pager(self):
        text = capture("AP Database", [("Name", "LAB-WEST"), ("Group", "Training Room"),
            ("AP Type", "535"), ("IP Address", "192.0.2.7"), ("Status", "Up 2d"),
            ("Switch IP", "192.0.2.1"), ("Standby IP", "")], "Total APs:1")
        text = text.replace("Training Room", "Training\x1b[7m-- More --\x1b[0m" + "\b"*10 + " "*10 + "\b"*10 + " Room")
        body = "(lab) [test] #show ap database\r\n" + text.replace("\n", "\r\n") + "\r\n(lab) >"
        self.assertEqual(inventory(body, context=offline_context("show ap database"))[0]["group"], "Training Room")
        with self.assertRaises(ParseError):
            inventory(body.replace("#show ap database", "#show ap association"))

    def test_active_numbered_columns_and_band_columns(self):
        common = [("Name", "LAB WEST"), ("Group", "LAB"), ("IP Address", "192.0.2.7")]
        for number, label in ((0, "5GHz"), (2, "6GHz")):
            fields = [*common, ("Radio 1 Band Ch/EIRP/MaxEIRP/Clients", ""),
                      (f"Radio {number} Band Ch/EIRP/MaxEIRP/Clients", f"AP:{label}-HE:37/16/20/4")]
            text = capture("Active AP Table", fields, "Flags: A = Active\nNum APs:1")
            row = active_details(text, context=offline_context("show ap active"))[0]
            self.assertEqual((row["roles"], row["radios"][0]["radio_id"], row["radios"][0]["band"]),
                             ([], number, label))
        text = capture("Active AP Table", [*common, ("11a Ch/EIRP/MaxEIRP", "AP:VHT:44+/12/21"),
                        ("11g Clients", "0"), ("11g Ch/EIRP/MaxEIRP", "AP:HT:6/9/18"),
                        ("11a Clients", "5")], "Num APs:1")
        row = active_details(text)[0]
        self.assertEqual(row["radios"], [])
        self.assertEqual([(item["band"], item["channel"], item["clients"]) for item in row["band_radios"]],
                         [("2.4GHz", 6, 0), ("5GHz", 44, 5)])

    def test_bss_two_layouts_and_unqualified_band(self):
        for heading, value, expected in (("phy", "a-VHT", "5GHz"),
                                         ("band/ht-mode/bandwidth", "6GHz/HE/80MHz", "6GHz"),
                                         ("band", "2.4GHz", "2.4GHz")):
            with self.subTest(heading=heading):
                fields = [("bss", "02:00:00:00:00:18"), ("ess", "Guest  Lab"), ("port", "1/1"),
                          ("ip", "192.0.2.18"), (heading, value), ("ch/EIRP/max-EIRP", "36/16/22"),
                          ("type", "ap"), ("cur-cl", "2"), ("ap name", "LAB A"), ("fm", "T")]
                if heading != "phy":
                    fields += [("flags", ""), ("cluster", ""), ("datazone", "no")]
                text = capture("Aruba AP BSS Table", fields, "Num APs:1\nNum Associations:2",
                               legends=("fm : T-Tunnel", "cluster : A-AAC"))
                row = bss_table(text)[0]
                self.assertEqual((row["bssid"], row["ssid"], row["band"]),
                                 ("02:00:00:00:00:18", "Guest  Lab", expected))

    def test_association_preserves_old_and_new_phy_labels(self):
        for phy in ("a-VHT-80sgi-2ss", "6GHz-HE-80-2ss"):
            fields = [("AP Name", "LAB-AP"), ("bssid", "02:00:00:00:00:18"),
                      ("mac", "02:00:00:00:01:18"), ("auth", "y"), ("assoc", "y"),
                      ("essid", "Guest  Lab"), ("phy", phy), ("Flags", "A"), ("phy_cap", phy)]
            text = capture("Association Table", fields, "Num Clients:1\nTotal num of single-band only clients:0",
                           legends=("Flags: A: Active", "PHY Details: HT : High throughput"))
            row = associations(text)[0]
            self.assertEqual((row["ssid"], row["phy"], row["phy_cap"]), ("Guest  Lab", phy, phy))

    def test_cpu_decimals_errors_and_cli_envelope(self):
        self.assertEqual(cpu_load("(lab) #show cpuload\r\nUser 1%, System 2%, Idle 97%\r\n(lab) #"), 3)
        for raw in ("user .%, system 7%, idle 91%", "user 1%, system 2%, idle 110%"):
            with self.assertRaises(ParseError):
                cpu_load(raw)
