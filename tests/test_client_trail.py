"""Synthetic single-client D09 fixtures, not field observations."""
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from awqm.aos8 import ParseError
from awqm.client_trail import COMMAND, MAX_ROWS, client_trail
from awqm.collector import BASE_COMMANDS, command
from awqm.jobs import DETAIL_COMMANDS

MAC = "02:00:00:00:00:01"
BSSID = "02:00:00:00:00:02"
STAMP = "Feb-29-2024 08:12:34"
EVENT = "AP-Down " + STAMP


def fixture(events=(EVENT,)):
    return "\n".join([
        "MAC BSSID ESSID AP-name VLAN Deauth-reason Alert",
        "--- --- --- --- --- --- ---",
        f"{MAC} {BSSID} DEMO-SSID DEMO-AP 10 AP-down Auth-failure",
        "Deauth Reason", "Reason Timestamp", "--- ---", *events,
        "Alert", "Reason Timestamp", "--- ---", "Auth-Failure " + STAMP,
        "Mobility Trail", "AP-name BSSID ESSID Timestamp", "--- --- --- ---",
        f"DEMO-AP {BSSID} DEMO-SSID {STAMP}",
    ]) + "\n"


class ClientTrailTests(unittest.TestCase):
    def test_reported_events_and_identity(self):
        data = client_trail("(DEMO) #" + COMMAND + " " + MAC + "\n" +
                            fixture((EVENT, EVENT)), MAC)
        self.assertEqual(data["row_count"], 4)
        self.assertEqual(data["rows"]["deauth"][0], data["rows"]["deauth"][1])
        self.assertEqual(data["rows"]["deauth"][0]["time_raw"], STAMP)
        self.assertEqual(data["summary"]["deauth_reason_raw"], "AP-down")
        self.assertTrue(data["target_row_matched"])
        for key, value in data.items():
            if key.endswith("_verified") or key == "field_validated":
                self.assertFalse(value, key)

    def test_invalid_layout_target_and_bounds(self):
        raw = fixture()
        for case in (raw.replace(MAC, BSSID), raw.replace("10 AP-down", "4095 AP-down"),
                     raw.replace("Feb-29-2024", "Feb-29-2023"),
                     raw.replace("08:12:34", "24:00:00"),
                     raw.replace("Deauth Reason", "Unexpected"),
                     raw.replace("AP-Down " + STAMP, ""),
                     raw.replace("DEMO-SSID", "DEMO SSID"),
                     raw + "--More--", raw + "Permission denied", raw + "\x00",
                     raw + raw, raw + "x" * 512_000,
                     COMMAND + " " + BSSID + "\n" + raw,
                     fixture((EVENT,) * (MAX_ROWS - 1))):
            with self.subTest(length=len(case)), self.assertRaises(ParseError):
                client_trail(case, MAC)
        self.assertEqual(client_trail(fixture((EVENT,) * (MAX_ROWS - 2)), MAC)["row_count"], MAX_ROWS)

    def test_probe_privacy_and_no_live_gate(self):
        with tempfile.TemporaryDirectory() as root:
            path = Path(root) / "fixture.txt"
            path.write_text(fixture(), encoding="utf-8")
            args = [sys.executable, "-m", "awqm.probe", "client-trail", str(path),
                    "--client-mac", MAC]
            output = subprocess.run(args, capture_output=True, text=True, check=True).stdout
            self.assertEqual(json.loads(output)["row_count"], 3)
            for private in (MAC, BSSID, STAMP, "DEMO-SSID", "DEMO-AP", "AP-down", '"rows"', '"summary"'):
                self.assertNotIn(private, output)
            detail = json.loads(subprocess.run(args + ["--detail"], capture_output=True,
                                               text=True, check=True).stdout)
            self.assertEqual(detail["observation"]["summary"]["client_mac"], MAC)
            path.write_text(fixture() + "--More--", encoding="utf-8")
            failed = subprocess.run(args, capture_output=True, text=True)
            self.assertEqual(failed.returncode, 2)
            self.assertNotIn(MAC, failed.stderr)
            self.assertNotIn("DEMO-SSID", failed.stderr)
        self.assertNotIn(COMMAND, BASE_COMMANDS)
        self.assertNotIn(COMMAND, DETAIL_COMMANDS)
        with self.assertRaises(ValueError):
            command(COMMAND)
