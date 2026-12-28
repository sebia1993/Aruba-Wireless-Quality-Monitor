"""Deterministic view-age boundaries independent of the collector clock and transport."""
from pathlib import Path
import shutil
import subprocess
import unittest


@unittest.skipUnless(shutil.which("node"), "Node is required")
class OperatorDisplayFreshness(unittest.TestCase):
    def test_scope_lifetime_and_monotonic_evidence(self):
        harness = r"""
const assert=require("node:assert/strict"), vm=require("node:vm");
const src=require("node:fs").readFileSync("./awqm/static/diagnostic.js","utf8");
const noop=()=>{}, now=10000, ctx=vm.createContext({
  Date:{now:()=>now*1000}, boardFilters:{}, pendingPrivateBookmark:null, overviewSparklines:new Map(),
  incidentsHubState:{}, incidentIndexState:{current:{nocCohort:"prior"}}, obsHubState:{}, boardView:()=>true, expired:false, detailRoute:null,
  sessionGeneration:1, revision:1, view:"overview", desktopHost:false, $:()=>null,
  renderedEvidenceAt:null, renderedCadence:null, renderedRfGroup:"", displayEpoch:0, showOperatorDisplay:noop,
  operatorDisplaySupported:()=>true, updateScopeBar:noop, renderOperatorRecent:noop,
  resetApComparison:noop, resetOperatorReturnScope:noop, resetOperatorNotifications:noop, clearDetail:noop,
});
vm.runInContext(src.slice(src.indexOf("function syncControllerScope("),src.indexOf("function applyScope("))+
  src.slice(src.indexOf("function resetOperatorDisplay("),src.indexOf('$("operator-stale-refresh").addEventListener')),ctx);
const collect=(age,period,pub=now)=>ctx.noteRenderedEvidence({available:true,published_at:pub,
  radio_observation:{controllers:{items:[{last_radio_success_at:now-age,scheduled_radio_interval:period}]}}});
const check=(age,period)=>assert.deepEqual([ctx.renderedEvidenceAt,ctx.renderedCadence],[now-age,period]);
ctx.syncControllerScope("A");collect(5,300);check(5,300);
assert.equal(ctx.incidentIndexState.current.nocCohort,null);
ctx.syncControllerScope("B");collect(600,60);check(600,60);
ctx.syncControllerScope("B");collect(600,3600);collect(650,120);collect(-1,120);collect(1,120,now+1);
ctx.noteRenderedEvidence({available:true,published_at:now,rows:[]});
check(600,60);
ctx.syncControllerScope("A");collect(5,300);check(5,300);
ctx.syncControllerScope("",false,false);collect(1200,120);check(1200,120);
ctx.resetOperatorDisplay();
assert.equal(ctx.renderedEvidenceAt,null);assert.equal(ctx.renderedCadence,null);
ctx.desktopHost=true;ctx.operatorLocal={interval:60};
collect(200,120);check(200,120);
"""
        result = subprocess.run(["node", "-e", harness], cwd=Path(__file__).resolve().parents[1],
                                capture_output=True, text=True, timeout=10)
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_real_timestamps_and_twice_interval_with_three_minute_floor(self):
        harness = r"""
const assert=require("node:assert/strict");
global.window={}; global.document={body:{dataset:{}}}; global.location={hash:""};
require("./awqm/static/unified.js");
const age=window.AwqmUnified.operatorDisplayFreshness;
assert.deepEqual(age(100,60,279),{stale:false,minutes:2});
assert.deepEqual(age(100,60,280),{stale:true,minutes:3});
assert.deepEqual(age(100,300,699),{stale:false,minutes:9});
assert.deepEqual(age(100,300,700),{stale:true,minutes:10});
assert.deepEqual(age(100,undefined,280),{stale:true,minutes:3});
assert.deepEqual(age(100,"300",280),{stale:true,minutes:3});
for(const bad of [undefined,null,0,Infinity,400,"100"])
  assert.deepEqual(age(bad,60,300),{stale:false,minutes:null});
"""
        result = subprocess.run(["node", "-e", harness], cwd=Path(__file__).resolve().parents[1],
                                capture_output=True, text=True, timeout=10)
        self.assertEqual(result.returncode, 0, result.stderr)
