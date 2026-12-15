import unittest
from dataclasses import replace
from awqm.aos8 import (radio_summary,inventory,active_details,associations,cpu_load,
    merge_radios,merge_associations,ControllerSnapshot,ParseError)

def table(title,fields,rows,footer):
    widths=[max(len(k),*(len(str(r[i])) for r in rows),1)+3 for i,k in enumerate(fields)]
    def line(values):return "".join(str(v).ljust(w) for v,w in zip(values,widths)).rstrip()
    return "\n".join([title,"-"*len(title),line(fields),line(["-"*(w-3) for w in widths]),*[line(r) for r in rows],footer])

def sample():
    ip="192.0.2.10"
    inv=table("AP Database",["Name","Group","AP Type","IP Address","Status","Switch IP","Standby IP","Wired MAC Address","Serial #"],
              [["DEMO-AP","demo","535",ip,"Up 1d","192.0.2.1","192.0.2.2","02:00:00:00:00:10","DEMO"]],"Total APs:1")
    act=table("Active AP Table",["Name","IP Address","Cluster Role","Radio 0 Band Ch/EIRP/MaxEIRP/Clients","Radio 1 Band Ch/EIRP/MaxEIRP/Clients"],
              [["DEMO-AP",ip,"A","AP:5GHz-HE:44+/18/24/12","AP:2.4GHz-HE:6/12/20/4"]],"Num APs:1")
    rf=table("APs Radios information",["Name","Group","AP Type","IP Address","Band","Mode","EIRP/MaxEIRP","NF/U/I","TD","TM","TC"],
             [["DEMO-AP","demo","535",ip,"5","AP:44+","18/24","-94/ 91/ 5","1/2/3/4/5/6","0/0/0/0/0/0","0/0/0/0/0/0"],
              ["DEMO-AP","demo","535",ip,"2.4","AP:6","12/20","-96/ 24/ 2","1/2/3/4/5/6","0/0/0/0/0/0","0/0/0/0/0/0"]],"Total Radios:2")
    assoc=table("Association Table",["Name","bssid","mac","auth","assoc","essid","Flags"],
                [["DEMO-AP","02:00:00:00:00:11","02:00:00:00:01:01","y","y","Demo SSID","WAB"],
                 ["DEMO-AP","02:00:00:00:00:12","02:00:00:00:01:02","n","n","Demo SSID","WB"]],"Num Clients:2")
    return inv,act,rf,assoc

class ParserTests(unittest.TestCase):
    def test_ap_stability_database_exposes_explicit_state_and_duration(self):
        fields = ["Name", "IP Address", "Status", "Wired MAC Address", "Flags"]
        for status, state, seconds in (
            ("Up 10d:8h:8m:6s", "UP", 893286), ("Up 1h:35m:9s", "UP", 5709),
            ("Up 14m:39s", "UP", 879), ("Up 45s", "UP", 45),
            ("Up", "UP", None), ("Up 1 2s", "UP", None),
            ("Down", "DOWN", None), ("Upgrading", "UNKNOWN", None),
            ("Rebooting", "UNKNOWN", None), ("Denied", "UNKNOWN", None),
        ):
            with self.subTest(status=status):
                row = inventory(table("AP Database", fields,
                    [["AP", "192.0.2.10", status, "", "r,p,T,t,D,U,XY"]], "Total APs:1"))[0]
                self.assertEqual(row["status"], status)
                self.assertEqual(row["state_normalized"], state)
                self.assertEqual(row["uptime_seconds"], seconds)
                self.assertEqual(row["uptime_source"], "database_status" if seconds is not None else None)
                self.assertIsNone(row["mac"])
                self.assertEqual(row["flags"], row["db_flags"])
                self.assertEqual(row["db_flags"], "r,p,T,t,D,U,XY")
                self.assertNotIn("active_flags", row)

    def test_ap_stability_active_exposes_comparative_duration_and_separate_role(self):
        fields = ["Name", "IP Address", "Cluster Role", "Uptime", "Flags"]
        reply = table("Active AP Table", fields,
                      [["AP", "192.0.2.10", "U", "5m:12s", "r,p,T,t,D,XY"]], "Num APs:1")
        row = active_details(reply)[0]
        self.assertEqual(row["roles"], ["U"])
        self.assertEqual(row["flags"], row["active_flags"])
        self.assertEqual(row["active_flags"], "r,p,T,t,D,XY")
        self.assertNotIn("db_flags", row)
        self.assertNotIn("state_normalized", row)
        self.assertEqual((row["uptime_seconds"], row["uptime_source"]), (312, "active_uptime"))
        empty = table("Active AP Table", fields, [], "Num APs:0")
        self.assertEqual(active_details(empty), [])

    def test_radio_mode_without_channel_and_documented_eirp_header(self):
        cols=["Name","Group","AP Type","IP Address","Band","Mode","EIRP/Max EIRP","NF/U/I","TD","TM","TC"]
        row=["AP","group","535","192.0.2.10","5 GHz","AP","18/24","-95/10/0","0","0","0"]
        parsed=radio_summary(table("APs Radios information",cols,[row],"Total Radios:1"))[0]
        self.assertEqual((parsed["band"],parsed["service"],parsed["channel"],parsed["width"]),
                         ("5GHz",True,None,None))
        self.assertEqual(parsed["utilization"],10)
    def test_table_diagnostic_codes_are_distinct_for_incomplete_or_ambiguous_output(self):
        _,_,radio,_=sample()
        cases=[
            (radio.replace("APs Radios information","Other table"),"TABLE_TITLE_MISSING"),
            (radio+"\nAPs Radios information","TABLE_TITLE_AMBIGUOUS"),
            (radio.replace("NF/U/I","Wrong "),"TABLE_HEADER_UNRECOGNIZED"),
            (radio.removesuffix("Total Radios:2"),"TABLE_FOOTER_MISSING"),
            (radio.replace("Total Radios:2","Total Radios:3"),"TABLE_ROW_COUNT_MISMATCH"),
            (radio+"\nTotal Radios:2","TABLE_FOOTER_AMBIGUOUS"),
        ]
        for raw,code in cases:
            with self.subTest(code=code),self.assertRaises(ParseError) as issue:
                radio_summary(raw)
            self.assertEqual(issue.exception.code,code)
    def test_parse_and_merge(self):
        inv,act,rf,assoc=sample()
        s=ControllerSnapshot("WLC-1",120,inventory(inv),active_details(act),radio_summary(rf),associations(assoc))
        rows,unresolved=merge_radios([s])
        self.assertEqual(len(rows),2);self.assertEqual(unresolved,[])
        self.assertEqual(rows[0].radio_id,"default:02:00:00:00:00:10:0")
        self.assertEqual(rows[0].utilization,91)
        self.assertEqual(rows[0].clients,12)
        self.assertEqual(len(merge_associations([s])[0]),1)
    def test_conflicts_and_stale(self):
        inv,act,rf,assoc=sample()
        s=ControllerSnapshot("WLC-1",120,inventory(inv),active_details(act),radio_summary(rf),associations(assoc))
        rows,issues=merge_radios([s,replace(s,controller="WLC-2")])
        self.assertEqual(rows,[]);self.assertTrue(issues)
        self.assertEqual(len(merge_radios([s,replace(s,controller="WLC-2",observed_at=30)])[0]),2)
        other=replace(s,controller="WLC-2",associations=[{**s.associations[0],"bssid":"02:00:00:00:00:22"}])
        self.assertEqual(len(merge_associations([s,other])[1]),1)
    def test_missing_and_malformed(self):
        _,_,rf,_=sample()
        for bad in (rf.replace("Total Radios:2","Total Radios:3"),rf.replace("Total Radios:2",""),rf+"\n--More--"):
            with self.assertRaises(ParseError):radio_summary(bad)
        from awqm.cli_response import offline_context
        for invalid in ("-94/ 191/5", "-94/ xx/ 5"):
            ctx = offline_context("show ap radio-summary")
            retained = radio_summary(rf.replace("-94/ 91/ 5", invalid), context=ctx)
            self.assertEqual([item["band"] for item in retained], ["2.4GHz"])
            self.assertEqual(ctx.diagnostics.drop_reasons, {"INVALID_NUMERIC_CAST": 1})
        # Missing markers are formatted in a new aligned table, not inserted into
        # an existing fixed-width output where they could shift following fields.
        fields=["Name","Group","AP Type","IP Address","Band","Mode","EIRP/MaxEIRP","NF/U/I","TD","TM","TC"]
        for raw,expected in (("N/A/ N/A/ N/A",(None,None,None)),
                             ("-94/ N/A/ 5",(-94,None,5)),
                             ("-94/ 0/ 0",(-94,0,0)),
                             ("-94/ -/ NA",(-94,None,None))):
            fixture=table("APs Radios information",fields,
                [["DEMO-AP","demo","535","192.0.2.10","5","AP:44+","18/24",raw,
                  "1/2/3/4/5/6","0/0/0/0/0/0","0/0/0/0/0/0"]],"Total Radios:1")
            row=radio_summary(fixture)[0]
            self.assertEqual((row["noise"],row["utilization"],row["interference"]),expected)
            self.assertEqual(row["td"],"1/2/3/4/5/6")
        for malformed in ("-94/ N/ 5","-94/ 191/ 5","-94/ 10/ 5/ 1","-94/ N/A"):
            fixture=table("APs Radios information",fields,
                [["DEMO-AP","demo","535","192.0.2.10","5","AP:44+","18/24",malformed,
                  "0","0","0"]],"Total Radios:1")
            with self.assertRaises(ParseError):radio_summary(fixture)
    def test_cpu(self):
        self.assertEqual(cpu_load("user 6.9%, system 7.7%, idle 85.4%"),14.6)
        with self.assertRaises(ParseError):cpu_load("user 50%, system 50%, idle 85%")
    def test_empty(self):
        txt=table("Association Table",["Name","bssid","mac","auth","assoc","essid","Flags"],[],"Num Clients:0")
        self.assertEqual(associations(txt),[])
    def test_radio_ambiguity(self):
        inv,act,rf,assoc=sample()
        a=active_details(act);a[0]["radios"].append({**a[0]["radios"][0],"radio_id":2})
        s=ControllerSnapshot("WLC-1",120,inventory(inv),a,radio_summary(rf),associations(assoc))
        rows,issues=merge_radios([s])
        self.assertEqual(len(rows),1);self.assertEqual(len(issues),1)

    def test_independently_fresh_radios_and_physical_owner_conflict(self):
        inv,act,rf,assoc=sample()
        s=ControllerSnapshot("WLC-1",120,inventory(inv),active_details(act),radio_summary(rf),associations(assoc))
        inv2=inv.replace("DEMO-AP","DEMO-BB").replace("192.0.2.10","192.0.2.11").replace("02:00:00:00:00:10","02:00:00:00:00:20")
        act2=act.replace("DEMO-AP","DEMO-BB").replace("192.0.2.10","192.0.2.11")
        rf2=rf.replace("DEMO-AP","DEMO-BB").replace("192.0.2.10","192.0.2.11")
        t=ControllerSnapshot("WLC-2",30,inventory(inv2),active_details(act2),radio_summary(rf2))
        self.assertEqual(len(merge_radios([s,t])[0]),2)
        self.assertEqual(len(merge_radios([s,t],max_skew=None)[0]),4)
        t=replace(t,inventory=inventory(inv2.replace("02:00:00:00:00:20","02:00:00:00:00:10")))
        rows,issues=merge_radios([s,t],max_skew=None)
        self.assertEqual(rows,[]);self.assertTrue(issues)

    def test_replicated_inventory_is_not_duplicate_local_identity(self):
        inv,act,rf,_=sample()
        s=ControllerSnapshot("WLC-1",120,inventory(inv),active_details(act),radio_summary(rf))
        peer=replace(s,controller="WLC-2",active=[{**s.active[0],"roles":["SA"]}])
        for snapshots in ([s,peer],[peer,s]):
            rows,issues=merge_radios(snapshots,max_skew=None)
            self.assertEqual(len(rows),2)
            self.assertEqual({r.controller for r in rows},{"WLC-1"})
            self.assertEqual(issues,[])
        # No local inventory: a peer cannot substitute its copy for AAC.
        rows,issues=merge_radios([replace(s,inventory=[]),peer],max_skew=None)
        self.assertEqual(rows,[])
        self.assertTrue(issues)

    def test_duplicate_local_claims_are_withheld(self):
        inv,act,rf,_=sample()
        s=ControllerSnapshot("WLC-1",120,inventory(inv),active_details(act),radio_summary(rf))
        row=s.inventory[0]
        a=s.active[0]
        for duplicate in (dict(row),dict(row,name="OTHER"),
                          dict(row,ip="192.0.2.99"),
                          dict(row,mac="02:00:00:00:00:99",ip="192.0.2.99"),
                          dict(row,mac="02:00:00:00:00:99",name="OTHER")):
            with self.subTest(duplicate=duplicate):
                rows,issues=merge_radios([replace(s,inventory=[row,duplicate])])
                self.assertEqual(rows,[])
                self.assertTrue(issues)
        for duplicate in (dict(a,roles=["SA"]),dict(a,name="OTHER",roles=["SA"]),
                          dict(a,ip="192.0.2.99",roles=["SA"])):
            rows,issues=merge_radios([replace(s,active=[a,duplicate])])
            self.assertEqual(rows,[])
            self.assertTrue(issues)

    def test_peer_positive_identity_conflict_without_second_aac(self):
        inv,act,rf,_=sample()
        s=ControllerSnapshot("WLC-1",120,inventory(inv),active_details(act),radio_summary(rf))
        row=s.inventory[0]
        for changed in (dict(row,name="RENAMED"),dict(row,ip="192.0.2.99"),
                        dict(row,name="RENAMED",ip=None)):
            peer=ControllerSnapshot("WLC-2",120,[changed],[],[])
            for snapshots in ([s,peer],[peer,s]):
                rows,issues=merge_radios(snapshots,max_skew=None)
                self.assertEqual(rows,[])
                self.assertEqual({x["reason"] for x in issues},
                                 {"cross-controller inventory identity conflict"})
            # Caller-selected freshness excludes a stale peer; no claim of
            # full cluster coverage is manufactured from its absence.
            self.assertEqual(len(merge_radios([s,replace(peer,observed_at=30)])[0]),2)
        incomplete=ControllerSnapshot("WLC-2",120,[dict(row,ip=None)],[],[])
        self.assertEqual(len(merge_radios([s,incomplete])[0]),2)

    def test_aruba_cli_manifest_and_aos8_command_fixtures(self):
        import json
        from pathlib import Path
        from awqm.cli_response import offline_context, synthetic_context

        root = Path(__file__).resolve().parent / "fixtures" / "aruba_cli"
        manifest = json.loads((root / "manifest.json").read_text(encoding="utf-8"))
        self.assertIs(manifest["field_validated"], False)
        allowed_kinds = {"documentation_derived", "synthetic_transport", "document_inconsistency_negative"}
        required_keys = {
            "id", "file", "command", "format_family", "source_urls", "fixture_kind",
            "transformations", "expected_status", "expected_count", "expected_reason",
        }
        parsers = {
            "show cpuload": cpu_load,
            "show ap radio-summary": radio_summary,
            "show ap active details": active_details,
            "show ap database long": inventory,
            "show ap association": associations,
        }
        seen_ids = set()
        for entry in manifest["fixtures"]:
            self.assertTrue(required_keys <= set(entry))
            self.assertIn(entry["fixture_kind"], allowed_kinds)
            self.assertNotIn(entry["id"], seen_ids)
            seen_ids.add(entry["id"])
            self.assertTrue(entry["source_urls"])
            text = (root / entry["file"]).read_text(encoding="utf-8")
            if entry["command"] not in parsers:
                continue
            if "pager_break_offsets" in entry:
                ctx = synthetic_context(
                    entry["command"],
                    pager_break_offsets=tuple(entry["pager_break_offsets"]),
                    prompt_status=entry.get("prompt_status", "matched"),
                )
            else:
                ctx = offline_context(entry["command"])
            with self.subTest(fixture=entry["id"]):
                if entry["expected_status"] == "parsed":
                    result = parsers[entry["command"]](text, context=ctx)
                    if entry["command"] == "show cpuload":
                        self.assertEqual(result, entry["expected_cpu_percent"])
                    else:
                        self.assertEqual(len(result), entry["expected_count"])
                    if "expected_evidence" in entry:
                        self.assertTrue(ctx.diagnostics.batch_complete)
                        self.assertEqual(ctx.diagnostics.declared_row_count, len(result))
                        for row, expected in zip(result, entry["expected_evidence"], strict=True):
                            self.assertEqual({key: row[key] for key in expected}, expected)
                            if entry["command"] == "show ap active details":
                                self.assertNotIn("state_normalized", row)
                                self.assertNotIn("db_flags", row)
                            else:
                                self.assertNotIn("active_flags", row)
                    self.assertEqual(list(ctx.diagnostics.warning_codes), entry.get("expected_warnings", []))
                    self.assertIs(ctx.diagnostics.field_validated, False)
                else:
                    with self.assertRaises(ParseError) as err:
                        parsers[entry["command"]](text, context=ctx)
                    self.assertEqual(err.exception.code, entry["expected_reason"])
                    self.assertIsNotNone(err.exception.diagnostics)
                    self.assertEqual(err.exception.diagnostics.reason_code, entry["expected_reason"])

    def test_stability_counted_replies_do_not_paint_partial_rows_as_valid(self):
        from pathlib import Path
        from awqm.cli_response import offline_context

        root = Path(__file__).resolve().parent / "fixtures" / "aruba_cli"
        for command, parser, file, footer in (
            ("show ap database long", inventory, "db_stability_evidence_01.txt", "Total APs:"),
            ("show ap active details", active_details, "active_stability_evidence_01.txt", "Num APs:"),
        ):
            raw = (root / file).read_text(encoding="utf-8")
            for malformed, expected in (
                (raw.replace(footer + "2", footer + "3"), "TABLE_ROW_COUNT_MISMATCH"),
                (raw.replace(footer + "2", ""), "TABLE_FOOTER_MISSING"),
            ):
                ctx = offline_context(command)
                with self.subTest(command=command, error=expected), self.assertRaises(ParseError) as err:
                    parser(malformed, context=ctx)
                self.assertEqual(err.exception.code, expected)
                self.assertFalse(ctx.diagnostics.batch_complete)

    def test_command_specific_blank_columns_case_and_footer_semantics(self):
        from pathlib import Path
        from awqm.cli_response import offline_context

        root = Path(__file__).resolve().parent / "fixtures" / "aruba_cli"

        # Radio: EIRP/Max EIRP alias, 0 vs N/A distinction, band labels.
        radio_rows = radio_summary((root / "radio_eirp_space_01.txt").read_text(encoding="utf-8"))
        self.assertEqual(radio_rows[0]["eirp_raw"], "18/24")
        self.assertEqual((radio_rows[0]["utilization"], radio_rows[0]["interference"]), (0.0, 0.0))
        self.assertEqual((radio_rows[1]["utilization"], radio_rows[1]["interference"]), (None, 4.0))
        self.assertEqual((radio_rows[0]["band"], radio_rows[1]["band"]), ("5GHz", "2.4GHz"))

        # Active: blank Cluster Role stays unresolved (empty roles), blank Radio 0/1 does not shift Radio 2.
        act_ctx = offline_context("show ap active details")
        act_rows = active_details((root / "active_6ghz_sparse_01.txt").read_text(encoding="utf-8"), context=act_ctx)
        self.assertEqual(act_rows[0]["name"], "LAB-AP-635")
        self.assertEqual(act_rows[0]["roles"], [])
        self.assertEqual(len(act_rows[0]["radios"]), 1)
        self.assertEqual(act_rows[0]["radios"][0]["radio_id"], 2)
        self.assertEqual((act_rows[0]["radios"][0]["band"], act_rows[0]["radios"][0]["channel"], act_rows[0]["radios"][0]["width"]), ("6GHz", 37, 160))
        self.assertEqual(act_rows[1]["roles"], ["A"])
        self.assertEqual(act_ctx.diagnostics.parser_contract, "aos8_active_details_v2")

        # Active: legacy Total APs alias keeps compatibility while tagging contract source.
        legacy_ctx = offline_context("show ap active details")
        legacy_active = table("Active AP Table", ["Name", "IP Address", "Cluster Role"], [["LAB-AP-1", "192.0.2.1", "A"]], "Total APs:1")
        self.assertEqual(len(active_details(legacy_active, context=legacy_ctx)), 1)
        self.assertEqual(legacy_ctx.diagnostics.parser_contract, "aos8_active_details_total_alias_v2")

        # Inventory: blank Flags/Port/User and Down '-' IP preserved; extra optional cols do not shift values.
        inv_rows = inventory((root / "db_long_normal_01.txt").read_text(encoding="utf-8"))
        self.assertEqual([r["name"] for r in inv_rows], ["LAB-AP-01", "LAB-AP-02", "LAB-AP-DOWN"])
        self.assertEqual(inv_rows[0]["serial"], "LABSN0001")
        self.assertEqual(inv_rows[1]["mac"], "02:00:00:00:00:12")
        self.assertIsNone(inv_rows[2]["ip"])
        self.assertEqual(inv_rows[2]["status"], "Down")

        # Association: case-sensitive Flags, space in ESSID, post-footer band stats excluded from rows.
        assoc_ctx = offline_context("show ap association")
        assoc_rows = associations((root / "assoc_normal_01.txt").read_text(encoding="utf-8"), context=assoc_ctx)
        self.assertEqual(len(assoc_rows), 2)
        self.assertEqual(assoc_rows[0]["ssid"], "LAB SSID CORP")
        self.assertEqual(assoc_rows[0]["flags"], "WAB")
        self.assertTrue(assoc_rows[0]["active"])
        self.assertEqual(assoc_rows[1]["flags"], "wB")
        self.assertFalse(assoc_rows[1]["active"])
        self.assertTrue(assoc_ctx.diagnostics.secondary_totals_present)
        self.assertEqual(assoc_ctx.diagnostics.primary_footer_count, 1)
