"""RF sparklines contain only valid, same-context committed observations."""
from pathlib import Path
import shutil
import subprocess
import unittest


@unittest.skipUnless(shutil.which("node"), "Node is required")
class OperatorRfSparklineTests(unittest.TestCase):
    def test_thresholds_and_gaps_are_not_fake_observations(self):
        script = r"""
const assert=require("node:assert/strict");
global.window={};
require("./awqm/static/diagnostic-charts.js");
const {sparklineGeometry,quickRfHistory}=window.AwqmDiagnosticCharts;
const r=(observed_at, utilization, interference, context_id="a")=>
  ({observed_at, utilization, interference, context_id});
const data={resolution:"raw",start:100,end:160,rows:[
  r(99,95,90),r(100,0,30),r(110,75,20),r(120,null,40),
  r(130,120,0),r(140,60,25,"b"),r(150,50,-1,"b"),r(160,100,100,"b"),
]};
const lines=sparklineGeometry(data,12);
assert.deepEqual(lines.utilization.segments.map(s=>s.map(p=>p.value)),[[0,75],[60,50]]);
assert.deepEqual(lines.interference.segments.map(s=>s.map(p=>p.value)),[[30,20,40,0],[25]]);
assert.equal(lines.utilization.threshold,75);
assert.equal(lines.interference.threshold,30);
assert.equal(sparklineGeometry({...data,rows:[r(100,5,6),r(145,20,40)]},12).utilization.segments.length,2);
assert.equal(sparklineGeometry({...data,rows:[r(100,10,15,""),r(105,11,16,"")]}).utilization.segments.length,2);
assert.deepEqual(sparklineGeometry({...data,rows:[]}).utilization.segments,[]);
assert.equal(sparklineGeometry({...data,rows:[r(100,5,6),r(105,20,40)]},0).utilization.segments.length,2);
assert.equal(sparklineGeometry({...data,resolution:"1h"}),null);
assert.equal(quickRfHistory({id:"a".repeat(32),observed_at:86400,controller:"WLC-1"},24,90000).get("start"),"1");
assert.equal(quickRfHistory({id:"a".repeat(32),observed_at:86400,controller:"WLC-1"},6,90000).get("end"),"86401");
assert.equal(quickRfHistory({id:"a".repeat(32),observed_at:86400,controller:"WLC-1"},6,90000).get("controller"),"WLC-1");
assert.equal(quickRfHistory({id:"a".repeat(32),observed_at:90001},1,90000),null);
assert.equal(quickRfHistory({id:"a".repeat(32),observed_at:86400},2,90000),null);
"""
        result = subprocess.run(["node", "-e", script], cwd=Path(__file__).resolve().parents[1],
                                capture_output=True, text=True, timeout=10)
        self.assertEqual(result.returncode, 0, result.stderr)
