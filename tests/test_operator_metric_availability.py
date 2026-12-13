"""Verify rendered labels preserve the distinction between zero and no evidence."""
from pathlib import Path
import shutil
import subprocess
import unittest

SOURCE = Path(__file__).resolve().parents[1] / "awqm/static/unified.js"
HARNESS = r"""
const fs=require("fs"),vm=require("vm"),assert=require("node:assert/strict");
const document={body:{dataset:{}},createElement:tag=>({tag,dataset:{},children:[],
  append(...children){this.children.push(...children)},setAttribute(){}})};
const ctx={window:{},document,location:{hash:""},URLSearchParams};
vm.runInNewContext(fs.readFileSync(process.argv[1],"utf8"),ctx);
const {radioMetric,wlcResourceAvailability,collectionSuccessCell}=ctx.window.AwqmUnified;
const fresh={display_fresh:true,observation_status:"observed",observed_at:100};
const noSample={observation_status:"not_run",observation_reason:"awaiting_first_collection"};
const stale={display_fresh:false,observation_status:"delayed",observed_at:100};
const failed={display_fresh:false,observation_status:"failed",observation_reason:"parse_error"};
for(const [value,source,want] of [
  [null,noSample,"미수집"],[null,stale,"갱신 지연"],[null,fresh,"장비 미보고"],
  [null,failed,"미측정"],[undefined,fresh,"미측정"],[101,fresh,"미측정"]
]){
  const cell=radioMetric(value,"interference",source.display_fresh,source);
  assert.equal(cell.textContent,want);
  assert.ok(cell.title);
  assert.equal(cell.children.length,0);
}
const zero=radioMetric(0,"interference",true,fresh);
assert.equal(zero.textContent,"0%");
assert.equal(zero.children[0].value,0);
assert.equal(zero.children[0].dataset.tone,"good");
const old=radioMetric(0,"interference",false,stale);
assert.equal(old.textContent,"0% (갱신 지연)");
assert.equal(old.children[0].dataset.tone,"");
for(const [value,status,want] of [
 [null,"not_collected","미수집"],[null,"stale","갱신 지연"],[0,"observed","0%"],
 [null,"unsupported","장비 미보고"],[null,"disabled","수집 OFF"],
 [null,"permission_denied","권한 부족"],[null,"unavailable","미측정"],
 [24,"stale","24% (갱신 지연)"],[24,"transport_error","24% (CLI 통신 실패)"]
]){
 const [text,hint]=wlcResourceAvailability(value,status);
 assert.equal(text,want);
 if(status!=="observed")assert.ok(hint);
}
const group=radioMetric(null,"interference",true,null,"device_omission");
const noRate=collectionSuccessCell(null);
assert.match(noRate.textContent,/실제 시도 없음|집계 근거 없음/);
const warn=collectionSuccessCell({window_seconds:3600,successes:899,attempts:1000});
assert.match(warn.textContent,/899\s*\/\s*1,000/);
assert.equal(warn.dataset.tone,"warn");
assert.ok(warn.title);
const okay=collectionSuccessCell({window_seconds:3600,successes:9,attempts:10});
assert.notEqual(okay.dataset.tone,"warn");
assert.match(collectionSuccessCell({window_seconds:3600,successes:3,attempts:1}).textContent,/집계 근거 없음/);
assert.equal(group.textContent,"장비 미보고");
assert.ok(group.title);
assert.equal(radioMetric(null,"interference",true,null,"unexpected").textContent,"미측정");
"""

class OperatorMetricAvailabilityTests(unittest.TestCase):
    @unittest.skipUnless(shutil.which("node"), "requires Node.js")
    def test_radio_labels_follow_observation_evidence(self):
        subprocess.run(["node", "-e", HARNESS, str(SOURCE)], check=True, timeout=15)
