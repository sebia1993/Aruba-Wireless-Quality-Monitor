"""Synthetic D06 output; not field validation."""
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from awqm.aos8 import ParseError
from awqm.monitor_ap_list import COMMAND, HEADER, monitor_ap_list
from awqm.collector import BASE_COMMANDS, command
from awqm.jobs import DETAIL_COMMANDS

AP = "DEMO-AP"
ROW = "02:00:00:00:00:01 DEMO-SSID 5GHz/44E/80MHz/HE no interfering disable 10/20 0/0 open 0 20 21 75 74 0 no 0 12 false false"
BLANK = "02:00:00:00:00:02(*) 6GHz/37S/160MHz/HE yes valid disable 1/2 0/0 unknown 0 0 0 0 0 0 no 0 --- --- ---"


def fixture(rows=(ROW, BLANK)):
    return "\n".join([COMMAND + " ap-name " + AP, "Monitored AP Table", "-----",
                      HEADER, " ".join(["---"] * 20), *rows,
                      "Start:0", f"Length:{len(rows)}", f"Total:{len(rows)}",
                      "Current max monitor size:2048", "(*): Non-transmitted BSSID"]) + "\n"


class MonitorAPTests(unittest.TestCase):
    def test_observation_and_empty(self):
        result = monitor_ap_list(fixture(), AP)
        self.assertEqual(result["row_count"], 2)
        self.assertEqual(result["rows"][0]["channel"], 44)
        self.assertEqual(result["rows"][0]["curr_rssi_raw"], 74)
        self.assertTrue(result["rows"][1]["non_transmitted_reported"])
        self.assertIsNone(result["rows"][1]["essid"])
        self.assertIsNone(result["rows"][1]["bss_color_raw"])
        self.assertTrue(result["reported_count_matched"])
        self.assertFalse(result["interference_cause_verified"])
        self.assertEqual(monitor_ap_list(fixture(()), AP)["rows"], [])

    def test_reject_partial_wrong_target_and_unsupported(self):
        raw = fixture()
        cases = (raw.replace("Start:0", "Start:1"), raw.replace("Length:2", "Length:1"),
                 raw.replace("Total:2", "Total:3"), raw.replace(AP, "OTHER-AP"),
                 raw.replace("Current max monitor size:2048", "Current max monitor size:1"),
                 raw.replace("(*): Non-transmitted BSSID", ""), fixture((ROW, ROW)),
                 raw.replace("44E/80MHz", "999E/80MHz"), raw.replace("10/20", "-1/20"),
                 raw.replace("0 20 21", "0 20"), raw.replace("12 false false", "64 false false"),
                 raw.replace("DEMO-SSID", "DEMO SSID"), raw.replace("cl-delay", "unknown"),
                 raw + "--More--", raw + "\x00", raw + "x" * 512_000)
        for case in cases:
            with self.subTest(length=len(case)), self.assertRaises(ParseError):
                monitor_ap_list(case, AP)

    def test_terminal_capture_with_wide_ssid_and_controller_node_prompt(self):
        prompt = "(TEST-MM) *[mynode] #"
        row = ROW.replace(" DEMO-SSID ", "     이웃 AP 5G      ").replace("75 74", "-75 -74")
        raw = prompt + fixture((row,)) + prompt
        observed, = monitor_ap_list(raw, AP)["rows"]
        self.assertEqual(observed["essid"], "이웃 AP 5G")
        self.assertEqual(observed["curr_rssi_raw"], -74)
        for bad in (raw.replace(AP, "OTHER"), raw + " trailing", raw.replace("이웃", "이\u202e웃")):
            with self.assertRaises(ParseError):
                monitor_ap_list(bad, AP)

    def test_probe_redaction_and_no_live_gate(self):
        with tempfile.TemporaryDirectory() as root:
            path = Path(root) / "monitor.txt"
            path.write_text(fixture(), encoding="utf-8")
            args = [sys.executable, "-m", "awqm.probe", "monitor-ap-list", str(path), "--ap-name", AP]
            result = subprocess.run(args, capture_output=True, text=True, check=True).stdout
            self.assertEqual(json.loads(result)["row_count"], 2)
            for private in (AP, "DEMO-SSID", "02:00:00:00:00:01", '"rows"'):
                self.assertNotIn(private, result)
            detail = json.loads(subprocess.run(args + ["--detail"], capture_output=True,
                                               text=True, check=True).stdout)
            self.assertEqual(detail["observation"]["rows"][0]["essid"], "DEMO-SSID")
            path.write_text(fixture().replace("Total:2", "Total:3"), encoding="utf-8")
            failed = subprocess.run(args, capture_output=True, text=True)
            self.assertEqual(failed.returncode, 2)
            self.assertNotIn(AP, failed.stderr)
        self.assertNotIn(COMMAND, BASE_COMMANDS)
        self.assertNotIn(COMMAND, DETAIL_COMMANDS)
        with self.assertRaises(ValueError):
            command(COMMAND)
