"""Operator summaries depend only on visible numeric evidence and recorded durations."""
from pathlib import Path
import shutil
import subprocess
import unittest


@unittest.skipUnless(shutil.which("node"), "Node is required")
class OperatorShareDurationTests(unittest.TestCase):
    def test_no_sensitive_fields_and_no_invented_metrics_or_duration(self):
        script = r"""
const assert=require("node:assert/strict");
global.window={};global.document={body:{dataset:{}}};global.location={hash:""};
require("./awqm/static/unified.js");
const ui=window.AwqmUnified;
const base={ap_name:"PRIVATE-LOCATION",controller:"PRIVATE-CONTROLLER",client_id:"SECRET-ID",
            band:"5GHz",channel:36,utilization:84.2,interference:38,clients:42,
            display_fresh:true, observed_at:1700000000, observation_attention:{status:"danger"}};
const text=ui.operatorShareText(base).split("\n");
assert.equal(text.length,3);
assert.match(text[0],/5 GHz ch36.*위험 참고/);
assert.match(text[1],/사용률 84.2% \/ 간섭률 38%/);
assert.match(text[2],/KST/);
assert(!text.join("").match(/PRIVATE|SECRET|42대/));
assert.match(ui.operatorShareText(base,{includeClients:true}),/연결 단말 42대/);
const blocked=ui.operatorShareText({...base,display_fresh:false,band:"https://private",channel:"192.0.2.1"});
assert.match(blocked,/현재 확인 불가/);
assert(!blocked.match(/https|192\.0\.2\.1|84\.2|38%|위험 참고/));
assert.match(ui.operatorShareText({...base,duration:"SECRET"},{recorded:true}),/기록상 관측/);
assert(!ui.operatorShareText({display_fresh:true, utilization:101, interference:NaN, clients:3.5},{includeClients:true}).includes("101"));
const explain=ui.operatorRadioBrief;
const high={...base,noise:-95,observation_attention:{status:"danger",triggers:[
  {metric:"utilization",level:"danger",summary:"RAW LINK"}, {metric:"interference",level:"danger"}]}};
assert.match(explain(high),/채널 사용률 84.2%.*간섭률 38%.*단말 42대.*원인 미확정/);
assert(!explain(high).includes("RAW LINK"));
assert.match(explain({...high,display_fresh:false}),/현재 근거 미확인/);
assert.match(explain({display_fresh:true,observation_attention:{status:"normal_reference"}}),/기준선 이내/);
assert(!explain({display_fresh:true,observation_attention:{status:"incomplete"}}).includes("기준선 이내"));
const duration=ui.incidentObservationDuration;
assert.equal(duration({first_at:100,last_at:160,display_state:"DETECTED"},1000).text,"방금 관측");
assert.equal(duration({first_at:100,last_at:1430,display_state:"PERSISTENT"},10000).text,"22분 관측");
assert(duration({first_at:100,last_at:1430,display_state:"PERSISTENT"},10000).emphasized);
assert.equal(duration({first_at:100,last_at:3820,display_state:"PERSISTENT"},10000).text,"1시간 2분 관측");
for(const row of [{},{first_at:100,last_at:43,display_state:"PERSISTENT"},
                  {first_at:100,last_at:1040,display_state:"UNCONFIRMED"},
                  {first_at:100,last_at:10001,display_state:"DETECTED"},
                  {first_at:100,last_at:1400,ended_at:1410,display_state:"PERSISTENT"}])
  assert.equal(duration(row,10000),null);
"""
        run = subprocess.run(["node", "-e", script], cwd=Path(__file__).resolve().parents[1],
                             capture_output=True, text=True, timeout=10)
        self.assertEqual(run.returncode, 0, run.stderr)
