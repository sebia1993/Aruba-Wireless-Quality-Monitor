import unittest
from dataclasses import replace
from awqm.client import client_table,station_stats,bss_table,match_bss,Sample,Airtime,analyze,estimate_payload
from awqm.aos8 import ParseError
from awqm.model import Radio
from test_aos8 import table

def fixture():
    cols=["MAC","ESSID","BSSID","Assoc_State","Tx_Pkts","Rx_Pkts","Tx_Retries","Tx_Rate","Rx_Rate","Last_ACK_SNR","Last_Rx_SNR","Idle time","Client health (C/R)"]
    rows=[["02:00:00:00:01:01","Demo SSID","02:00:00:00:00:11","Associated",1000,500,200,24,54,13,15,0,"22/88"]]
    return table("Client Table",cols,rows,"UAPSD:(VO,VI,BK,BE,Max SP,Q Len)\nHT_State shows client's original capabilities (not operational capabilities)")

def sam(mac,at,tx=1000,health=90,retried=0):
    return Sample(mac,"ap:0","02:00:00:00:00:11","demo","epoch",at,tx,tx,health,13 if health<50 else 35,24,
                  sent=tx,retried=retried)
def rad(t=120):
    return Radio("ap:0","ap","AP","w1","5GHz",44,t,92,5,-94)
def peers():
    return [(sam(m,0,1000),sam(m,60,1200),sam(m,120,1400,40,80)) for m in ("peer1","peer2")]

class ClientTests(unittest.TestCase):
    def test_table(self):
        r=client_table(fixture())[0]
        self.assertEqual((r["health"],r["radio_health"]),(22,88))
        self.assertEqual(r["tx_rate"],24)
        self.assertFalse(r["row_count_verified"])
        self.assertIsNone(r["tx_bytes"])
        with self.assertRaises(ParseError):client_table(fixture().split("UAPSD:")[0])
    def test_stats(self):
        f="Station Stats\nParameter Value\nFrames Transmitted 200\nSuccess With Retry 70\nMissed ACKs 8"
        self.assertEqual(station_stats(f)["retried"],70)
        with self.assertRaises(ParseError):station_stats(f+"\nFrames Transmitted 20")
    def test_bss(self):
        fields=["bss","ess","ip","band/ht-mode/bandwidth","ch/EIRP/max-EIRP","type","cur-cl","ap name","fm","cluster"]
        data=table("Aruba AP BSS Table",fields,[["02:00:00:00:00:11","demo","192.0.2.10","5GHz/HE/20MHz","44/18/24","ap",4,"AP","T","A"]],"Num APs:1")
        b=bss_table(data)
        self.assertEqual(match_bss(b[0]["bssid"],"demo",b,[rad()]),"ap:0")
        self.assertIsNone(match_bss(b[0]["bssid"],"demo",b,[rad(),replace(rad(),radio_id="ap:2")]))
    def test_documented_legacy_bss_phy_preserves_unknown_width(self):
        fields=["bss","ess","port","ip","phy","type","ch/EIRP/max-EIRP","cur-cl","ap name","fm"]
        for phy,expected in (("g","2.4GHz"),("g-HT","2.4GHz"),("a","5GHz"),("a-VHT","5GHz")):
            row=["02:00:00:00:00:11","ssid","N/A","192.0.2.10",phy,"ap","36/10/20",2,"AP","T"]
            if expected=="2.4GHz":
                row[6]="6/19/19"
            data=table("Aruba AP BSS Table",fields,[row],"Num APs:1")
            parsed=bss_table(data)[0]
            self.assertEqual((parsed["band"],parsed["clients"],parsed["width"]),(expected,2,None))
            self.assertEqual(parsed["channel"],int(row[6].split("/")[0]))
        for invalid in ("other","a-unknown"):
            row[4]=invalid
            with self.assertRaises(ParseError):
                bss_table(table("Aruba AP BSS Table",fields,[row],"Num APs:1"))
        for invalid_fields in (fields+["band/ht-mode/bandwidth"], [f for f in fields if f!="phy"]):
            with self.assertRaises(ParseError):
                bss_table(table("Aruba AP BSS Table",invalid_fields,[],"Num APs:0"))
    def test_measured_not_auto_confirmed(self):
        p=sam("client",60,1000,30);c=sam("client",120,1200,20,70)
        a=Airtime(42,"measured","whole_interval",60,120,"epoch",True)
        r=analyze(p,c,rad(),True,peers(),a)
        self.assertEqual(r["candidate"],"RF01")
        self.assertEqual(r["impact_score"],90)
        self.assertEqual(r["peer_degraded"],2)
        self.assertFalse(r["verified"])
        self.assertEqual(r["confidence"],"medium")
    def test_missing_and_idle(self):
        p=sam("client",60,1000,30);c=sam("client",120,1200,20,70)
        a=Airtime(42,"measured","whole_interval",60,120,"epoch",False)
        r=analyze(p,c,rad(),True,peers(),a)
        self.assertIsNone(r["airtime"]);self.assertEqual(r["candidate"],"RF03")
        self.assertEqual(r["confidence"],"low")
        self.assertIsNone(analyze(p,c,rad(),True)["candidate"])
        self.assertIsNone(analyze(p,replace(c,epoch="new"),rad(),True,peers(),a)["candidate"])
        self.assertEqual(analyze(p,replace(c,tx=p.tx,rx=p.rx),rad(),True,peers(),a)["activity"],"idle")
    def test_low_airtime_is_contrary_evidence(self):
        p=sam("client",60,1000,30);c=sam("client",120,1200,20,70)
        a=Airtime(4,"measured","whole_interval",60,120,"epoch",True)
        self.assertIsNone(analyze(p,c,rad(),True,peers(),a)["candidate"])
    def test_alignment(self):
        p=sam("client",60,1000,30);c=sam("client",120,1200,20,70)
        self.assertIsNone(analyze(p,c,rad(180),True,peers())["candidate"])
        self.assertIsNone(analyze(p,c,rad(),False,peers())["candidate"])
        self.assertIsNone(estimate_payload([(1000,24)],60))
        self.assertAlmostEqual(estimate_payload([(3_000_000,24)],60,True),100/60)

    def test_bss_manifest_profiles_and_secondary_total_diagnostics(self):
        import json
        from pathlib import Path
        from awqm.cli_response import offline_context

        root = Path(__file__).resolve().parent / "fixtures" / "aruba_cli"
        manifest = json.loads((root / "manifest.json").read_text(encoding="utf-8"))
        for entry in manifest["fixtures"]:
            if entry["command"] != "show ap bss-table":
                continue
            text = (root / entry["file"]).read_text(encoding="utf-8")
            ctx = offline_context("show ap bss-table")
            with self.subTest(fixture=entry["id"]):
                if entry["expected_status"] == "parsed":
                    rows = bss_table(text, context=ctx)
                    self.assertEqual(len(rows), entry["expected_count"])
                    self.assertEqual(list(ctx.diagnostics.warning_codes), entry.get("expected_warnings", []))
                else:
                    with self.assertRaises(ParseError) as err:
                        bss_table(text, context=ctx)
                    self.assertEqual(err.exception.code, entry["expected_reason"])

        # V13: 4 BSS rows for 1 physical AP name -> Num APs:4 checked against BSS row count 4, cur-cl sum 2 matches Num Associations:2.
        pre_ctx = offline_context("show ap bss-table")
        pre_rows = bss_table((root / "bss_pre89_phy_01.txt").read_text(encoding="utf-8"), context=pre_ctx)
        self.assertEqual(len(pre_rows), 4)
        self.assertEqual({r["ap_name"] for r in pre_rows}, {"LAB-AP-204"})
        self.assertEqual(sum(r["clients"] for r in pre_rows), 2)
        self.assertEqual(pre_ctx.diagnostics.parser_contract, "aos8_bss_pre_8_9_v2")
        self.assertTrue(pre_ctx.diagnostics.secondary_totals_present)
        self.assertEqual(pre_ctx.diagnostics.secondary_consistency, "matched")
        self.assertEqual(pre_ctx.diagnostics.warning_codes, ())

        # V16: 8.9/8.10 and 8.11/8.12 modern profiles preserve blank cluster and U (AAC=...) role.
        mod_ctx = offline_context("show ap bss-table")
        mod_rows = bss_table((root / "bss_811_812_01.txt").read_text(encoding="utf-8"), context=mod_ctx)
        self.assertEqual(mod_ctx.diagnostics.parser_contract, "aos8_bss_8_9_plus_v2")
        self.assertEqual(mod_rows[0]["role"], "U (AAC=192.0.2.9)")
        self.assertEqual(mod_ctx.diagnostics.secondary_consistency, "matched")

        # V14: primary valid, secondary mismatched -> warning only, raw cur-cl preserved untouched.
        warn_ctx = offline_context("show ap bss-table")
        warn_rows = bss_table((root / "bss_secondary_mismatch_warn_01.txt").read_text(encoding="utf-8"), context=warn_ctx)
        self.assertEqual([r["clients"] for r in warn_rows], [1, 2])
        self.assertEqual(warn_ctx.diagnostics.secondary_consistency, "mismatched")
        self.assertEqual(warn_ctx.diagnostics.warning_codes, ("BSS_SECONDARY_TOTAL_MISMATCH",))

        # Absent secondary total does not fail and reports not_present.
        no_sec_ctx = offline_context("show ap bss-table")
        fields = ["bss", "ess", "ip", "band/ht-mode/bandwidth", "ch/EIRP/max-EIRP", "type", "cur-cl", "ap name", "fm"]
        no_sec = table("Aruba AP BSS Table", fields,
                       [["02:00:00:00:00:11", "LAB", "192.0.2.10", "5GHz/HE/20MHz", "44/18/24", "ap", 3, "LAB-AP", "T"]],
                       "Num APs:1")
        self.assertEqual(len(bss_table(no_sec, context=no_sec_ctx)), 1)
        self.assertFalse(no_sec_ctx.diagnostics.secondary_totals_present)
        self.assertEqual(no_sec_ctx.diagnostics.secondary_consistency, "not_present")
        self.assertEqual(no_sec_ctx.diagnostics.warning_codes, ())

        # Non-numeric cur-cl with Num Associations present -> not_comparable (no false mismatch warning).
        na_ctx = offline_context("show ap bss-table")
        na_bss = table("Aruba AP BSS Table", fields,
                       [["02:00:00:00:00:11", "LAB", "192.0.2.10", "5GHz/HE/20MHz", "44/18/24", "ap", "-", "LAB-AP", "T"]],
                       "Num APs:1\nNum Associations:0")
        rows_na = bss_table(na_bss, context=na_ctx)
        self.assertIsNone(rows_na[0]["clients"])
        self.assertTrue(na_ctx.diagnostics.secondary_totals_present)
        self.assertEqual(na_ctx.diagnostics.secondary_consistency, "not_comparable")
        self.assertEqual(na_ctx.diagnostics.warning_codes, ())
