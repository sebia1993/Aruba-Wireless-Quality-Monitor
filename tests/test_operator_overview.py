"""Exercise the operator overview summary with deterministic fixtures."""
from pathlib import Path
import shutil
import subprocess
import unittest

SOURCE = Path(__file__).resolve().parents[1] / "awqm/static/unified.js"
HARNESS = r"""
const fs = require("fs"), vm = require("vm"), assert = require("node:assert/strict");
const ctx = {window:{}, document:{body:{dataset:{}}}, location:{hash:""}, URLSearchParams};
vm.runInNewContext(fs.readFileSync(process.argv[1], "utf8"), ctx);
const summarize = ctx.window.AwqmUnified.operatorOverview;
const row = {id:"radio-a", status:"danger", controller:"wlc-a"};
const data = {available:true, coherent_controllers:4, expected_controllers:4, published_at:100,
  rf_candidates:{candidate_total:0, coverage_status:"full", scope_rows:3, items:[]}};
assert.equal(summarize(data).state, "clear");
const quiet=ctx.window.AwqmUnified.operatorQuietSummary;
const known={...data,operator_quiet:{verified_at:93,recoveries:0}};
assert.match(quiet(known,false,false,100),/관측된 위험 없음/);
assert.match(quiet({...known,operator_quiet:{verified_at:93,recoveries:2}},false,false,100),/복귀 2건/);
assert.equal(quiet(known,true,false,100),null);
assert.equal(quiet(known,false,true,100),null);
assert.equal(quiet(known,false,false,121),null);
assert.equal(quiet({...known,coherent_controllers:3},false,false,100),null);
assert.equal(summarize({...data, paused:true}).state, "unknown");
assert.equal(summarize({...data, available:false}).state, "unknown");
assert.equal(summarize({...data, published_at:null}).state, "unknown");
assert.equal(summarize({...data, coherent_controllers:3}).state, "partial");
assert.equal(summarize(data, true).state, "partial");
assert.equal(summarize({...data, rf_candidates:{...data.rf_candidates, scope_rows:0}}).state, "partial");
assert.equal(summarize({...data, rf_candidates:{...data.rf_candidates, coverage_status:"partial"}}).state, "partial");
const warning = summarize({...data, coherent_controllers:3, rf_candidates:{candidate_total:14,
  coverage_status:"partial", danger_count:14, watch_count:0,
  items:[...Array(14)].map((_,i)=>({...row,id:"r"+i}))}});
assert.equal(warning.state, "candidates");
assert.equal(warning.items.length, 10);
assert.equal(warning.items[0].controller, "wlc-a");
assert.equal(warning.danger, 14);
assert.equal(warning.watch, 0);
assert.equal(summarize({...data, available:false, rf_candidates:{candidate_total:1,items:[row]}}).items.length, 0);
assert.equal(summarize({...data,rf_candidates:{...data.rf_candidates,maintenance_excluded:1}}).state,"partial");
const tab=ctx.window.AwqmUnified.operatorTabState;
assert.equal(tab(data,{},100).tone,"good");
assert.match(tab({...data,rf_candidates:{...data.rf_candidates,candidate_total:3,danger_count:2,watch_count:1}}, {},100).title,/2.*위험 참고/);
assert.match(tab({...data,rf_candidates:{...data.rf_candidates,candidate_total:3,danger_count:0,watch_count:3}}, {},100).title,/3.*주의 참고/);
assert.equal(tab(data,{},121).tone,"unknown");
assert.match(tab(data,{issues:[{reconnecting:false}]},100).title,/수집 연결 끊김/);
assert.equal(tab({...data,rf_candidates:{...data.rf_candidates,maintenance_excluded:1}}, {},100).tone,"unknown");
const deadline=ctx.window.AwqmUnified.maintenanceDeadline, active=ctx.window.AwqmUnified.activeMaintenance;
const now=Date.parse("2026-12-10T14:30:00Z"), id="a".repeat(32);
assert.equal(deadline("hour",now),now+3600000);
assert.equal(deadline("today",now),Date.parse("2026-12-10T15:00:00Z"));
assert.equal(deadline("off",now),null);
assert.equal(active([[id,now+1],["bad",now+10]],now).size,1);
assert.equal(active([[id,now]],now).size,0);
assert.equal(active([[id,now+86400001]],now).size,0);
const tone = ctx.window.AwqmUnified.radioMetricTone;
assert.equal(tone(49,"utilization",true), "good");
assert.equal(tone(50,"utilization",true), "warn");
assert.equal(tone(75,"utilization",true), "bad");
assert.equal(tone(10,"interference",true), "warn");
assert.equal(tone(30,"interference",true), "bad");
assert.equal(tone(0,"interference",false), "");
assert.equal(tone(null,"interference",true), "");
assert.equal(tone(101,"interference",true), "");
const collection = ctx.window.AwqmUnified.operatorCollectionStatus;
const device={id:"WLC-1",running:true,connection:"연결 성공",next_poll_at:132,observed_at:91};
const local={slots:[device],seenAt:98};
assert.equal(collection(null,local,true,100).caption,"최근 수집 · 다음 수집 32초");
assert.equal(collection(null,{...local,slots:[{...device,current_command:"fixture"}]},true,100).caption,"수집 중");
assert.equal(collection(null,{...local,seenAt:80},true,100).tone,"");
assert.equal(collection(null,{...local,slots:[{...device,observed_at:null}]},true,100).tone,"");
const lost={...device,connection:"연결 끊김"};
assert.equal(collection(null,{...local,slots:[lost]},true,100).issues[0].canRetry,true);
const backoff={...local,slots:[{...lost,retry_at:120}]};
assert.equal(collection(null,backoff,true,100).issues[0].canRetry,false);
const auth={...local,slots:[{...device,running:false,can_start:true,connection:"인증 실패"}]};
assert.equal(collection(null,auth,true,100).issues.length,0);
const incomplete={...local,slots:[{...lost,running:false,can_start:false}]};
assert.equal(collection(null,incomplete,true,100).issues[0].canRetry,false);
assert.equal(collection(null,{...local,handoff:true,slots:[lost]},true,100).issues.length,0);
const service={available:true,published_at:90,controllers:[{id:"WLC-1",next_due_at:105,ssh_connection:{status:"disconnected"}}],
 radio_observation:{publication:{status:"ok",ttl_seconds:30,published_at:90}}};
assert.equal(collection(service,null,false,100).issues[0].canRetry,false);
assert.equal(collection(service,null,false,125).issues.length,0);
"""
class OperatorOverviewTests(unittest.TestCase):
    @unittest.skipUnless(shutil.which("node"), "requires Node.js")
    def test_summary_never_equates_partial_or_paused_with_normal(self):
        subprocess.run(["node", "-e", HARNESS, str(SOURCE)], check=True, timeout=15)
