"""Invented documentation-shaped C09/C11 fixtures, no production data."""
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from awqm.aos8 import ParseError
from awqm.cluster_peer_observations import HEARTBEAT, VLAN_PROBE, heartbeat_counters, vlan_probe_status
from awqm.collector import command, BASE_COMMANDS
from awqm.jobs import DETAIL_COMMANDS

HB_HEADER = "IPv4 Address RES RSR MIS HMPD LMRPD IDPD CPDPD CDPD LMHINT LTOD"
HB_ROW = "192.0.2.1 20 18 2 1 0 0 0 0 3 Tue Jan  2 03:04:05 2024"
HB_ZERO = "192.0.2.2 0 0 0 0 0 0 0 0 0"
HB_LEGEND = ("-----------PREAMBLE-----------------", "RES - REQ SENT", "RSR - RSP RCVD",
             "MIS - MISSES", "HMPD - HBT MISS PEER DEAD", "LMRPD - LINK MAP RCVD PEER DEAD",
             "IDPD - IPSEC DOWN PEER DEAD")
VP_HEADER = "Type IPv4 Address REQ-SENT REQ-FAIL ACK-SENT ACK-FAIL REQ-RCVD ACK-RCVD VLAN_FAIL CONN-TYPE START/STOP"
VP_ROW = "peer 192.0.2.1 20 1 30 0 32 19 2 L2 Conn 5/ 5"
VP_ZERO = "peer 192.0.2.2 0 0 0 0 0 0 0 N/A 0/ 49"

def fixture(title, header, rows, tail=()):
    return "\n".join([title, "-"*25, header, " ".join(["-----"]*11), *rows, *tail])+"\n"

def hb(*rows):
    return fixture("Cluster Heartbeat Counters", HB_HEADER, rows, HB_LEGEND)

def vp(*rows):
    return fixture("Cluster VLAN Probe Status", VP_HEADER, rows)

class PeerObservationTests(unittest.TestCase):
    def test_heartbeat_raw_contract(self):
        result = heartbeat_counters("#"+HEARTBEAT+"\n"+hb(HB_ROW, HB_ZERO))
        self.assertEqual(result["command_id"],"C09")
        a,b = result["rows"]
        self.assertEqual(a["counters"]["MIS"],2)
        self.assertEqual(a["counters"]["HMPD"],1)
        self.assertEqual(a["ltod_raw"],"Tue Jan  2 03:04:05 2024")
        self.assertEqual(b["counters"]["MIS"],0)
        self.assertIsNone(b["ltod_raw"])
        self.assertEqual(result["row_count"],2)
        self.assertFalse(result["row_count_verified"])
        self.assertFalse(result["peer_state_verified"])
        self.assertFalse(result["sample_time_verified"])
        self.assertFalse(result["source_wlc_verified"])
        self.assertFalse(result["field_validated"])
        self.assertFalse(heartbeat_counters(hb(HB_ZERO))["row_count_verified"])

    def test_vlan_raw_contract(self):
        result = vlan_probe_status(vp(VP_ROW, VP_ZERO))
        self.assertEqual(result["command_id"],"C11")
        a,b = result["rows"]
        self.assertEqual((a["counters"]["REQ-FAIL"], a["counters"]["VLAN_FAIL"]),(1,2))
        self.assertEqual((a["connection_label_raw"],a["start_raw"],a["stop_raw"]),("L2 Conn",5,5))
        self.assertIsNone(b["connection_label_raw"])
        self.assertEqual(b["stop_raw"],49)
        self.assertFalse(result["peer_state_verified"])
        self.assertFalse(result["row_count_verified"])
        self.assertFalse(result["field_validated"])

    def test_reject_unsupported_partial_and_ambiguous(self):
        cases = (
            (heartbeat_counters, hb()),
            (heartbeat_counters, hb(HB_ROW,HB_ROW)),
            (heartbeat_counters, hb(HB_ZERO.rsplit(" ",1)[0])),
            (heartbeat_counters, hb(HB_ROW.replace(" 20 "," -1 "))),
            (heartbeat_counters, hb(HB_ROW.replace(" 20 "," 18446744073709551616 "))),
            (heartbeat_counters, hb(HB_ROW.replace("192.0.2.1","2001:db8::1"))),
            (heartbeat_counters, hb(HB_ROW.replace("03:04:05","unknown"))),
            (heartbeat_counters, hb(HB_ROW).replace("LMHINT","TOTMIS")),
            (heartbeat_counters, hb(HB_ROW).replace(HB_LEGEND[-1],"")),
            (heartbeat_counters, hb(HB_ROW).split(HB_LEGEND[0])[0]),
            (heartbeat_counters, hb(HB_ROW)+"--More--"),
            (vlan_probe_status, vp()),
            (vlan_probe_status, vp(VP_ROW,VP_ROW)),
            (vlan_probe_status, vp(VP_ROW.rsplit("/",1)[0])),
            (vlan_probe_status, vp(VP_ROW.replace("L2 Conn","Unknown"))),
            (vlan_probe_status, vp(VP_ROW.replace(" 20 "," N/A "))),
            (vlan_probe_status, vp(VP_ROW.replace(" 20 "," 18446744073709551616 "))),
            (vlan_probe_status, vp(VP_ROW)+"Permission denied\n"),
            (vlan_probe_status, vp(VP_ROW)*2),
            (vlan_probe_status, vp(*(VP_ROW.replace("192.0.2.1",f"192.0.2.{i}") for i in range(1,34)))),
        )
        for parser, raw in cases:
            with self.subTest(parser=parser.__name__, raw=raw[-70:]), self.assertRaises(ParseError):
                parser(raw)

    def test_probe_default_redaction_and_live_gate(self):
        with tempfile.TemporaryDirectory() as tmp:
            p=Path(tmp)/"fixture.txt"
            for kind, raw in (("cluster-heartbeat",hb(HB_ROW)),("cluster-vlan-probe",vp(VP_ROW))):
                p.write_text(raw,encoding="utf-8")
                args=[sys.executable,"-m","awqm.probe",kind,str(p)]
                result=subprocess.run(args,capture_output=True,text=True,check=True)
                report=json.loads(result.stdout)
                self.assertEqual(report["row_count"],1)
                self.assertNotIn("192.0.2.1",result.stdout)
                self.assertNotIn("03:04:05",result.stdout)
                self.assertNotIn("counters",report)
                self.assertNotIn("rows",report)
                detailed=json.loads(subprocess.run(args+["--detail"],capture_output=True,text=True,check=True).stdout)
                self.assertEqual(detailed["observation"]["rows"][0]["peer_address"],"192.0.2.1")
                p.write_text(raw+"--More--",encoding="utf-8")
                failed=subprocess.run(args,capture_output=True,text=True)
                self.assertEqual(failed.returncode,2)
                self.assertNotIn("192.0.2.1",failed.stderr)
        for name in (HEARTBEAT,VLAN_PROBE):
            self.assertNotIn(name,BASE_COMMANDS)
            self.assertNotIn(name,DETAIL_COMMANDS)
            with self.assertRaises(ValueError):
                command(name)
