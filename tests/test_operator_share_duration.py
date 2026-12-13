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
const one=ui.operatorIncidentLine;
const now=1700000100;
const ap="[AWQM] AP 대표 Radio: 위험 참고 · 관측 2023-11-15 07:13:20 KST · 서비스 영향 미확인";
assert.equal(one("ap",base,now),ap);
assert.match(one("ap",{...base,display_fresh:false},now),/현재 확인 불가 · 관측 시각 미확인/);
assert.match(one("ap",{...base,observed_at:now+1},now),/현재 확인 불가/);
const wlc={available:true,published_at:1700000000,ssh_connection:{status:"disconnected",label:"raw SECRET\n"}};
assert.match(one("wlc",wlc,now),/WLC SSH: 연결 끊김 · 스냅샷 2023-11-15 07:13:20 KST/);
assert.match(one("wlc",{...wlc,available:false},now),/현재 확인 불가 · 스냅샷 시각 미확인/);
assert.match(one("wlc",{...wlc,paused:true,ssh_connection:{status:"connected"}},now),/수집 일시 중지/);
const record={display_state:"RESOLVED",last_at:1700000000,ap_name:"SECRET"};
assert.match(one("incident",record,now),/AP RF 이력: RF 정책 정상화 · 마지막 기록 2023-11-15 07:13:20 KST/);
for(const result of [ap,one("wlc",wlc,now),one("incident",record,now),
                      one("incident",{...record,display_state:"constructor"},now)]){
  assert(!result.match(/PRIVATE|SECRET|\r|\n|function/));
}
assert(!one("incident",{...record,last_at:Infinity},now).includes("정상화"));
assert.equal(one("other",base,now),"");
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
