"""C08 invented local fixtures; never treat reported history as live state."""
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from awqm.aos8 import ParseError
from awqm.cluster_history import COMMAND, LEGEND, MAX_ROWS, cluster_history
from awqm.collector import BASE_COMMANDS, command
from awqm.jobs import DETAIL_COMMANDS

A = "Tue Jan  2 03:04:05 2024 192.0.2.1 CONNECTED HRPC"
B = "Tue Jan  2 03:04:06 2024 192.0.2.1 DISCONNECTED HMPD"


def fixture(*rows, version=4):
    return "\n".join(["Cluster History", "-----", "---LEGEND---",
                      *[c + " - EXAMPLE" for c in LEGEND], "-----",
                      f"TIME IPv{version} Address STATUS REASON",
                      "---- ---- ---- ----", *rows]) + "\n"


class ClusterHistoryTests(unittest.TestCase):
    def test_raw_order_and_no_current_state(self):
        result = cluster_history("#" + COMMAND + "\n" + fixture(A, B, A))
        self.assertEqual(result["command_id"], "C08")
        self.assertEqual(result["row_count"], 3)
        self.assertEqual(result["rows"][0], result["rows"][2])
        self.assertEqual(result["rows"][1]["reason_raw"], "HMPD")
        self.assertEqual(result["rows"][1]["status_raw"], "DISCONNECTED")
        self.assertEqual(result["rows"][0]["time_raw"], "Tue Jan  2 03:04:05 2024")
        for name in ("field_validated", "row_count_verified", "event_timezone_verified",
                     "event_identity_verified", "source_wlc_verified", "sample_time_verified",
                     "peer_state_verified", "service_impact_verified"):
            self.assertFalse(result[name], name)

    def test_ipv6_and_calendar(self):
        result = cluster_history("(DEMO) #" + COMMAND + "\n" +
                                 fixture(A.replace("192.0.2.1", "2001:0db8::1"), version=6))
        self.assertEqual(result["address_family"], 6)
        self.assertEqual(result["rows"][0]["peer_address"], "2001:db8::1")
        leap = A.replace("Tue Jan  2", "Thu Feb 29")
        self.assertEqual(cluster_history(fixture(leap))["row_count"], 1)

    def test_fail_closed_and_bounds(self):
        cases = [fixture(), fixture(A.replace("Tue", "Mon")),
                 fixture(A.replace("Jan  2", "Feb 30")),
                 fixture(A.replace("HRPC", "HMPD")), fixture(A.replace("HRPC", "UNKNOWN")),
                 fixture(A.replace("192.0.2.1", "2001:db8::1")),
                 fixture(A.replace("192.0.2.1", "fe80::1%eth0"), version=6),
                 fixture(A) + "--More--", fixture(A) + "Permission denied",
                 fixture(A).replace("HRPC - EXAMPLE", "UNKNOWN - EXAMPLE"),
                 fixture(A) + "\x00", fixture(A).replace("---- ---- ---- ----", "---- ----"),
                 fixture(A.rsplit(" ", 1)[0]), fixture(A) * 2,
                 fixture(*([A] * (MAX_ROWS + 1))), fixture(A) + "x" * 512_000]
        for index, raw in enumerate(cases):
            with self.subTest(index=index), self.assertRaises(ParseError):
                cluster_history(raw)
        self.assertEqual(cluster_history(fixture(*([A] * MAX_ROWS)))["row_count"], MAX_ROWS)

    def test_probe_redaction_and_no_live_gate(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "fixture.txt"
            p.write_text(fixture(A, B), encoding="utf-8")
            args = [sys.executable, "-m", "awqm.probe", "cluster-history", str(p)]
            output = subprocess.run(args, capture_output=True, text=True, check=True).stdout
            self.assertEqual(json.loads(output)["row_count"], 2)
            for private in ("192.0.2.1", "03:04:05", "HMPD", "DISCONNECTED", '"rows"'):
                self.assertNotIn(private, output)
            detail = json.loads(subprocess.run(args + ["--detail"], capture_output=True,
                                               text=True, check=True).stdout)
            self.assertEqual(detail["observation"]["rows"][0]["peer_address"], "192.0.2.1")
            p.write_text(fixture(A) + "--More--", encoding="utf-8")
            failed = subprocess.run(args, capture_output=True, text=True)
            self.assertEqual(failed.returncode, 2)
            self.assertNotIn("192.0.2.1", failed.stderr)
        self.assertNotIn(COMMAND, BASE_COMMANDS)
        self.assertNotIn(COMMAND, DETAIL_COMMANDS)
        with self.assertRaises(ValueError):
            command(COMMAND)
