"""Unit tests for V02, D10, and D12 offline parsers based on HPE ArubaOS 8 CLI docs."""
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from awqm.aaa_cluster_essid import COMMAND as D10_CMD, aaa_cluster_essid
from awqm.aos8 import ParseError
from awqm.arm_rf_summary import rf_summary_verbose
from awqm.collector import AP_COMMANDS, BASE_COMMANDS, PROTECTED_CLUSTER_COMMANDS, command
from awqm.standby_bss import COMMAND as V02_CMD, standby_bss_table

ROOT = Path(__file__).resolve().parents[1]

STANDBY_BSS_810 = """(wlc-01) #show ap bss-table standby

Aruba AP BSS Table
------------------
bss                ess         port  ip           band/ht-mode/bandwidth  ch/EIRP/max-EIRP  type  cur-cl  ap name    in-t(s)  tot-t        mtu   acl-state  acl  fm  cluster
---                ---         ----  --           ----------------------  ----------------  ----  ------  -------    -------  -----        ---   ---------  ---  --  -------
aa:bb:cc:dd:ee:01  Corp-WiFi   ?/?   192.0.2.11   5GHz/HE/40MHz           36+/15.0/21.0     ap    4       AP-FL1-01  0        1d:2h:3m:4s  1500  -          1    T   S
aa:bb:cc:dd:ee:02  Guest-WiFi  ?/?   192.0.2.12   2.4GHz/VHT/20MHz        6/12.0/18.0       ap    1       AP-FL1-02  0        1d:2h:3m:4s  1500  -          1    T   S

Num APs:2
Num Associations:5
"""

STANDBY_BSS_NO_ECHO = """Aruba AP BSS Table
------------------
bss                ess        port  ip          band/ht-mode/bandwidth  ch/EIRP/max-EIRP  type  cur-cl  ap name    in-t(s)  tot-t       mtu   acl-state  acl  fm
---                ---        ----  --          ----------------------  ----------------  ----  ------  -------    -------  -----       ---   ---------  ---  --
aa:bb:cc:dd:ee:11  Corp-WiFi  ?/?   192.0.2.21  5GHz/VHT/40MHz          44+/15.0/21.0     ap    2       AP-FL2-01  0        4h:12m:0s   1500  -          1    T

Num APs:1
Num Associations:2
"""

RF_SUMMARY_VERBOSE = """(wlc-01) #show ap arm rf-summary ap-name AP-FL1-01 verbose
Channel Summary
---------------
channel  retry  phy-err  mac-err  noise  util(qual)      cov-idx(total)  intf_idx(total)
-------  -----  -------  -------  -----  ----------      --------------  ---------------
36       12     3        2        94     18/6/5/2/88     12/8(20)        0/1//0/0(1)
40       8      1        0        95     10/4/3/1/92     10/6(16)        0/0//0/0(0)
Columns:util(Qual): ch-util/rx/tx/ext-ch-util/quality

Interface Name              : wifi0
phy-type                    : 5GHz
Current ARM Assignment      : 36+/15
ARM Edge State              : enable
Assignment Mode             : single-band

Interface Name              : wifi1
phy-type                    : 2.4GHz
Current ARM Assignment      : 6/12
ARM Edge State              : disable
Assignment Mode             : single-band
"""

AAA_BUCKETMAP = """(wlc-01) #show aaa cluster essid Corp-WiFi
Active Bucket Values
--------------------
Essid      Bucket  ActiveUAC   StandbyUAC  L2Conn  IS_Active  IS_Standby
-----      ------  ---------   ----------  ------  ---------  ----------
Corp-WiFi  0       198.51.100.10  198.51.100.11  1  1  0
Corp-WiFi  1       198.51.100.11  198.51.100.10  1  0  1
"""

AAA_COUNTERS = """(wlc-01) #show aaa cluster essid Corp-WiFi counters
Counters for ESSID: Corp-WiFi
Bucketmap ESSID create  ........ 2
Total Bucketmap updates ........ 15
Last update reason      ........ 4
Last update time        ........ Mon Nov 30 12:34:56 2026
"""


def _run_probe(*args):
    return subprocess.run(
        [sys.executable, "-m", "awqm.probe", *args],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=False,
    )


class TestOfficialCliParsers(unittest.TestCase):
    def test_standby_rejects_wrong_command_target_duplicate_rows_and_incomplete_totals(self):
        for raw in (
            STANDBY_BSS_810.replace("bss-table standby", "bss-table"),
            STANDBY_BSS_810.replace("bss-table standby", "bss-table standby ap-name AP-FL1-02"),
            STANDBY_BSS_810.replace("aa:bb:cc:dd:ee:02", "aa:bb:cc:dd:ee:01"),
            STANDBY_BSS_810.replace("Num Associations:5", "Num Associations:4"),
            STANDBY_BSS_810.replace("Num Associations:5", ""),
            STANDBY_BSS_810 + "\n% Not authorized\n",
        ):
            with self.subTest(raw=raw[-80:]), self.assertRaises(ParseError):
                standby_bss_table(raw)
        empty = "\n".join(line for line in STANDBY_BSS_810.splitlines() if not line.startswith("aa:"))
        parsed = standby_bss_table(empty.replace("Num APs:2", "Num APs:0").replace("Num Associations:5", "Num Associations:0"))
        self.assertEqual(parsed["row_count"], 0)
        self.assertFalse(parsed["service_impact_verified"])

    def test_d10_subcommand_and_selected_bucket_must_match_observed_layout(self):
        prefix = "#show aaa cluster essid Corp-WiFi"
        for suffix in (" mac 02:00:00:00:00:01", " counters", " users", " bucketmap bucket 1"):
            with self.subTest(suffix=suffix), self.assertRaises(ParseError):
                aaa_cluster_essid(AAA_BUCKETMAP.replace(prefix, prefix + suffix), "Corp-WiFi")
        raw = AAA_BUCKETMAP.replace(prefix, prefix + " bucketmap bucket 1")
        single = "\n".join(line for line in raw.splitlines() if not line.startswith("Corp-WiFi  0"))
        self.assertEqual(aaa_cluster_essid(single, "Corp-WiFi")["rows"][0]["bucket"], 1)
        with self.assertRaises(ParseError):
            aaa_cluster_essid(AAA_COUNTERS.replace(" counters\n", " bucketmap\n"), "Corp-WiFi")

    def test_verbose_rejects_truncated_interface_blocks(self):
        for suffix in ("Interface Name : wifi2", "Interface Name : wifi2\nphy-type :",
                       "Interface Name : wifi4\nphy-type : 5GHz"):
            with self.subTest(suffix=suffix), self.assertRaises(ParseError):
                rf_summary_verbose(RF_SUMMARY_VERBOSE + suffix, "AP-FL1-01")

    def test_v02_standby_bss_with_and_without_echo(self):
        parsed = standby_bss_table(STANDBY_BSS_810)
        self.assertEqual(parsed["command_id"], "V02")
        self.assertEqual(parsed["row_count"], 2)
        self.assertTrue(parsed["echo_matched"])
        self.assertFalse(parsed["field_validated"])
        self.assertFalse(parsed["standby_layout_verified"])
        self.assertEqual(parsed["rows"][0]["ap_name"], "AP-FL1-01")
        self.assertEqual(parsed["rows"][0]["role"], "S")

        no_echo = standby_bss_table(STANDBY_BSS_NO_ECHO)
        self.assertEqual(no_echo["row_count"], 1)
        self.assertFalse(no_echo["echo_matched"])
        self.assertEqual(no_echo["rows"][0]["ap_name"], "AP-FL2-01")
        with_legends = STANDBY_BSS_810.replace("Aruba AP BSS Table",
            "fm (forward mode): T-Tunnel\ncluster (cluster role): sA-Standby AAC\nAruba AP BSS Table")
        self.assertEqual(standby_bss_table(with_legends)["rows"], parsed["rows"])

    def test_v02_rejects_invalid_and_probe_redacts(self):
        with self.assertRaises(ParseError):
            standby_bss_table("not a bss table")
        with self.assertRaises(ParseError):
            standby_bss_table("bad\x00char")

        with tempfile.TemporaryDirectory() as tmp:
            sample = Path(tmp) / "standby.txt"
            sample.write_text(STANDBY_BSS_810, encoding="utf-8")
            proc = _run_probe("bss-standby", str(sample))
            self.assertEqual(proc.returncode, 0, proc.stderr)
            out = json.loads(proc.stdout)
            self.assertEqual(out["status"], "parsed")
            self.assertEqual(out["row_count"], 2)
            self.assertNotIn("rows", out)
            for secret in ("aa:bb:cc:dd:ee:01", "Corp-WiFi", "192.0.2.11", "AP-FL1-01"):
                self.assertNotIn(secret, proc.stdout)

    def test_d12_rf_summary_verbose(self):
        parsed = rf_summary_verbose(RF_SUMMARY_VERBOSE, "AP-FL1-01")
        self.assertEqual(parsed["command_id"], "D12")
        self.assertEqual(parsed["row_count"], 2)
        self.assertEqual(parsed["interface_count"], 2)
        self.assertFalse(parsed["field_validated"])
        self.assertFalse(parsed["verbose_history_verified"])
        self.assertEqual(parsed["interfaces"][0]["interface"], "wifi0")
        self.assertEqual(parsed["interfaces"][0]["phy_type"], "5GHz")
        self.assertEqual(parsed["interfaces"][0]["current_assignment"], "36+/15")
        self.assertEqual(parsed["interfaces"][1]["interface"], "wifi1")

    def test_d12_rejects_mismatch_or_non_verbose_and_probe_redacts(self):
        with self.assertRaises(ParseError):
            rf_summary_verbose(RF_SUMMARY_VERBOSE, "AP-OTHER")
        with self.assertRaises(ParseError):
            rf_summary_verbose(RF_SUMMARY_VERBOSE.replace(" verbose", ""), "AP-FL1-01")
        # Duplicate/conflicting interface fields must fail closed instead of silently overwriting.
        with self.assertRaises(ParseError):
            rf_summary_verbose(RF_SUMMARY_VERBOSE + "\nphy-type : 5GHz\n", "AP-FL1-01")
        with self.assertRaises(ParseError):
            rf_summary_verbose(RF_SUMMARY_VERBOSE + "\nCurrent ARM Assignment : 149/18\n", "AP-FL1-01")
        with self.assertRaises(ParseError):
            rf_summary_verbose(RF_SUMMARY_VERBOSE + "\nInterface Name : wifi0\n", "AP-FL1-01")
        with self.assertRaises(ParseError):
            rf_summary_verbose(RF_SUMMARY_VERBOSE.replace("phy-type                    : 5GHz", "phy-type                    : 9GHz"), "AP-FL1-01")

        with tempfile.TemporaryDirectory() as tmp:
            sample = Path(tmp) / "rf_verbose.txt"
            sample.write_text(RF_SUMMARY_VERBOSE, encoding="utf-8")
            proc = _run_probe("rf-summary-verbose", str(sample), "--ap-name", "AP-FL1-01")
            self.assertEqual(proc.returncode, 0, proc.stderr)
            out = json.loads(proc.stdout)
            self.assertEqual(out["status"], "parsed")
            self.assertEqual(out["interface_count"], 2)
            self.assertFalse(out["verbose_history_verified"])
            self.assertNotIn("AP-FL1-01", proc.stdout)
            self.assertNotIn("wifi0", proc.stdout)

    def test_d10_aaa_cluster_essid_both_official_layouts(self):
        bm = aaa_cluster_essid(AAA_BUCKETMAP, "Corp-WiFi")
        self.assertEqual(bm["command_id"], "D10")
        self.assertEqual(bm["layout"], "bucketmap")
        self.assertEqual(bm["row_count"], 2)
        self.assertFalse(bm["field_validated"])
        self.assertFalse(bm["mac_layout_verified"])
        self.assertEqual(bm["rows"][0]["active_uac"], "198.51.100.10")
        self.assertEqual(bm["rows"][1]["is_standby"], 1)

        ct = aaa_cluster_essid(AAA_COUNTERS, "Corp-WiFi")
        self.assertEqual(ct["command_id"], "D10")
        self.assertEqual(ct["layout"], "counters")
        self.assertEqual(ct["counters"]["total bucketmap updates"], 15)
        self.assertEqual(ct["last_update_time_raw"], "Mon Nov 30 12:34:56 2026")
        self.assertFalse(ct["mac_layout_verified"])

    def test_d10_rejects_invalid_and_probe_redacts(self):
        with self.assertRaises(ParseError):
            aaa_cluster_essid(AAA_BUCKETMAP, "Other-WiFi")
        with self.assertRaises(ParseError):
            aaa_cluster_essid(AAA_BUCKETMAP.replace("198.51.100.10", "999.1.1.1", 1), "Corp-WiFi")
        with self.assertRaises(ParseError):
            aaa_cluster_essid(AAA_BUCKETMAP.replace("  1  0\n", "  2  0\n"), "Corp-WiFi")
        with self.assertRaises(ParseError):
            aaa_cluster_essid(AAA_BUCKETMAP.replace("Corp-WiFi  1", "Corp-WiFi  0"), "Corp-WiFi")
        with self.assertRaises(ParseError):
            aaa_cluster_essid(AAA_COUNTERS.replace("Last update reason      ........ 4\n", ""), "Corp-WiFi")

        with tempfile.TemporaryDirectory() as tmp:
            sample = Path(tmp) / "aaa.txt"
            sample.write_text(AAA_BUCKETMAP, encoding="utf-8")
            proc = _run_probe("aaa-cluster-essid", str(sample), "--essid", "Corp-WiFi")
            self.assertEqual(proc.returncode, 0, proc.stderr)
            out = json.loads(proc.stdout)
            self.assertEqual(out["status"], "parsed")
            self.assertEqual(out["layout"], "bucketmap")
            self.assertEqual(out["row_count"], 2)
            for secret in ("Corp-WiFi", "198.51.100.10", "198.51.100.11"):
                self.assertNotIn(secret, proc.stdout)

    def test_offline_commands_remain_outside_live_catalog(self):
        for cmd in (V02_CMD, D10_CMD, "show ap arm rf-summary ap-name AP-01 verbose", "show lc-cluster global-events"):
            self.assertNotIn(cmd, BASE_COMMANDS)
            self.assertNotIn(cmd, AP_COMMANDS)
            self.assertNotIn(cmd, PROTECTED_CLUSTER_COMMANDS)
            with self.assertRaises(ValueError):
                command(cmd)


if __name__ == "__main__":
    unittest.main()
