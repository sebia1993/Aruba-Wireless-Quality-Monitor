"""Settings for visual advice must never turn stale evidence into warning color."""
from pathlib import Path
import shutil
import subprocess
from unittest import TestCase, skipUnless


SOURCE = Path(__file__).resolve().parents[1] / "awqm/static/unified.js"
CHECK = r"""
const fs=require("node:fs"), vm=require("node:vm"), assert=require("node:assert/strict");
const ctx={window:{},document:{body:{dataset:{}}},location:{hash:""},URLSearchParams};
vm.runInNewContext(fs.readFileSync(process.argv[1],"utf8"),ctx);
const ui=ctx.window.AwqmUnified, asData=value=>JSON.parse(JSON.stringify(value));
const defaults={clientWatch:40,clientDanger:60,rfWatch:50,rfDanger:75};
const configured={clientWatch:20,clientDanger:30,rfWatch:40,rfDanger:60};
assert.deepEqual(asData(ui.operatorReferenceThresholds()), defaults);
assert.deepEqual(asData(ui.operatorReferenceThresholds(configured)), configured);
for(const broken of [{...configured,rfDanger:30},{...configured,rfDanger:101},
    {...configured,clientWatch:"20"},{...configured,clientWatch:20.5},
    {...configured,clientWatch:0},{...configured,clientDanger:1001},
    {...configured,cpu:99},{},[]]){
  assert.deepEqual(asData(ui.operatorReferenceThresholds(broken)), defaults);
  assert.deepEqual(asData(ui.operatorViewPrefs({referenceThresholds:broken})), {});
}
assert.deepEqual(asData(ui.operatorViewPrefs({referenceThresholds:configured})),
  {referenceThresholds:configured});
const records=Array.from({length:55},(_,i)=>({at:1797000000+i,event:"saved",username:"PRIVATE"}));
records.unshift({at:1797000100,event:"reset",path:"PRIVATE_PATH"},{at:1,event:"arbitrary"},{at:-1,event:"reset"});
const prefs=asData(ui.operatorViewPrefs({referenceThresholds:configured,thresholdAudit:records}));
assert.equal(prefs.thresholdAudit.length,50);
assert.deepEqual(prefs.thresholdAudit[0],{event:"reset",at:1797000100});
assert.deepEqual(prefs.thresholdAudit[49],{event:"saved",at:1797000048});
assert.equal(JSON.stringify(prefs).includes("PRIVATE"),false);
assert.deepEqual(asData(ui.operatorScreenResetPrefs(prefs)).thresholdAudit,prefs.thresholdAudit);
assert.equal(ui.radioMetricTone(40,"utilization",true,configured),"warn");
assert.equal(ui.radioMetricTone(60,"utilization",true,configured),"bad");
assert.equal(ui.radioMetricTone(60,"utilization",false,configured),"");
assert.equal(ui.radioMetricTone(10,"interference",true,configured),"warn");
assert.equal(ui.radioMetricTone(30,"interference",true,configured),"bad");
const board={available:true,paused:false,published_at:100};
const row={clients:30,display_fresh:true,observation_status:"observed",observed_at:95};
assert.equal(ui.radioClientCrowding(row,board,false,101,configured).tone,"bad");
assert.equal(ui.radioClientCrowding(row,board,true,101,configured),null);
assert.equal(ui.radioClientCrowding(row,board,false,121,configured),null);
assert.equal(ui.apClientHeadroom({...row,clients:19},board,false,101,configured),null);
assert.equal(ui.apClientHeadroom({...row,clients:22},board,false,101,configured).tone,"warn");
assert.equal(ui.apClientHeadroom(row,board,false,101,configured).tone,"bad");
"""


@skipUnless(shutil.which("node"), "Node required for threshold presentation")
class ReferenceThresholds(TestCase):
    def test_atomic_numeric_limits_and_keep_policy_boundaries(self):
        check = subprocess.run(["node", "-e", CHECK, str(SOURCE)], text=True, capture_output=True, timeout=8)
        self.assertEqual(check.returncode, 0, check.stderr)
