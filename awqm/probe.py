"""Offline parser validation entry point. Does not connect to any device."""
import argparse
import json
from pathlib import Path
from .aos8 import radio_summary,inventory,active_details,associations,cpu_load,ParseError
from .cli_response import PARSE_REASON_LABELS, ParseDiagnostics, offline_context
from .cli_structure import inspect_structure
from .cli_observation import new_run_id

from .client import client_table,station_stats,bss_table
from .field_validation import version_identity
from .rf_neighbors import arm_neighbors
from .cluster import group_membership,ap_load,client_load
from .association_history import user_table
from .controller_resources import memory,datapath
from .ap_anchors import standby,uac_database
from .ap_port_status import port_status
from .radio_stats import radio_stats
from .arm_history import arm_history
from .arm_rf_summary import rf_summary,rf_summary_verbose
from .client_info_airtime import client_info,parse as parse_client_info,inspect as inspect_client_info
from .airtime_contract import estimated_transmission,inspect_counter_pair
from .counter_epoch import inspect_epoch_pair
from .cluster_peer_observations import heartbeat_counters, vlan_probe_status
from .cluster_history import cluster_history
from .client_trail import client_trail
from .monitor_ap_list import monitor_ap_list
from .standby_bss import standby_bss_table
from .aaa_cluster_essid import aaa_cluster_essid
PARSERS={"radio":radio_summary,"inventory":inventory,"active":active_details,"association":associations,"cpu":cpu_load,
         "client":client_table,"stats":station_stats,"bss":bss_table,"bss-standby":standby_bss_table,"version":version_identity,"neighbors":arm_neighbors,"cluster":group_membership,"ap-load":ap_load,"client-load":client_load,"users":user_table,"memory":memory,"datapath":datapath,"standby":standby,"uac-ap":uac_database,"client-info-airtime":client_info,"airtime-estimate":estimated_transmission,"airtime-counter":inspect_counter_pair,"counter-epoch":inspect_epoch_pair,"ap-port":port_status,"radio-stats":radio_stats,"arm-history":arm_history,"rf-summary":rf_summary,"rf-summary-verbose":rf_summary_verbose,"cluster-heartbeat":heartbeat_counters,"cluster-vlan-probe":vlan_probe_status,"cluster-history":cluster_history,"client-trail":client_trail,"monitor-ap-list":monitor_ap_list,"aaa-cluster-essid":aaa_cluster_essid}
DIAGNOSTIC_KINDS={"cpu":"show cpuload","radio":"show ap radio-summary","active":"show ap active",
                  "inventory":"show ap database","association":"show ap association","bss":"show ap bss-table",
                  "client":"show ap debug client-table","neighbors":"show ap arm neighbors"}

def main():
    p=argparse.ArgumentParser(description="Local AOS 8 CLI parser validation (no SSH connection)")
    p.add_argument("kind",choices=PARSERS)
    p.add_argument("file",type=Path)
    output=p.add_mutually_exclusive_group()
    output.add_argument("--detail",action="store_true",help="show parsed fields locally; may include sensitive data")
    output.add_argument("--structure-only",action="store_true",help="report only structure, counts and reason codes")
    p.add_argument("--diagnostics",action="store_true",help="include raw-free structural parse diagnostics (no identifiers)")
    p.add_argument("--compare-file",type=Path,help="second local client-info-airtime output; no ratio calculation")
    p.add_argument("--ap-name",help="expected AP name for offline ap-port/radio-stats/arm-history/rf-summary/rf-summary-verbose/monitor-ap-list validation")
    p.add_argument("--radio-id",type=int,choices=(0,1,2),help="expected Radio ID for offline radio-stats validation")
    p.add_argument("--client-mac",help="expected MAC for client-trail (required) or client-info-airtime (optional)")
    p.add_argument("--essid",help="expected ESSID for offline aaa-cluster-essid validation")
    a=p.parse_args()
    if a.detail and a.kind in DIAGNOSTIC_KINDS:
        p.error("Use the authenticated local capture viewer for field values.")
    if a.structure_only and a.kind not in DIAGNOSTIC_KINDS:
        p.error("--structure-only requires a supported table or cpu")
    if a.kind=="client-trail" and a.client_mac is None:p.error("--client-mac is required for client-trail")
    if a.client_mac is not None and a.kind not in ("client-trail", "client-info-airtime"):
        p.error("--client-mac is accepted only for client-trail and client-info-airtime")
    if (a.kind=="aaa-cluster-essid") != (a.essid is not None):p.error("--essid is required only for aaa-cluster-essid")
    if (a.kind in ("ap-port","radio-stats","arm-history","rf-summary","rf-summary-verbose","monitor-ap-list")) != (a.ap_name is not None):p.error("--ap-name is required only for ap-port/radio-stats/arm-history/rf-summary/rf-summary-verbose/monitor-ap-list")
    if (a.kind=="radio-stats") != (a.radio_id is not None):p.error("--radio-id is required only for radio-stats")
    if a.compare_file and a.kind!="client-info-airtime":p.error("--compare-file is only for client-info-airtime")
    ctx=None
    try:
        file_size=a.file.stat().st_size
        if file_size>16_000_000:
            raise ParseError("input too large", code="RESPONSE_INVALID")
        with a.file.open(encoding="utf-8-sig", newline="") as source:
            raw=source.read()
        if a.kind in DIAGNOSTIC_KINDS:
            ctx=offline_context(DIAGNOSTIC_KINDS[a.kind], received_bytes=file_size)
            ctx.diagnostics.structure=inspect_structure(DIAGNOSTIC_KINDS[a.kind], raw)
            ctx.diagnostics.structure["trace"]={"run_id": new_run_id()}
        if a.kind in ("airtime-estimate","airtime-counter","counter-epoch"):
            # Offline numerical summaries never disclose supplied epochs,
            # raw counter values, distributions or identifiers, even with --detail.
            print(json.dumps({"kind":a.kind,**PARSERS[a.kind](raw)},ensure_ascii=False,indent=2))
            return
        if a.kind=="client-info-airtime":
            first=parse_client_info(raw, a.client_mac)
            second=None
            if a.compare_file:
                if a.compare_file.stat().st_size>16_000_000:raise ParseError("input too large")
                second=parse_client_info(a.compare_file.read_text(encoding="utf-8-sig"), a.client_mac)
            # Safe summary even when --detail is supplied: no raw fields,
            # peer IDs, MACs, driver interfaces or counter values.
            print(json.dumps({"kind":a.kind,**inspect_client_info(first,second)},ensure_ascii=False,indent=2))
            return
        if a.kind=="bss-standby":
            result=standby_bss_table(raw)
            report={k:v for k,v in result.items() if k != "rows"}
            report.update(status="parsed",kind=a.kind)
            if a.detail:report["observation"]=result
            print(json.dumps(report,ensure_ascii=False,indent=2))
            return
        if a.kind=="aaa-cluster-essid":
            result=aaa_cluster_essid(raw,a.essid)
            report={k:v for k,v in result.items() if k.endswith("_verified") or k in ("command_id","parser_contract","layout","row_count","field_validated")}
            report.update(status="parsed",kind=a.kind)
            if a.detail:report["observation"]=result
            print(json.dumps(report,ensure_ascii=False,indent=2))
            return
        if a.kind=="monitor-ap-list":
            result=monitor_ap_list(raw,a.ap_name)
            report={k:v for k,v in result.items() if k != "rows"}
            report.update(status="parsed",kind=a.kind)
            if a.detail:report["observation"]=result
            print(json.dumps(report,ensure_ascii=False,indent=2))
            return
        if a.kind=="client-trail":
            result=client_trail(raw,a.client_mac)
            report={k:v for k,v in result.items() if k not in ("rows","summary")}
            report.update(status="parsed",kind=a.kind)
            if a.detail:report["observation"]=result
            print(json.dumps(report,ensure_ascii=False,indent=2))
            return
        if a.kind in ("cluster-heartbeat","cluster-vlan-probe","cluster-history"):
            result=PARSERS[a.kind](raw)
            report={k:v for k,v in result.items() if k != "rows"}
            report.update(status="parsed",kind=a.kind)
            if a.detail:report["observation"]=result
            print(json.dumps(report,ensure_ascii=False,indent=2))
            return
        if a.kind=="rf-summary":
            result=rf_summary(raw,a.ap_name)
            report={k:v for k,v in result.items() if k.endswith("_verified") or k in ("field_validated","row_count","unparsed_tail_lines")}
            report.update(status="parsed",kind=a.kind)
            if a.detail:report["observation"]=result
            print(json.dumps(report,ensure_ascii=False,indent=2))
            return
        if a.kind=="rf-summary-verbose":
            result=rf_summary_verbose(raw,a.ap_name)
            report={k:v for k,v in result.items() if k.endswith("_verified") or k in ("field_validated","row_count","unparsed_tail_lines","interface_count")}
            report.update(status="parsed",kind=a.kind)
            if a.detail:report["observation"]=result
            print(json.dumps(report,ensure_ascii=False,indent=2))
            return
        if a.kind=="arm-history":
            result=arm_history(raw,a.ap_name)
            report={k:v for k,v in result.items() if k.endswith("_verified") or k in ("field_validated","interface_count","event_count")}
            report.update(status="parsed",kind=a.kind)
            if a.detail:report["observation"]=result
            print(json.dumps(report,ensure_ascii=False,indent=2))
            return
        if a.kind=="radio-stats":
            result=radio_stats(raw,a.ap_name,a.radio_id)
            report={k:v for k,v in result.items() if k.endswith("_verified") or k in ("field_validated","observed_field_count","ignored_row_count")}
            report.update(status="parsed",kind=a.kind)
            if a.detail:report["observation"]=result
            print(json.dumps(report,ensure_ascii=False,indent=2))
            return
        if a.kind=="ap-port":
            result=port_status(raw,a.ap_name)
            report={"status":"parsed","kind":a.kind,"count":result["row_count"],"field_validated":False,"row_count_verified":False,"physical_uplink_verified":False,"sample_time_verified":False}
            if a.detail:report["observation"]=result
            print(json.dumps(report,ensure_ascii=False,indent=2))
            return
        if ctx is not None:
            result=PARSERS[a.kind](raw,context=ctx)
        else:
            result=PARSERS[a.kind](raw)
    except (OSError,UnicodeError,ParseError) as exc:
        if a.kind in DIAGNOSTIC_KINDS:
            code=exc.code if isinstance(exc,ParseError) and exc.code in PARSE_REASON_LABELS else "RESPONSE_INVALID"
            diag=(exc.diagnostics if isinstance(exc,ParseError) and isinstance(exc.diagnostics,ParseDiagnostics)
                  else (ctx.diagnostics if ctx is not None else offline_context(DIAGNOSTIC_KINDS[a.kind]).diagnostics))
            diag.reason_code=code
            safe=diag.to_dict()
            structure=safe["structure"]
            public_code=(structure or {}).get("reason_code") or code
            report={
                "status":"parse_error",
                "kind":a.kind,
                "reason_code":code if a.diagnostics else public_code,
                "field_validated":False,
                "structure":structure,
            }
            if a.diagnostics:
                report["diagnostics"]=safe
            print(json.dumps(report,ensure_ascii=False,indent=2),flush=True)
            p.exit(2,f"Parser validation failed: {public_code}\n")
        if a.kind=="bss-standby":
            p.exit(2,"Parser validation failed: invalid or unreadable standby BSS table\n")
        if a.kind=="aaa-cluster-essid":
            p.exit(2,"Parser validation failed: invalid or unreadable AAA cluster ESSID output\n")
        if a.kind=="monitor-ap-list":
            p.exit(2,"Parser validation failed: invalid or unreadable monitor AP list\n")
        if a.kind=="client-trail":
            p.exit(2,"Parser validation failed: invalid or unreadable client trail\n")
        if a.kind=="cluster-history":
            p.exit(2,"Parser validation failed: invalid or unreadable cluster history\n")
        if a.kind=="counter-epoch":
            p.exit(2,"Parser validation failed: invalid or unreadable physical counter manifest\n")
        if a.kind in ("airtime-estimate","airtime-counter"):
            p.exit(2,"Parser validation failed: invalid or unreadable airtime manifest\n")
        p.exit(2,"Parser validation failed: "+str(exc)+"\n")
    if isinstance(result,list):
        report={"status":"parsed","kind":a.kind,"count":len(result),"field_validated":False}
        if a.detail:report["rows"]=result
    elif isinstance(result,tuple):
        report={"status":"parsed","kind":a.kind,"model":result[0],"firmware":result[1],"field_validated":False}
    elif isinstance(result,dict):
        report={"status":"parsed","kind":a.kind,"fields":sorted(result),"field_validated":False}
        if a.detail:report["counters"]=result
    else:
        report={"status":"parsed","kind":a.kind,"cpu_percent":result,"field_validated":False}
    if ctx is not None:
        if isinstance(result,list) and ctx.diagnostics.received_row_count is None:
            ctx.diagnostics.received_row_count=len(result)
        safe=ctx.diagnostics.to_dict()
        report["structure"]=safe["structure"]
        if a.structure_only:
            report.pop("cpu_percent",None)
        if a.diagnostics:
            report["diagnostics"]=safe
    partial = ctx is not None and (ctx.diagnostics.dropped_row_count or ctx.diagnostics.batch_complete is False)
    if partial:
        report["status"] = "partial"
        if safe["structure"]["reason_code"]:
            report["reason_code"] = safe["structure"]["reason_code"]
    print(json.dumps(report,ensure_ascii=False,indent=2))
    if partial:
        p.exit(2)
if __name__=="__main__":
    main()
